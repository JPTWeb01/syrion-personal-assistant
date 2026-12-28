"""The Mail agent's link to Google (ADR-0064): a read-only sign-in and four Gmail API reads.

Syrion connects only to the owner's decoy Gmail account, and asks Google for one permission,
``gmail.readonly``. Google itself then refuses any send, delete, move or label change, whatever
happens on this PC.

Sign-in is Google's flow for desktop apps: the owner's browser opens Google's own page, and Google
sends the answer back to a one-time listener on ``127.0.0.1`` with a random port. PKCE (S256) and
a random ``state`` tie the answer to this sign-in. The refresh token Google returns is kept, with
the OAuth client's id and secret, in Windows Credential Manager as ``Syrion/mail-google``, never in
the database, a log, a backup or a config export. An access token lives in memory only, for at
most the hour Google gives it.

Only three hosts are ever contacted: ``accounts.google.com`` in the owner's browser for sign-in,
``oauth2.googleapis.com`` for tokens and ``gmail.googleapis.com`` for reading. No proxy from the
environment is used and no redirect is followed. Google's error text never reaches the dashboard;
only a short code does.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx2

from syrion_runtime.credentials import KeyStoreError, Secret, SecretStore

SECRET_NAME = "mail-google"  # noqa: S105 - a name, not a secret; Syrion/mail-google in Credential Manager
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - an address
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
GMAIL = "https://gmail.googleapis.com"
TIMEOUT_S = 20.0
SIGN_IN_WAIT_S = 300.0
PAGE = 100  # messages per page when listing
MAX_LIST = 200  # messages per check, at most

_CLIENT_ID = re.compile(r"^[0-9]{6,30}-[a-z0-9]{10,64}\.apps\.googleusercontent\.com$")
_CLIENT_SECRET = re.compile(r"^[A-Za-z0-9_-]{10,100}$")
_TOKEN = re.compile(r"^[A-Za-z0-9._~+/=-]{10,2048}$")
_MESSAGE_ID = re.compile(r"^[0-9a-f]{1,32}$")
_HISTORY_ID = re.compile(r"^[0-9]{1,20}$")
_ADDRESS = re.compile(r"^[^@\s]{1,64}@[A-Za-z0-9.-]{1,253}$")
_HEADERS = {"User-Agent": "syrion-runtime", "Accept": "application/json"}
# Anything that can change the mailbox. Google should never grant these to Syrion's request.
_WRITE_SCOPES = (
    "https://mail.google.com/",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.insert",
    "https://www.googleapis.com/auth/gmail.labels",
    "https://www.googleapis.com/auth/gmail.settings.basic",
    "https://www.googleapis.com/auth/gmail.settings.sharing",
)


class MailError(Exception):
    """A short code and a plain sentence; never Google's own text or a token."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


class HistoryExpiredError(MailError):
    """Gmail no longer has the history Syrion asked from: list recent mail again instead."""

    def __init__(self) -> None:
        super().__init__("history_gone", "Gmail's history from the last check has expired")


@dataclass(frozen=True, slots=True)
class Client:
    """The owner's OAuth client: a Desktop app made in their own Google Cloud project."""

    client_id: str
    client_secret: str

    def __repr__(self) -> str:
        return f"Client({self.client_id!r}, <secret hidden>)"


@dataclass(frozen=True, slots=True)
class SignIn:
    """What is kept in Credential Manager. ``repr`` never shows the secrets."""

    client: Client
    refresh_token: str

    def __repr__(self) -> str:
        return f"SignIn({self.client.client_id!r}, <hidden>)"

    def __reduce__(self) -> str | tuple[object, ...]:
        raise TypeError("a sign-in can't be pickled: it would land in a file in plain text")


