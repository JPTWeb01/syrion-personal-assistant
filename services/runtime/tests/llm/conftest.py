from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine

from syrion_runtime.storage.database import create_db_engine, upgrade_to_head


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    url = f"sqlite:///{(tmp_path / 'syrion.db').as_posix()}"
    upgrade_to_head(url)
    db = create_db_engine(url)
    yield db
    db.dispose()
