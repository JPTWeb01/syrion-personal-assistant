from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import MetaData, Table, create_engine, event, inspect, select, text
from sqlalchemy.exc import IntegrityError

from syrion_runtime.agents.activity import activity
from syrion_runtime.audit.chain import append_event, verify_chain
from syrion_runtime.storage.database import alembic_config, head_revision, upgrade_to_head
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


def _search_rows(c: object) -> tuple[list[tuple[object, ...]], ...]:
    run = c.execute  # type: ignore[attr-defined]
    return (
        [tuple(r) for r in run(text("SELECT * FROM search_docs ORDER BY id"))],
        [tuple(r) for r in run(text("SELECT * FROM search_chunks ORDER BY id"))],
        [
            tuple(r)
            for r in run(text("SELECT rowid FROM search_fts WHERE search_fts MATCH 'adobo'"))
        ],
    )


def test_0016_keeps_the_index_and_its_embeddings_and_allows_code(tmp_path: Path) -> None:
    """ADR-0054: unlike 0013, the index is kept (re-embedding it takes the CPU a long while)."""
    url = _url(tmp_path)
    config = alembic_config(url)
    command.upgrade(config, "0015")
    engine = create_engine(url)
    insert_doc = text(
        "INSERT INTO search_docs(id, source, path, sha256, size, mtime, classification, "
        "indexed_at) VALUES (:id, :source, :path, :s, 1, 1, 'private', 1)"
    )
    insert_chunk = text(
        "INSERT INTO search_chunks(id, doc_id, position, heading, text, embedding) "
        "VALUES (:id, :doc, 0, 'Recipes', :t, :e)"
    )
    with engine.begin() as c:
        c.execute(insert_doc, {"id": 7, "source": "vault", "path": "a.md", "s": "0" * 64})
        c.execute(insert_doc, {"id": 9, "source": "jobs", "path": "match/1", "s": "1" * 64})
        c.execute(insert_chunk, {"id": 30, "doc": 7, "t": "adobo with vinegar", "e": b"\x01" * 8})
        c.execute(insert_chunk, {"id": 31, "doc": 9, "t": "a job, not adobo", "e": None})
        with pytest.raises(IntegrityError):
            c.execute(insert_doc, {"id": 11, "source": "code", "path": "X:a", "s": "2" * 64})
        before = _search_rows(c)
    engine.dispose()
    assert before[2] == [(30,), (31,)]

    command.upgrade(config, "0016")
    engine = create_engine(url)
    with engine.begin() as c:
        assert _search_rows(c) == before
        c.execute(insert_doc, {"id": 11, "source": "code", "path": "X:README.md", "s": "2" * 64})
        c.execute(insert_chunk, {"id": 32, "doc": 11, "t": "adobo app in Flask", "e": None})
        c.execute(text("DELETE FROM search_chunks WHERE id = 31"))  # the FTS triggers still work
        c.execute(text("DELETE FROM search_docs WHERE id = 9"))
        assert [r[0] for r in c.execute(text("SELECT id FROM search_chunks"))] == [30, 32]
        assert _search_rows(c)[2] == [(30,), (32,)]
    engine.dispose()

    command.downgrade(config, "0015")
    engine = create_engine(url)
    with engine.begin() as c:
        docs, chunks, fts = _search_rows(c)
        assert [d[0] for d in docs] == [7]  # the code rows go; the rest stays
        assert chunks == [before[1][0]]
        assert fts == [(30,)]
    engine.dispose()


def test_0017_keeps_the_index_and_allows_mail(tmp_path: Path) -> None:
    """ADR-0064: the index is kept again; mail rows go on the way down."""
    url = _url(tmp_path)
    config = alembic_config(url)
    command.upgrade(config, "0016")
    engine = create_engine(url)
    insert_doc = text(
        "INSERT INTO search_docs(id, source, path, sha256, size, mtime, classification, "
        "indexed_at) VALUES (:id, :source, :path, :s, 1, 1, 'private', 1)"
    )
    insert_chunk = text(
        "INSERT INTO search_chunks(id, doc_id, position, heading, text, embedding) "
        "VALUES (:id, :doc, 0, 'Recipes', :t, :e)"
    )
    with engine.begin() as c:
        c.execute(insert_doc, {"id": 7, "source": "vault", "path": "a.md", "s": "0" * 64})
        c.execute(insert_chunk, {"id": 30, "doc": 7, "t": "adobo with vinegar", "e": b"\x01" * 8})
        with pytest.raises(IntegrityError):
            c.execute(insert_doc, {"id": 11, "source": "mail", "path": "a1", "s": "2" * 64})
        before = _search_rows(c)
    engine.dispose()

    command.upgrade(config, "0017")
    engine = create_engine(url)
    with engine.begin() as c:
        assert _search_rows(c) == before
        c.execute(insert_doc, {"id": 11, "source": "mail", "path": "a1", "s": "2" * 64})
        c.execute(insert_chunk, {"id": 31, "doc": 11, "t": "adobo night on Friday", "e": None})
        assert _search_rows(c)[2] == [(30,), (31,)]
    engine.dispose()

    command.downgrade(config, "0016")
    engine = create_engine(url)
    with engine.begin() as c:
        docs, chunks, fts = _search_rows(c)
        assert [d[0] for d in docs] == [7]
        assert chunks == before[1]
        assert fts == [(30,)]
    engine.dispose()


