"""``syrion cloud limits`` (ADR-0023): shown, changed and reset at the PC, every change audited."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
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


def _changes(data_dir: Path) -> list[dict[str, object]]:
    with closing(sqlite3.connect(data_dir / "syrion.db")) as db:
        rows = db.execute(
            "SELECT data FROM audit_events WHERE type = 'cloud.limits_changed' ORDER BY seq"
        ).fetchall()
    return [json.loads(data) for (data,) in rows]


def test_show_lists_every_cloud_model_with_the_defaults(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["cloud", "limits"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "groq/openai/gpt-oss-120b (default)" in out
    assert "gemini/gemini-3.8-flash (default)" in out
    assert "requests a day: 18 (free tier: 20), used in the last 24 hours: 0" in out
    assert "tokens a day:   180,000 (free tier: 200,000)" in out
    assert "spending cap:   $0 a month" in out
    assert "qwen" not in out  # local models have no cloud limits


def test_set_then_reset_is_audited(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["cloud", "limits", "set", "gemini-3.8-flash", "--requests", "10"]) == EXIT_OK
    assert "gemini-3.8-flash: 10 requests a day, no token limit" in capsys.readouterr().out
    assert main(["cloud", "limits"]) == EXIT_OK
    assert "gemini/gemini-3.8-flash (set by you)" in capsys.readouterr().out
    assert main(["cloud", "limits", "reset", "gemini-3.8-flash"]) == EXIT_OK
    assert "18 requests a day" in capsys.readouterr().out
    changes = _changes(data_dir)
    assert [c["new"]["daily_requests"] for c in changes] == [10, 18]  # type: ignore[index]


def test_going_past_the_free_tier_is_warned(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["cloud", "limits", "set", "openai/gpt-oss-20b", "--requests", "2000"]
    assert main([*args, "--no-token-limit", "--spend-cap", "$1.50"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "spending cap $1.5 a month" in out
    assert "Above the free tier's 1,000 requests a day" in out
    assert "Above the free tier's 200,000 tokens a day" in out
    assert "the cap matters only once a" in out


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--requests", "-1"], "must be between 0 and"),
        (["--spend-cap", "lots"], "is not an amount in dollars"),
        (["--spend-cap", "0.0000001"], "a millionth of a dollar"),
        (["--spend-cap", "-2"], "must be between $0 and"),
    ],
)
def test_bad_values_change_nothing(
    data_dir: Path, capsys: pytest.CaptureFixture[str], args: list[str], message: str
) -> None:
    assert main(["cloud", "limits", "set", "openai/gpt-oss-120b", *args]) == EXIT_BROKEN
    assert message in capsys.readouterr().err
    assert not (data_dir / "syrion.db").exists() or _changes(data_dir) == []


def test_nothing_to_change_is_said(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["cloud", "limits", "set", "openai/gpt-oss-120b"]) == EXIT_BROKEN
    assert "Nothing to change" in capsys.readouterr().out


def test_only_cloud_models_and_one_token_option(data_dir: Path) -> None:
    for args in (
        ["cloud", "limits", "set", "qwen3:8b", "--requests", "5"],
        ["cloud", "limits", "set", "openai/gpt-oss-120b", "--tokens", "5", "--no-token-limit"],
    ):
        with pytest.raises(SystemExit):
            main(args)
