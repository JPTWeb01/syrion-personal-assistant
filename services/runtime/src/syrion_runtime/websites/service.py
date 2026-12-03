"""The owner's sites, their checks and the timer that runs them (ADR-0039).

Adding a site widens what Syrion may contact, so it needs a fresh passkey assertion on the PC over
a challenge naming the address and a one-time number (each challenge works once, for 5 minutes).
Ticking, unticking, changing how often and removing only narrow or reshape it, so they need just
the dashboard session. At most 20 sites.

While Syrion runs, a timer looks once a minute for ticked sites whose time has come and checks
them one at a time. "Check now" checks one site at once, at most once a minute. The emergency stop
pauses the timer and refuses Check now and adding. The last 24 checks of each site are kept.

Each change and each change of a site's state (up, padlock soon, padlock expiring, down) is
audited; an unchanged check is not.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, Engine, Row, delete, func, insert, select, update

from syrion_runtime.audit.chain import append_event
from syrion_runtime.canonical import canonical_bytes, sha256_hex
from syrion_runtime.gateway.errors import ApprovalError
from syrion_runtime.sources import AssertionVerifier
from syrion_runtime.storage.models import WEBSITE_EVERY, Website, WebsiteCheck
from syrion_runtime.websites.probe import Probe, ProbeError, ProbeResult, host_of, normalize

logger = logging.getLogger(__name__)

MAX_SITES = 20
KEEP = 24  # checks kept per site
DEFAULT_EVERY = 3600
CHECK_NOW_EVERY = 60  # seconds between two checks of one site asked for by the owner
TICK = 60  # how often the timer looks for sites that are due
ADD_LASTS = 300  # how long an add challenge works
SOON_DAYS = 14  # padlock soon (amber) at this many days or fewer
EXPIRING_DAYS = 7  # padlock expiring (red) at this many days or fewer
ADD_TYPE = "syrion.websites.add"


class WebsiteError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class CheckView:
    checked_at: int
    state: str
    status: int | None
    ms: int | None
    cert_days: int | None
    detail: str | None


@dataclass(frozen=True, slots=True)
class SiteView:
    id: str
    url: str
    enabled: bool
    every: int
    added_at: int
    history: tuple[CheckView, ...]  # oldest first, the last one is the latest

    @property
    def last(self) -> CheckView | None:
        return self.history[-1] if self.history else None


def judge(result: ProbeResult, now: int) -> CheckView:
    days = (result.not_after - now) // 86400
    if result.status >= 400:
        state, detail = "down", f"http_{result.status}"
    elif days <= EXPIRING_DAYS:
        state, detail = "expiring", None
    elif days <= SOON_DAYS:
        state, detail = "soon", None
    else:
        state, detail = "up", None
    return CheckView(now, state, result.status, result.ms, days, detail)


def add_challenge(url: str, nonce: str) -> str:
    return sha256_hex(canonical_bytes({"type": ADD_TYPE, "version": 1, "url": url, "nonce": nonce}))


def _now() -> int:
    return int(time.time())


class WebsiteService:
    def __init__(
        self,
        engine: Engine,
        probe: Probe | None = None,
        *,
        stopped: Callable[[], bool],
        clock: Callable[[], int] = _now,
    ) -> None:
        self._engine = engine
        self._probe = probe or Probe()
        self._stopped = stopped
        self._clock = clock
        self._lock = threading.Lock()
        self._pending: dict[str, tuple[str, int]] = {}  # url -> (nonce, until)

    # -- reading ---------------------------------------------------------------------------------

    def _history(self, connection: Connection, site_id: str) -> tuple[CheckView, ...]:
        rows = connection.execute(
            select(WebsiteCheck)
            .where(WebsiteCheck.site_id == site_id)
            .order_by(WebsiteCheck.checked_at.desc(), WebsiteCheck.id.desc())
            .limit(KEEP)
        ).all()
        views = [
            CheckView(r.checked_at, r.state, r.status, r.ms, r.cert_days, r.detail) for r in rows
        ]
        return tuple(reversed(views))

    def _view(self, connection: Connection, site: Row[Any]) -> SiteView:
        return SiteView(
            site.id,
            site.url,
            bool(site.enabled),
            site.every,
            site.added_at,
            self._history(connection, site.id),
        )

    def sites(self) -> list[SiteView]:
        with self._engine.connect() as connection:
            rows = connection.execute(select(Website).order_by(Website.url)).all()
            return [self._view(connection, site) for site in rows]

    def _site(self, connection: Connection, site_id: str) -> Row[Any]:
        site = connection.execute(select(Website).where(Website.id == site_id)).one_or_none()
        if site is None:
            raise WebsiteError("unknown_site", "no such site")
        return site

    def site(self, site_id: str) -> SiteView:
        with self._engine.connect() as connection:
            return self._view(connection, self._site(connection, site_id))

    # -- changing --------------------------------------------------------------------------------

    def _audit(self, connection: Connection, event: str, actor: str, data: dict[str, Any]) -> None:
        append_event(connection, ts=self._clock(), type=event, actor=actor, data=data)

    def _not_stopped(self) -> None:
        if self._stopped():
            raise WebsiteError("stopped", "clear the emergency stop at the PC first")

    def _can_add(self, connection: Connection, url: str) -> None:
        if connection.execute(select(Website.id).where(Website.url == url)).first() is not None:
            raise WebsiteError("already_added", "this site is already on the list")
        count = connection.execute(select(func.count()).select_from(Website)).scalar_one()
        if count >= MAX_SITES:
            raise WebsiteError("too_many", f"at most {MAX_SITES} sites")

    def add_options(self, text: str) -> tuple[str, str]:
        """The address as it will be stored and the challenge the owner's passkey signs."""
        self._not_stopped()
        url = self._normalize(text)
        with self._engine.connect() as connection:
            self._can_add(connection, url)
        nonce = secrets.token_hex(16)
        with self._lock:
            now = self._clock()
            self._pending = {k: v for k, v in self._pending.items() if v[1] > now}
            self._pending[url] = (nonce, now + ADD_LASTS)
        return url, add_challenge(url, nonce)

    def add(self, text: str, credential: object, verifier: AssertionVerifier) -> SiteView:
        self._not_stopped()
        url = self._normalize(text)
        with self._lock:
            pending = self._pending.pop(url, None)
        if pending is None or pending[1] <= self._clock():
            raise WebsiteError("no_challenge", "ask for a new passkey prompt")
        site_id = secrets.token_hex(16)
        with self._engine.begin() as connection:
            self._can_add(connection, url)
            try:
                actor = verifier.verify_approval(
                    connection, add_challenge(url, pending[0]), credential
                )
            except ApprovalError as error:
                raise WebsiteError("verification_failed", error.detail) from None
            connection.execute(
                insert(Website).values(
                    id=site_id, url=url, enabled=1, every=DEFAULT_EVERY, added_at=self._clock()
                )
            )
            self._audit(connection, "websites.added", actor, {"url": url})
        return self.site(site_id)

    def change(
        self,
        site_id: str,
        *,
        enabled: bool | None = None,
        every: int | None = None,
        actor: str = "owner",
    ) -> SiteView:
        if every is not None and every not in WEBSITE_EVERY:
            raise WebsiteError("bad_every", f"every is one of {list(WEBSITE_EVERY)} seconds")
        with self._engine.begin() as connection:
            site = self._site(connection, site_id)
            values: dict[str, int] = {}
            if enabled is not None and bool(site.enabled) != enabled:
                values["enabled"] = int(enabled)
            if every is not None and site.every != every:
                values["every"] = every
            if values:
                connection.execute(update(Website).where(Website.id == site_id).values(**values))
                data: dict[str, Any] = {"url": site.url}
                if "enabled" in values:
                    data["enabled"] = bool(values["enabled"])
                if "every" in values:
                    data["every"] = values["every"]
                self._audit(connection, "websites.changed", actor, data)
        return self.site(site_id)

    def remove(self, site_id: str, *, actor: str = "owner") -> None:
        with self._engine.begin() as connection:
            site = self._site(connection, site_id)
            connection.execute(delete(WebsiteCheck).where(WebsiteCheck.site_id == site_id))
            connection.execute(delete(Website).where(Website.id == site_id))
            self._audit(connection, "websites.removed", actor, {"url": site.url})

    @staticmethod
    def _normalize(text: str) -> str:
        try:
            return normalize(text)
        except ProbeError as error:
            raise WebsiteError(error.code, "not an address Syrion may check") from None

    # -- checking --------------------------------------------------------------------------------

    def _look(self, url: str) -> CheckView:
        now = self._clock()
        try:
            return judge(self._probe.fetch(url), now)
        except ProbeError as error:
            return CheckView(now, "down", None, None, None, error.code)
        except Exception as error:  # noqa: BLE001 - one odd site never stops the timer
            logger.warning("websites: a check failed (%s)", type(error).__name__)
            return CheckView(now, "down", None, None, None, "error")

    def check(self, site_id: str) -> SiteView:
        """One check now, recorded. Never raises for anything the network or the site does."""
        with self._engine.connect() as connection:
            url = self._site(connection, site_id).url
        view = self._look(url)
        with self._engine.begin() as connection:
            if connection.execute(select(Website.id).where(Website.id == site_id)).first() is None:
                raise WebsiteError("unknown_site", "the site was removed during the check")
            before = connection.execute(
                select(WebsiteCheck.state)
                .where(WebsiteCheck.site_id == site_id)
                .order_by(WebsiteCheck.checked_at.desc(), WebsiteCheck.id.desc())
                .limit(1)
            ).scalar_one_or_none()
            connection.execute(
                insert(WebsiteCheck).values(
                    site_id=site_id,
                    checked_at=view.checked_at,
                    state=view.state,
                    status=view.status,
                    ms=view.ms,
                    cert_days=view.cert_days,
                    detail=view.detail,
                )
            )
            keep = (
                select(WebsiteCheck.id)
                .where(WebsiteCheck.site_id == site_id)
                .order_by(WebsiteCheck.checked_at.desc(), WebsiteCheck.id.desc())
                .limit(KEEP)
            )
            connection.execute(
                delete(WebsiteCheck).where(
                    WebsiteCheck.site_id == site_id, WebsiteCheck.id.not_in(keep)
                )
            )
            if before != view.state:
                data: dict[str, Any] = {"url": url, "state": view.state}
                if view.detail:
                    data["detail"] = view.detail
                if view.cert_days is not None:
                    data["cert_days"] = view.cert_days
                self._audit(connection, "websites.state_changed", "runtime", data)
        return self.site(site_id)

    def check_now(self, site_id: str) -> SiteView:
        """The owner's Check now: refused during a stop and within a minute of the last check."""
        self._not_stopped()
        last = self.site(site_id).last
        if last is not None and 0 <= self._clock() - last.checked_at < CHECK_NOW_EVERY:
            raise WebsiteError("too_soon", "checked less than a minute ago")
        return self.check(site_id)

    def due(self) -> list[str]:
        now = self._clock()
        return [
            site.id
            for site in self.sites()
            if site.enabled and (site.last is None or now - site.last.checked_at >= site.every)
        ]

    def run_due(self) -> int:
        """Check every ticked site whose time has come, one at a time. Returns how many."""
        if self._stopped():
            return 0
        done = 0
        for site_id in self.due():
            if self._stopped():
                break
            try:
                self.check(site_id)
                done += 1
            except WebsiteError:
                continue  # removed meanwhile
        return done

    async def run(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self.run_due)
            except Exception as error:  # noqa: BLE001 - the timer keeps going
                logger.error("websites: the timer failed (%s)", type(error).__name__)
            await asyncio.sleep(TICK)

    # -- the brief -------------------------------------------------------------------------------

    def summary(self) -> dict[str, Any]:
        """The brief's Websites section: the ticked sites, and the ones that need a look."""
        ticked = [site for site in self.sites() if site.enabled]
        items: list[dict[str, Any]] = []
        up = unchecked = 0
        for site in ticked:
            last = site.last
            if last is None:
                unchecked += 1
                continue
            if last.state != "down":
                up += 1  # loads, whatever its padlock says
            if last.state == "up":
                continue
            items.append(
                {
                    "host": host_of(site.url),
                    "state": last.state,
                    "cert_days": last.cert_days,
                    "detail": last.detail,
                    "checked_at": last.checked_at,
                }
            )
        order = {"down": 0, "expiring": 1, "soon": 2}
        items.sort(key=lambda item: (order.get(item["state"], 3), item["host"]))
        return {
            "state": "ok",
            "total": len(ticked),
            "up": up,
            "unchecked": unchecked,
            "items": items,
        }
