"""The Calendar agent's link to Google (ADR-0067): a narrow sign-in and five Calendar API calls.

Syrion connects only to the owner's decoy Google account, the one Mail reads, and asks Google for
two calendar permissions:

- ``calendar.app.created``: make calendars and change events only on calendars Syrion itself made.
  Syrion makes one, called "Syrion". Google refuses any change to every other calendar.
- ``calendar.freebusy``: see when the calendars the decoy can see are busy, never what is in them.
  The owner's personal calendar is checked for clashes only if they share its free/busy with the
  decoy.

``openid email`` is asked for too, only so Google says which account signed in, and the owner can
confirm it's the decoy. Sign-in reuses the Mail agent's flow (desktop-app OAuth with PKCE through
a one-time listener on ``127.0.0.1``) and, when Mail is connected, its OAuth client. The refresh
token is kept apart from Mail's, in Windows Credential Manager as ``Syrion/calendar-google``.

Only ``oauth2.googleapis.com`` and ``www.googleapis.com/calendar/v3`` are contacted after sign-in.
No proxy from the environment is used and no redirect is followed. Google's error text never
reaches the dashboard; only a short code does.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx2

from syrion_runtime.credentials import KeyStoreError, Secret, SecretStore
from syrion_runtime.mail import google as mg
from syrion_runtime.mail.google import Client, MailError, SignIn

GoogleError = MailError

SECRET_NAME = "calendar-google"  # noqa: S105 - a name, not a secret; Syrion/calendar-google
APP_CREATED = "https://www.googleapis.com/auth/calendar.app.created"
FREEBUSY = "https://www.googleapis.com/auth/calendar.freebusy"
SCOPE = f"openid email {APP_CREATED} {FREEBUSY}"
_IDENTITY = frozenset({"openid", "email", "https://www.googleapis.com/auth/userinfo.email"})
_ALLOWED = _IDENTITY | {APP_CREATED, FREEBUSY}
API = "https://www.googleapis.com"
CALENDAR_NAME = "Syrion"
CALENDAR_DESCRIPTION = (
    "Events the owner approved in Syrion. Syrion can change only this calendar, and only after "
    "the owner approves each change."
)
MAX_BUSY_CALENDARS = 10

_CALENDAR_ID = re.compile(r"^[A-Za-z0-9._%+-]{1,200}@[A-Za-z0-9.-]{1,200}$")
_EVENT_ID = re.compile(r"^[a-v0-9]{5,1024}$")  # Google's base32hex rule for chosen ids


def check_scope(scope: str) -> None:
    """Refuses a grant wider than the two calendar permissions. Empty means Google didn't say."""
    granted = set(scope.split())
    if not granted:
        return
    if granted - _ALLOWED:
        raise GoogleError("too_much_access", "Google granted more than Syrion asked for")
    if APP_CREATED not in granted or FREEBUSY not in granted:
        raise GoogleError(
            "missing_access",
            "Google didn't grant both calendar permissions: tick both boxes when you sign in",
        )


def check_calendar_id(value: object) -> str:
    if not isinstance(value, str) or not _CALENDAR_ID.fullmatch(value):
        raise GoogleError("bad_calendar", "that isn't a Google calendar id")
    return value


def check_event_id(value: object) -> str:
    if not isinstance(value, str) or not _EVENT_ID.fullmatch(value):
        raise GoogleError("bad_event", "that isn't an event id Syrion made")
    return value


# -- the sign-in in Credential Manager ---------------------------------------------------------


def save_sign_in(store: SecretStore, sign_in: SignIn) -> None:
    blob = json.dumps(
        {
            "client_id": sign_in.client.client_id,
            "client_secret": sign_in.client.client_secret,
            "refresh_token": sign_in.refresh_token,
        },
        separators=(",", ":"),
    ).encode()
    store.set(SECRET_NAME, Secret(blob))


def load_sign_in(store: SecretStore) -> SignIn | None:
    """The stored sign-in, or None when there is none. An unreadable one is refused."""
    stored = store.get(SECRET_NAME)
    if stored is None:
        return None
    damaged = GoogleError(
        "bad_sign_in", "the stored sign-in is damaged: run `syrion calendar connect`"
    )
    try:
        data = json.loads(stored.reveal())
        client = mg.check_client(data["client_id"], data["client_secret"])
        token = data["refresh_token"]
    except (ValueError, KeyError, TypeError, MailError):
        raise damaged from None
    if not isinstance(token, str) or not 10 <= len(token) <= 2048:
        raise damaged
    return SignIn(client, token)


def remove_sign_in(store: SecretStore) -> bool:
    try:
        return store.remove(SECRET_NAME)
    except KeyStoreError as error:
        raise GoogleError("store_failed", str(error)) from None


def mail_client(store: SecretStore) -> Client | None:
    """The OAuth client the Mail agent signed in with, when Mail is connected."""
    try:
        sign_in = mg.load_sign_in(store)
    except (MailError, KeyStoreError):
        return None
    return sign_in.client if sign_in is not None else None


# -- HTTP --------------------------------------------------------------------------------------


