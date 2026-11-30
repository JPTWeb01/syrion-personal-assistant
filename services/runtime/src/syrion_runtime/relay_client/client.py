"""The runtime's side of the relay (ADR-0024, ADR-0025): it polls outward and never listens.

Each poll:
1. pushes the relay's passkeys and devices when they changed (on start, after a pairing or a
   revocation), so a revoked device loses access at the next poll;
2. answers pairings and deletes any that are not the one pending here;
3. reads the inbox, opens each envelope with its device's keys, stores the sequence number and
   only then acts on it. Anything forged, replayed, stale or from an unknown device is dropped,
   counted and acknowledged so it can't be retried;
4. seals and posts the answers and chat frames, and puts a status snapshot for each device.

Every 2 seconds while a remote session, a chat or a pairing is active, otherwise every 30. Nothing
is logged except counts and error codes.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from syrion_runtime.auth.service import PasskeyAuth
from syrion_runtime.relay_client import crypto
from syrion_runtime.relay_client.crypto import CryptoError
from syrion_runtime.relay_client.devices import DeviceError, DeviceStore
from syrion_runtime.relay_client.dispatch import Dispatcher
from syrion_runtime.relay_client.http import RelayError, RelayHttp
from syrion_runtime.relay_client.pairing import DeletePairing, PairingService, PutReply

logger = logging.getLogger(__name__)

ACTIVE_INTERVAL = 2.0
IDLE_INTERVAL = 30.0
FLUSH_INTERVAL = 1.0  # chat deltas are batched this often
STATUS_EVERY = 30  # seconds between status snapshots
MAX_PAGES = 4  # inbox pages read per poll
MAX_FRAMES_BYTES = 24 * 1024  # chat frames per envelope, inside crypto.MAX_PLAINTEXT


class RelayClient:
    def __init__(
        self,
        *,
        http: RelayHttp,
        devices: DeviceStore,
        remote: PasskeyAuth,
        dispatcher: Dispatcher,
        pairing: PairingService | None,
        clock: Callable[[], datetime],
        enabled: Callable[[], bool],
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._http = http
        self._devices = devices
        self._remote = remote
        self._dispatcher = dispatcher
        self._pairing = pairing
        self._clock = clock
        self._enabled = enabled
        self._sleep = sleep
        self._pushed: str | None = None
        self._outgoing: dict[str, list[dict[str, Any]]] = {}
        self._status_due: set[str] = set()
        self._status_at = 0
        self._wake = asyncio.Event()
        # One post at a time, so a device receives its sequence numbers in order.
        self._posting = asyncio.Lock()
        self.refused: Counter[str] = Counter()

    def _now(self) -> int:
        return int(self._clock().timestamp())

    # -- hooks -----------------------------------------------------------------------------------

    def changed(self) -> None:
        """A pairing, revocation or passkey change: push the registry at the next poll, soon. A new
        device gets its first status then too."""
        self._pushed = None
        self._status_at = 0
        self._wake.set()

    def status_changed(self, device: str | None = None) -> None:
        if device is None:
            self._status_at = 0
        else:
            self._status_due.add(device)
        self._wake.set()

    # -- the loop --------------------------------------------------------------------------------

    async def run(self) -> None:
        flusher = asyncio.create_task(self._flush_loop())
        try:
            while True:
                interval = await self.poll()
                await self._wait(interval)
        finally:
            flusher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await flusher
            await self._dispatcher.close()

    async def _wait(self, seconds: float) -> None:
        if self._sleep is not None:
            await self._sleep(seconds)
            return
        self._wake.clear()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._wake.wait(), timeout=seconds)

    async def _flush_loop(self) -> None:
        while True:
            await asyncio.sleep(FLUSH_INTERVAL)
            if self._dispatcher.chat_active() or self._outgoing:
                try:
                    await self.flush()
                except RelayError as error:
                    logger.warning("relay: posting failed: %s", error.code)
                except Exception as error:  # noqa: BLE001 - the flusher must keep running
                    logger.error("relay: posting failed: %s", type(error).__name__)

    async def poll(self) -> float:
        """One poll; returns how long to wait before the next."""
        if not self._enabled():
            return IDLE_INTERVAL
        remote_active = False
        try:
            await asyncio.to_thread(self._sync_registry)
            await asyncio.to_thread(self._sync_pairings)
            remote_active = await self._read_inbox()
            await self.flush()
            await asyncio.to_thread(self._put_statuses)
        except RelayError as error:
            logger.warning("relay: %s", error)
            return IDLE_INTERVAL
        except Exception as error:  # noqa: BLE001 - the loop must outlive any one bad poll
            logger.error("relay: poll failed: %s", type(error).__name__)
            return IDLE_INTERVAL
        pairing = self._pairing is not None and self._pairing.status().state is not None
        busy = remote_active or pairing or self._dispatcher.chat_active()
        return ACTIVE_INTERVAL if busy else IDLE_INTERVAL

    # -- registry and pairings -------------------------------------------------------------------

    def _sync_registry(self) -> None:
        credentials = self._remote.relay_credentials()
        devices = self._devices.active_ids()
        digest = hashlib.sha256(
            json.dumps([credentials, devices], sort_keys=True).encode()
        ).hexdigest()
        if digest == self._pushed:
            return
        self._http.put_credentials(credentials)
        self._http.put_devices(devices)
        self._pushed = digest
        logger.info("relay: pushed %d passkeys and %d devices", len(credentials), len(devices))

    def _sync_pairings(self) -> None:
        pairings = self._http.read_pairings()
        if not pairings:
            return
        if self._pairing is None:
            actions: list[PutReply | DeletePairing] = [
                DeletePairing(p["id"]) for p in pairings if isinstance(p.get("id"), str)
            ]
        else:
            actions = self._pairing.sync(pairings)
        for action in actions:
            if isinstance(action, PutReply):
                self._http.answer_pairing(action.pair_id, action.reply)
                if self._pairing is not None:
                    self._pairing.delivered(action)
            else:
                with contextlib.suppress(RelayError):
                    self._http.delete_pairing(action.pair_id)

    # -- inbox -----------------------------------------------------------------------------------

    async def _read_inbox(self) -> bool:
        remote_active = False
        for _ in range(MAX_PAGES):
            items, more, remote_active = await asyncio.to_thread(self._http.read_inbox)
            ids: list[int] = []
            for item in items:
                if isinstance(item, dict) and type(item.get("id")) is int:
                    ids.append(item["id"])
                    await self._take(item.get("envelope"))
            await asyncio.to_thread(self._http.ack_inbox, ids)
            if not more:
                break
        return remote_active

    async def _take(self, envelope: object) -> None:
        try:
            device = crypto.envelope_device(envelope)
            keys = await asyncio.to_thread(self._devices.keys, device)
            if keys is None:
                raise CryptoError("unknown_device")
            after = await asyncio.to_thread(self._devices.in_seq, device)
            opened = crypto.open_envelope(
                keys, envelope, kind="in", after_seq=after, now=self._now()
            )
            if not await asyncio.to_thread(self._devices.accept_in, device, opened.seq):
                raise CryptoError("replayed")
        except CryptoError as error:
            self.refused[error.code] += 1
            logger.warning("relay: refused an envelope: %s", error.code)
            return
        answer = await self._dispatcher.handle(device, opened.message)
        if answer is not None:
            self._outgoing.setdefault(device, []).append(answer)

    # -- outbox ----------------------------------------------------------------------------------

    def _messages(self) -> dict[str, list[dict[str, Any]]]:
        messages, self._outgoing = self._outgoing, {}
        for device, frames in self._dispatcher.take_chat_frames().items():
            batch: list[dict[str, Any]] = []
            size = 0
            for frame in frames:
                length = len(json.dumps(frame, ensure_ascii=False).encode())
                if batch and size + length > MAX_FRAMES_BYTES:
                    messages.setdefault(device, []).append({"type": "chat", "frames": batch})
                    batch, size = [], 0
                batch.append(frame)
                size += length
            if batch:
                messages.setdefault(device, []).append({"type": "chat", "frames": batch})
        return messages

    async def flush(self) -> None:
        async with self._posting:
            messages = self._messages()
            if messages:
                await asyncio.to_thread(self._post, messages)

    def _post(self, messages: dict[str, list[dict[str, Any]]]) -> None:
        envelopes: list[dict[str, Any]] = []
        now = self._now()
        for device, items in messages.items():
            keys = self._devices.keys(device)
            if keys is None:
                continue  # revoked meanwhile
            try:
                first = self._devices.reserve_out(device, len(items))
            except DeviceError:
                continue
            for offset, message in enumerate(items):
                try:
                    envelopes.append(
                        crypto.seal(
                            keys,
                            kind="out",
                            device=device,
                            seq=first + offset,
                            ts=now,
                            message=message,
                        )
                    )
                except CryptoError:
                    logger.warning("relay: an answer was too large to send")
        self._http.post_outbox(envelopes)

    # -- status ----------------------------------------------------------------------------------

    def _put_statuses(self) -> None:
        now = self._now()
        if now - self._status_at >= STATUS_EVERY:
            due = set(self._devices.active_ids())
            self._status_at = now
        else:
            due = self._status_due & set(self._devices.active_ids())
        self._status_due.clear()
        if not due:
            return
        snapshot = self._dispatcher.snapshot()
        snapshot["at"] = now
        for device in sorted(due):
            keys = self._devices.keys(device)
            if keys is None:
                continue
            seq = self._devices.reserve_out(device, 1, status=True)
            self._http.put_status(
                crypto.seal(keys, kind="status", device=device, seq=seq, ts=now, message=snapshot)
            )
