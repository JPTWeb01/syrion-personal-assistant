"""``syrion mail connect|disconnect|status|keep`` (ADR-0064), at the PC only.

``connect`` signs in to the decoy Gmail account in the browser, read-only, through the owner's own
Desktop OAuth client, and keeps the sign-in in Credential Manager. ``disconnect`` ends the sign-in
at Google, removes it from this PC and deletes every message Syrion kept. Neither is offered in the
dashboard or through the relay.
"""

from __future__ import annotations

import webbrowser
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx2
from sqlalchemy import Engine

from syrion_runtime.audit.chain import append_event
from syrion_runtime.credentials import KeyStoreError, SecretStore
from syrion_runtime.mail import google as g
from syrion_runtime.mail.store import (
    ADDRESS_KEY,
    HISTORY_KEY,
    KEEP_KEY,
    LAST_CHECK_KEY,
    MailStore,
    check_keep,
    drop_meta,
    set_meta,
)
from syrion_runtime.search.index import SearchIndex
from syrion_runtime.sources import Sources

EXIT_OK = 0
EXIT_BROKEN = 1
MAX_CLIENT_FILE = 16 * 1024

Ask = Callable[[str], str]
Say = Callable[[str], None]


def _now() -> int:
    return int(datetime.now(UTC).timestamp())


def _audit(engine: Engine, event: str, **data: object) -> None:
    with engine.begin() as connection:
        append_event(connection, ts=_now(), type=event, actor="owner", data=dict(data))


def _forget_mail(engine: Engine, store: MailStore) -> int:
    with engine.begin() as connection:
        gone = store.clear(connection)
    SearchIndex(engine).clear("mail")
    return gone


def connect(
    engine: Engine,
    secrets: SecretStore,
    client_file: Path,
    *,
    ask: Ask = input,
    say: Say = print,
    open_browser: Callable[[str], object] = webbrowser.open,
    listener: g.LoopbackListener | None = None,
    transport: httpx2.BaseTransport | None = None,
) -> int:
    """Sign in to the decoy account in the browser and keep the read-only sign-in."""
    try:
        if client_file.stat().st_size > MAX_CLIENT_FILE:
            say("That file is too big to be a Google OAuth client file.")
            return EXIT_BROKEN
        client = g.client_from_file(client_file.read_text(encoding="utf-8"))
    except OSError as error:
        say(f"Can't read {client_file}: {error.strerror or error}")
        return EXIT_BROKEN
    except g.MailError as error:
        say(f"Not connected: {error.detail}.")
        return EXIT_BROKEN
    store = MailStore(engine)
    try:
        loopback = listener or g.LoopbackListener()
        pkce = g.new_pkce()
        url = g.authorize_url(client, loopback.redirect_uri, pkce)
        say("Sign in with the DECOY account in the browser window that opens.")
        say(
            "Google asks to let Syrion read your email: that is read-only; it can't send or delete."
        )
        say(f"If no window opens, open this address yourself:\n{url}")
        open_browser(url)
        code = loopback.wait(pkce)
        google = g.Google(transport=transport)
        sign_in = g.SignIn(client, google.exchange(client, code, loopback.redirect_uri, pkce))
        profile = g.Gmail(sign_in, google, transport=transport).profile()
    except g.MailError as error:
        say(f"Not connected ({error.code}): {error.detail}.")
        return EXIT_BROKEN
    say(f"Signed in as {profile.address}.")
    answer = ask("Is this the decoy account, not your personal one? Type yes to connect it: ")
    if answer.strip().lower() != "yes":
        google.revoke(sign_in)
        say("Not connected. The sign-in was ended at Google.")
        return EXIT_BROKEN
    previous = store.meta(ADDRESS_KEY)
    if previous is not None and previous != profile.address:
        gone = _forget_mail(engine, store)
        say(f"Deleted {gone} messages from {previous}, the account connected before.")
    try:
        g.save_sign_in(secrets, sign_in)
    except KeyStoreError:
        google.revoke(sign_in)
        say("Not connected: Windows Credential Manager couldn't keep the sign-in.")
        return EXIT_BROKEN
    with engine.begin() as connection:
        set_meta(connection, ADDRESS_KEY, profile.address)
        drop_meta(connection, HISTORY_KEY)
        drop_meta(connection, LAST_CHECK_KEY)
        append_event(
            connection,
            ts=_now(),
            type="mail.connected",
            actor="owner",
            data={"address": profile.address},
        )
    say("Connected. The sign-in is kept in Windows Credential Manager as Syrion/mail-google.")
    if not Sources(engine).enabled("mail"):
        say("Turn the Mail source on to start reading it: syrion sources on mail")
    say("Syrion reads the last 14 days first, then checks every 15 minutes while it runs.")
    return EXIT_OK