def check_client(client_id: object, client_secret: object) -> Client:
    if not isinstance(client_id, str) or not _CLIENT_ID.fullmatch(client_id.strip()):
        raise MailError("bad_client", "that is not a Google OAuth client id for a desktop app")
    if not isinstance(client_secret, str) or not _CLIENT_SECRET.fullmatch(client_secret.strip()):
        raise MailError("bad_client", "the OAuth client's secret is missing or malformed")
    return Client(client_id.strip(), client_secret.strip())


def client_from_file(text: str) -> Client:
    """The client from the JSON file Google Cloud gives for a Desktop app client."""
    try:
        data = json.loads(text)
    except ValueError:
        raise MailError("bad_client", "the file is not JSON") from None
    installed = data.get("installed") if isinstance(data, dict) else None
    if not isinstance(installed, dict):
        raise MailError(
            "bad_client",
            "the file is not for a Desktop app client (choose Desktop app when you create it)",
        )
    return check_client(installed.get("client_id"), installed.get("client_secret"))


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
    try:
        data = json.loads(stored.reveal())
        client = check_client(data["client_id"], data["client_secret"])
        token = data["refresh_token"]
    except (ValueError, KeyError, TypeError, MailError):
        raise MailError(
            "bad_sign_in", "the stored sign-in is damaged: run `syrion mail connect`"
        ) from None
    if not isinstance(token, str) or not _TOKEN.fullmatch(token):
        raise MailError("bad_sign_in", "the stored sign-in is damaged: run `syrion mail connect`")
    return SignIn(client, token)


def remove_sign_in(store: SecretStore) -> bool:
    try:
        return store.remove(SECRET_NAME)
    except KeyStoreError as error:
        raise MailError("store_failed", str(error)) from None


# -- sign-in ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Pkce:
    verifier: str
    challenge: str
    state: str


def new_pkce() -> Pkce:
    verifier = secrets.token_urlsafe(64)  # 86 characters, within 43 to 128
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return Pkce(verifier, challenge, secrets.token_urlsafe(24))


def authorize_url(client: Client, redirect_uri: str, pkce: Pkce, *, scope: str = SCOPE) -> str:
    return (
        AUTH_URL
        + "?"
        + urlencode(
            {
                "client_id": client.client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": scope,
                "code_challenge": pkce.challenge,
                "code_challenge_method": "S256",
                "state": pkce.state,
                "access_type": "offline",
                "prompt": "consent",
            }
        )
    )


_DONE_PAGE = (
    b"<!doctype html><meta charset=utf-8><title>Syrion</title>"
    b"<p>Syrion received Google's answer. You can close this tab and go back to the terminal."
)
_FAILED_PAGE = (
    b"<!doctype html><meta charset=utf-8><title>Syrion</title>"
    b"<p>Syrion was not connected. Go back to the terminal to see why."
)


class _Answer:
    def __init__(self) -> None:
        self.query: dict[str, list[str]] | None = None


