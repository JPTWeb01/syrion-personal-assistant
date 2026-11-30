"""Is the relay's site still serving the release we deployed? (THREAT_MODEL T-03, ADR-0027)

The phone runs whatever JavaScript Hostinger serves, so a changed file on the server could make a
passkey sign something the owner didn't mean. While the relay is enabled the runtime checks, every
15 minutes (2 after a failed check), that every file the site serves has the SHA-256 the release
manifest gives, and that its pages carry the manifest's CSP. The manifest comes from the GitHub
release, never from Hostinger.

Until a check passes, and once one is older than ``FRESH_FOR``, the site counts as unverified and
the dispatcher refuses remote approvals and resumes. Stop and deny still work: they only take
authority away. Each change of state is one audit event, not one per check.

The limit: a server that serves altered files only to the phone looks fine from here. That is why
high-risk approvals stay on the PC by default.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx2

from syrion_runtime import __version__
from syrion_runtime.relay_client.release import Release, ReleaseError

logger = logging.getLogger(__name__)

MANIFEST_URL = (
    "https://github.com/JPTWeb01/syrion-personal-assistant/releases/latest/download/"
    "relay-manifest.json"
)
CHECK_EVERY = 15 * 60
RETRY_EVERY = 2 * 60  # after a failed check, so a check that raced a deploy clears soon
FRESH_FOR = 2 * CHECK_EVERY + 5 * 60  # a passed check older than this no longer counts
MAX_MANIFEST = 1024 * 1024
MAX_FILE = 5 * 1024 * 1024
MAX_TOTAL = 20 * 1024 * 1024
MAX_REDIRECTS = 5


class SiteState(StrEnum):
    UNCHECKED = "unchecked"
    OK = "ok"
    MISMATCH = "mismatch"  # the site serves something the release doesn't have
    UNAVAILABLE = "unavailable"  # the manifest or the site couldn't be read


@dataclass(frozen=True, slots=True)
class SiteStatus:
    state: SiteState
    checked_at: int | None = None
    commit: str | None = None
    # Safe to show and log: a code, a count, or file paths from the manifest.
    detail: str | None = None
    files: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Fetched:
    status: int
    headers: Mapping[str, str]
    body: bytes


class FetchError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Fetcher:
    """Plain GETs with a size cap, no cookies, no proxy from the environment, no credentials.

    Redirects are followed only for the manifest (GitHub sends release assets elsewhere), and only
    to https. The site's files must answer directly.
    """

    def __init__(self, *, transport: httpx2.BaseTransport | None = None) -> None:
        self._client = httpx2.Client(
            timeout=httpx2.Timeout(20.0, connect=5.0),
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            headers={"User-Agent": f"syrion-runtime/{__version__}"},
        )

    def close(self) -> None:
        self._client.close()

    def get(self, url: str, *, limit: int, redirects: bool = False) -> Fetched:
        for _ in range(MAX_REDIRECTS + 1):
            if urlsplit(url).scheme != "https":
                raise FetchError("not_https")
            try:
                with self._client.stream("GET", url) as response:
                    location = response.headers.get("location")
                    if redirects and response.status_code in (301, 302, 303, 307, 308) and location:
                        url = urljoin(url, location)
                        continue
                    body = bytearray()
                    for chunk in response.iter_bytes():
                        body += chunk
                        if len(body) > limit:
                            raise FetchError("too_large")
                    return Fetched(response.status_code, dict(response.headers), bytes(body))
            except httpx2.TimeoutException:
                raise FetchError("timeout") from None
            except httpx2.TransportError:
                raise FetchError("unreachable") from None
        raise FetchError("too_many_redirects")


Record = Callable[[str, dict[str, Any]], None]  # (audit event type, data)


class IntegrityMonitor:
    def __init__(
        self,
        *,
        site: str,
        fetcher: Fetcher,
        clock: Callable[[], datetime],
        record: Record,
        manifest_url: str = MANIFEST_URL,
    ) -> None:
        self._site = site.rstrip("/")
        self._fetcher = fetcher
        self._clock = clock
        self._record = record
        self._manifest_url = manifest_url
        self._lock = threading.Lock()
        self._status = SiteStatus(SiteState.UNCHECKED)

    def _now(self) -> int:
        return int(self._clock().timestamp())

    def status(self) -> SiteStatus:
        with self._lock:
            return self._status

    def verified(self) -> bool:
        """True only after a passed check that is still fresh."""
        status = self.status()
        return (
            status.state is SiteState.OK
            and status.checked_at is not None
            and 0 <= self._now() - status.checked_at <= FRESH_FOR
        )

    # -- checking --------------------------------------------------------------------------------

    def check(self) -> SiteStatus:
        """One full check. Never raises for anything the network or the site does."""
        now = self._now()
        try:
            release = self._manifest()
        except (FetchError, ReleaseError) as error:
            code = error.code if isinstance(error, FetchError) else "bad_manifest"
            return self._set(SiteStatus(SiteState.UNAVAILABLE, now, None, f"manifest: {code}"))
        if release.origin != self._site:
            detail = "the release is for another site"
            return self._set(SiteStatus(SiteState.MISMATCH, now, release.commit, detail))
        try:
            differ = self._compare(release)
        except FetchError as error:
            return self._set(
                SiteStatus(SiteState.UNAVAILABLE, now, release.commit, f"site: {error.code}")
            )
        if differ:
            detail = f"{len(differ)} file{'s' if len(differ) != 1 else ''} differ"
            return self._set(
                SiteStatus(SiteState.MISMATCH, now, release.commit, detail, tuple(differ[:20]))
            )
        return self._set(SiteStatus(SiteState.OK, now, release.commit))

    def _manifest(self) -> Release:
        fetched = self._fetcher.get(self._manifest_url, limit=MAX_MANIFEST, redirects=True)
        if fetched.status != 200:
            raise FetchError(f"http_{fetched.status}")
        try:
            data = json.loads(fetched.body)
        except ValueError:
            raise ReleaseError("not JSON") from None
        return Release.from_manifest(data)

    def _compare(self, release: Release) -> list[str]:
        """The paths that differ: a wrong hash, a non-200 answer, or a page without the CSP."""
        differ: list[str] = []
        total = 0
        for path, digest in sorted(release.files.items()):
            fetched = self._fetcher.get(f"{self._site}/{path}", limit=MAX_FILE)
            total += len(fetched.body)
            if total > MAX_TOTAL:
                raise FetchError("too_large")
            ok = fetched.status == 200 and hashlib.sha256(fetched.body).hexdigest() == digest
            if ok and path.endswith(".html"):
                headers = {k.lower(): v for k, v in fetched.headers.items()}
                ok = headers.get("content-security-policy") == release.csp
            if not ok:
                differ.append(path)
        return differ

    def _set(self, status: SiteStatus) -> SiteStatus:
        with self._lock:
            before, self._status = self._status, status
        if (before.state, before.commit) != (status.state, status.commit):
            data: dict[str, Any] = {"state": status.state.value}
            if status.commit:
                data["commit"] = status.commit
            if status.detail:
                data["detail"] = status.detail
            if status.files:
                data["files"] = list(status.files)
            try:
                self._record("relay.site_checked", data)
            except Exception as error:  # noqa: BLE001 - a failed audit write must not stop checks
                logger.error("relay: could not record the site check: %s", type(error).__name__)
        if status.state is SiteState.OK:
            logger.info("relay: the site matches release %s", (status.commit or "")[:12])
        else:
            logger.warning("relay: site %s (%s)", status.state.value, status.detail)
        return status

    # -- the loop --------------------------------------------------------------------------------

    async def run(self, enabled: Callable[[], bool]) -> None:
        while True:
            wait = CHECK_EVERY
            if enabled():
                status = await asyncio.to_thread(self.check)
                if status.state is not SiteState.OK:
                    wait = RETRY_EVERY
            await asyncio.sleep(wait)
