"""The Receipts agent (ADR-0065): add, read, check, correct, confirm and delete receipts.

A receipt comes from the Receipts page on the PC or on a paired phone. Its picture is cleaned
(``image.clean``) and stored waiting; a background reader then lets the local vision model read
waiting receipts, one at a time, whenever one fits in memory now, and retries every few minutes
while none does. The emergency stop pauses reading. Everything read is checked by rules
(``read.warnings``) and shown to the owner, who corrects it and confirms.

Only ids are audited (``receipts.added``, ``receipts.confirmed``, ``receipts.deleted``), never a
merchant, an amount or the picture.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from sqlalchemy import Engine

from syrion_runtime.audit.chain import append_event
from syrion_runtime.llm.errors import LLMError
from syrion_runtime.receipts import read as r
from syrion_runtime.receipts.image import PictureError, clean
from syrion_runtime.receipts.store import ReceiptStore, Stored

logger = logging.getLogger(__name__)

TICK = 5  # seconds between looks for a new upload
RETRY = 300  # seconds before trying again when no model fitted
READS_PER_RUN = 5
WAITING_MODEL = ("insufficient_resources", "provider_unavailable", "model_missing", "stopped")

MESSAGES: dict[str, str] = {
    "insufficient_resources": "no local vision model fits in memory right now; Syrion tries again "
    "in a few minutes",
    "provider_unavailable": "Ollama isn't answering; Syrion tries again in a few minutes",
    "model_missing": "gemma3:4b isn't installed: run `ollama pull gemma3:4b` at the PC",
    "stopped": "the emergency stop is on",
    "no_model": "reading isn't available in this runtime",
}


class ReceiptsError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


def _now() -> int:
    return int(time.time())


class ReceiptsService:
    def __init__(
        self,
        engine: Engine,
        *,
        stopped: Callable[[], bool],
        models: r.LocalModels | None = None,
        clock: Callable[[], int] = _now,
        today: Callable[[], dt.date] = dt.date.today,
    ) -> None:
        self._engine = engine
        self._stopped = stopped
        self._models = models
        self._clock = clock
        self._today = today
        self.store = ReceiptStore(engine)
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self.last_code: str | None = None  # why the last read stopped early, if it did

    # -- the owner's actions -----------------------------------------------------------------------

    def _audit(self, event: str, actor: str, data: dict[str, Any]) -> None:
        with self._engine.begin() as connection:
            append_event(connection, ts=self._clock(), type=event, actor=actor, data=data)

    def add(self, data: bytes, *, source: str, actor: str) -> tuple[Stored, bool]:
        """A new receipt from an uploaded picture; True when it was already uploaded."""
        try:
            picture = clean(data)
        except PictureError as error:
            raise ReceiptsError(error.code) from None
        stored, duplicate = self.store.add(picture, source, self._clock())
        if not duplicate:
            self._audit("receipts.added", actor, {"id": stored.id, "source": source})
            self._wake.set()
        return stored, duplicate

    def get(self, receipt_id: str) -> Stored:
        stored = self.store.get(receipt_id)
        if stored is None:
            raise ReceiptsError("not_found", "no such receipt")
        return stored

    def save(self, receipt_id: str, fields: r.Fields, *, confirm: bool, actor: str) -> Stored:
        before = self.get(receipt_id)
        fields = replace(fields, note=r.plain(fields.note, r.NOTE_CHARS))
        warnings = r.warnings(fields, self._today())
        stored = self.store.save(receipt_id, fields, warnings, confirm=confirm, now=self._clock())
        if stored is None:
            raise ReceiptsError("not_found", "no such receipt")
        if confirm and before.status != "confirmed":
            self._audit("receipts.confirmed", actor, {"id": receipt_id})
        return stored

    def read_again(self, receipt_id: str) -> Stored:
        self.get(receipt_id)
        stored = self.store.read_again(receipt_id, self._clock())
        if stored is None:
            raise ReceiptsError("not_found", "no such receipt")
        self._wake.set()
        return stored

    def delete(self, receipt_id: str, *, actor: str) -> None:
        if not self.store.delete(receipt_id):
            raise ReceiptsError("not_found", "no such receipt")
        self._audit("receipts.deleted", actor, {"id": receipt_id})

    def status(self) -> dict[str, Any]:
        today = self._today()
        month = f"{today.year:04d}-{today.month:02d}"
        counts = self.store.counts()
        code = self.last_code if counts["waiting"] else None
        return {
            "counts": counts,
            "month": month,
            "month_total": self.store.month(month),
            "reading": {"code": code, "message": MESSAGES.get(code, code)} if code else None,
        }

    # -- reading -----------------------------------------------------------------------------------

    def read_waiting(self, limit: int = READS_PER_RUN) -> tuple[int, str | None]:
        """Let the local vision model read waiting receipts. Returns how many, and why it stopped
        early (None when it didn't)."""
        if not self._lock.acquire(blocking=False):
            return 0, "busy"
        try:
            done, code = self._read_waiting(limit)
        finally:
            self._lock.release()
        self.last_code = code
        return done, code

    def _read_waiting(self, limit: int) -> tuple[int, str | None]:
        if self._models is None:
            return 0, "no_model"
        waiting = self.store.waiting(limit)
        if not waiting:
            return 0, None
        if self._stopped():
            return 0, "stopped"
        try:
            spec = r.pick(self._models)
        except LLMError as error:
            return 0, error.code
        done = 0
        for receipt_id, picture in waiting:
            if self._stopped():
                return done, "stopped"
            try:
                fields = r.read(self._models, spec, picture)
            except LLMError as error:
                if error.code in WAITING_MODEL:
                    return done, error.code
                self.store.failed_read(receipt_id, self._clock())
                continue
            except r.ReadError:
                self.store.failed_read(receipt_id, self._clock())
                continue
            warnings = r.warnings(fields, self._today())
            if self.store.set_read(receipt_id, fields, warnings, spec.name, self._clock()):
                done += 1
        return done, None

    async def run(self) -> None:
        """The reader: at once after an upload, and every few minutes while receipts wait."""
        last_try = 0.0
        while True:
            try:
                now = time.monotonic()
                woken = self._wake.is_set()
                if (woken or now - last_try >= RETRY) and self.store.has_waiting():
                    self._wake.clear()
                    last_try = now
                    await asyncio.to_thread(self.read_waiting)
                elif woken:
                    self._wake.clear()
            except Exception as error:  # noqa: BLE001 - the reader keeps going
                logger.error("receipts: the reader failed (%s)", type(error).__name__)
            await asyncio.sleep(TICK)
