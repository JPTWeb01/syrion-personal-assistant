"""Roots: what the owner may add, the audit trail, and the database guards."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import DatabaseError

from syrion_runtime.storage.models import AuditEvent
from syrion_runtime.tools.roots import Classification, RootError, RootStore
from tests.tools.conftest import IS_WINDOWS, windows_only


def _code(call: object, *args: object) -> str:
    with pytest.raises(RootError) as refused:
        call(*args)  # type: ignore[operator]
    return refused.value.code


def _events(engine: Engine) -> list[tuple[str, str, dict[str, object]]]:
    with engine.connect() as connection:
        rows = connection.execute(
            select(AuditEvent.type, AuditEvent.actor, AuditEvent.data).order_by(AuditEvent.seq)
        ).all()
    return [(r.type, r.actor, json.loads(r.data)) for r in rows]


def test_add_list_remove(store: RootStore, vault: Path, engine: Engine) -> None:
    root = store.add(vault, Classification.PRIVATE)
    assert root.path == str(vault)
    assert [r.id for r in store.active()] == [root.id]
    removed = store.remove(root.id)
    assert removed.id == root.id
    assert store.active() == []
    events = _events(engine)
    assert [(t, a) for t, a, _ in events] == [("root.added", "owner"), ("root.removed", "owner")]
    # The audit log names the root by id, never by path.
    assert events[0][2] == {"root_id": root.id, "classification": "private"}
    assert str(vault) not in json.dumps([d for _, _, d in events])


def test_paths_are_stored_canonical(store: RootStore, vault: Path) -> None:
    given = os.path.join(str(vault), "projects", "..")
    assert store.add(given, Classification.PRIVATE).path == str(vault)


@windows_only
def test_case_variants_are_one_root(store: RootStore, vault: Path) -> None:
    store.add(vault, Classification.PRIVATE)
    assert _code(store.add, str(vault).upper(), Classification.PRIVATE) == "already_added"


def test_duplicate_is_refused_until_removed(store: RootStore, vault: Path) -> None:
    root = store.add(vault, Classification.PRIVATE)
    assert _code(store.add, vault, Classification.RESTRICTED) == "already_added"
    store.remove(root.id)
    store.add(vault, Classification.RESTRICTED)


def test_missing_folder_and_file_are_refused(store: RootStore, vault: Path) -> None:
    assert _code(store.add, vault / "missing", Classification.PRIVATE) == "not_found"
    assert _code(store.add, vault / "note.md", Classification.PRIVATE) == "not_a_directory"


def test_whole_drive_is_refused(store: RootStore) -> None:
    anchor = os.path.abspath(os.sep)
    assert _code(store.add, anchor, Classification.PRIVATE) == "drive_root"


def test_runtime_data_cannot_be_or_contain_a_root(
    store: RootStore, data_dir: Path, base: Path
) -> None:
    assert _code(store.add, data_dir, Classification.PRIVATE) == "runtime_data"
    inner = data_dir / "inner"
    inner.mkdir()
    assert _code(store.add, inner, Classification.PRIVATE) == "runtime_data"
    # A parent of the data folder would expose it too.
    assert _code(store.add, base, Classification.PRIVATE) == "runtime_data"


def test_private_root_inside_restricted_is_refused(store: RootStore, vault: Path) -> None:
    store.add(vault / "private", Classification.RESTRICTED)
    assert _code(store.add, vault / "private", Classification.PRIVATE) == "inside_restricted"
    deeper = vault / "private" / "deeper"
    deeper.mkdir()
    assert _code(store.add, deeper, Classification.PRIVATE) == "inside_restricted"
    store.add(deeper, Classification.RESTRICTED)  # more restriction is always allowed
    store.add(vault, Classification.PRIVATE)  # a PRIVATE parent is fine: RESTRICTED still wins


@windows_only
def test_junction_as_a_root_is_stored_as_its_real_target(
    store: RootStore, vault: Path, outside: Path
) -> None:
    import _winapi  # type: ignore[import-not-found,unused-ignore]

    link = vault / "junction"
    _winapi.CreateJunction(str(outside), str(link))
    # The owner sees, in `roots list`, the folder that is really allowed.
    assert store.add(link, Classification.PRIVATE).path == str(outside)


def test_remove_unknown_or_twice(store: RootStore, vault: Path) -> None:
    assert _code(store.remove, "0" * 32) == "not_found"
    root = store.add(vault, Classification.PRIVATE)
    store.remove(root.id)
    assert _code(store.remove, root.id) == "not_found"


# -- database guards ---------------------------------------------------------------------------


def test_rows_cannot_be_deleted(store: RootStore, vault: Path, engine: Engine) -> None:
    store.add(vault, Classification.PRIVATE)
    with pytest.raises(DatabaseError, match="roots"), engine.begin() as connection:
        connection.execute(text("DELETE FROM roots"))


@pytest.mark.parametrize(
    "change",
    [
        "path = 'C:\\elsewhere'",
        "path_key = 'c:\\elsewhere'",
        "classification = 'restricted'",
        "created_at = 0",
        "id = 'x'",
    ],
)
def test_a_root_cannot_be_rewritten(
    store: RootStore, vault: Path, engine: Engine, change: str
) -> None:
    store.add(vault, Classification.PRIVATE)
    with pytest.raises(DatabaseError, match="roots"), engine.begin() as connection:
        connection.execute(text(f"UPDATE roots SET {change}"))  # noqa: S608 - fixed test strings


def test_a_removed_root_stays_removed(store: RootStore, vault: Path, engine: Engine) -> None:
    root = store.add(vault, Classification.PRIVATE)
    store.remove(root.id)
    with pytest.raises(DatabaseError, match="roots"), engine.begin() as connection:
        connection.execute(text("UPDATE roots SET removed_at = NULL"))


def test_classification_is_checked(engine: Engine) -> None:
    with pytest.raises(DatabaseError), engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO roots (id, path, path_key, classification, created_at) "
                "VALUES ('a', '/x', '/x', 'public', 1)"
            )
        )


def test_flavour_matches_the_platform() -> None:
    from syrion_runtime.tools.paths import NATIVE

    assert NATIVE.windows is IS_WINDOWS
