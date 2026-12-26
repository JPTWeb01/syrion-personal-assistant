"""The vault, note classification and the source switches (ADR-0029, SECURITY §6)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Connection, Engine

from syrion_runtime.audit.chain import iter_events, verify_chain
from syrion_runtime.gateway import ApprovalError
from syrion_runtime.sources import SourceError, Sources, enable_challenge
from syrion_runtime.tools.roots import Classification, RootStore
from syrion_runtime.tools.vault import (
    NoteClass,
    VaultError,
    VaultStore,
    content_class,
    frontmatter_class,
    restricted_name,
)


def _events(engine: Engine) -> list[tuple[str, str, dict[str, Any]]]:
    with engine.connect() as connection:
        assert verify_chain(connection).ok
        return [(e.type, e.actor, e.data) for e in iter_events(connection)]


# -- classification ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("# Plain note\n", None),
        ("---\nclassification: public\n---\nhello", NoteClass.PUBLIC),
        ("---\nClassification: 'Restricted'\n---\n", NoteClass.RESTRICTED),
        ("---\nclassification: private\n---\n", NoteClass.PRIVATE),
        ("---\nclassification: secret-ish\n---\n", NoteClass.PRIVATE),  # unknown -> PRIVATE
        ("---\nstatus: active\n---\n", None),
        # Several declarations: the strictest wins.
        ("---\nclassification: public\nclassification: restricted\n---\n", NoteClass.RESTRICTED),
        # A block that never closes can't make a note PUBLIC.
        ("---\nclassification: public\nno end", NoteClass.PRIVATE),
        # Only a block on the very first line counts.
        ("intro\n---\nclassification: public\n---\n", None),
        ("﻿---\nclassification: public\n---\n", NoteClass.PUBLIC),
    ],
)
def test_frontmatter_classification(text: str, expected: NoteClass | None) -> None:
    assert frontmatter_class(text) is expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("just thoughts", NoteClass.PRIVATE),
        ("---\nclassification: public\n---\nhello", NoteClass.PUBLIC),
        # A secret makes even a PUBLIC note RESTRICTED.
        ("---\nclassification: public\n---\npassword: hunter2", NoteClass.RESTRICTED),
        ("key gsk_" + "a" * 30, NoteClass.RESTRICTED),
        ("-----BEGIN OPENSSH PRIVATE KEY-----", NoteClass.RESTRICTED),
    ],
)
def test_content_classification(text: str, expected: NoteClass) -> None:
    assert content_class(text) is expected


@pytest.mark.parametrize(
    ("name", "restricted"),
    [
        ("99_Restricted", True),
        ("restricted", True),
        ("Health_RESTRICTED", True),
        ("Unrestricted", False),
        ("Restricted notes", False),
    ],
)
def test_restricted_folder_names(name: str, restricted: bool) -> None:
    assert restricted_name(name) is restricted


# -- the vault --------------------------------------------------------------------------------


def test_setting_the_vault_adds_its_roots_and_is_audited(
    engine: Engine, store: RootStore, vault: Path
) -> None:
    (vault / "99_Restricted").mkdir()
    vaults = VaultStore(engine, store)
    assert vaults.get() is None
    result, added = vaults.set(vault)
    assert result.path == str(vault)
    assert vaults.get() == result
    assert [(r.path, r.classification) for r in added] == [
        (str(vault), Classification.PRIVATE),
        (str(vault / "99_Restricted"), Classification.RESTRICTED),
    ]
    # Setting it again adds nothing.
    assert vaults.set(vault)[1] == []
    events = [e for e in _events(engine) if e[0] == "vault.set"]
    assert events[0][2] == {"root_ids": [r.id for r in added]}
    assert events[1][2] == {"root_ids": []}


def test_a_vault_inside_an_existing_root_adds_no_private_root(
    engine: Engine, store: RootStore, base: Path
) -> None:
    inner = base / "documents" / "vault"
    inner.mkdir(parents=True)
    store.add(inner.parent, Classification.PRIVATE)
    _, added = VaultStore(engine, store).set(inner)
    assert added == []


@pytest.mark.parametrize("bad", ["missing", "file"])
def test_the_vault_must_be_an_existing_folder(
    engine: Engine, store: RootStore, vault: Path, bad: str
) -> None:
    target = vault / ("nope" if bad == "missing" else "note.md")
    with pytest.raises(VaultError):
        VaultStore(engine, store).set(target)
    assert VaultStore(engine, store).get() is None


def test_the_vault_cannot_hold_the_runtime_data(
    engine: Engine, store: RootStore, data_dir: Path
) -> None:
    with pytest.raises(VaultError):
        VaultStore(engine, store).set(data_dir.parent)


def test_clearing_the_vault(engine: Engine, store: RootStore, vault: Path) -> None:
    vaults = VaultStore(engine, store)
    assert vaults.clear() is False
    vaults.set(vault)
    assert vaults.clear() is True
    assert vaults.get() is None
    assert store.active()  # its roots stay until `syrion roots remove`
    assert "vault.cleared" in [e[0] for e in _events(engine)]


def test_paths_relative_to_the_vault(engine: Engine, store: RootStore, vault: Path) -> None:
    vaults = VaultStore(engine, store)
    v, _ = vaults.set(vault)
    assert vaults.relative(v, str(vault / "projects" / "syrion.md")) == ("projects", "syrion.md")
    assert vaults.relative(v, str(vault)) == ()
    assert vaults.relative(v, str(vault.parent)) is None
    note = str(vault / "Health_Restricted" / "a.md")
    assert vaults.folder_restricted(v, note, folder=False)
    # A note's own name doesn't count; a folder's does.
    assert not vaults.folder_restricted(v, str(vault / "Restricted"), folder=False)
    assert vaults.folder_restricted(v, str(vault / "Restricted"), folder=True)
    assert vaults.hidden(v, str(vault / ".obsidian" / "app.json"))


# -- source switches --------------------------------------------------------------------------


class FakePasskeys:
    """Accepts an assertion only when it signs the exact challenge, like the PC's passkeys."""

    def __init__(self) -> None:
        self.challenges: list[str] = []

    def verify_approval(self, connection: Connection, bundle: str, credential: object) -> str:
        self.challenges.append(bundle)
        if credential != {"signed": bundle}:
            raise ApprovalError("verification_failed", "assertion does not match")
        return "passkey:abc"


