"""Importing ChatGPT and Claude exports into the vault (6c, ADR-0034)."""

from __future__ import annotations

import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from syrion_runtime.audit.chain import iter_events
from syrion_runtime.cli import main
from syrion_runtime.sources import SourceError, Sources
from syrion_runtime.tools.chat_import import (
    MAX_EXPORT_BYTES,
    PART_BYTES,
    ImportRefused,
    import_chats,
    parse_chatgpt,
    parse_claude,
    read_export,
    render,
)
from syrion_runtime.tools.paths import PathPolicy
from syrion_runtime.tools.roots import Classification, RootStore
from syrion_runtime.tools.vault import VaultStore, archive_source

SECRET = "gsk_" + "Z" * 32
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


def _node(node_id: str, parent: str | None, role: str, text: Any, kind: str = "text") -> Any:
    return {
        "id": node_id,
        "parent": parent,
        "children": [],
        "message": {
            "author": {"role": role},
            "content": {"content_type": kind, "parts": [text]},
            "create_time": 1_764_000_000,
            "metadata": {},
        },
    }


def chatgpt(conv_id: str, title: str, *turns: tuple[str, str], **extra: Any) -> dict[str, Any]:
    mapping: dict[str, Any] = {"root": {"id": "root", "parent": None, "message": None}}
    parent = "root"
    for n, (role, text) in enumerate(turns):
        mapping[f"n{n}"] = _node(f"n{n}", parent, role, text)
        parent = f"n{n}"
    return {
        "conversation_id": conv_id,
        "title": title,
        "create_time": 1_764_000_000,
        "update_time": 1_764_100_000,
        "mapping": mapping,
        "current_node": parent,
        **extra,
    }


def claude(conv_id: str, name: str, *turns: tuple[str, str]) -> dict[str, Any]:
    return {
        "uuid": conv_id,
        "name": name,
        "created_at": "2026-11-20T10:00:00.000000Z",
        "updated_at": "2026-11-21T10:00:00.000000Z",
        "chat_messages": [
            {
                "sender": sender,
                "text": text,
                "content": [{"type": "text", "text": text}],
                "created_at": "2026-11-20T10:01:00Z",
                "attachments": [],
                "files": [],
            }
            for sender, text in turns
        ],
    }


def export_zip(base: Path, items: list[Any], name: str = "export.zip") -> Path:
    path = base / name
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("conversations.json", json.dumps(items))
        archive.writestr("user.json", "{}")
    return path


@pytest.fixture
def vaults(engine: Engine, store: RootStore, vault: Path) -> VaultStore:
    stores = VaultStore(engine, store)
    stores.set(vault)
    return stores


@pytest.fixture
def policy(store: RootStore) -> PathPolicy:
    return PathPolicy(store.views, protected=store.protected)


def _run(items: list[Any], vaults: VaultStore, policy: PathPolicy, **kw: Any) -> Any:
    return import_chats(items, vaults, policy, clock=lambda: NOW, **kw)


def _notes(vault: Path, provider: str) -> dict[str, str]:
    folder = vault / "05_Archive" / "AI Chats" / provider
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(folder.glob("*.md"))}


# -- reading exports ----------------------------------------------------------------------------


def test_chatgpt_follows_the_current_branch_and_keeps_only_what_was_said() -> None:
    item = chatgpt("abcdef12-3456", "Adobo", ("user", "Which vinegar?"), ("assistant", "Cane."))
    mapping = item["mapping"]
    mapping["old"] = _node("old", "n0", "assistant", "An edited-away answer")
    mapping["sys"] = _node("sys", "root", "system", "You are ChatGPT")
    mapping["n1"]["parent"] = "n0"
    mapping["tool"] = _node("tool", "n1", "tool", "browsing result")
    mapping["think"] = _node("think", "tool", "assistant", "hidden reasoning", kind="thoughts")
    item["current_node"] = "n1"
    conversation = parse_chatgpt(item)
    assert conversation is not None
    assert [(m.role, m.text) for m in conversation.messages] == [
        ("user", "Which vinegar?"),
        ("assistant", "Cane."),
    ]
    assert conversation.id == "abcdef12-3456"


def test_chatgpt_images_are_left_out_and_say_so() -> None:
    item = chatgpt("abcdef12", "Pic", ("user", "x"))
    item["mapping"]["n0"]["message"]["content"] = {
        "content_type": "multimodal_text",
        "parts": [{"asset_pointer": "file-service://x"}, "What is this?"],
    }
    conversation = parse_chatgpt(item)
    assert conversation is not None
    assert conversation.messages[0].text == "[an image or file, left out]\n\nWhat is this?"