class LoopbackListener:
    """A listener on 127.0.0.1 for Google's one answer to this sign-in, then it closes."""

    def __init__(self) -> None:
        answer = _Answer()
        self._answer = answer

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                parts = urlsplit(self.path)
                query = parse_qs(parts.query)
                if parts.path not in ("", "/") or not query:
                    self.send_error(404)
                    return
                if answer.query is None:
                    answer.query = query
                ok = "code" in query
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                self.wfile.write(_DONE_PAGE if ok else _FAILED_PAGE)

            def log_message(self, format: str, *args: Any) -> None:
                return  # the address bar holds the code; never log it

        self._server = HTTPServer(("127.0.0.1", 0), Handler)
        self._server.timeout = 0.5

    @property
    def redirect_uri(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def wait(
        self,
        pkce: Pkce,
        *,
        timeout_s: float = SIGN_IN_WAIT_S,
        check: Callable[[str], None] | None = None,
    ) -> str:
        """The authorization code, once Google answers with this sign-in's state. ``check`` judges
        the permissions Google granted: Mail's read-only check unless another is given."""
        deadline = time.monotonic() + timeout_s
        try:
            while self._answer.query is None:
                if time.monotonic() > deadline:
                    raise MailError("sign_in_timeout", "no answer from Google within 5 minutes")
                self._server.handle_request()
        finally:
            self._server.server_close()
        query = self._answer.query
        state = (query.get("state") or [""])[0]
        if not secrets.compare_digest(state, pkce.state):
            raise MailError("sign_in_mismatch", "the answer was not for this sign-in")
        if "error" in query:
            raise MailError("sign_in_refused", "Google's page was cancelled or refused")
        code = (query.get("code") or [""])[0]
        if not code or len(code) > 1024:
            raise MailError("sign_in_refused", "Google sent no code")
        scope = (query.get("scope") or [""])[0]
        (check or check_scope)(scope)
        return code


def check_scope(scope: str) -> None:
    """Refuses any grant that could change the mailbox. Empty means Google didn't say."""
    granted = set(scope.split())
    if granted & set(_WRITE_SCOPES):
        raise MailError("too_much_access", "Google granted more than read-only access")
    if granted and SCOPE not in granted:
        raise MailError("no_read_access", "Google didn't grant read-only access to Gmail")


# -- HTTP -------------------------------------------------------------------------------------


def _problem(status: int, body: Any = None) -> MailError:
    error = body.get("error") if isinstance(body, dict) else None
    if status == 400 and error == "invalid_grant":
        return MailError(
            "signed_out",
            "Google no longer accepts Syrion's sign-in (a password change or a removed access "
            "ends it): run `syrion mail connect` again",
        )
    if status in (400, 401) and error == "invalid_client":
        return MailError("bad_client", "Google doesn't know that OAuth client any more")
    if status == 401:
        return MailError("signed_out", "Google refused the sign-in: run `syrion mail connect`")
    if status == 403:
        return MailError(
            "forbidden", "Google refused: is the Gmail API turned on in your Google Cloud project?"
        )
    if status == 429:
        return MailError("rate_limited", "Gmail asked Syrion to slow down; it tries later")
    return MailError("google_error", f"Google answered {status}")


class Http:
    """One host's client: no proxy from the environment, no redirects, fixed headers.

    A 404 or 410 answers ``NOT_FOUND`` and a 409 ``CONFLICT``; 200, 201 and 204 are success;
    anything else is turned into an error by ``problem``."""

    def __init__(
        self,
        base: str,
        *,
        transport: httpx2.BaseTransport | None,
        timeout_s: float,
        problem: Callable[[int, Any], MailError] | None = None,
    ) -> None:
        self._base = base
        self._transport = transport
        self._timeout = timeout_s
        self._problem = problem or _problem

    def request(
        self,
        method: str,
        path: str,
        *,
        token: str | None = None,
        form: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
    ) -> Any:
        headers = dict(_HEADERS)
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        with httpx2.Client(
            base_url=self._base,
            timeout=self._timeout,
            transport=self._transport,
            trust_env=False,
            follow_redirects=False,
        ) as client:
            try:
                answer = client.request(
                    method, path, data=form, json=body, params=params, headers=headers
                )
            except httpx2.TimeoutException:
                raise MailError("google_timeout", "Google didn't answer in time") from None
            except httpx2.TransportError:
                raise MailError("google_offline", "couldn't reach Google") from None
        try:
            found = answer.json() if answer.content else {}
        except ValueError:
            found = None
        if answer.status_code in (404, 410):
            return _NOT_FOUND
        if answer.status_code == 409:
            return CONFLICT
        if answer.status_code not in (200, 201, 204):
            raise self._problem(answer.status_code, found)
        if not isinstance(found, dict):
            raise MailError("google_error", "Google's answer can't be read")
        return found


_NOT_FOUND = object()
NOT_FOUND = _NOT_FOUND
CONFLICT = object()


def id_token_email(id_token: object) -> str | None:
    """The address in an OpenID id_token Google's token endpoint just returned over TLS (OpenID
    Connect Core 3.1.3.7 lets a client that got it straight from the token endpoint skip checking
    its signature). None unless Google says the address is verified."""
    if not isinstance(id_token, str) or id_token.count(".") != 2 or len(id_token) > 8192:
        return None
    payload = id_token.split(".")[1]
    try:
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("email_verified") is not True:
        return None
    email = data.get("email")
    if not isinstance(email, str) or not _ADDRESS.fullmatch(email):
        return None
    return email.lower()


class Google:
    """Tokens from oauth2.googleapis.com. Transports are injected by the tests."""

    def __init__(
        self,
        *,
        transport: httpx2.BaseTransport | None = None,
        timeout_s: float = TIMEOUT_S,
        check: Callable[[str], None] = check_scope,
        problem: Callable[[int, Any], MailError] | None = None,
    ) -> None:
        self._http = Http(
            "https://oauth2.googleapis.com",
            transport=transport,
            timeout_s=timeout_s,
            problem=problem,
        )
        self._check = check

    def exchange(self, client: Client, code: str, redirect_uri: str, pkce: Pkce) -> str:
        """The refresh token for the code the listener received."""
        return self.exchange_identity(client, code, redirect_uri, pkce)[0]

    def exchange_identity(
        self, client: Client, code: str, redirect_uri: str, pkce: Pkce
    ) -> tuple[str, str | None]:
        """The refresh token, and the verified address when ``openid email`` was asked for."""
        body = self._http.request(
            "POST",
            "/token",
            form={
                "code": code,
                "client_id": client.client_id,
                "client_secret": client.client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
                "code_verifier": pkce.verifier,
            },
        )
        if body is _NOT_FOUND:
            raise MailError("google_error", "Google's token address wasn't found")
        self._check(str(body.get("scope", "")))
        token = body.get("refresh_token")
        if not isinstance(token, str) or not _TOKEN.fullmatch(token):
            raise MailError("no_refresh_token", "Google didn't give a lasting sign-in")
        return token, id_token_email(body.get("id_token"))

    def access_token(self, sign_in: SignIn) -> tuple[str, float]:
        """A fresh access token and how many seconds it lasts."""
        body = self._http.request(
            "POST",
            "/token",
            form={
                "client_id": sign_in.client.client_id,
                "client_secret": sign_in.client.client_secret,
                "refresh_token": sign_in.refresh_token,
                "grant_type": "refresh_token",
            },
        )
        if body is _NOT_FOUND:
            raise MailError("google_error", "Google's token address wasn't found")
        self._check(str(body.get("scope", "")))
        token = body.get("access_token")
        lasts = body.get("expires_in", 3600)
        if not isinstance(token, str) or not _TOKEN.fullmatch(token):
            raise MailError("google_error", "Google's answer can't be read")
        if not isinstance(lasts, int) or lasts <= 0:
            lasts = 3600
        return token, float(lasts)

    def revoke(self, sign_in: SignIn) -> bool:
        """Ends the sign-in at Google. False when Google didn't confirm it (it may be gone)."""
        try:
            body = self._http.request("POST", "/revoke", form={"token": sign_in.refresh_token})
        except MailError:
            return False
        return body is not _NOT_FOUND


@dataclass(frozen=True, slots=True)
class Profile:
    address: str
    history_id: str


class Gmail:
    """The four reads the Mail agent makes, with an access token renewed as needed."""

    def __init__(
        self,
        sign_in: SignIn,
        google: Google,
        *,
        transport: httpx2.BaseTransport | None = None,
        timeout_s: float = TIMEOUT_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._sign_in = sign_in
        self._google = google
        self._http = Http(GMAIL, transport=transport, timeout_s=timeout_s)
        self._clock = clock
        self._token: str | None = None
        self._until = 0.0
        self._lock = threading.Lock()

    def _access(self) -> str:
        with self._lock:
            if self._token is None or self._clock() >= self._until:
                token, lasts = self._google.access_token(self._sign_in)
                self._token = token
                self._until = self._clock() + max(lasts - 60.0, 30.0)
            return self._token

    def _get(self, path: str, params: dict[str, str] | None = None) -> Any:
        return self._http.request("GET", path, token=self._access(), params=params)

    def profile(self) -> Profile:
        body = self._get("/gmail/v1/users/me/profile")
        if body is _NOT_FOUND:
            raise MailError("google_error", "Gmail's profile wasn't found")
        address = body.get("emailAddress")
        history = str(body.get("historyId", ""))
        if not isinstance(address, str) or not _ADDRESS.fullmatch(address):
            raise MailError("google_error", "Gmail's answer can't be read")
        if not _HISTORY_ID.fullmatch(history):
            raise MailError("google_error", "Gmail's answer can't be read")
        return Profile(address.lower(), history)

    def recent(self, days: int, *, limit: int = MAX_LIST) -> list[str]:
        """The ids of the mail received in the last ``days`` days, newest first."""
        ids: list[str] = []
        page: str | None = None
        while len(ids) < limit:
            params = {"q": f"newer_than:{int(days)}d", "maxResults": str(min(PAGE, limit))}
            if page:
                params["pageToken"] = page
            body = self._get("/gmail/v1/users/me/messages", params)
            if body is _NOT_FOUND:
                raise MailError("google_error", "Gmail's message list wasn't found")
            for item in body.get("messages") or []:
                found = item.get("id") if isinstance(item, dict) else None
                if isinstance(found, str) and _MESSAGE_ID.fullmatch(found) and found not in ids:
                    ids.append(found)
            page = body.get("nextPageToken")
            if not isinstance(page, str) or not page:
                break
        return ids[:limit]

    def added_since(self, history_id: str, *, limit: int = MAX_LIST) -> tuple[list[str], str]:
        """The ids of the mail added since ``history_id``, oldest first, and the new history id.
        Raises HistoryExpiredError when Gmail no longer has that history."""
        if not _HISTORY_ID.fullmatch(history_id):
            raise HistoryExpiredError
        ids: list[str] = []
        newest = history_id
        page: str | None = None
        while True:
            params = {
                "startHistoryId": history_id,
                "historyTypes": "messageAdded",
                "maxResults": "500",
            }
            if page:
                params["pageToken"] = page
            body = self._get("/gmail/v1/users/me/history", params)
            if body is _NOT_FOUND:
                raise HistoryExpiredError
            for record in body.get("history") or []:
                if not isinstance(record, dict):
                    continue
                for added in record.get("messagesAdded") or []:
                    message = added.get("message") if isinstance(added, dict) else None
                    found = message.get("id") if isinstance(message, dict) else None
                    if isinstance(found, str) and _MESSAGE_ID.fullmatch(found) and found not in ids:
                        ids.append(found)
            current = str(body.get("historyId", ""))
            if _HISTORY_ID.fullmatch(current) and int(current) > int(newest):
                newest = current
            page = body.get("nextPageToken")
            if not isinstance(page, str) or not page:
                break
        # Too many at once: keep the newest; the rest are left, as Gmail still has them.
        return ids[-limit:], newest

    def message(self, message_id: str) -> dict[str, Any] | None:
        """One message in Gmail's full form (headers and parts; attachments are never fetched).
        None when it is gone."""
        if not _MESSAGE_ID.fullmatch(message_id):
            raise MailError("bad_id", "not a Gmail message id")
        body = self._get(f"/gmail/v1/users/me/messages/{message_id}", {"format": "full"})
        if body is _NOT_FOUND:
            return None
        return dict(body)


def pages(ids: list[str], size: int) -> Iterator[list[str]]:
    for start in range(0, len(ids), size):
        yield ids[start : start + size]
