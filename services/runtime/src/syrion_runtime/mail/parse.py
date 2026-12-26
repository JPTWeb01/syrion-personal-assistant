"""One Gmail message as plain data (ADR-0064): headers, plain text, links and attachment names.

Everything in an email is untrusted (threat X3). Nothing here renders HTML, loads an image,
downloads an attachment or follows a link: HTML is turned into plain text by Python's own parser,
keeping each link's text and address so the checks can compare them; an attachment is only its
name, type and size as Gmail lists them. All text is cleaned of invisible and control characters
and capped.
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass, field
from email.utils import getaddresses, parseaddr
from html import unescape
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit

from syrion_runtime.tools.untrusted import clean_text

MAX_TEXT = 20_000
MAX_LINKS = 100
MAX_ATTACHMENTS = 50
MAX_PARTS = 200
MAX_DECODED = 2_000_000  # bytes of one part's body, before it is cut to MAX_TEXT
SKIPPED_LABELS = frozenset({"DRAFT", "SENT", "CHAT"})

_URL = re.compile(r"\b(?:https?://|www\.)[^\s<>\"'()\[\]{}]{2,2000}", re.IGNORECASE)
_SPACES = re.compile(r"[ \t\f\v]+")
_BLANKS = re.compile(r"\n{3,}")
_BLOCK = frozenset(
    {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section", "hr"}
)


@dataclass(frozen=True, slots=True)
class Link:
    text: str  # what the email shows for it (may be empty)
    url: str  # where it really goes, as plain text, never clickable


@dataclass(frozen=True, slots=True)
class Attachment:
    name: str
    mime: str
    size: int


@dataclass(frozen=True, slots=True)
class Mail:
    id: str
    thread_id: str
    received_at: int  # seconds since 1970, from Gmail's internal date
    labels: frozenset[str]
    sender_name: str
    sender_address: str
    reply_to: str  # an address, or ""
    recipients: str  # To and Cc, joined, capped
    subject: str
    text: str
    links: tuple[Link, ...] = ()
    attachments: tuple[Attachment, ...] = ()
    auth: dict[str, str] = field(default_factory=dict)  # spf, dkim, dmarc -> pass, fail, ...

    @property
    def sender_domain(self) -> str:
        return domain_of_address(self.sender_address)


def domain_of_address(address: str) -> str:
    return address.rpartition("@")[2].strip().lower().rstrip(".")


def host_of(url: str) -> str:
    """The host a URL goes to, lower case, or "" when it has none."""
    candidate = url.strip()
    if candidate.lower().startswith("www."):
        candidate = "http://" + candidate
    try:
        host = urlsplit(candidate).hostname or ""
    except ValueError:
        return ""
    return host.lower().rstrip(".")


def _decode(data: object) -> str:
    if not isinstance(data, str) or not data:
        return ""
    try:
        raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    except (binascii.Error, ValueError):
        return ""
    return raw[:MAX_DECODED].decode("utf-8", "replace")


class _Html(HTMLParser):
    """Visible text and links from HTML; scripts, styles and hidden heads are dropped."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.links: list[Link] = []
        self._skip = 0
        self._href: str | None = None
        self._anchor: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style", "head", "title", "template"):
            self._skip += 1
        elif tag in _BLOCK:
            self.parts.append("\n")
        if tag == "a":
            href = dict(attrs).get("href")
            self._href = href.strip() if isinstance(href, str) else None
            self._anchor = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "head", "title", "template") and self._skip:
            self._skip -= 1
        elif tag in _BLOCK:
            self.parts.append("\n")
        if tag == "a" and self._href is not None:
            if len(self.links) < MAX_LINKS:
                self.links.append(Link(" ".join("".join(self._anchor).split()), self._href))
            self._href = None

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        self.parts.append(data)
        if self._href is not None:
            self._anchor.append(data)


def html_text(html: str) -> tuple[str, list[Link]]:
    parser = _Html()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001, S110 - malformed HTML gives what was read so far
        pass
    return "".join(parser.parts), parser.links


def _tidy(text: str) -> str:
    lines = [_SPACES.sub(" ", line).strip() for line in unescape(text).splitlines()]
    return _BLANKS.sub("\n\n", "\n".join(lines)).strip()


def _walk(part: Any, found: list[dict[str, Any]], depth: int = 0) -> None:
    if not isinstance(part, dict) or depth > 20 or len(found) >= MAX_PARTS:
        return
    found.append(part)
    for child in part.get("parts") or []:
        _walk(child, found, depth + 1)


