"""Cleaning an uploaded picture before anything else sees it (ADR-0065).

A picture is untrusted. Only JPEG, PNG and WebP are opened, and one larger than ``MAX_PIXELS`` is
refused before it is decoded. It is turned upright from its EXIF orientation, flattened onto white,
made at most ``LONG_SIDE`` pixels a side, and saved again as a plain JPEG. Nothing else from the
upload is kept: no EXIF (so no location, time or camera), no colour profile, no comment, no
thumbnail. The local model, the database and the dashboard only ever get the cleaned JPEG.
"""

from __future__ import annotations

import hashlib
import io
import warnings
from dataclasses import dataclass

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_UPLOAD_BYTES = 15 * 1024 * 1024
MAX_PIXELS = 40_000_000  # a 40-megapixel photo; anything larger is refused unopened
MIN_SIDE = 200
LONG_SIDE = 1600  # enough to read small print; Gemma 3 sees 896 x 896 anyway
QUALITY = 85
FORMATS = ("JPEG", "PNG", "WEBP")


class PictureError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class Cleaned:
    jpeg: bytes
    width: int
    height: int
    sha256: str


def clean(data: bytes) -> Cleaned:
    """The picture saved again as a plain JPEG. Raises PictureError: ``empty``, ``too_large``,
    ``not_a_picture`` or ``too_small``."""
    if not data:
        raise PictureError("empty")
    if len(data) > MAX_UPLOAD_BYTES:
        raise PictureError("too_large")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=FORMATS) as opened:
                if opened.width * opened.height > MAX_PIXELS:
                    raise PictureError("too_large")
                opened.load()
                picture = ImageOps.exif_transpose(opened)
                picture = _flattened(picture)
    except PictureError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise PictureError("too_large") from None
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        raise PictureError("not_a_picture") from None
    if min(picture.width, picture.height) < MIN_SIDE:
        raise PictureError("too_small")
    picture.thumbnail((LONG_SIDE, LONG_SIDE), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    picture.save(out, format="JPEG", quality=QUALITY, optimize=True)
    jpeg = out.getvalue()
    return Cleaned(jpeg, picture.width, picture.height, hashlib.sha256(jpeg).hexdigest())


def _flattened(picture: Image.Image) -> Image.Image:
    """RGB, with any transparency put on white (a receipt's paper)."""
    if picture.mode in ("RGBA", "LA") or (picture.mode == "P" and "transparency" in picture.info):
        rgba = picture.convert("RGBA")
        white = Image.new("RGB", rgba.size, (255, 255, 255))
        white.paste(rgba, mask=rgba.getchannel("A"))
        return white
    return picture.convert("RGB")
