"""The handle-based file layer against a real file system: links, junctions, short names."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from syrion_runtime.canonical import sha256_hex
from syrion_runtime.tools import fs
from syrion_runtime.tools.paths import FileRefused
from tests.tools.conftest import IS_WINDOWS, windows_only


def _code(call: object, *args: object) -> str:
    with pytest.raises(FileRefused) as refused:
        call(*args)  # type: ignore[operator]
    return refused.value.code


def _symlink(link: Path, target: Path, *, directory: bool) -> None:
    try:
        os.symlink(target, link, target_is_directory=directory)
    except OSError as error:  # Windows without Developer Mode or admin rights
        pytest.skip(f"cannot create symlinks here: {error}")


def _junction(link: Path, target: Path) -> None:
    import _winapi  # type: ignore[import-not-found,unused-ignore]

    _winapi.CreateJunction(str(target), str(link))


# -- reading -----------------------------------------------------------------------------------


def test_reads_a_regular_file(vault: Path) -> None:
    assert fs.read_file(str(vault / "note.md"), 1024) == b"# Roadmap\nShip 2d.\n".replace(
        b"\n", os.linesep.encode()
    )


def test_read_limit_is_enforced(vault: Path) -> None:
    big = vault / "big.bin"
    big.write_bytes(b"x" * 2049)
    assert _code(fs.read_file, str(big), 2048) == "too_large"
    assert fs.read_file(str(big), 2049) == b"x" * 2049


def test_missing_and_wrong_kinds(vault: Path) -> None:
    assert _code(fs.read_file, str(vault / "nope.md"), 10) == "not_found"
    assert _code(fs.read_file, str(vault / "projects"), 10) == "not_a_file"
    assert _code(fs.list_directory, str(vault / "note.md"), 10) == "not_a_directory"
    assert _code(fs.check_directory, str(vault / "nope")) == "not_found"


def test_hard_linked_file_is_refused(vault: Path, outside: Path) -> None:  # S-03
    link = vault / "innocent.md"
    os.link(outside / "secret.txt", link)
    assert _code(fs.read_file, str(link), 1024) == "hard_link"
    assert _code(fs.check_file, str(outside / "secret.txt")) == "hard_link"


def test_symlinked_file_is_refused(vault: Path, outside: Path) -> None:  # S-03
    link = vault / "shortcut.md"
    _symlink(link, outside / "secret.txt", directory=False)
    assert _code(fs.read_file, str(link), 1024) == "link"


def test_file_through_a_symlinked_folder_is_refused(vault: Path, outside: Path) -> None:
    link = vault / "elsewhere"
    _symlink(link, outside, directory=True)
    assert _code(fs.read_file, str(link / "secret.txt"), 1024) == "moved"
    assert _code(fs.list_directory, str(link), 10) == "link"


@windows_only
def test_junction_is_refused(vault: Path, outside: Path) -> None:  # S-03
    link = vault / "junction"
    _junction(link, outside)
    assert _code(fs.list_directory, str(link), 10) == "link"
    assert _code(fs.check_directory, str(link)) == "link"


@windows_only
def test_file_through_a_junction_is_refused(vault: Path, outside: Path) -> None:  # S-03
    link = vault / "junction"
    _junction(link, outside)
    assert _code(fs.read_file, str(link / "secret.txt"), 1024) == "moved"
    assert _code(fs.check_file, str(link / "secret.txt")) == "moved"


@windows_only
def test_short_names_are_refused(vault: Path) -> None:
    import ctypes

    long_dir = vault / "a folder with a long name"
    long_dir.mkdir()
    (long_dir / "note.md").write_text("x", encoding="utf-8")
    buffer = ctypes.create_unicode_buffer(1024)
    ctypes.windll.kernel32.GetShortPathNameW(str(long_dir), buffer, 1024)  # type: ignore[attr-defined,unused-ignore]
    short = buffer.value
    if not short or short.lower() == str(long_dir).lower():
        pytest.skip("8.3 short names are disabled on this volume")
    assert _code(fs.read_file, short + "\\note.md", 10) == "moved"


@windows_only
def test_different_case_is_the_same_file(vault: Path) -> None:
    upper = str(vault / "NOTE.MD")
    fs.check_file(upper)
    assert fs.read_file(upper, 1024).startswith(b"# Roadmap")


@windows_only
def test_alternate_data_stream_is_not_reached_by_its_file(vault: Path) -> None:
    note = vault / "note.md"
    with open(str(note) + ":hidden", "w", encoding="utf-8") as stream:
        stream.write("smuggled")
    assert b"smuggled" not in fs.read_file(str(note), 1024)


# -- listing -----------------------------------------------------------------------------------


def test_lists_one_level_with_kinds(vault: Path) -> None:
    entries, truncated = fs.list_directory(str(vault), 100)
    assert not truncated
    kinds = {e.name: e.kind for e in entries}
    assert kinds == {"note.md": "file", "projects": "directory", "private": "directory"}
    sizes = {e.name: e.size for e in entries if e.kind == "file"}
    assert sizes["note.md"] == (vault / "note.md").stat().st_size


def test_listing_never_follows_links(vault: Path, outside: Path) -> None:
    if IS_WINDOWS:
        _junction(vault / "junction", outside)
        name = "junction"
    else:
        _symlink(vault / "elsewhere", outside, directory=True)
        name = "elsewhere"
    entries, _ = fs.list_directory(str(vault), 100)
    assert {e.name: e.kind for e in entries}[name] == "link"
    assert "secret.txt" not in {e.name for e in entries}


def test_listing_is_truncated_at_the_limit(vault: Path) -> None:
    for i in range(20):
        (vault / "projects" / f"n{i:02}.md").write_text("x", encoding="utf-8")
    entries, truncated = fs.list_directory(str(vault / "projects"), 5)
    assert truncated
    assert len(entries) == 5


def test_empty_folder(vault: Path) -> None:
    empty = vault / "empty"
    empty.mkdir()
    assert fs.list_directory(str(empty), 10) == ([], False)


# -- real_directory ----------------------------------------------------------------------------


def test_real_directory_resolves_to_the_canonical_path(tmp_path: Path, base: Path) -> None:
    (tmp_path / "Vault").mkdir()
    assert fs.real_directory(str(tmp_path / "Vault")) == str(base / "Vault")
    if IS_WINDOWS:  # the stored root keeps the folder's real case and long names
        assert fs.real_directory(str(tmp_path / "vault")) == str(base / "Vault")
    assert _code(fs.real_directory, str(tmp_path / "missing")) == "not_found"


# -- writing (ADR-0030) ------------------------------------------------------------------------


def test_creates_a_new_file(vault: Path) -> None:
    fs.write_new_file(str(vault / "new.md"), b"# New\n")
    assert (vault / "new.md").read_bytes() == b"# New\n"


def test_create_never_replaces_anything(vault: Path) -> None:
    assert _code(fs.write_new_file, str(vault / "note.md"), b"x") == "exists"
    assert (vault / "note.md").read_text(encoding="utf-8").startswith("# Roadmap")
    assert _code(fs.write_new_file, str(vault / "projects"), b"x") == "exists"


def test_create_needs_an_existing_folder(vault: Path) -> None:
    assert _code(fs.write_new_file, str(vault / "nowhere" / "new.md"), b"x") == "not_found"


def test_create_through_a_symlinked_name_is_refused(vault: Path, outside: Path) -> None:
    _symlink(vault / "link.md", outside / "target.md", directory=False)
    assert _code(fs.write_new_file, str(vault / "link.md"), b"x") == "exists"
    assert not (outside / "target.md").exists()


@windows_only
def test_create_through_a_junction_is_refused(vault: Path, outside: Path) -> None:  # S-03
    _junction(vault / "junction", outside)
    assert _code(fs.write_new_file, str(vault / "junction" / "new.md"), b"x") == "link"
    assert not (outside / "new.md").exists()


def test_replaces_a_file_whose_content_is_as_expected(vault: Path) -> None:
    path = vault / "note.md"
    old = path.read_bytes()
    fs.replace_file(str(path), b"new text", sha256_hex(old), 1024)
    assert path.read_bytes() == b"new text"
    assert sorted(p.name for p in vault.iterdir()) == ["note.md", "private", "projects"]


def test_replace_refuses_a_changed_file(vault: Path) -> None:  # a Syncthing change in between
    path = vault / "note.md"
    expected = sha256_hex(path.read_bytes())
    path.write_text("edited on the phone", encoding="utf-8")
    assert _code(fs.replace_file, str(path), b"mine", expected, 1024) == "changed"
    assert path.read_text(encoding="utf-8") == "edited on the phone"
    assert sorted(p.name for p in vault.iterdir()) == ["note.md", "private", "projects"]


def test_replace_refuses_a_hard_linked_file(vault: Path, outside: Path) -> None:  # S-03
    os.link(outside / "secret.txt", vault / "twin.md")
    data = (vault / "twin.md").read_bytes()
    assert _code(fs.replace_file, str(vault / "twin.md"), b"x", sha256_hex(data), 1024) == (
        "hard_link"
    )
    assert (outside / "secret.txt").read_bytes() == data


def test_moves_a_file_to_a_new_name(vault: Path) -> None:
    fs.move_file(str(vault / "note.md"), str(vault / "projects" / "roadmap.md"))
    assert not (vault / "note.md").exists()
    assert (vault / "projects" / "roadmap.md").read_text(encoding="utf-8").startswith("# Roadmap")


def test_move_never_replaces_a_file(vault: Path) -> None:
    source, taken = vault / "note.md", vault / "projects" / "syrion.md"
    assert _code(fs.move_file, str(source), str(taken)) == "exists"
    assert source.exists()
    assert taken.read_text(encoding="utf-8") == "Syrion notes"


@windows_only
def test_move_into_a_junction_is_refused(vault: Path, outside: Path) -> None:  # S-03
    _junction(vault / "junction", outside)
    assert _code(fs.move_file, str(vault / "note.md"), str(vault / "junction" / "n.md")) == ("link")
    assert (vault / "note.md").exists()
    assert not (outside / "n.md").exists()
