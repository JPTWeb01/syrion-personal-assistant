from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine

from syrion_runtime.desktop.controller import TrayController
from syrion_runtime.gateway import EmergencyStops, PermissionGateway, ToolRegistry
from syrion_runtime.storage.database import create_db_engine, upgrade_to_head
from tests.gateway.support import READ_TOOL, FakeVerifier


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    url = f"sqlite:///{(tmp_path / 'desktop.db').as_posix()}"
    upgrade_to_head(url)
    engine = create_db_engine(url)
    yield engine
    engine.dispose()


@pytest.fixture
def verifier() -> FakeVerifier:
    return FakeVerifier()


@pytest.fixture
def stops(engine: Engine, verifier: FakeVerifier) -> EmergencyStops:
    return EmergencyStops(engine, verifier=verifier)


@pytest.fixture
def gateway(engine: Engine, verifier: FakeVerifier) -> PermissionGateway:
    return PermissionGateway(engine, registry=ToolRegistry([READ_TOOL]), verifier=verifier)


@pytest.fixture
def controller(stops: EmergencyStops) -> TrayController:
    controller = TrayController(stops, dashboard_url="http://localhost:8765/")
    controller.start()
    return controller
