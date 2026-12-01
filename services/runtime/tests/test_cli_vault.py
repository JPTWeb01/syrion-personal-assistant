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