def test_claude_messages_and_attachments() -> None:
    item = claude("1234abcd-0000", "Plan", ("human", "Hi"), ("assistant", "Hello"))
    item["chat_messages"][0]["attachments"] = [{"file_name": "cv.pdf"}]
    conversation = parse_claude(item)
    assert conversation is not None
    assert [(m.role, m.text) for m in conversation.messages] == [
        ("user", "Hi\n\n[1 attached file, left out]"),
        ("assistant", "Hello"),
    ]


def test_an_export_is_read_from_its_zip_without_extracting(base: Path) -> None:
    path = export_zip(base, [claude("1234abcd", "A", ("human", "x"))])
    assert read_export(str(path))[0]["uuid"] == "1234abcd"
    assert sorted(p.name for p in base.iterdir() if p.is_file()) == ["export.zip"]


def test_not_an_export_is_refused(base: Path) -> None:
    bad = base / "x.zip"
    with zipfile.ZipFile(bad, "w") as archive:
        archive.writestr("notes.txt", "hi")
    with pytest.raises(ImportRefused) as refused:
        read_export(str(bad))
    assert refused.value.code == "no_conversations"
    (base / "c.json").write_text('{"a": 1}', encoding="utf-8")
    with pytest.raises(ImportRefused) as refused:
        read_export(str(base / "c.json"))
    assert refused.value.code == "not_an_export"


