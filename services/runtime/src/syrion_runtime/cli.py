"""Owner command line: ``uv run syrion audit verify``."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from sqlalchemy import create_engine, inspect

from syrion_runtime.audit.chain import verify_chain
from syrion_runtime.settings import get_settings

EXIT_OK = 0
EXIT_BROKEN = 1
EXIT_UNAVAILABLE = 2


def _read_only_url(path: Path) -> str:
    """Open the database read-only, so verifying can never change or create it."""
    return f"sqlite+pysqlite:///file:{quote(path.resolve().as_posix())}?mode=ro&uri=true"


def audit_verify(database: Path) -> int:
    if not database.is_file():
        print(f"No database at {database}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    engine = create_engine(_read_only_url(database))
    try:
        with engine.connect() as connection:
            if not inspect(connection).has_table("audit_events"):
                print("This database has no audit log (run the runtime once to migrate it).")
                return EXIT_UNAVAILABLE
            result = verify_chain(connection)
    finally:
        engine.dispose()

    if not result.ok:
        print(f"FAILED at event #{result.problem_seq}: {result.problem}")
        print(f"Events verified before the failure: {result.count}")
        return EXIT_BROKEN
    if result.count == 0:
        print("OK: the audit log is empty.")
        return EXIT_OK
    print(f"OK: {result.count} events, chain intact.")
    print(f"Newest event: #{result.head_seq}")
    print(f"Head hash:    {result.head_hash}")
    print(
        "Keep the head hash somewhere outside this PC to detect removal of the newest events.",
    )
    print(f"Checked at {datetime.now(UTC):%Y-%m-%d %H:%M:%S} UTC")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="syrion", description="Syrion owner tools")
    commands = parser.add_subparsers(dest="command", required=True)
    audit = commands.add_parser("audit", help="audit log tools")
    audit_commands = audit.add_subparsers(dest="audit_command", required=True)
    verify = audit_commands.add_parser("verify", help="check the audit log hash chain")
    verify.add_argument(
        "--database",
        type=Path,
        default=None,
        help="path to syrion.db (default: the runtime's data directory)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "audit" and args.audit_command == "verify":
        database = args.database or get_settings().database_path
        return audit_verify(database)
    return EXIT_UNAVAILABLE  # pragma: no cover - argparse rejects anything else


if __name__ == "__main__":
    sys.exit(main())
