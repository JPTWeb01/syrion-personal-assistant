"""Database-level guarantees from migration 0002, independent of the Python code."""

from __future__ import annotations

import importlib
import itertools

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from syrion_runtime.gateway import ApprovalStatus, PermissionGateway
from syrion_runtime.gateway.status import TERMINAL, allowed_pairs, can_transition
from syrion_runtime.storage.models import APPROVAL_STATUSES

from .support import make_proposal

migration = importlib.import_module("syrion_runtime.storage.migrations.versions.0002_gateway")

STATUSES = [status.value for status in ApprovalStatus]


def test_migration_matches_the_code() -> None:
    assert sorted(migration.ALLOWED_TRANSITIONS) == allowed_pairs()
    assert tuple(STATUSES) == migration.STATUSES == APPROVAL_STATUSES


def test_terminal_states() -> None:
    assert {s.value for s in TERMINAL} == {"denied", "expired", "cancelled", "executed", "failed"}
    assert not can_transition(ApprovalStatus.CONSUMED, ApprovalStatus.APPROVED)


def _insert(engine: Engine, index: int, status: str) -> str:
    operation_hash = f"{index:064x}"
    approval_id = f"{index:032x}"
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO operations (hash, canonical, agent_id, tool, risk_tier, created_at,"
                " expires_at) VALUES (:h, x'7b7d', 'research', 'test.read', 'R0', 0, 300)"
            ),
            {"h": operation_hash},
        )
        connection.execute(
            text(
                "INSERT INTO approvals (id, operation_hash, agent_id, status, expires_at,"
                " updated_at) VALUES (:i, :h, 'research', :s, 300, 0)"
            ),
            {"i": approval_id, "h": operation_hash, "s": status},
        )
    return approval_id


@pytest.mark.parametrize(("old", "new"), list(itertools.product(STATUSES, STATUSES)))
def test_trigger_enforces_the_transition_table(engine: Engine, old: str, new: str) -> None:
    approval_id = _insert(engine, 1, old)
    statement = text("UPDATE approvals SET status = :s WHERE id = :i")
    if (old, new) in allowed_pairs():
        with engine.begin() as connection:
            connection.execute(statement, {"s": new, "i": approval_id})
    else:
        with (
            pytest.raises(DBAPIError, match="illegal approval status transition"),
            engine.begin() as connection,
        ):
            connection.execute(statement, {"s": new, "i": approval_id})


def test_unknown_status_is_refused(engine: Engine) -> None:
    with pytest.raises(DBAPIError, match="ck_approvals_status"):
        _insert(engine, 2, "approved-ish")


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("UPDATE operations SET tool = 'test.delete'", "operations are immutable"),
        ("UPDATE operations SET canonical = x'00'", "operations are immutable"),
        ("DELETE FROM operations", "operations are immutable"),
        ("UPDATE approvals SET agent_id = 'writer'", "approval binding is immutable"),
        ("UPDATE approvals SET expires_at = expires_at + 3600", "approval binding is immutable"),
        ("UPDATE approvals SET operation_hash = 'x'", "approval binding is immutable"),
        ("DELETE FROM approvals", "approvals cannot be deleted"),
    ],
)
def test_triggers_protect_stored_operations(
    gateway: PermissionGateway, engine: Engine, statement: str, message: str
) -> None:
    gateway.propose(make_proposal())
    with pytest.raises(DBAPIError, match=message), engine.begin() as connection:
        connection.execute(text(statement))