def test_sources_start_on_and_switch_off_with_an_audit(engine: Engine) -> None:
    sources = Sources(engine)
    assert [(s.info.name, s.enabled) for s in sources.states()] == [
        ("vault", True),
        ("jobs", True),
        ("groq", True),
        ("gemini", True),
        ("chatgpt", False),  # the imported chats start off (6c)
        ("claude", False),
        ("code", True),  # project notes refresh from their repositories (6b-2)
        ("mail", False),  # the decoy Gmail starts off (ADR-0064)
    ]
    assert sources.disable("groq", actor="owner") is True
    assert sources.disable("groq", actor="owner") is False  # already off: nothing recorded
    assert not sources.enabled("groq")
    assert sources.enabled("gemini")
    assert [e for e in _events(engine) if e[0].startswith("source.")] == [
        ("source.disabled", "owner", {"source": "groq"})
    ]


def test_an_unknown_source_is_refused(engine: Engine) -> None:
    with pytest.raises(SourceError) as refused:
        Sources(engine).disable("notion", actor="owner")
    assert refused.value.code == "unknown_source"


def test_turning_on_needs_a_passkey_over_this_state(engine: Engine) -> None:
    sources = Sources(engine)
    passkeys = FakePasskeys()
    with pytest.raises(SourceError) as on:
        sources.enable_options("vault")
    assert on.value.code == "already_on"
    sources.disable("vault", actor="owner")
    challenge = sources.enable_options("vault")
    with pytest.raises(SourceError) as wrong:
        sources.enable("vault", {"signed": "0" * 64}, passkeys)
    assert wrong.value.code == "verification_failed"
    assert not sources.enabled("vault")
    assert sources.enable("vault", {"signed": challenge}, passkeys) == "passkey:abc"
    assert sources.enabled("vault")
    assert ("source.enabled", "passkey:abc", {"source": "vault"}) in _events(engine)


def test_an_old_assertion_cannot_turn_a_source_on_again(engine: Engine) -> None:
    sources = Sources(engine)
    passkeys = FakePasskeys()
    sources.disable("gemini", actor="owner")
    first = sources.enable_options("gemini")
    sources.enable("gemini", {"signed": first}, passkeys)
    sources.disable("gemini", actor="owner")
    # Each change records a fresh state, so the challenge changes with it.
    second = sources.enable_options("gemini")
    assert second != first
    with pytest.raises(SourceError) as replay:
        sources.enable("gemini", {"signed": first}, passkeys)
    assert replay.value.code == "verification_failed"
    assert not sources.enabled("gemini")


def test_the_challenge_names_the_source(engine: Engine) -> None:
    assert enable_challenge("groq", "off:1") != enable_challenge("gemini", "off:1")


def test_the_command_line_switches_without_a_passkey(engine: Engine) -> None:
    sources = Sources(engine)
    assert sources.enable_at_pc("vault") is False
    sources.disable("vault", actor="owner")
    assert sources.enable_at_pc("vault") is True
    assert sources.enabled("vault")
    assert ("source.enabled", "owner", {"source": "vault"}) in _events(engine)