def _headers(payload: dict[str, Any]) -> list[tuple[str, str]]:
    headers = payload.get("headers") or []
    return [
        (str(h.get("name", "")).lower(), str(h.get("value", "")))
        for h in headers
        if isinstance(h, dict)
    ]


def _first(headers: list[tuple[str, str]], name: str) -> str:
    for key, value in headers:
        if key == name:
            return value
    return ""


_RESULT = re.compile(r"\b(spf|dkim|dmarc)\s*=\s*([a-z]+)", re.IGNORECASE)
_ARC_INSTANCE = re.compile(r"^\s*i\s*=\s*(\d+)\s*;", re.IGNORECASE)


def auth_results(headers: list[tuple[str, str]]) -> dict[str, str]:
    """SPF, DKIM and DMARC for the original delivery.

    A forwarded copy's own Authentication-Results describe the forwarding, not the sender. Gmail
    seals what it found when the mail first arrived in an ARC set; the lowest instance (``i=1``)
    is that first arrival. Without ARC, the message came straight to this account, so its own
    Authentication-Results are used. The first result of each kind is kept.
    """
    arc = []
    for key, value in headers:
        if key == "arc-authentication-results":
            found = _ARC_INSTANCE.match(value)
            arc.append((int(found.group(1)) if found else 99, value))
    source = min(arc)[1] if arc else _first(headers, "authentication-results")
    results: dict[str, str] = {}
    for kind, verdict in _RESULT.findall(source):
        results.setdefault(kind.lower(), verdict.lower())
    return results


def parse(raw: dict[str, Any]) -> Mail | None:
    """The message as plain data, or None for one Syrion skips (a draft, sent mail, a chat)."""
    labels = frozenset(str(label) for label in raw.get("labelIds") or [] if isinstance(label, str))
    if labels & SKIPPED_LABELS:
        return None
    payload = raw.get("payload")
    if not isinstance(payload, dict):
        return None
    headers = _headers(payload)
    name, address = parseaddr(_first(headers, "from"))
    _, reply = parseaddr(_first(headers, "reply-to"))
    to = [a for _, a in getaddresses([_first(headers, "to"), _first(headers, "cc")]) if a]
    parts: list[dict[str, Any]] = []
    _walk(payload, parts)
    plain: list[str] = []
    html: list[str] = []
    attachments: list[Attachment] = []
    for part in parts:
        mime = str(part.get("mimeType", "")).lower()
        found_body = part.get("body")
        body: dict[str, Any] = found_body if isinstance(found_body, dict) else {}
        filename = str(part.get("filename") or "")
        if filename or body.get("attachmentId"):
            if len(attachments) < MAX_ATTACHMENTS:
                size = body.get("size")
                attachments.append(
                    Attachment(
                        clean_text(filename or "(unnamed)", 200),
                        clean_text(mime, 100),
                        size if isinstance(size, int) and size >= 0 else 0,
                    )
                )
            continue
        if mime == "text/plain":
            plain.append(_decode(body.get("data")))
        elif mime == "text/html":
            html.append(_decode(body.get("data")))
    links: list[Link] = []
    html_body = ""
    for page in html:
        text, found = html_text(page)
        html_body += text + "\n"
        links.extend(found)
    text = "\n".join(plain) if any(p.strip() for p in plain) else html_body
    for url in _URL.findall("\n".join(plain)):
        if len(links) >= MAX_LINKS:
            break
        link = Link("", url.rstrip(".,;:!?"))
        if link not in links:
            links.append(link)
    try:
        received = int(str(raw.get("internalDate", "0"))) // 1000
    except ValueError:
        received = 0
    return Mail(
        id=str(raw.get("id", "")),
        thread_id=str(raw.get("threadId", "")),
        received_at=received,
        labels=labels,
        sender_name=clean_text(name, 200),
        sender_address=clean_text(address.lower(), 320),
        reply_to=clean_text(reply.lower(), 320),
        recipients=clean_text(", ".join(to), 1000),
        subject=clean_text(_first(headers, "subject"), 500),
        text=clean_text(_tidy(text), MAX_TEXT, lines=True),
        links=tuple(
            Link(clean_text(link.text, 300), clean_text(link.url, 2000))
            for link in links[:MAX_LINKS]
        ),
        attachments=tuple(attachments),
        auth=auth_results(headers),
    )
