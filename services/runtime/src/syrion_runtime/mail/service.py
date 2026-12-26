"""Checking the decoy Gmail account (ADR-0064).

While Syrion runs and the Mail source is on, a timer checks every 15 minutes; the Mail page's
Check now checks at once, at most once a minute. The emergency stop pauses both. A check:

1. reads the stored sign-in (``syrion mail connect`` made it) and asks Gmail which account it is;
   a different account than the one connected is refused, so a mixed-up sign-in never reads the
   owner's own mail;
2. lists what arrived since the last check (Gmail's history), or, the first time and when Gmail no
   longer has that history, the last 14 days; at most 200 messages a check;
3. reads each new message in full (never an attachment), turns it into plain text, runs the rule
   checks, and stores it;
4. lets the local model sort and summarise up to 10 waiting messages, when one fits now;
5. deletes mail older than the owner's number of days.

Only counts are audited (``mail.checked``), never a sender, a subject or any text. Syrion only
reads: it can't send, delete, label or mark anything (the sign-in is read-only).
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections.abc import Callable
from typing import Any, cast

from sqlalchemy import Engine

from syrion_runtime.audit.chain import append_event
from syrion_runtime.credentials import KeyStoreError, SecretStore
from syrion_runtime.llm.errors import LLMError
from syrion_runtime.mail import google as g
from syrion_runtime.mail.checks import Check, Verdict, check, raised
from syrion_runtime.mail.parse import parse
from syrion_runtime.mail.store import (
    ADDRESS_KEY,
    HISTORY_KEY,
    LAST_CHECK_KEY,
    MailStore,
    set_meta,
)
from syrion_runtime.mail.summarise import LocalModels, SummaryError, pick, summarise

logger = logging.getLogger(__name__)

EVERY = 900  # seconds between timer checks
CHECK_NOW_EVERY = 60
FIRST_DAYS = 14  # how far back the first check reads
SUMMARIES_PER_CHECK = 10
TICK = 60


class MailServiceError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


MESSAGES: dict[str, str] = {
    "not_connected": "Mail isn't connected: run `syrion mail connect` at the PC",
    "source_off": "the Mail source is off",
    "stopped": "the emergency stop is on",
    "signed_out": "Google ended the sign-in: run `syrion mail connect` again at the PC",
    "bad_sign_in": "the stored sign-in is damaged: run `syrion mail connect` again at the PC",
    "address_changed": "the sign-in is for a different account than the one connected",
    "forbidden": "Gmail refused: is the Gmail API turned on in the Google Cloud project?",
    "rate_limited": "Gmail asked Syrion to slow down; the next check tries again",
    "google_offline": "Gmail couldn't be reached",
    "google_timeout": "Gmail didn't answer in time",
    "google_error": "Gmail's answer couldn't be read",
    "bad_client": "Google doesn't know the OAuth client any more: run `syrion mail connect`",
    "too_much_access": "Google granted more than read-only access, so Syrion refused it",
    "no_read_access": "Google didn't grant read-only access to Gmail",
    "keys_unavailable": "Windows Credential Manager couldn't be read",
}


def _now() -> int:
    return int(time.time())


class MailService:
    def __init__(
        self,
        engine: Engine,
        secrets: SecretStore,
        *,
        stopped: Callable[[], bool],
        source_on: Callable[[], bool],
        models: LocalModels | None = None,
        on_new: Callable[[], None] | None = None,
        google_transport: Any = None,
        gmail_transport: Any = None,
        clock: Callable[[], int] = _now,
    ) -> None:
        self._engine = engine
        self._secrets = secrets
        self._stopped = stopped
        self._source_on = source_on
        self._models = models
        self._on_new = on_new
        self._google_transport = google_transport
        self._gmail_transport = gmail_transport
        self._clock = clock
        self.store = MailStore(engine)
        self._lock = threading.Lock()
        self._gmail: tuple[str, g.Gmail] | None = None  # (refresh token, client) reused

    # -- state -----------------------------------------------------------------------------------

    def connected(self) -> bool:
        try:
            return g.load_sign_in(self._secrets) is not None
        except (g.MailError, KeyStoreError):
            return False

    def status(self) -> dict[str, Any]:
        last = self.store.last_check()
        return {
            "connected": self.connected(),
            "address": self.store.meta(ADDRESS_KEY),
            "source_on": self._source_on(),
            "keep_days": self.store.keep_days(),
            "every": EVERY,
            "last_check": last,
            "counts": self.store.counts(),
        }

    # -- checking --------------------------------------------------------------------------------

    def _client(self) -> g.Gmail:
        try:
            sign_in = g.load_sign_in(self._secrets)
        except KeyStoreError:
            raise MailServiceError("keys_unavailable") from None
        except g.MailError as error:
            raise MailServiceError(error.code) from None
        if sign_in is None:
            raise MailServiceError("not_connected")
        if self._gmail is None or self._gmail[0] != sign_in.refresh_token:
            gmail = g.Gmail(
                sign_in,
                g.Google(transport=self._google_transport),
                transport=self._gmail_transport,
            )
            self._gmail = (sign_in.refresh_token, gmail)
        return self._gmail[1]

    def _record(self, result: dict[str, Any], actor: str) -> None:
        before = self.store.last_check() or {}
        with self._engine.begin() as connection:
            set_meta(connection, LAST_CHECK_KEY, json.dumps(result))
            changed = before.get("code") != result.get("code")
            if result.get("new") or changed:
                data = {k: v for k, v in result.items() if k != "at"}
                append_event(
                    connection, ts=result["at"], type="mail.checked", actor=actor, data=data
                )

    def check_now(self) -> dict[str, Any]:
        """The owner's Check now: at most once a minute."""
        last = self.store.last_check()
        if last is not None and 0 <= self._clock() - int(last.get("at", 0)) < CHECK_NOW_EVERY:
            raise MailServiceError("too_soon", "checked less than a minute ago")
        return self.check(actor="owner")

    def check(self, *, actor: str = "runtime") -> dict[str, Any]:
        """One check. Returns what happened; refusals are recorded and returned, not raised,
        except that a check already running is refused at once."""
        if not self._lock.acquire(blocking=False):
            raise MailServiceError("busy", "a check is already running")
        try:
            result = self._check()
        finally:
            self._lock.release()
        self._record(result, actor)
        if result.get("new") and self._on_new is not None:
            self._on_new()
        return result

    def _check(self) -> dict[str, Any]:
        now = self._clock()
        result: dict[str, Any] = {"at": now, "ok": False, "code": None, "new": 0}
        if self._stopped():
            result["code"] = "stopped"
            return result
        if not self._source_on():
            result["code"] = "source_off"
            return result
        try:
            gmail = self._client()
            profile = gmail.profile()
            connected = self.store.meta(ADDRESS_KEY)
            if connected is None:
                result["code"] = "not_connected"
                return result
            if profile.address != connected:
                result["code"] = "address_changed"
                return result
            history = self.store.meta(HISTORY_KEY)
            if history is None:
                ids, newest = list(reversed(gmail.recent(FIRST_DAYS))), profile.history_id
            else:
                try:
                    ids, newest = gmail.added_since(history)
                except g.HistoryExpiredError:
                    ids, newest = list(reversed(gmail.recent(FIRST_DAYS))), profile.history_id
            known = self.store.known(ids)
            fresh = [i for i in ids if i not in known]
            counts = {"safe": 0, "caution": 0, "suspicious": 0, "skipped": 0}
            for message_id in fresh:
                if self._stopped():
                    result["code"] = "stopped"
                    break
                raw = gmail.message(message_id)
                mail = parse(raw) if raw is not None else None
                if mail is None or mail.id != message_id:
                    counts["skipped"] += 1
                    continue
                verdict = check(mail, first_contact=self.store.first_contact(mail.sender_address))
                if self.store.add(mail, verdict, now):
                    counts[verdict.verdict] += 1
            else:
                self.store.put_meta(HISTORY_KEY, newest)
        except MailServiceError as error:
            result["code"] = error.code
            return result
        except g.MailError as error:
            result["code"] = error.code
            return result
        except KeyStoreError:
            result["code"] = "keys_unavailable"
            return result
        result["new"] = counts["safe"] + counts["caution"] + counts["suspicious"]
        result["suspicious"] = counts["suspicious"]
        result["caution"] = counts["caution"]
        result["skipped"] = counts["skipped"]
        if result["code"] is None:
            result["ok"] = True
            result["summarised"], result["summary_code"] = self.summarise_waiting()
            result["deleted"] = self.store.purge(now - self.store.keep_days() * 86400)
        return result

    def summarise_waiting(self, limit: int = SUMMARIES_PER_CHECK) -> tuple[int, str | None]:
        """Sort and summarise waiting mail with a local model. Returns how many, and why it
        stopped early (None when it didn't)."""
        if self._models is None:
            return 0, "no_model"
        waiting = self.store.pending_summaries(limit)
        if not waiting:
            return 0, None
        try:
            spec = pick(self._models)
        except LLMError as error:
            return 0, error.code
        done = 0
        for message in waiting:
            if self._stopped():
                return done, "stopped"
            try:
                summary = summarise(self._models, spec, message)
            except LLMError as error:
                if error.code in ("insufficient_resources", "stopped", "provider_unavailable"):
                    return done, error.code
                self.store.failed_summary(message.id)
                continue
            except SummaryError:
                self.store.failed_summary(message.id)
                continue
            current = Check(cast(Verdict, message.verdict), tuple(message.reasons))
            self.store.set_summary(
                message.id,
                category=summary.category,
                summary=summary.summary,
                model=summary.model,
                check=raised(current, summary.concern),
            )
            done += 1
        if done and self._on_new is not None:
            self._on_new()
        return done, None

    def due(self) -> bool:
        last = self.store.last_check()
        return last is None or self._clock() - int(last.get("at", 0)) >= EVERY

    async def run(self) -> None:
        """The timer: a check every 15 minutes while connected and the source is on."""
        while True:
            try:
                if (
                    not self._stopped()
                    and self._source_on()
                    and self.store.meta(ADDRESS_KEY) is not None
                    and self.due()
                ):
                    await asyncio.to_thread(self.check)
            except MailServiceError:
                pass  # a Check now is running
            except Exception as error:  # noqa: BLE001 - the timer keeps going
                logger.error("mail: the timer failed (%s)", type(error).__name__)
            await asyncio.sleep(TICK)

    # -- the brief -------------------------------------------------------------------------------

    def brief_section(self) -> dict[str, Any]:
        """Counts for the last 24 hours, and the subjects of mail that needs a reply or a look.
        Suspicious mail is counted, never listed by subject."""
        if self.store.meta(ADDRESS_KEY) is None:
            return {"state": "unavailable", "code": "mail_not_connected"}
        if not self._source_on():
            return {"state": "unavailable", "code": "mail_source_off"}
        since = self._clock() - 86400
        counts = self.store.counts(since)
        items = [
            {
                "id": m.id,
                "sender": m.sender_name or m.sender_address,
                "subject": m.subject,
                "category": m.category,
                "verdict": m.verdict,
            }
            for m in self.store.messages(since=since, limit=50)
            if m.verdict != "suspicious" and m.category in ("reply", "bills")
        ][:8]
        return {
            "state": "ok",
            "total": counts["total"],
            "suspicious": counts["verdicts"]["suspicious"],
            "caution": counts["verdicts"]["caution"],
            "reply": counts["categories"]["reply"],
            "bills": counts["categories"]["bills"],
            "items": items,
            "last_check": (self.store.last_check() or {}).get("at"),
        }
