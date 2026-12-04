"""``syrion keys`` (ADR-0021): a hidden prompt, no key ever printed or audited, and the cloud models
in ``syrion models`` and ``syrion ask``, which still refuses them."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from syrion_runtime.cli import EXIT_BROKEN, EXIT_OK, EXIT_UNAVAILABLE, main
from syrion_runtime.credentials import ApiKey, KeyStoreError, MemoryKeyStore
from tests.llm.test_cli_llm import ollama  # noqa: F401 - the fake Ollama fixture

KEY = "gsk_" + "s" * 40


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    from syrion_runtime.settings import get_settings

    path = tmp_path / "data"
    monkeypatch.setenv("SYRION_DATA_DIR", str(path))
    get_settings.cache_clear()
    yield path
    get_settings.cache_clear()


def _typed(monkeypatch: pytest.MonkeyPatch, text: str | type[BaseException]) -> list[str]:
    prompts: list[str] = []

    def fake(prompt: str = "") -> str:
        prompts.append(prompt)
        if isinstance(text, type):
            raise text
        return text

    monkeypatch.setattr("syrion_runtime.cli.getpass.getpass", fake)
    return prompts


def _events(data_dir: Path) -> list[tuple[str, str]]:
    with closing(sqlite3.connect(data_dir / "syrion.db")) as db:
        return db.execute("SELECT type, data FROM audit_events ORDER BY seq").fetchall()


def _database_text(data_dir: Path) -> bytes:
    return b"".join(p.read_bytes() for p in data_dir.glob("syrion.db*"))


def test_set_saves_the_key_and_never_shows_it(
    data_dir: Path,
    key_store: MemoryKeyStore,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    prompts = _typed(monkeypatch, f"  {KEY}  ")
    assert main(["keys", "set", "groq"]) == EXIT_OK
    assert key_store.get("groq") == ApiKey(KEY)
    assert prompts == ["Paste the Groq API key (it won't be shown): "]
    captured = capsys.readouterr()
    assert KEY not in captured.out + captured.err
    assert "Saved the Groq API key" in captured.out
    assert "no card" in captured.out
    [(event, data)] = _events(data_dir)
    assert event == "cloud.key_set"
    assert data == '{"provider":"groq","replaced":false}'
    assert KEY.encode() not in _database_text(data_dir)


def test_setting_again_replaces_it(
    data_dir: Path,
    key_store: MemoryKeyStore,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    key_store.set("gemini", ApiKey("AIza" + "o" * 35))
    _typed(monkeypatch, "AIza" + "n" * 35)
    assert main(["keys", "set", "gemini"]) == EXIT_OK
    assert key_store.get("gemini") == ApiKey("AIza" + "n" * 35)
    out = capsys.readouterr().out
    assert "Replaced the Gemini API key" in out
    assert "PRIVATE" in out
    assert _events(data_dir)[0][1] == '{"provider":"gemini","replaced":true}'


@pytest.mark.parametrize("typed", ["", "not a key", "x" * 300])
def test_something_that_is_not_a_key_is_not_saved_or_echoed(
    typed: str,
    data_dir: Path,
    key_store: MemoryKeyStore,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _typed(monkeypatch, typed)
    assert main(["keys", "set", "groq"]) == EXIT_BROKEN
    assert key_store.get("groq") is None
    err = capsys.readouterr().err
    assert "Not saved" in err
    if typed:
        assert typed not in err
    assert not (data_dir / "syrion.db").exists() or _events(data_dir) == []


@pytest.mark.parametrize("interrupt", [EOFError, KeyboardInterrupt])
def test_a_cancelled_prompt_saves_nothing(
    interrupt: type[BaseException],
    data_dir: Path,
    key_store: MemoryKeyStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _typed(monkeypatch, interrupt)
    assert main(["keys", "set", "groq"]) == EXIT_BROKEN
    assert key_store.get("groq") is None


def test_a_store_failure_is_reported(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        "syrion_runtime.credentials.default_key_store", lambda: MemoryKeyStore(writable=False)
    )
    _typed(monkeypatch, KEY)
    assert main(["keys", "set", "groq"]) == EXIT_BROKEN
    assert "Credential Manager" in capsys.readouterr().err


def test_a_key_can_not_be_given_as_an_argument(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["keys", "set", "groq", KEY])
    with pytest.raises(SystemExit):
        main(["keys", "set", "openai"])


def test_list_says_only_set_or_not_set(
    key_store: MemoryKeyStore, capsys: pytest.CaptureFixture[str]
) -> None:
    key_store.set("groq", ApiKey(KEY))
    assert main(["keys", "list"]) == EXIT_OK
    out = capsys.readouterr().out
    assert out.splitlines() == ["groq     set", "gemini   not set", "github   not set"]


def test_list_reports_an_unreadable_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Broken(MemoryKeyStore):
        def get(self, provider: str) -> ApiKey | None:
            raise KeyStoreError("Credential Manager could not read the key (Windows error 5)")

    monkeypatch.setattr("syrion_runtime.credentials.default_key_store", Broken)
    assert main(["keys", "list"]) == EXIT_OK
    assert "unreadable (Credential Manager could not read" in capsys.readouterr().out


def test_remove_deletes_the_key_and_audits_it(
    data_dir: Path, key_store: MemoryKeyStore, capsys: pytest.CaptureFixture[str]
) -> None:
    key_store.set("groq", ApiKey(KEY))
    assert main(["keys", "remove", "groq"]) == EXIT_OK
    assert key_store.get("groq") is None
    assert "Removed the Groq API key" in capsys.readouterr().out
    assert _events(data_dir) == [("cloud.key_removed", '{"provider":"groq"}')]
    assert main(["keys", "remove", "groq"]) == EXIT_OK
    assert "No Groq API key was set" in capsys.readouterr().out
    assert len(_events(data_dir)) == 1


def test_the_github_token_is_set_and_removed_like_a_key(
    data_dir: Path,
    key_store: MemoryKeyStore,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # ADR-0045: the token that starts Job Finder runs, audited under its own name.
    token = "github_pat_" + "g" * 70
    prompts = _typed(monkeypatch, token)
    assert main(["keys", "set", "github"]) == EXIT_OK
    assert key_store.get("github") == ApiKey(token)
    assert prompts == ["Paste the GitHub token (it won't be shown): "]
    out = capsys.readouterr().out
    assert token not in out
    assert "Saved the GitHub token in Credential Manager (Syrion/github)" in out
    assert "Actions: Read and write" in out
    assert "cloud" not in out
    assert main(["keys", "remove", "github"]) == EXIT_OK
    assert key_store.get("github") is None
    out = capsys.readouterr().out
    assert "Removed the GitHub token" in out
    assert "Fine-grained tokens" in out
    assert main(["keys", "remove", "github"]) == EXIT_OK
    assert "No GitHub token was set." in capsys.readouterr().out
    assert _events(data_dir) == [
        ("github.key_set", '{"provider":"github","replaced":false}'),
        ("github.key_removed", '{"provider":"github"}'),
    ]
    assert token.encode() not in _database_text(data_dir)


def test_models_lists_cloud_models_by_key_state(
    data_dir: Path,
    ollama: dict[str, Any],  # noqa: F811
    key_store: MemoryKeyStore,
    capsys: pytest.CaptureFixture[str],
) -> None:
    key_store.set("groq", ApiKey(KEY))
    assert main(["models"]) == EXIT_OK
    out = capsys.readouterr().out
    lines = {line.split()[0]: line for line in out.splitlines() if line[:1].isalnum()}
    assert " cloud " in lines["openai/gpt-oss-120b"]
    assert " key set " in lines["openai/gpt-oss-120b"]
    assert " no key " in lines["gemini-3.8-flash"]
    assert " this PC " in lines["gemma3:4b"]
    pull = next(line for line in out.splitlines() if "ollama pull" in line)
    assert "gpt-oss" not in pull
    assert "gemini" not in pull
    assert "always refused" in out


@pytest.mark.parametrize("model", ["openai/gpt-oss-120b", "gemini-3.8-flash"])
def test_ask_refuses_a_cloud_model_even_with_a_key(
    model: str,
    data_dir: Path,
    ollama: dict[str, Any],  # noqa: F811
    key_store: MemoryKeyStore,
    capsys: pytest.CaptureFixture[str],
) -> None:
    key_store.set("groq", ApiKey(KEY))
    key_store.set("gemini", ApiKey("AIza" + "g" * 35))
    assert main(["ask", "hello", "--model", model]) == EXIT_UNAVAILABLE
    assert "No reply (approval_required)" in capsys.readouterr().err
    assert ollama["bodies"] == []
