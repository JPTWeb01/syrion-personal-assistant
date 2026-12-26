"""The morning brief, built once a day (ADR-0036).

The first time the dashboard asks on a given local day, on the PC or a paired phone, the brief is
built and kept in memory until midnight; Refresh builds it again. A switch turned on or off since
then also builds it again, so a section switched off disappears at once. There is no timer: nothing
runs until the owner opens the dashboard.

While an emergency stop is active a new brief isn't built (``stopped``). A phone gets the brief
only while the ``phone`` switch is on (``phone_off``). Each build is audited as ``brief.built``
with the state of each section, never its content.

The Websites section (ADR-0039) is the exception to once a day: it is read again on every open,
from Syrion's own record of the last checks, so a site that went down since the morning shows.
So is "Projects this week" (ADR-0040), from the notes agent's memory, so a review run since the
morning shows at once, "Applications" (ADR-0041), so a status changed since shows, "Study
this week" (ADR-0042), so a plan made since the morning shows, and "Repos needing attention"
(ADR-0046), so a check run on the Developer page since the morning shows, and "Mail" (ADR-0064),
so mail checked since the morning shows. A phone gets Mail's counts only, never a subject.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import Engine

from syrion_runtime.audit.chain import append_event
from syrion_runtime.brief.graph import build_graph, run_graph
from syrion_runtime.brief.permission import SECTIONS, BriefPermission
from syrion_runtime.brief.sections import BriefReaders

AGENT_ID = "brief"
logger = logging.getLogger(__name__)


class BriefRefused(Exception):  # noqa: N818 - a refusal, like the other agents'
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _local_now() -> datetime:
    return datetime.now().astimezone()


@dataclass(frozen=True, slots=True)
class _Cached:
    day: str
    allowed: tuple[tuple[str, bool], ...]
    brief: dict[str, Any]


def _for(brief: dict[str, Any], *, remote: bool) -> dict[str, Any]:
    """The brief as a phone may see it: Mail's counts without the subjects (ADR-0064)."""
    mail = brief.get("mail")
    if not remote or not isinstance(mail, dict) or "items" not in mail:
        return brief
    return {**brief, "mail": {k: v for k, v in mail.items() if k != "items"}}


class BriefService:
    def __init__(
        self,
        engine: Engine,
        permission: BriefPermission,
        readers: BriefReaders,
        *,
        stopped: Callable[[], bool],
        clock: Callable[[], datetime] = _local_now,
    ) -> None:
        self._engine = engine
        self.permission = permission
        self._graph = build_graph(readers)
        self._websites = readers.websites
        self._review = readers.review
        self._applications = readers.applications
        self._study = readers.study
        self._repos = readers.repos
        self._mail = readers.mail
        self._stopped = stopped
        self._clock = clock
        self._lock = threading.Lock()
        self._cached: _Cached | None = None

    def last_built(self) -> int | None:
        cached = self._cached
        return int(cached.brief["built_at"]) if cached is not None else None

    def clear(self) -> None:
        with self._lock:
            self._cached = None

    def get(self, *, refresh: bool = False, remote: bool = False) -> dict[str, Any]:
        """Today's brief: the one kept since the first open today, or a new one."""
        self.permission.expire()
        allowed = self.permission.allowed_sections()
        if remote and not allowed["phone"]:
            raise BriefRefused("phone_off")
        now = self._clock()
        day = now.date().isoformat()
        key = tuple(sorted((k, v) for k, v in allowed.items() if k in SECTIONS))
        with self._lock:
            cached = self._cached
            if not refresh and cached is not None and cached.day == day and cached.allowed == key:
                return _for(self._live(cached.brief, allowed, now.date()), remote=remote)
            if self._stopped():
                raise BriefRefused("stopped")
            sections = run_graph(self._graph, allowed, now.date())
            brief = {"day": day, "built_at": int(now.timestamp()), **sections}
            with self._engine.begin() as connection:
                append_event(
                    connection,
                    ts=int(now.timestamp()),
                    type="brief.built",
                    actor=AGENT_ID,
                    data={
                        "by": "phone" if remote else "pc",
                        "refresh": refresh,
                        **{name: str(sections[name]["state"]) for name in SECTIONS},
                    },
                )
            self._cached = _Cached(day, key, brief)
            return _for(brief, remote=remote)

    def _live(self, brief: dict[str, Any], allowed: dict[str, bool], today: date) -> dict[str, Any]:
        """The kept brief with its live sections read again (see the module's docstring)."""
        live: dict[str, Any] = {}
        for name, read in (
            ("websites", self._websites),
            ("review", lambda: self._review(today)),
            ("applications", lambda: self._applications(today)),
            ("study", lambda: self._study(today)),
            ("repos", lambda: self._repos(today)),
            ("mail", self._mail),
        ):
            if not allowed.get(name):
                continue
            try:
                live[name] = read()
            except Exception as error:  # noqa: BLE001 - like a failing graph node
                logger.warning("brief: the %s section failed (%s)", name, type(error).__name__)
                live[name] = {"state": "error"}
        return {**brief, **live} if live else brief
