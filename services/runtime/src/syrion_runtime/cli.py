"""Owner command line: ``uv run syrion audit verify`` and ``uv run syrion passkey ...``.

Adding a passkey needs a one-time code from this command, so it needs a shell on this PC. That is
also the recovery path when every passkey is lost (SECURITY §7).
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from sqlalchemy import create_engine, inspect

from syrion_runtime.audit.chain import verify_chain
from syrion_runtime.auth import AuthError, PasskeyAuth
from syrion_runtime.settings import Settings, get_settings
from syrion_runtime.storage.database import create_db_engine, ensure_data_dir, upgrade_to_head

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


def _when(ts: int | None) -> str:
    return "-" if ts is None else f"{datetime.fromtimestamp(ts, UTC):%Y-%m-%d %H:%M} UTC"


@contextmanager
def _passkey_auth(settings: Settings) -> Iterator[PasskeyAuth]:
    ensure_data_dir(settings.data_dir)
    upgrade_to_head(settings.database_url)
    engine = create_db_engine(settings.database_url)
    try:
        yield PasskeyAuth(engine, rp_id=settings.rp_id, origins=settings.webauthn_origins)
    finally:
        engine.dispose()


def passkey_enroll(settings: Settings) -> int:
    with _passkey_auth(settings) as auth:
        created = auth.create_enrollment()
    print(f"One-time code: {created.code}")
    print(f"Valid until:   {_when(created.expires_at)} (10 minutes); any older code is cancelled.")
    print(f"Open http://{settings.rp_id}:{settings.port}/enroll/ and enter the code.")
    print(
        "Register two passkeys (for example laptop and phone) so losing one does not lock you out."
    )
    return EXIT_OK


def passkey_list(settings: Settings) -> int:
    with _passkey_auth(settings) as auth:
        passkeys = auth.list_passkeys()
    if not passkeys:
        print("No passkeys yet. Run `syrion passkey enroll` to add one.")
        return EXIT_OK
    for p in passkeys:
        state = "revoked " + _when(p.revoked_at) if p.revoked_at else "active"
        print(f"{p.id}  {p.label:<24}  added {_when(p.created_at)}")
        print(f"{'':32}  last used {_when(p.last_used_at)}  {state}")
    return EXIT_OK


def passkey_revoke(settings: Settings, passkey_id: str) -> int:
    with _passkey_auth(settings) as auth:
        try:
            ended = auth.revoke_passkey(passkey_id, keep_one=False)
        except AuthError:
            print(f"No active passkey with id {passkey_id}.", file=sys.stderr)
            return EXIT_BROKEN
        remaining = [p for p in auth.list_passkeys() if p.revoked_at is None]
    print(f"Revoked. Sessions ended: {ended}.")
    if not remaining:
        print("No active passkeys remain. Run `syrion passkey enroll` to add a new one.")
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
    passkey = commands.add_parser("passkey", help="dashboard passkeys")
    passkey_commands = passkey.add_subparsers(dest="passkey_command", required=True)
    passkey_commands.add_parser("enroll", help="print a one-time code to add a passkey")
    passkey_commands.add_parser("list", help="list passkeys")
    revoke = passkey_commands.add_parser("revoke", help="revoke a passkey and end its sessions")
    revoke.add_argument("passkey_id", help="the id shown by `syrion passkey list`")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "audit" and args.audit_command == "verify":
        database = args.database or get_settings().database_path
        return audit_verify(database)
    if args.command == "passkey":
        settings = get_settings()
        if args.passkey_command == "enroll":
            return passkey_enroll(settings)
        if args.passkey_command == "list":
            return passkey_list(settings)
        if args.passkey_command == "revoke":
            return passkey_revoke(settings, args.passkey_id)
    return EXIT_UNAVAILABLE  # pragma: no cover - argparse rejects anything else


if __name__ == "__main__":
    sys.exit(main())
