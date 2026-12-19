"""``syrion config export|import`` (ADR-0061): settings travel; secrets and passkey grants don't."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from syrion_runtime import config_file
from syrion_runtime.cli import EXIT_BROKEN, EXIT_OK, main
from syrion_runtime.llm import ModelRegistry
from syrion_runtime.search.permission import ChatSearchPermission
from syrion_runtime.settings import get_settings
from syrion_runtime.sources import Sources
from syrion_runtime.storage import backup
from syrion_runtime.storage.database import create_db_engine
from syrion_runtime.tools.apps import AppsStore
from syrion_runtime.websites.service import WebsiteService

CLOUD = next(spec.name for spec in ModelRegistry().all() if spec.cloud)


@pytest.fixture
def use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str], Path]]:
    """Point the commands at one of several data folders: ``use("old")``, ``use("new")``."""
    monkeypatch.setenv("SYRION_PORT", "1031")  # nothing listens there
    monkeypatch.setattr(backup, "limit_access", lambda _: None)

    def switch(name: str) -> Path:
        path = tmp_path / name
        monkeypatch.setenv("SYRION_DATA_DIR", str(path))
        get_settings.cache_clear()
        return path

    yield switch
    get_settings.cache_clear()


def _set_up_old_pc(tmp_path: Path) -> None:
    for name in ("Vault", "Code", "Backups", "Private"):
        (tmp_path / name).mkdir()
    (tmp_path / "budget.xlsx").write_bytes(b"x")
    for command in (
        ["vault", "set", str(tmp_path / "Vault")],
        ["projects", "set", str(tmp_path / "Code")],
        ["roots", "add", str(tmp_path / "Private"), "--restricted"],
        ["backup", "set", str(tmp_path / "Backups")],
        ["sources", "on", "chatgpt"],
        ["apps", "add-site", "YouTube", "https://www.youtube.com/"],
        ["apps", "add-file", "budget", str(tmp_path / "budget.xlsx")],
        ["cloud", "limits", "set", CLOUD, "--requests", "50", "--no-token-limit"],
        ["relay", "enable", "--url", "https://relay.example.com"],
        ["voice", "wake", "on"],
        ["search", "on", "vault"],
    ):
        assert main(command) == EXIT_OK, command


def _without_time(path: Path) -> dict[str, object]:
    data = json.loads(path.read_text(encoding="utf-8"))
    data.pop("exported_at")
    data.pop("turn_on_again")
    return data


def test_export_then_import_on_a_new_pc_gives_the_same_settings(
    use: Callable[[str], Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    use("old")
    _set_up_old_pc(tmp_path)
    exported = tmp_path / "syrion-config.json"
    assert main(["config", "export", str(exported)]) == EXIT_OK
    out = capsys.readouterr().out
    assert "Not in the file, on purpose: API keys" in out
    assert set(json.loads(exported.read_text(encoding="utf-8"))) == {
        "syrion_config",
        "exported_at",
        "folders",
        "roots",
        "sources",
        "apps",
        "cloud_limits",
        "relay",
        "wake_by_voice",
        "turn_on_again",
    }, "nothing else, and no secrets"

    new = use("new")
    assert main(["config", "import", str(exported), "--yes"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "+ Vault: " in out
    assert "+ App budget (file): " in out
    assert "Chat search, in Settings: vault" in out, "a passkey permission is only named"

    again = tmp_path / "again.json"
    assert main(["config", "export", str(again)]) == EXIT_OK
    assert _without_time(again) == _without_time(exported)

    engine = create_db_engine(f"sqlite:///{new / 'syrion.db'}")
    try:
        assert not ChatSearchPermission(engine, Sources(engine)).allowed("vault")
    finally:
        engine.dispose()

    capsys.readouterr()
    assert main(["config", "import", str(exported), "--yes"]) == EXIT_OK
    assert "Nothing to change: this PC already has these settings." in capsys.readouterr().out


def test_import_asks_first_and_no_changes_nothing(
    use: Callable[[str], Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    use("old")
    _set_up_old_pc(tmp_path)
    exported = tmp_path / "syrion-config.json"
    main(["config", "export", str(exported)])
    use("new")
    monkeypatch.setattr("builtins.input", lambda _prompt: "n")
    capsys.readouterr()
    assert main(["config", "import", str(exported)]) == EXIT_OK
    assert "Nothing changed." in capsys.readouterr().out
    assert main(["config", "export", str(tmp_path / "empty.json")]) == EXIT_OK
    empty = json.loads((tmp_path / "empty.json").read_text(encoding="utf-8"))
    assert empty["folders"] == {}
    assert empty["apps"]["list"] == []


def test_import_never_removes_and_goes_on_past_a_refusal(
    use: Callable[[str], Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    new = use("new")
    assert main(["apps", "add-site", "Mine", "https://example.org/"]) == EXIT_OK
    settings_file = tmp_path / "in.json"
    settings_file.write_text(
        json.dumps(
            {
                "syrion_config": 1,
                "folders": {"vault": str(tmp_path / "not-here")},
                "apps": {"list": [{"name": "Docs", "kind": "site", "target": "https://d.org/"}]},
                "turn_on_again": {
                    "websites": [{"url": "https://example.com", "enabled": True, "every": 3600}]
                },
            }
        ),
        encoding="utf-8",
    )
    capsys.readouterr()
    assert main(["config", "import", str(settings_file), "--yes"]) == EXIT_BROKEN
    captured = capsys.readouterr()
    assert "Not changed: Vault: " in captured.err
    assert "1 of 2 changes were refused" in captured.out
    assert "Websites, on the Websites page: https://example.com" in captured.out

    engine = create_db_engine(f"sqlite:///{new / 'syrion.db'}")
    try:
        assert sorted(a.name for a in AppsStore(engine).apps()) == ["Docs", "Mine"]
        assert WebsiteService(engine, stopped=lambda: False).sites() == []
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("content", "why"),
    [
        ("not json", "it can't be read"),
        ("[]", "not a Syrion settings file"),
        ('{"syrion_config": 2}', "update Syrion first"),
        ('{"syrion_config": 1, "folders": {"home": "C:\\\\x"}}', "not a folder Syrion keeps"),
        ('{"syrion_config": 1, "roots": [{"path": 3}]}', "wrong type"),
        ('{"syrion_config": 1, "apps": {"list": [{"name": "x", "kind": "macro"}]}}', "each app"),
        ('{"syrion_config": 1, "cloud_limits": [{"model": "m", "daily_requests": true}]}', "whole"),
        ('{"syrion_config": 1, "wake_by_voice": "yes"}', "wrong type"),
    ],
)
def test_a_bad_file_changes_nothing(
    use: Callable[[str], Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    content: str,
    why: str,
) -> None:
    new = use("new")
    path = tmp_path / "bad.json"
    path.write_text(content, encoding="utf-8")
    assert main(["config", "import", str(path), "--yes"]) == EXIT_BROKEN
    assert why in capsys.readouterr().err
    assert not (new / "syrion.db").exists()


def test_a_huge_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "big.json"
    path.write_text(" " * (config_file.MAX_BYTES + 1), encoding="utf-8")
    with pytest.raises(config_file.ConfigFileError, match="over 256 KB"):
        config_file.read(path)


def test_export_never_overwrites(
    use: Callable[[str], Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    use("old")
    path = tmp_path / "keep.json"
    path.write_text("mine", encoding="utf-8")
    assert main(["config", "export", str(path)]) == EXIT_BROKEN
    assert "already there" in capsys.readouterr().err
    assert path.read_text(encoding="utf-8") == "mine"
