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
    import_claude_extra,
    parse_chatgpt,
    parse_claude,
    parse_memory,
    read_claude_extra,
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
        "kind": "conversations",
        "conversations": 1,
        "written": 1,
        "notes": 1,
        "already": 0,
        "secret": 0,
        "empty": 0,
        "unreadable": 0,
        "starter": 0,
    }
    assert "Secret plan" not in json.dumps(events[0].data)


# -- Claude's projects and memories -------------------------------------------------------------


def project(
    uuid: str, name: str, *, docs: list[tuple[str, str]] = (), starter: bool = False, **extra: Any
) -> dict[str, Any]:
    return {
        "uuid": uuid,
        "name": name,
        "description": extra.pop("description", ""),
        "is_private": True,
        "is_starter_project": starter,
        "prompt_template": extra.pop("prompt_template", ""),
        "created_at": "2026-05-14T10:00:00.000000+00:00",
        "updated_at": "2026-05-15T10:00:00.000000+00:00",
        "creator": {"uuid": "u", "full_name": "Owner Name"},
        "docs": [
            {"uuid": f"d{n}", "filename": f, "content": c, "created_at": "2026-05-14T10:00:00Z"}
            for n, (f, c) in enumerate(docs)
        ],
    }


def memory(general: str = "Builds WordPress plugins.", **projects: str) -> dict[str, Any]:
    return {
        "conversations_memory": general,
        "project_memories": projects,
        "memory_files": [
            {"path": "/profile.md", "content": "Web developer.", "updated_at": "2026-12-01T00:00Z"},
            *(
                {
                    "path": f"/projects/{pid}/overview.md",
                    "content": f"About {pid}.",
                    "updated_at": "",
                }
                for pid in projects
            ),
        ],
        "account_uuid": "acct",
    }


def extra_zip(base: Path, folder: str, items: list[Any], name: str = "extra.zip") -> Path:
    path = base / name
    with zipfile.ZipFile(path, "w") as archive:
        for n, item in enumerate(items):
            archive.writestr(f"{folder}/{n:04d}.json", json.dumps(item))
    return path


def _extra_notes(vault: Path, folder: str) -> dict[str, str]:
    path = vault / "05_Archive" / "AI Chats" / "Claude" / folder
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(path.glob("*.md"))}


def test_projects_and_memories_are_read_from_their_zips(base: Path) -> None:
    path = extra_zip(base, "projects", [project("019e6aac-1", "Ai chat plugin")])
    kind, items = read_claude_extra(str(path))
    assert (kind, items[0]["name"]) == ("projects", "Ai chat plugin")
    # read_export still refuses it the way the command expects, so the command tries this next
    with pytest.raises(ImportRefused) as refused:
        read_export(str(path))
    assert refused.value.code == "no_conversations"
    kind, _ = read_claude_extra(str(extra_zip(base, "memories", [memory()], "m.zip")))
    assert kind == "memories"
    assert sorted(p.name for p in base.iterdir() if p.is_file()) == ["extra.zip", "m.zip"]


def test_a_zip_with_neither_or_both_is_refused(base: Path) -> None:
    neither = base / "n.zip"
    with zipfile.ZipFile(neither, "w") as archive:
        archive.writestr("frames/0.json", "{}")
    with pytest.raises(ImportRefused) as refused:
        read_claude_extra(str(neither))
    assert refused.value.code == "no_conversations"
    both = base / "b.zip"
    with zipfile.ZipFile(both, "w") as archive:
        archive.writestr("projects/0.json", "{}")
        archive.writestr("memories/0.json", "{}")
    with pytest.raises(ImportRefused) as refused:
        read_claude_extra(str(both))
    assert refused.value.code == "not_an_export"


