"""SQLite engine and schema migrations."""

from __future__ import annotations

from importlib.resources import files
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, Engine, create_engine, event, text
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.pool import ConnectionPoolEntry

BUSY_TIMEOUT_MS = 5000


def create_db_engine(database_url: str) -> Engine:
    """Engine whose transactions all start with BEGIN IMMEDIATE.

    The write lock is taken at the start of each transaction, so read-check-write sequences such as
    approval consumption cannot interleave between connections. Competing connections wait up to
    BUSY_TIMEOUT_MS instead of failing. One owner on one PC makes the lost read concurrency
    irrelevant.
    """
    engine = create_engine(database_url, connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_connection: DBAPIConnection, _record: ConnectionPoolEntry) -> None:
        # Let SQLAlchemy, not the sqlite3 module, decide when transactions begin.
        dbapi_connection.isolation_level = None
        cursor = dbapi_connection.cursor()
        # First, so every later statement waits for a competing connection instead of failing.
        cursor.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        cursor.execute("PRAGMA foreign_keys=ON")
        # WAL is persistent. Switching needs a lock, so only switch when the file is not WAL yet.
        if cursor.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
            cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.close()

    @event.listens_for(engine, "begin")
    def _begin_immediate(connection: Connection) -> None:
        connection.exec_driver_sql("BEGIN IMMEDIATE")

    return engine


def alembic_config(database_url: str) -> Config:
    migrations = files("syrion_runtime.storage").joinpath("migrations")
    config = Config()
    config.set_main_option("script_location", str(migrations))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def head_revision() -> str:
    """The newest schema revision this version of Syrion knows."""
    head = ScriptDirectory.from_config(alembic_config("sqlite://")).get_current_head()
    if head is None:  # the migrations are part of the package: never, unless it is broken
        raise RuntimeError("no schema migrations found")
    return head


def upgrade_to_head(database_url: str) -> None:
    """Migrate, then switch the file to WAL while nothing else is connected.

    Changing the journal mode needs an exclusive lock that SQLite does not wait for, so doing it
    here keeps concurrent connections from racing to make the switch.
    """
    command.upgrade(alembic_config(database_url), "head")
    engine = create_db_engine(database_url)
    try:
        with engine.connect():
            pass  # the connect hook switches the file to WAL
    finally:
        engine.dispose()


def ensure_data_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def database_ok(engine: Engine) -> bool:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001 - health check reports any failure as "down"
        return False
    return True