def test_a_size_the_zip_header_understates_is_still_capped(
    base: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = export_zip(base, [claude("1234abcd", "A", ("human", "x" * 5000))])
    monkeypatch.setattr("syrion_runtime.tools.chat_import.MAX_EXPORT_BYTES", 1000)
    with pytest.raises(ImportRefused) as refused:
        read_export(str(path))
    assert refused.value.code == "too_large"
    assert MAX_EXPORT_BYTES == 512 * 1024 * 1024


# -- writing notes ------------------------------------------------------------------------------


def test_one_note_per_conversation_in_the_archive(
    vaults: VaultStore, policy: PathPolicy, vault: Path
) -> None:
    items = [
        chatgpt("abcdef12-1", "Adobo: vinegar?", ("user", "Which?"), ("assistant", "Cane.")),
        chatgpt("bcdef123-2", "", ("user", "Hi"), ("assistant", "Hello")),
    ]
    result = _run(items, vaults, policy)
    assert (result.provider, result.conversations, result.written, result.notes) == (
        "chatgpt",
        2,
        2,
        2,
    )
    notes = _notes(vault, "ChatGPT")
    assert sorted(notes) == [
        "2025-11-24 Adobo vinegar (abcdef12).md",
        "2025-11-24 Untitled (bcdef123).md",
    ]
    text = notes["2025-11-24 Adobo vinegar (abcdef12).md"]
    assert text.startswith("---\nclassification: private\nsource: chatgpt\n")
    assert "conversation: abcdef12-1\n" in text
    assert "# Adobo: vinegar?\n" in text
    assert "## You · 2025-11-24 16:00 UTC\n\n~~~text\nWhich?\n~~~\n" in text
    assert "## ChatGPT · " in text


def test_importing_again_never_overwrites(
    vaults: VaultStore, policy: PathPolicy, vault: Path
) -> None:
    items = [claude("1234abcd-0", "Plan", ("human", "Hi"), ("assistant", "Hello"))]
    _run(items, vaults, policy)
    name, _ = next(iter(_notes(vault, "Claude").items()))
    note = vault / "05_Archive" / "AI Chats" / "Claude" / name
    note.write_text("edited by the owner", encoding="utf-8")
    renamed = [claude("1234abcd-0", "Plan, renamed", ("human", "Hi"), ("assistant", "More"))]
    again = _run(renamed, vaults, policy)
    assert (again.written, again.already) == (0, 1)
    assert note.read_text(encoding="utf-8") == "edited by the owner"
    assert len(_notes(vault, "Claude")) == 1


def test_a_conversation_with_a_secret_is_not_written(
    vaults: VaultStore, policy: PathPolicy, vault: Path
) -> None:
    items = [
        claude("1234abcd", "Keys", ("human", f"my key is {SECRET}")),
        claude("5678abcd", "Fine", ("human", "nothing here")),
    ]
    result = _run(items, vaults, policy)
    assert (result.written, result.secret) == (1, 1)
    notes = _notes(vault, "Claude")
    assert list(notes) == ["2026-11-20 Fine (5678abcd).md"]
    assert all(SECRET not in t for t in notes.values())


def test_message_text_is_inert(vaults: VaultStore, policy: PathPolicy, vault: Path) -> None:
    hostile = (
        "---\nclassification: public\n---\n# Not a heading\n"
        "![x](https://tracker.example/p.png) <img src=https://e.example> [[Other note]]\n"
        "~~~~\nfence escape?\n~~~~"
    )
    _run([claude("1234abcd", "# Title", ("assistant", hostile))], vaults, policy)
    text = next(iter(_notes(vault, "Claude").values()))
    assert text.count("classification:") == 2  # ours, and the quoted one inside the fence
    assert text.startswith("---\nclassification: private\n")
    block = text.split("~~~~~text\n", 1)[1]
    assert block.endswith("\n~~~~~\n")  # longer than any fence inside
    assert "# Title\n" in text
    assert "## Title" not in text


def test_a_long_conversation_is_split_into_parts(
    vaults: VaultStore, policy: PathPolicy, vault: Path
) -> None:
    long = "word " * 40_000  # 200 KB a message, the cap
    turns = [("human", long), ("assistant", long)] * 3
    result = _run([claude("1234abcd", "Long", *turns)], vaults, policy)
    notes = _notes(vault, "Claude")
    assert result.notes == len(notes) >= 2
    assert all(len(t.encode("utf-8")) <= PART_BYTES for t in notes.values())
    assert "(part 1 of" in notes["2026-11-20 Long (1234abcd) part 1.md"]


def test_a_dry_run_writes_nothing(vaults: VaultStore, policy: PathPolicy, vault: Path) -> None:
    result = _run([claude("1234abcd", "Plan", ("human", "Hi"))], vaults, policy, dry_run=True)
    assert (result.written, result.names) == (1, ["2026-11-20 Plan (1234abcd).md"])
    assert not (vault / "05_Archive").exists()


def test_empty_and_unreadable_conversations_are_counted(
    vaults: VaultStore, policy: PathPolicy
) -> None:
    items = [claude("1234abcd", "Empty"), {"chat_messages": []}, "junk"]
    result = _run(items, vaults, policy)
    assert (result.empty, result.unreadable, result.written) == (1, 2, 0)


def test_a_restricted_archive_folder_is_refused(
    engine: Engine, store: RootStore, vault: Path, policy: PathPolicy
) -> None:
    (vault / "05_Archive").mkdir()
    vaults = VaultStore(engine, store)
    vaults.set(vault)
    store.add(vault / "05_Archive", Classification.RESTRICTED)
    with pytest.raises(ImportRefused) as refused:
        _run([claude("1234abcd", "Plan", ("human", "Hi"))], vaults, policy)
    assert refused.value.code == "restricted"


def test_render_keeps_each_part_under_the_read_limit() -> None:
    conversation = parse_claude(claude("1234abcd", "X", ("human", "y" * 2_000_000)))
    assert conversation is not None
    # A message is capped at 200,000 characters (800 KB at most), so it always fits in one part.
    assert len(conversation.messages[0].text) == 200_000
    parts = render(conversation, NOW)
    assert len(parts) == 1
    assert len(parts[0].encode("utf-8")) <= PART_BYTES


# -- the switches -------------------------------------------------------------------------------


def test_archive_folders_belong_to_their_source() -> None:
    assert archive_source(("05_Archive", "AI Chats", "ChatGPT", "a.md")) == "chatgpt"
    assert archive_source(("05_archive", "ai chats", "CLAUDE")) == "claude"
    assert archive_source(("05_Archive", "AI Chats")) is None
    assert archive_source(("05_Archive", "Projects", "Claude", "x.md")) is None


def test_the_chat_sources_start_off_and_turn_on_once(engine: Engine) -> None:
    sources = Sources(engine)
    assert not sources.enabled("chatgpt")
    assert not sources.enabled("claude")
    assert sources.enabled("vault")
    challenge = sources.enable_options("claude")
    assert sources.enable_at_pc("claude") is True
    assert sources.enabled("claude")
    with pytest.raises(SourceError):
        sources.enable_options("claude")
    sources.disable("claude", actor="owner")
    assert sources.enable_options("claude") != challenge  # a used challenge never returns


# -- the command --------------------------------------------------------------------------------


def test_the_command_imports_and_audits_counts_only(
    base: Path,
    vault: Path,
    data_dir: Path,
    engine: Engine,
    vaults: VaultStore,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("SYRION_DATA_DIR", str(data_dir))
    from syrion_runtime.settings import get_settings

    get_settings.cache_clear()
    path = export_zip(base, [chatgpt("abcdef12", "Secret plan", ("user", "Hi"))])
    try:
        assert main(["import", "chats", str(path), "--dry-run"]) == 0
        assert "Would write 1 (1 notes)" in capsys.readouterr().out
        assert not (vault / "05_Archive").exists()
        assert main(["import", "chats", str(path)]) == 0
        out = capsys.readouterr().out
    finally:
        get_settings.cache_clear()
    assert "Wrote 1 (1 notes)" in out
    assert "The ChatGPT chats source is off" in out
    with engine.connect() as connection:
        events = [e for e in iter_events(connection) if e.type == "chats.imported"]
    assert len(events) == 1
    assert events[0].data == {
        "provider": "chatgpt",
        "conversations": 1,
        "written": 1,
        "notes": 1,
        "already": 0,
        "secret": 0,
        "empty": 0,
        "unreadable": 0,
    }
    assert "Secret plan" not in json.dumps(events[0].data)