def problem(status: int, body: Any = None) -> GoogleError:
    error = body.get("error") if isinstance(body, dict) else None
    reason = ""
    if isinstance(error, dict):
        details = error.get("errors")
        if isinstance(details, list) and details and isinstance(details[0], dict):
            reason = str(details[0].get("reason", ""))
    if status == 400 and error == "invalid_grant":
        return GoogleError(
            "signed_out",
            "Google no longer accepts Syrion's calendar sign-in (a password change or a removed "
            "access ends it): run `syrion calendar connect` again",
        )
    if status in (400, 401) and error == "invalid_client":
        return GoogleError("bad_client", "Google doesn't know that OAuth client any more")
    if status == 401:
        return GoogleError(
            "signed_out", "Google refused the sign-in: run `syrion calendar connect`"
        )
    if status == 403 and reason in ("rateLimitExceeded", "userRateLimitExceeded"):
        return GoogleError("rate_limited", "Google Calendar asked Syrion to slow down")
    if status == 403:
        return GoogleError(
            "forbidden",
            "Google refused: is the Google Calendar API turned on in your Google Cloud project?",
        )
    if status == 429:
        return GoogleError("rate_limited", "Google Calendar asked Syrion to slow down")
    if status == 400:
        return GoogleError("refused", "Google Calendar refused the event")
    return GoogleError("google_error", f"Google answered {status}")


def google(transport: httpx2.BaseTransport | None = None) -> mg.Google:
    """Tokens from oauth2.googleapis.com, judged by the calendar permissions."""
    return mg.Google(transport=transport, check=check_scope, problem=problem)


@dataclass(frozen=True, slots=True)
class Busy:
    """When one calendar is busy, or why it couldn't be checked."""

    calendar: str
    spans: tuple[tuple[datetime, datetime], ...]
    error: str | None = None


class Calendar:
    """The calls the Calendar agent makes, with an access token renewed as needed."""

    def __init__(
        self,
        sign_in: SignIn,
        tokens: mg.Google,
        *,
        transport: httpx2.BaseTransport | None = None,
        timeout_s: float = mg.TIMEOUT_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._sign_in = sign_in
        self._tokens = tokens
        self._http = mg.Http(API, transport=transport, timeout_s=timeout_s, problem=problem)
        self._clock = clock
        self._token: str | None = None
        self._until = 0.0
        self._lock = threading.Lock()

    def _access(self) -> str:
        with self._lock:
            if self._token is None or self._clock() >= self._until:
                token, lasts = self._tokens.access_token(self._sign_in)
                self._token = token
                self._until = self._clock() + max(lasts - 60.0, 30.0)
            return self._token

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        return self._http.request(method, "/calendar/v3" + path, token=self._access(), body=body)

    @staticmethod
    def _path(calendar_id: str) -> str:
        return "/calendars/" + quote(check_calendar_id(calendar_id), safe="")

    def create_calendar(self, time_zone: str | None = None) -> str:
        """Makes the Syrion calendar and returns its id."""
        body: dict[str, Any] = {"summary": CALENDAR_NAME, "description": CALENDAR_DESCRIPTION}
        if time_zone:
            body["timeZone"] = time_zone
        answer = self._call("POST", "/calendars", body)
        if not isinstance(answer, dict):
            raise GoogleError("google_error", "Google didn't make the calendar")
        return check_calendar_id(answer.get("id"))

    def calendar_exists(self, calendar_id: str) -> bool:
        return isinstance(self._call("GET", self._path(calendar_id)), dict)

    def add_event(self, calendar_id: str, event_id: str, body: dict[str, Any]) -> bool:
        """Puts the event on the calendar under Syrion's id. False when it was already there."""
        sent = dict(body, id=check_event_id(event_id))
        answer = self._call("POST", self._path(calendar_id) + "/events", sent)
        if answer is mg.CONFLICT:
            return False
        if answer is mg.NOT_FOUND:
            raise GoogleError(
                "no_calendar",
                "the Syrion calendar is gone from the decoy account: run `syrion calendar "
                "connect` to make it again",
            )
        return True

    def remove_event(self, calendar_id: str, event_id: str) -> bool:
        """Takes the event off. False when it was already gone."""
        path = self._path(calendar_id) + "/events/" + check_event_id(event_id)
        return self._call("DELETE", path) is not mg.NOT_FOUND

    def busy(self, calendars: list[str], start: datetime, end: datetime) -> list[Busy]:
        """When each calendar is busy between start and end (both with a time zone)."""
        asked = [c for c in calendars if c == "primary" or _CALENDAR_ID.fullmatch(c)]
        asked = asked[:MAX_BUSY_CALENDARS]
        if not asked:
            return []
        answer = self._call(
            "POST",
            "/freeBusy",
            {
                "timeMin": start.isoformat(),
                "timeMax": end.isoformat(),
                "items": [{"id": c} for c in asked],
            },
        )
        found = answer.get("calendars") if isinstance(answer, dict) else None
        if not isinstance(found, dict):
            raise GoogleError("google_error", "Google's free/busy answer can't be read")
        return [_busy(c, found.get(c)) for c in asked]


def _busy(calendar: str, entry: object) -> Busy:
    if not isinstance(entry, dict):
        return Busy(calendar, (), "not_found")
    errors = entry.get("errors")
    if isinstance(errors, list) and errors:
        first = errors[0] if isinstance(errors[0], dict) else {}
        reason = str(first.get("reason", "")) or "unknown"
        return Busy(calendar, (), "not_shared" if reason == "notFound" else reason[:40])
    spans: list[tuple[datetime, datetime]] = []
    for item in entry.get("busy") or []:
        if not isinstance(item, dict):
            continue
        try:
            start = datetime.fromisoformat(str(item.get("start", "")))
            end = datetime.fromisoformat(str(item.get("end", "")))
        except ValueError:
            continue
        if start.tzinfo is not None and end.tzinfo is not None and end > start:
            spans.append((start, end))
    return Busy(calendar, tuple(spans))
