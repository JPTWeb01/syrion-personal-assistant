"""A real vault folder, roots in a real database, and a gateway with the real file tools."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from syrion_runtime.gateway import (
    OperationProposal,
    PendingApproval,
    PermissionGateway,
    ToolRegistry,
)
from syrion_runtime.storage.database import create_db_engine, upgrade_to_head
from syrion_runtime.tools.files import file_tools
from syrion_runtime.tools.paths import PathPolicy
from syrion_runtime.tools.roots import Classification, Root, RootStore
from tests.gateway.support import FakeClock, FakeVerifier, evidence_for

IS_WINDOWS = sys.platform == "win32"
windows_only = pytest.mark.skipif(not IS_WINDOWS, reason="Windows file system feature")


@pytest.fixture
def base(tmp_path: Path) -> Path:
    """tmp_path as the OS really names it (no 8.3 short names, no /var -> /private/var)."""
    return Path(os.path.realpath(tmp_path))


@pytest.fixture
def data_dir(base: Path) -> Path:
    path = base / "data"
    path.mkdir()
    return path


@pytest.fixture
def engine(data_dir: Path) -> Iterator[Engine]:
    url = f"sqlite:///{(data_dir / 'syrion.db').as_posix()}"
    upgrade_to_head(url)
    engine = create_db_engine(url)
    yield engine
    engine.dispose()


@pytest.fixture
def store(engine: Engine, data_dir: Path) -> RootStore:
    return RootStore(engine, protected=[data_dir])


@pytest.fixture
def vault(base: Path) -> Path:
    """A vault folder with a note, a subfolder and a RESTRICTED-to-be folder."""
    root = base / "vault"
    (root / "projects").mkdir(parents=True)
    (root / "private").mkdir()
    (root / "note.md").write_text("# Roadmap\nShip 2d.\n", encoding="utf-8")
    (root / "projects" / "syrion.md").write_text("Syrion notes", encoding="utf-8")
    (root / "private" / "diary.md").write_text("very personal", encoding="utf-8")
    return root


@pytest.fixture
def outside(base: Path) -> Path:
    folder = base / "outside"
    folder.mkdir()
    (folder / "secret.txt").write_text("outside the vault", encoding="utf-8")
    return folder


@pytest.fixture
def root(store: RootStore, vault: Path) -> Root:
    return store.add(vault, Classification.PRIVATE)


@pytest.fixture
def policy(store: RootStore) -> PathPolicy:
    return PathPolicy(store.views, protected=store.protected)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def gateway(engine: Engine, policy: PathPolicy, clock: FakeClock) -> PermissionGateway:
    return PermissionGateway(
        engine, registry=ToolRegistry(file_tools(policy)), verifier=FakeVerifier(), clock=clock
    )


def file_proposal(tool: str, target: Path | str, **overrides: Any) -> OperationProposal:
    return OperationProposal.model_validate(
        {
            "agent_id": "research",
            "tool": tool,
            "target": str(target),
            "params": {},
            "scope": "read: a single file" if tool == "files.read" else "list: one folder",
            "data_read": "That file, classification PRIVATE",
            "data_written_or_sent": "None",
            "destination": "Local only",
            "expected_result": "Returned to the agent",
            "risks": "Content enters the model context",
            **overrides,
        }
    )


def approved(
    gateway: PermissionGateway, tool: str, target: Path | str, **kw: Any
) -> PendingApproval:
    pending = gateway.propose(file_proposal(tool, target, **kw))
    gateway.approve(
        pending.approval_id, pending.operation_hash, evidence_for(pending.operation_hash)
    )
    return pending


def run(gateway: PermissionGateway, pending: PendingApproval, agent: str = "research") -> Any:
    return gateway.execute(pending.approval_id, pending.operation_hash, agent)
