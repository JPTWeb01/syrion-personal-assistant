"""``syrion calendar connect|disconnect|status`` (ADR-0067), at the PC only.

``connect`` signs in to the decoy Google account in the browser with only the two calendar
permissions, makes the Syrion calendar there (or finds the one made before), and keeps the sign-in
in Credential Manager. ``disconnect`` ends the sign-in at Google and removes it from this PC.
Neither is offered in the dashboard or through the relay.
"""

from __future__ import annotations

import webbrowser
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx2
from sqlalchemy import Engine

from syrion_runtime.audit.chain import append_event
from syrion_runtime.calendar_agent import google as g
from syrion_runtime.calendar_agent.store import ADDRESS_KEY, CALENDAR_KEY, CalendarStore
from syrion_runtime.credentials import KeyStoreError, SecretStore
from syrion_runtime.mail import google as mg
from syrion_runtime.mail.store import ADDRESS_KEY as MAIL_ADDRESS_KEY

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


def _client(secrets: SecretStore, client_file: Path | None, say: Say) -> mg.Client | None:
    if client_file is None:
        client = g.mail_client(secrets)
        if client is None:
            say(
                "Mail isn't connected, so there is no OAuth client to reuse. Give the Desktop "
                "app client file: syrion calendar connect <client_file.json>"
            )
        return client
    try:
        if client_file.stat().st_size > MAX_CLIENT_FILE:
            say("That file is too big to be a Google OAuth client file.")
            return None
        return mg.client_from_file(client_file.read_text(encoding="utf-8"))
    except OSError as error:
        say(f"Can't read {client_file}: {error.strerror or error}")
    except g.GoogleError as error:
        say(f"Not connected: {error.detail}.")
    return None


def connect(
    engine: Engine,
    secrets: SecretStore,
    client_file: Path | None = None,
    *,
    ask: Ask = input,
    say: Say = print,
    open_browser: Callable[[str], object] = webbrowser.open,
    listener: mg.LoopbackListener | None = None,
    transport: httpx2.BaseTransport | None = None,
) -> int:
    """Sign in to the decoy account, make the Syrion calendar there and keep the sign-in."""
    client = _client(secrets, client_file, say)
    if client is None:
        return EXIT_BROKEN
    store = CalendarStore(engine)
    tokens = g.google(transport)
    try:
        loopback = listener or mg.LoopbackListener()
        pkce = mg.new_pkce()
        url = mg.authorize_url(client, loopback.redirect_uri, pkce, scope=g.SCOPE)
        say("Sign in with the DECOY account in the browser window that opens.")
        say(
            "Google asks to let Syrion make its own calendar and see when you're busy. Tick "
            "both boxes. Syrion can't read or change any other calendar."
        )
        say(f"If no window opens, open this address yourself:\n{url}")
        open_browser(url)
        code = loopback.wait(pkce, check=g.check_scope)
        refresh, address = tokens.exchange_identity(client, code, loopback.redirect_uri, pkce)
    except g.GoogleError as error:
        say(f"Not connected ({error.code}): {error.detail}.")
        return EXIT_BROKEN
    sign_in = mg.SignIn(client, refresh)
    mail_address = store.meta(MAIL_ADDRESS_KEY)
    say(f"Signed in as {address or 'an account Google did not name'}.")
    if mail_address and address and mail_address != address:
        say(f"Note: Mail reads {mail_address}, a different account.")
    answer = ask("Is this the decoy account, not your personal one? Type yes to connect it: ")
    if answer.strip().lower() != "yes":
        tokens.revoke(sign_in)
        say("Not connected. The sign-in was ended at Google.")
        return EXIT_BROKEN
    previous_address = store.meta(ADDRESS_KEY)
    previous = store.meta(CALENDAR_KEY) if previous_address == address else None
    calendar = g.Calendar(sign_in, tokens, transport=transport)
    try:
        if previous is not None and calendar.calendar_exists(previous):
            calendar_id = previous
            say("Found the Syrion calendar made before.")
        else:
            calendar_id = calendar.create_calendar()
            say('Made a calendar called "Syrion" in the decoy account.')
    except g.GoogleError as error:
        tokens.revoke(sign_in)
        say(f"Not connected ({error.code}): {error.detail}.")
        return EXIT_BROKEN
    try:
        g.save_sign_in(secrets, sign_in)
    except KeyStoreError:
        tokens.revoke(sign_in)
        say("Not connected: Windows Credential Manager couldn't keep the sign-in.")
        return EXIT_BROKEN
    if previous_address is not None and previous_address != address:
        gone = store.clear()
        say(f"Forgot {gone} events kept for {previous_address}, the account connected before.")
    store.put_meta(ADDRESS_KEY, address or "")
    store.put_meta(CALENDAR_KEY, calendar_id)
    _audit(engine, "calendar.connected", address=address, made=calendar_id != previous)
    say("Connected. The sign-in is kept in Windows Credential Manager as Syrion/calendar-google.")
    say("To see Syrion's events on your phone, share the Syrion calendar with your personal")
    say("account: open calendar.google.com as the decoy, Syrion > Settings and sharing > Share")
    say("with specific people. To get clash warnings from your personal calendar, share its")
    say('free/busy with the decoy ("See only free/busy") and add it on the Calendar page.')
    return EXIT_OK


def disconnect(
    engine: Engine,
    secrets: SecretStore,
    *,
    say: Say = print,
    transport: httpx2.BaseTransport | None = None,
) -> int:
    """End the sign-in at Google and remove it here. The Syrion calendar stays in the account."""
    store = CalendarStore(engine)
    address = store.meta(ADDRESS_KEY)
    revoked = False
    try:
        sign_in = g.load_sign_in(secrets)
    except (g.GoogleError, KeyStoreError):
        sign_in = None
    if sign_in is not None:
        revoked = g.google(transport).revoke(sign_in)
    try:
        removed = g.remove_sign_in(secrets)
    except g.GoogleError:
        say("Windows Credential Manager couldn't be reached; nothing was changed.")
        return EXIT_BROKEN
    store.drop_meta(CALENDAR_KEY)
    _audit(engine, "calendar.disconnected", address=address, revoked=revoked)
    if not removed and sign_in is None:
        say("Google Calendar wasn't connected.")
        return EXIT_OK
    say(f"Disconnected{f' {address}' if address else ''}.")
    say("The Syrion calendar and its events stay in the decoy account; delete it there if you")
    say("want. Events waiting on a card go back to suggestions.")
    if sign_in is not None and not revoked:
        say(
            "Google didn't confirm the sign-in ended. Remove Syrion at "
            "myaccount.google.com/connections while signed in to the decoy account."
        )
    return EXIT_OK


def status(engine: Engine, secrets: SecretStore, *, say: Say = print) -> int:
    store = CalendarStore(engine)
    try:
        signed_in = g.load_sign_in(secrets) is not None
    except (g.GoogleError, KeyStoreError):
        signed_in = False
    address = store.meta(ADDRESS_KEY)
    connected = signed_in and store.meta(CALENDAR_KEY) is not None
    say(f"Connected:  {'yes, ' + (address or 'the decoy account') if connected else 'no'}")
    busy = store.busy()
    say(f"Clashes:    {', '.join(['the decoy calendar', *busy])}")
    counts: dict[str, int] = {}
    for stored in store.listing():
        counts[stored.status] = counts.get(stored.status, 0) + 1
    say(
        f"Events:     {counts.get('added', 0)} added, {counts.get('suggested', 0)} suggested, "
        f"{counts.get('waiting', 0) + counts.get('removing', 0)} waiting on a card"
    )
    return EXIT_OK