def _revisions() -> list[str]:
    script = ScriptDirectory.from_config(alembic_config("sqlite://"))
    return [r.revision for r in reversed(list(script.walk_revisions()))]


def test_every_step_goes_down_and_back_up(tmp_path: Path) -> None:
    """Each migration can be undone and redone on its own, not only all of them at once."""
    config = alembic_config(_url(tmp_path))
    revisions = _revisions()
    assert revisions[-1] == head_revision()
    for revision in revisions:
        command.upgrade(config, revision)
        command.downgrade(config, "-1")
        command.upgrade(config, revision)


def _dump(url: str) -> dict[str, list[tuple[object, ...]]]:
    engine = create_engine(url)
    with engine.connect() as c:
        names = [n for n in inspect(c).get_table_names() if n != "alembic_version"]
        out: dict[str, list[tuple[object, ...]]] = {}
        for n in names:
            if n.startswith("search_fts"):
                continue
            table = Table(n, MetaData(), autoload_with=c)
            out[n] = [tuple(r) for r in c.execute(select(table).order_by(*table.columns))]
    engine.dispose()
    return out


def test_data_written_at_0014_survives_the_upgrade_to_head(tmp_path: Path) -> None:
    """The owner's database after Phase 9 is upgraded in place: every row is kept as it was,
    the audit log still verifies and still refuses to be changed."""
    url = _url(tmp_path)
    config = alembic_config(url)
    command.upgrade(config, "0014")
    engine = create_engine(url)
    with engine.begin() as c:
        for n, agent in enumerate(["notes", "brief", "owner"]):
            append_event(c, ts=1_000 + n, type="operation.refused", actor=agent, data={"n": n})
        c.execute(
            text("INSERT INTO operations VALUES (:h, :c, 'notes', 'notes.read', 'R1', 10, 610)"),
            {"h": "a" * 64, "c": b"{}"},
        )
        c.execute(
            text(
                "INSERT INTO approvals(id, operation_hash, agent_id, status, expires_at, "
                "updated_at) VALUES (:id, :h, 'notes', 'executed', 610, 40)"
            ),
            {"id": "1" * 32, "h": "a" * 64},
        )
        c.execute(text("INSERT INTO conversations VALUES (:id, 'Adobo', 5, 6)"), {"id": "2" * 32})
        c.execute(
            text(
                "INSERT INTO chat_messages(conversation_id, seq, role, content, model, status, "
                "created_at) VALUES (:id, 1, 'user', 'How much vinegar?', NULL, 'complete', 5)"
            ),
            {"id": "2" * 32},
        )
        c.execute(text("INSERT INTO runtime_meta(key, value) VALUES ('brief.on', 'yes')"))
    engine.dispose()
    before = _dump(url)
    assert sum(1 for rows in before.values() if rows) >= 6  # the case means something

    upgrade_to_head(url)

    after = _dump(url)
    assert {n: rows for n, rows in after.items() if n in before} == before
    assert all(not rows for n, rows in after.items() if n not in before)  # new tables start empty
    engine = create_engine(url)
    with engine.connect() as c:
        result = verify_chain(c)
        assert result.ok
        assert result.count == 3
    for statement in ("UPDATE audit_events SET actor = 'x'", "DELETE FROM audit_events"):
        with pytest.raises(IntegrityError, match="append-only"), engine.begin() as c:
            c.execute(text(statement))
    engine.dispose()


def test_the_agents_page_reads_by_index_not_whole_tables(tmp_path: Path) -> None:
    """Every query the Agents page makes finds its agent's rows by an index (migration 0015):
    none reads the whole of approvals or audit_events."""
    url = _url(tmp_path)
    upgrade_to_head(url)
    engine = create_engine(url)
    seen: list[tuple[str, object]] = []

    @event.listens_for(engine, "before_cursor_execute")
    def _keep(_conn: object, _cursor: object, sql: str, params: object, *_: object) -> None:
        if sql.lstrip().upper().startswith("SELECT"):
            seen.append((sql, params))

    activity(engine, "notes", 10_000_000)
    event.remove(engine, "before_cursor_execute", _keep)
    assert len(seen) >= 4
    with engine.connect() as c:
        for sql, params in seen:
            plan = " | ".join(
                r[3]
                for r in c.exec_driver_sql("EXPLAIN QUERY PLAN " + sql, params)  # type: ignore[arg-type]
            )
            assert "SCAN approvals" not in plan, plan
            assert "SCAN audit_events" not in plan, plan
    engine.dispose()
