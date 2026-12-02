from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text

from syrion_runtime.storage.database import alembic_config, upgrade_to_head
from syrion_runtime.storage.models import Base


def _url(tmp_path: Path) -> str:
    return f"sqlite:///{(tmp_path / 'm.db').as_posix()}"


def test_models_match_migrations(tmp_path: Path) -> None:
    url = _url(tmp_path)
    upgrade_to_head(url)
    engine = create_engine(url)
    with engine.connect() as connection:
        context = MigrationContext.configure(connection, opts={"include_name": _not_fts})
        diff = compare_metadata(context, Base.metadata)
    engine.dispose()
    assert diff == []


def _not_fts(name: str | None, type_: str, _parents: object) -> bool:
    """The FTS5 index and its shadow tables are made by migration 0012, outside the metadata."""
    return not (type_ == "table" and name is not None and name.startswith("search_fts"))


def test_downgrade_and_upgrade_round_trip(tmp_path: Path) -> None:
    url = _url(tmp_path)
    config = alembic_config(url)
    command.upgrade(config, "head")
    command.downgrade(config, "base")
    engine = create_engine(url)
    assert "runtime_meta" not in inspect(engine).get_table_names()
    engine.dispose()
    command.upgrade(config, "head")


def test_0013_rebuilds_the_index_for_job_finder_and_keeps_the_switches(tmp_path: Path) -> None:
    url = _url(tmp_path)
    config = alembic_config(url)
    command.upgrade(config, "0012")
    engine = create_engine(url)
    with engine.begin() as c:
        c.execute(
            text("INSERT INTO runtime_meta(key, value) VALUES ('chatsearch.vault', 'on:a:9')")
        )
        c.execute(
            text(
                "INSERT INTO search_docs(source, path, sha256, size, mtime, classification, "
                "indexed_at) VALUES ('vault', 'a.md', :s, 1, 1, 'private', 1)"
            ),
            {"s": "0" * 64},
        )
    engine.dispose()
    command.upgrade(config, "0013")
    engine = create_engine(url)
    with engine.begin() as c:
        assert c.execute(
            text("SELECT value FROM runtime_meta WHERE key = 'chatsearch.vault'")
        ).one()
        assert c.execute(text("SELECT count(*) FROM search_docs")).scalar() == 0  # a cache
        c.execute(
            text(
                "INSERT INTO search_docs(source, path, sha256, size, mtime, classification, "
                "indexed_at) VALUES ('jobs', 'match/1', :s, 1, 1, 'private', 1)"
            ),
            {"s": "0" * 64},
        )
    engine.dispose()
