"""``syrion vault`` and ``syrion sources`` (ADR-0029)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from syrion_runtime.cli import EXIT_BROKEN, EXIT_OK, main


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    from syrion_runtime.settings import get_settings

    path = tmp_path / "data"
    monkeypatch.setenv("SYRION_DATA_DIR", str(path))
    get_settings.cache_clear()
    yield path
    get_settings.cache_clear()


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    root = Path(os.path.realpath(tmp_path)) / "Vault"
    (root / "99_Restricted").mkdir(parents=True)
    return root


def test_vault_set_show_clear(
    data_dir: Path, vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["vault", "show"]) == EXIT_OK
    assert "No vault set" in capsys.readouterr().out
    assert main(["vault", "set", str(vault)]) == EXIT_OK
    out = capsys.readouterr().out
    assert str(vault) in out
    assert "Added PRIVATE root" in out
    assert "Added RESTRICTED root" in out
    assert main(["vault", "set", str(vault)]) == EXIT_OK
    assert "already in place" in capsys.readouterr().out
    assert main(["vault", "show"]) == EXIT_OK
    out = capsys.readouterr().out
    assert f"Vault: {vault}" in out
    assert "source: on" in out
    assert main(["vault", "clear"]) == EXIT_OK
    assert "Vault cleared" in capsys.readouterr().out
    assert main(["vault", "clear"]) == EXIT_OK
    assert "No vault was set" in capsys.readouterr().out


def test_vault_set_refuses_a_missing_folder(
    data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["vault", "set", str(tmp_path / "nope")]) == EXIT_BROKEN
    assert "Vault not set" in capsys.readouterr().err


def test_sources_list_and_switch(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["sources"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "on   vault" in out
    assert "on   groq" in out
    assert main(["sources", "off", "groq"]) == EXIT_OK
    assert "groq switched off" in capsys.readouterr().out
    assert main(["sources", "off", "groq"]) == EXIT_OK
    assert "already off" in capsys.readouterr().out
    assert main(["sources", "list"]) == EXIT_OK
    assert "off  groq" in capsys.readouterr().out
    assert main(["sources", "on", "groq"]) == EXIT_OK
    assert "groq switched on" in capsys.readouterr().out
    assert main(["sources", "off", "chatgpt"]) == EXIT_BROKEN
    assert "unknown_source" in capsys.readouterr().err


def test_chat_search_switches(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["search"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "off  vault" in out
    assert "off  phone" in out
    assert "0 passages" in out
    assert main(["search", "on", "chats"]) == EXIT_OK
    assert "lasts 90 days" in capsys.readouterr().out
    assert main(["search", "status"]) == EXIT_OK
    assert "on   chats" in capsys.readouterr().out
    assert main(["search", "off", "chats"]) == EXIT_OK
    assert "chats switched off" in capsys.readouterr().out
    assert main(["search", "off", "chats"]) == EXIT_OK
    assert "already off" in capsys.readouterr().out
    assert main(["search", "on", "email"]) == EXIT_BROKEN
    assert "unknown_switch" in capsys.readouterr().err
    assert main(["sources", "off", "vault"]) == EXIT_OK
    assert main(["search", "on", "vault"]) == EXIT_BROKEN
    assert "source_off" in capsys.readouterr().err
    assert main(["search", "rebuild"]) == EXIT_OK
    assert "Index cleared" in capsys.readouterr().out


def test_notes_backups_and_restore(
    data_dir: Path, vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:  # ADR-0030
    from syrion_runtime.tools.note_backups import NoteBackups

    note = vault / "03_Projects" / "Syrion.md"
    note.parent.mkdir()
    note.write_text("# Before\n", encoding="utf-8")
    assert main(["vault", "set", str(vault)]) == EXIT_OK
    assert main(["notes", "backups"]) == EXIT_OK
    assert "No note backups" in capsys.readouterr().out

    backup = NoteBackups(data_dir).save("03_Projects/Syrion.md", note.read_bytes())
    note.write_text("# After\n", encoding="utf-8")
    assert main(["notes", "backups"]) == EXIT_OK
    assert backup.id in capsys.readouterr().out

    assert main(["notes", "restore", backup.id]) == EXIT_OK
    out = capsys.readouterr().out
    assert "Restored 03_Projects/Syrion.md" in out
    assert note.read_text(encoding="utf-8") == "# Before\n"
    # The version it replaced was itself backed up.
    assert len(NoteBackups(data_dir).list()) == 2

    assert main(["notes", "restore", "../../nope"]) == EXIT_BROKEN
    assert "Not restored (not_found)" in capsys.readouterr().err


def test_notes_restore_refuses_a_restricted_note(
    data_dir: Path, vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from syrion_runtime.tools.note_backups import NoteBackups

    assert main(["vault", "set", str(vault)]) == EXIT_OK
    backup = NoteBackups(data_dir).save("99_Restricted/bank.md", b"payments")
    assert main(["notes", "restore", backup.id]) == EXIT_BROKEN
    assert "Not restored (restricted)" in capsys.readouterr().err
    assert not (vault / "99_Restricted" / "bank.md").exists()