def test_extra_files_are_capped_together(base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = extra_zip(
        base, "projects", [project(f"abcdef1{n}", "P", description="x" * 600) for n in range(3)]
    )
    monkeypatch.setattr("syrion_runtime.tools.chat_import.MAX_EXPORT_BYTES", 1500)
    with pytest.raises(ImportRefused) as refused:
        read_claude_extra(str(path))
    assert refused.value.code == "too_large"


def test_one_note_per_project_with_its_instructions_and_documents(
    vaults: VaultStore, policy: PathPolicy, vault: Path
) -> None:
    items = [
        project("019d92cd-a", "How to use Claude", docs=[("guide.md", "x")], starter=True),
        project(
            "019f0bcf-b",
            "Website ![x](https://t.example/p.png) Revamp",
            description="My portfolio.",
            prompt_template="Use Tailwind.",
            docs=[("Plan.md", "# Step 1\n<img src=https://t.example/a.png>")],
        ),
        project("019eada4-c", "Resume"),  # only a name: kept, so memories can name it
        None,
    ]
    result = import_claude_extra("projects", items, vaults, policy, clock=lambda: NOW)
    assert (result.kind, result.conversations, result.written, result.notes) == (
        "projects",
        4,
        2,
        2,
    )
    assert (result.starter, result.empty, result.unreadable) == (1, 0, 1)
    notes = _extra_notes(vault, "Projects")
    assert list(notes) == [
        "2026-05-14 Resume (019eada4).md",
        "2026-05-14 Website x (https t.example p.png) Revamp (019f0bcf).md",
    ]
    assert "The export has only this project's name" in notes["2026-05-14 Resume (019eada4).md"]
    text = notes["2026-05-14 Website x (https t.example p.png) Revamp (019f0bcf).md"]
    assert text.startswith("---\nclassification: private\nsource: claude\nproject: 019f0bcf-b\n")
    assert "# Website ! x (https://t.example/p.png) Revamp\n" in text  # no image can form
    assert "## Instructions\n\n~~~text\nUse Tailwind.\n~~~" in text
    assert (
        "## Document: Plan.md\n\n~~~text\n# Step 1\n<img src=https://t.example/a.png>\n~~~" in text
    )
    assert "Owner Name" not in text  # the creator is not kept
    assert archive_source(["05_Archive", "AI Chats", "Claude", "Projects", "x.md"]) == "claude"
    again = import_claude_extra("projects", items, vaults, policy, clock=lambda: NOW)
    assert (again.written, again.already) == (0, 2)


def test_a_project_with_a_secret_is_not_written(
    vaults: VaultStore, policy: PathPolicy, vault: Path
) -> None:
    items = [project("019f0bcf-b", "Keys", prompt_template=f"Use {SECRET}")]
    result = import_claude_extra("projects", items, vaults, policy, clock=lambda: NOW)
    assert (result.written, result.secret) == (0, 1)
    assert not (vault / "05_Archive").exists()


def test_the_memory_note_names_projects_and_a_change_adds_a_new_note(
    vaults: VaultStore, policy: PathPolicy, vault: Path
) -> None:
    import_claude_extra(
        "projects",
        [project("019e6aac-7394", "Ai chat plugin", description="Widget.")],
        vaults,
        policy,
        clock=lambda: NOW,
    )
    first = [memory(**{"019e6aac-7394": "Flask and Gemini."})]
    result = import_claude_extra("memories", first, vaults, policy, clock=lambda: NOW)
    assert (result.kind, result.written, result.notes) == ("memories", 1, 1)
    notes = _extra_notes(vault, "Memories")
    [(name, text)] = notes.items()
    assert name.startswith("2026-12-02 Claude memory (")
    assert name.endswith(").md")
    assert (
        "## What Claude remembers from your chats\n\n~~~text\nBuilds WordPress plugins.\n" in text
    )
    assert "## Project memory: Ai chat plugin\n" in text
    assert "## Memory file: projects/Ai chat plugin/overview.md\n" in text
    assert "## Memory file: /profile.md\n" in text
    same = import_claude_extra("memories", first, vaults, policy, clock=lambda: NOW)
    assert (same.written, same.already) == (0, 1)
    changed = [memory("Builds WordPress plugins and Syrion.")]
    assert import_claude_extra("memories", changed, vaults, policy, clock=lambda: NOW).written == 1
    assert len(_extra_notes(vault, "Memories")) == 2


def test_a_memory_without_its_project_note_names_the_id() -> None:
    parsed = parse_memory(memory(**{"019e6aac-7394": "x"}))
    assert parsed is not None
    assert [s.heading for s in parsed.sections][1] == "Project memory: project 019e6aac"


def test_a_conversation_title_cannot_load_an_image(
    vaults: VaultStore, policy: PathPolicy, vault: Path
) -> None:
    _run([claude("1234abcd", "See ![x](https://t.example/p.png)", ("human", "hi"))], vaults, policy)
    [text] = _notes(vault, "Claude").values()
    assert "# See ! x (https://t.example/p.png)\n" in text


def test_the_command_imports_projects_and_audits_counts_only(
    base: Path,
    vault: Path,
    data_dir: Path,
    engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    vaults: VaultStore,
) -> None:
    monkeypatch.setenv("SYRION_DATA_DIR", str(data_dir))
    from syrion_runtime.settings import get_settings

    get_settings.cache_clear()
    path = extra_zip(
        base,
        "projects",
        [
            project("019e6aac-1", "Secret plan", description="x"),
            project("019d92cd", "Demo", starter=True),
        ],
    )
    try:
        assert main(["import", "chats", str(path), "--dry-run"]) == 0
        out = capsys.readouterr().out
        assert "Claude projects export: 2 projects" in out
        assert "Would write 1 (1 notes)" in out
        assert "1 left out: Claude's own example project" in out
        assert main(["import", "chats", str(path)]) == 0
        out = capsys.readouterr().out
    finally:
        get_settings.cache_clear()
    assert "Wrote 1 (1 notes)" in out
    assert "The Claude chats source is off" in out
    with engine.connect() as connection:
        events = [e for e in iter_events(connection) if e.type == "chats.imported"]
    assert [e.data["kind"] for e in events] == ["projects"]
    assert events[0].data["starter"] == 1
    assert "Secret plan" not in json.dumps(events[0].data)
