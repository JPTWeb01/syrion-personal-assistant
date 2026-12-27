"""Every uploaded picture is cleaned before anything else sees it (ADR-0065)."""

from __future__ import annotations

import io

import pytest
from PIL import ExifTags, Image

from syrion_runtime.receipts.image import LONG_SIDE, MAX_UPLOAD_BYTES, PictureError, clean

from .conftest import photo


def _opened(jpeg: bytes) -> Image.Image:
    return Image.open(io.BytesIO(jpeg))


def test_a_photo_is_saved_again_as_a_plain_jpeg_without_its_location() -> None:
    exif = Image.Exif()
    exif[ExifTags.Base.Make] = "PhoneMaker"
    exif[ExifTags.Base.DateTime] = "2026:12:20 10:00:00"
    exif[ExifTags.Base.GPSInfo] = {
        ExifTags.GPS.GPSLatitudeRef: "N",
        ExifTags.GPS.GPSLatitude: (49.0, 16.0, 0.0),
    }
    cleaned = clean(photo(exif=exif))
    picture = _opened(cleaned.jpeg)
    assert picture.format == "JPEG"
    assert picture.mode == "RGB"
    assert len(picture.getexif()) == 0
    assert b"PhoneMaker" not in cleaned.jpeg
    assert "icc_profile" not in picture.info
    assert (cleaned.width, cleaned.height) == (600, 900)
    assert len(cleaned.sha256) == 64


def test_a_sideways_photo_is_turned_upright() -> None:
    exif = Image.Exif()
    exif[ExifTags.Base.Orientation] = 6  # the camera was turned: show it rotated 90 degrees
    cleaned = clean(photo(600, 900, exif=exif))
    assert (cleaned.width, cleaned.height) == (900, 600)


def test_a_large_photo_is_made_smaller() -> None:
    cleaned = clean(photo(2400, 4000))
    assert max(cleaned.width, cleaned.height) == LONG_SIDE
    assert cleaned.width == 960


def test_png_and_webp_are_read_and_transparency_goes_white() -> None:
    clear = clean(photo(fmt="PNG", mode="RGBA", color=(0, 0, 0, 0)))
    pixel = _opened(clear.jpeg).getpixel((10, 10))
    assert isinstance(pixel, tuple)
    assert min(pixel) > 245
    assert clean(photo(fmt="WEBP")).width == 600


def test_the_same_picture_cleans_the_same() -> None:
    assert clean(photo()).sha256 == clean(photo()).sha256
    assert clean(photo()).sha256 != clean(photo(color=(0, 0, 200))).sha256


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (b"", "empty"),
        (b"not a picture at all", "not_a_picture"),
        (b"%PDF-1.7\n", "not_a_picture"),
        (b"GIF89a" + b"\0" * 50, "not_a_picture"),
        (b"\xff" * (MAX_UPLOAD_BYTES + 1), "too_large"),
    ],
)
def test_what_isnt_a_usable_picture_is_refused(data: bytes, code: str) -> None:
    with pytest.raises(PictureError) as refused:
        clean(data)
    assert refused.value.code == code


def test_gifs_and_tiny_pictures_are_refused() -> None:
    with pytest.raises(PictureError) as gif:
        clean(photo(fmt="GIF", mode="P", color=(1,)))
    assert gif.value.code == "not_a_picture"
    with pytest.raises(PictureError) as tiny:
        clean(photo(150, 900))
    assert tiny.value.code == "too_small"


def test_a_signed_32_bit_tiff_is_never_opened() -> None:
    """Pillow's ImageMath flaw (GHSA-rr9w-vmjp-9cg9) needs a mode-I image from a TIFF; CI's audit
    skips that advisory because a TIFF is refused before it is decoded and ImageMath is never used.
    """
    buffer = io.BytesIO()
    Image.new("I", (900, 900), -(2**31)).save(buffer, format="TIFF")
    with pytest.raises(PictureError) as tiff:
        clean(buffer.getvalue())
    assert tiff.value.code == "not_a_picture"


def test_a_cut_off_picture_is_refused() -> None:
    with pytest.raises(PictureError) as cut:
        clean(photo()[:400])
    assert cut.value.code == "not_a_picture"


def test_a_picture_with_too_many_pixels_is_refused_before_it_is_decoded() -> None:
    huge = photo(8000, 5001, fmt="PNG", mode="L", color=(255,))
    with pytest.raises(PictureError) as refused:
        clean(huge)
    assert refused.value.code == "too_large"
