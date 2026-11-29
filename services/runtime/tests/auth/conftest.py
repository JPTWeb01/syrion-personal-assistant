from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine

from syrion_runtime.auth import PasskeyAuth
from syrion_runtime.storage.database import create_db_engine, upgrade_to_head
from tests.gateway.support import FakeClock

ORIGIN = "http://localhost:8765"


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    url = f"sqlite:///{(tmp_path / 'auth.db').as_posix()}"
    upgrade_to_head(url)
    engine = create_db_engine(url)
    yield engine
    engine.dispose()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def auth(engine: Engine, clock: FakeClock) -> PasskeyAuth:
    return PasskeyAuth(engine, rp_id="localhost", origins=[ORIGIN], clock=clock)