def disconnect(
    engine: Engine,
    secrets: SecretStore,
    *,
    say: Say = print,
    transport: httpx2.BaseTransport | None = None,
) -> int:
    """End the sign-in at Google, remove it here and delete every message Syrion kept."""
    store = MailStore(engine)
    address = store.meta(ADDRESS_KEY)
    revoked = False
    try:
        sign_in = g.load_sign_in(secrets)
    except (g.MailError, KeyStoreError):
        sign_in = None
    if sign_in is not None:
        revoked = g.Google(transport=transport).revoke(sign_in)
    try:
        removed = g.remove_sign_in(secrets)
    except KeyStoreError:
        say("Windows Credential Manager couldn't be reached; nothing was changed.")
        return EXIT_BROKEN
    gone = _forget_mail(engine, store)
    _audit(engine, "mail.disconnected", address=address, revoked=revoked, deleted=gone)
    if not removed and address is None and not gone:
        say("Mail wasn't connected.")
        return EXIT_OK
    say(f"Disconnected{f' {address}' if address else ''}. Deleted {gone} messages from this PC.")
    if sign_in is not None and not revoked:
        say(
            "Google didn't confirm the sign-in ended. Remove Syrion at "
            "myaccount.google.com/connections while signed in to the decoy account."
        )
    return EXIT_OK


def status(engine: Engine, secrets: SecretStore, *, say: Say = print) -> int:
    store = MailStore(engine)
    try:
        connected = g.load_sign_in(secrets) is not None
    except (g.MailError, KeyStoreError):
        connected = False
    address = store.meta(ADDRESS_KEY)
    say(f"Connected:  {'yes, ' + address if connected and address else 'no'}")
    say(f"Source:     {'on' if Sources(engine).enabled('mail') else 'off'}")
    say(f"Kept for:   {store.keep_days()} days")
    last = store.last_check()
    if last is None:
        say("Last check: never")
    else:
        when = datetime.fromtimestamp(int(last.get("at", 0)), UTC).astimezone()
        outcome = "ok" if last.get("ok") else f"failed ({last.get('code')})"
        say(f"Last check: {when:%Y-%m-%d %H:%M}, {outcome}, {last.get('new', 0)} new")
    counts = store.counts()
    verdicts = counts["verdicts"]
    say(
        f"Messages:   {counts['total']} "
        f"({verdicts.get('suspicious', 0)} suspicious, {verdicts.get('caution', 0)} caution)"
    )
    return EXIT_OK


def keep(engine: Engine, days: int, *, say: Say = print) -> int:
    """How long messages are kept, 7 to 365 days; older ones go at the next check."""
    try:
        days = check_keep(days)
    except ValueError as error:
        say(f"Not changed: {error}.")
        return EXIT_BROKEN
    with engine.begin() as connection:
        set_meta(connection, KEEP_KEY, str(days))
        append_event(connection, ts=_now(), type="mail.keep", actor="owner", data={"days": days})
    say(f"Mail is kept for {days} days; older messages are deleted at the next check.")
    return EXIT_OK
