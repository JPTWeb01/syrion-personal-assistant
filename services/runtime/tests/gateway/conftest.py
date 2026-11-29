from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine

from syrion_runtime.gateway import PermissionGateway, ToolRegistry
from syrion_runtime.storage.database import create_db_engine, upgrade_to_head

from .support import DELETE_TOOL, READ_TOOL, FakeClock, FakeVerifier


@pytest.fixture
def database_url(tmp_path: Path) -> str:
    url = f"sqlite:///{(tmp_path / 'gateway.db').as_posix()}"
    upgrade_to_head(url)
    return url


@pytest.fixture
def engine(database_url: str) -> Iterator[Engine]:
    engine = create_db_engine(database_url)
    yield engine
    engine.dispose()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def verifier() -> FakeVerifier:
    return FakeVerifier()


@pytest.fixture
def registry() -> ToolRegistry:
    return ToolRegistry([READ_TOOL, DELETE_TOOL])


@pytest.fixture
def gateway(
    engine: Engine, registry: ToolRegistry, verifier: FakeVerifier, clock: FakeClock
) -> PermissionGateway:
    return PermissionGateway(engine, registry=registry, verifier=verifier, clock=clock)
