"""What a paired device may ask for, through the relay (ADR-0025). Deny by default.

Each request carries an ``rid`` the answer repeats:

  approvals.list                            pending approval cards
  approvals.options {items}                 WebAuthn options over the bundle hash, for the relay's
                                            RP ID; the phone's passkey signs them
  approvals.approve {items, credential}     the gateway checks it exactly as for the dashboard
  approvals.deny {approval_id, operation_hash, reason?}
  stop.engage {reason?}                     an emergency stop, recorded as from relay:<device>
  stop.resume.options / stop.resume {stop_id, credential}
  status.get                                a fresh status snapshot
  jobs.status                               Job Finder's clone and switch (ADR-0031)
  jobs.read                                 propose reading the matches for this phone
  jobs.cancel                               discard this phone's waiting card
  jobs.state                                how the read is going; runs it once approved
  jobs.page {page}                          one page of the finished read's matches
  jobs.guide {page}                         one page of its study guides (8a-2a)
  jobs.done                                 the phone has every page; the PC forgets them
  brief.get {refresh?}                      today's morning brief, while its phone switch is on
                                            (ADR-0036)
  voice.status / voice.hear / voice.speak / voice.part
                                            the device's microphone and speaker with the PC's
                                            speech models (ADR-0059, relay_client/voice.py)
  receipts.list / receipts.add / receipts.get / receipts.save / receipts.read
                                            the Receipts agent: a picture in parts, then checking
                                            and confirming (ADR-0065, relay_client/receipts.py)
  expenses.report {period?, offset?}        what was spent in a period, the newest 30 receipts;
                                            the settings change on the PC only (ADR-0066)
  calendar.list / calendar.suggest / calendar.create / calendar.save / calendar.propose /
  calendar.remove / calendar.withdraw / calendar.discard
                                            the Calendar agent's suggestions and cards (ADR-0067,
                                            relay_client/calendar.py)

and ``chat {frame}`` drives a chat exactly like the dashboard's WebSocket: the same frames, the same
checks, the same cloud cards. Its server frames go back as ``chat {frames}``, with deltas merged.

A device only ever acts as the owner it is: approving still needs a passkey assertion each time.

Two more checks apply to approving and resuming, never to stopping or denying (ADR-0027): the
relay's site must have passed its last integrity check (``site_unverified``), and a high-risk (R2)
approval is refused unless the owner allowed that from the PC's command line, and so is any card
whose tool is approved only on the PC, such as a note write (``local_only``, ADR-0030).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Callable
from typing import Any, ClassVar, Literal, Protocol

from fastapi import WebSocketDisconnect
from pydantic import BaseModel, Field, ValidationError

from syrion_runtime.api.approvals import (
    ApprovalItemModel,
    Reason,
    approval_response,
)
from syrion_runtime.api.expenses import report as expenses_report
from syrion_runtime.auth.service import PasskeyAuth
from syrion_runtime.brief.service import BriefService
from syrion_runtime.expenses.periods import MAX_AHEAD, MAX_BACK
from syrion_runtime.expenses.service import ExpensesError, ExpensesService
from syrion_runtime.gateway import (
    ApprovalError,
    ApprovalItem,
    EmergencyStops,
    PermissionGateway,
    RiskTier,
)
from syrion_runtime.gateway.errors import GatewayError
from syrion_runtime.relay_client.brief import RemoteBrief
from syrion_runtime.relay_client.calendar import RemoteCalendar, RemoteCalendarError
from syrion_runtime.relay_client.devices import DeviceStore
from syrion_runtime.relay_client.jobs import RemoteJobs, RemoteJobsError
from syrion_runtime.relay_client.receipts import RemoteReceipts, RemoteReceiptsError
from syrion_runtime.relay_client.voice import RemoteVoice, RemoteVoiceError
from syrion_runtime.voice import VoiceError

logger = logging.getLogger(__name__)

MAX_MERGED_DELTA = 8000  # characters in one merged delta frame, well inside an envelope
MAX_QUEUED_FRAMES = 200  # client frames waiting for one chat; more are refused


class RemotePolicy(Protocol):
    """What the PC allows a paired device beyond the gateway's own checks. Deny by default."""

    def site_verified(self) -> bool: ...

    def remote_r2(self) -> bool: ...

    def refused(self, device: str, code: str, approval_ids: list[str]) -> None: ...


EXPENSES_LIMIT = 30  # receipts in one answer, well inside one sealed message


class _ExpensesReport(BaseModel):
    period: Literal["day", "week", "payday", "month"] | None = None
    offset: int = Field(default=0, ge=-MAX_BACK, le=MAX_AHEAD)


class RemoteRefusedError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _Items(BaseModel):
    items: list[ApprovalItemModel] = Field(min_length=1, max_length=50)


class _Approve(_Items):
    credential: dict[str, Any]


class _Deny(BaseModel):
    approval_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    operation_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    reason: Reason = "denied by owner"


class _Engage(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class _Resume(BaseModel):
    stop_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    credential: dict[str, Any]


class _ActiveDevice:
    """The chat's session check: a device may chat while it stays paired."""

    def __init__(self, devices: DeviceStore) -> None:
        self._devices = devices

    def authenticate(self, token: str | None) -> object | None:
        return True if token and self._devices.is_active(token) else None


class RelaySocket:
    """One device's chat transport: frames in from envelopes, frames out to be sealed."""

    def __init__(self) -> None:
        self._incoming: asyncio.Queue[str | None] = asyncio.Queue(MAX_QUEUED_FRAMES)
        self.outgoing: list[dict[str, Any]] = []
        self.closed = False

    def feed(self, text: str) -> bool:
        if self.closed:
            return False
        try:
            self._incoming.put_nowait(text)
        except asyncio.QueueFull:
            return False
        return True

    async def receive_text(self) -> str:
        text = await self._incoming.get()
        if text is None:
            raise WebSocketDisconnect(1000)
        return text

    async def send_json(self, data: Any) -> None:
        if not self.closed and isinstance(data, dict):
            self.outgoing.append(data)

    async def close(self, code: int = 1000) -> None:
        if not self.closed:
            self.closed = True
            with contextlib.suppress(asyncio.QueueFull):
                self._incoming.put_nowait(None)

    def take(self) -> list[dict[str, Any]]:
        """The frames to send, consecutive deltas merged."""
        frames, self.outgoing = self.outgoing, []
        merged: list[dict[str, Any]] = []
        for frame in frames:
            last = merged[-1] if merged else None
            if (
                last is not None
                and frame.get("type") == "delta"
                and last.get("type") == "delta"
                and len(last["content"]) + len(frame.get("content", "")) <= MAX_MERGED_DELTA
            ):
                merged[-1] = {"type": "delta", "content": last["content"] + frame["content"]}
            else:
                merged.append(frame)
        return merged


ChatFactory = Callable[[RelaySocket, Any, str], Any]  # (socket, session check, device) -> run()


class Dispatcher:
    def __init__(
        self,
        *,
        gateway: PermissionGateway,
        stops: EmergencyStops,
        remote: PasskeyAuth,
        devices: DeviceStore,
        chat_factory: ChatFactory | None,
        policy: RemotePolicy,
        on_status: Callable[[str], None] = lambda device: None,
        jobs: RemoteJobs | None = None,
        brief: BriefService | None = None,
        voice: RemoteVoice | None = None,
        receipts: RemoteReceipts | None = None,
        expenses: ExpensesService | None = None,
        calendar: RemoteCalendar | None = None,
    ) -> None:
        self._gateway = gateway
        self._stops = stops
        self._remote = remote
        self._devices = devices
        self._chat_factory = chat_factory
        self._policy = policy
        self._on_status = on_status
        self._jobs = jobs
        self._brief = RemoteBrief(brief) if brief is not None else None
        self._voice = voice
        self._receipts = receipts
        self._expenses = expenses
        self._calendar = calendar
        self._chats: dict[str, tuple[RelaySocket, asyncio.Task[None]]] = {}

    # -- chat ------------------------------------------------------------------------------------

    def chat_active(self) -> bool:
        """A chat is running, or a phone waits on a jobs read: poll and flush often."""
        if self._jobs is not None and self._jobs.active():
            return True
        return any(not task.done() for _, task in self._chats.values())

    def take_chat_frames(self) -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {}
        for device, (socket, task) in list(self._chats.items()):
            frames = socket.take()
            if frames:
                out[device] = frames
            if task.done() and not socket.outgoing:
                del self._chats[device]
        return out

    async def close_chat(self, device: str) -> None:
        entry = self._chats.pop(device, None)
        if entry is not None:
            socket, task = entry
            await socket.close()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(task, timeout=10)

    async def close(self) -> None:
        for device in list(self._chats):
            await self.close_chat(device)

    def _chat(self, device: str, message: dict[str, Any]) -> dict[str, Any] | None:
        if self._chat_factory is None:
            return {"type": "chat", "frames": [{"type": "error", "code": "unavailable"}]}
        frame = message.get("frame")
        if not isinstance(frame, dict):
            return {"type": "chat", "frames": [{"type": "error", "code": "invalid_frame"}]}
        entry = self._chats.get(device)
        if entry is None or entry[1].done():
            socket = RelaySocket()
            run = self._chat_factory(socket, _ActiveDevice(self._devices), device)
            entry = (socket, asyncio.create_task(run))
            self._chats[device] = entry
        if not entry[0].feed(json.dumps(frame)):
            return {"type": "chat", "frames": [{"type": "error", "code": "busy"}]}
        return None

    # -- requests --------------------------------------------------------------------------------

    async def handle(self, device: str, message: dict[str, Any]) -> dict[str, Any] | None:
        """Act on one opened message; returns the answer to seal, if any."""
        kind = message.get("type")
        if kind == "chat":
            return self._chat(device, message)
        rid = message.get("rid")
        if not isinstance(rid, str) or not 1 <= len(rid) <= 64 or not rid.isprintable():
            return {"type": "result", "rid": None, "ok": False, "error": "bad_request"}
        handler = self._HANDLERS.get(kind) if isinstance(kind, str) else None
        if handler is None:
            return {"type": "result", "rid": rid, "ok": False, "error": "unknown_type"}
        try:
            data = await asyncio.to_thread(handler, self, device, message)
        except ValidationError:
            return {"type": "result", "rid": rid, "ok": False, "error": "bad_request"}
        except (
            ApprovalError,
            GatewayError,
            RemoteRefusedError,
            RemoteJobsError,
            RemoteVoiceError,
            VoiceError,
            RemoteReceiptsError,
            ExpensesError,
            RemoteCalendarError,
        ) as error:
            return {"type": "result", "rid": rid, "ok": False, "error": error.code}
        except ValueError:
            return {"type": "result", "rid": rid, "ok": False, "error": "bad_request"}
        return {"type": "result", "rid": rid, "ok": True, **data}

    def _list(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return {
            "approvals": [
                approval_response(p).model_dump(mode="json") for p in self._gateway.list_pending()
            ]
        }

    @staticmethod
    def _items(body: _Items) -> list[ApprovalItem]:
        return [ApprovalItem(i.approval_id, i.operation_hash) for i in body.items]

    def _may_approve(self, device: str, items: list[ApprovalItem]) -> None:
        code = None
        if not self._policy.site_verified():
            code = "site_unverified"
        else:
            pending = {p.approval_id: p.operation for p in self._gateway.list_pending()}
            chosen = [pending[item.approval_id] for item in items if item.approval_id in pending]
            if any(self._gateway.local_only(op.tool) for op in chosen) or (
                not self._policy.remote_r2() and any(op.risk_tier == RiskTier.R2 for op in chosen)
            ):
                code = "local_only"
        if code is not None:
            self._policy.refused(device, code, [item.approval_id for item in items])
            raise RemoteRefusedError(code)

    def _may_resume(self, device: str) -> None:
        if not self._policy.site_verified():
            self._policy.refused(device, "site_unverified", [])
            raise RemoteRefusedError("site_unverified")

    def _options(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        body = _Items.model_validate({"items": message.get("items")})
        self._may_approve(device, self._items(body))
        bundle = self._gateway.bundle_challenge(self._items(body))
        return {"bundle": bundle, "options": self._remote.approval_options(bundle)}

    def _approve(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        body = _Approve.model_validate(
            {"items": message.get("items"), "credential": message.get("credential")}
        )
        items = self._items(body)
        self._may_approve(device, items)
        bundle = self._gateway.approve_bundle(items, body.credential)
        return {"bundle": bundle, "approved": len(items)}

    def _deny(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        body = _Deny.model_validate(
            {k: message[k] for k in ("approval_id", "operation_hash", "reason") if k in message}
        )
        self._gateway.deny(body.approval_id, body.operation_hash, body.reason)
        return {}

    def _engage(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        body = _Engage.model_validate({"reason": message.get("reason")})
        result = self._stops.engage("dashboard", body.reason, actor=f"relay:{device}")
        self._on_status(device)
        return {
            "stop_id": result.stop_id,
            "already_stopped": result.already_stopped,
            "cancelled": result.cancelled,
        }

    def _resume_options(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        self._may_resume(device)
        stop_id, challenge = self._stops.resume_challenge()
        return {
            "stop_id": stop_id,
            "challenge": challenge,
            "options": self._remote.approval_options(challenge),
        }

    def _resume(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        body = _Resume.model_validate(
            {"stop_id": message.get("stop_id"), "credential": message.get("credential")}
        )
        self._may_resume(device)
        resumed_by = self._stops.resume(body.stop_id, body.credential)
        self._on_status(device)
        return {"resumed_by": resumed_by}

    def _status(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        self._on_status(device)
        return {}

    # -- jobs (ADR-0031) --------------------------------------------------------------------------

    def _jobs_or_refuse(self) -> RemoteJobs:
        if self._jobs is None:
            raise RemoteRefusedError("unavailable")
        return self._jobs

    def _jobs_status(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._jobs_or_refuse().status(device)

    def _jobs_read(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._jobs_or_refuse().read(device)

    def _jobs_cancel(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._jobs_or_refuse().cancel(device)

    def _jobs_state(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._jobs_or_refuse().state(device)

    def _jobs_page(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._jobs_or_refuse().page(device, message.get("page"))

    def _jobs_guide(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._jobs_or_refuse().guide(device, message.get("page"))

    def _jobs_done(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._jobs_or_refuse().done(device)

    # -- the morning brief (ADR-0036) -------------------------------------------------------------

    def _brief_get(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        if self._brief is None:
            raise RemoteRefusedError("unavailable")
        return self._brief.get(message.get("refresh"))

    # -- voice (ADR-0059) -------------------------------------------------------------------------

    def _voice_or_refuse(self) -> RemoteVoice:
        if self._voice is None:
            raise RemoteRefusedError("unavailable")
        return self._voice

    def _voice_status(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._voice_or_refuse().status()

    def _voice_hear(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._voice_or_refuse().hear(device, message)

    def _voice_speak(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._voice_or_refuse().speak(device, message)

    def _voice_part(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._voice_or_refuse().part(device, message)

    # -- receipts (ADR-0065) ----------------------------------------------------------------------

    def _receipts_or_refuse(self) -> RemoteReceipts:
        if self._receipts is None:
            raise RemoteRefusedError("unavailable")
        return self._receipts

    def _receipts_list(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._receipts_or_refuse().list(device, message)

    def _receipts_add(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._receipts_or_refuse().add(device, message)

    def _receipts_get(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._receipts_or_refuse().get(device, message)

    def _receipts_save(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._receipts_or_refuse().save(device, message)

    def _receipts_read(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._receipts_or_refuse().read(device, message)

    # -- expenses (ADR-0066) ----------------------------------------------------------------------

    def _expenses_report(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        del device
        if self._expenses is None:
            raise RemoteRefusedError("unavailable")
        wanted = _ExpensesReport.model_validate(
            {k: v for k, v in message.items() if k in ("period", "offset")}
        )
        found = expenses_report(self._expenses, wanted.period, wanted.offset, EXPENSES_LIMIT)
        return found.model_dump(mode="json")

    # -- calendar (ADR-0067) ----------------------------------------------------------------------

    def _calendar_or_refuse(self) -> RemoteCalendar:
        if self._calendar is None:
            raise RemoteRefusedError("unavailable")
        return self._calendar

    def _calendar_list(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._calendar_or_refuse().list(device, message)

    def _calendar_suggest(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._calendar_or_refuse().suggest(device, message)

    def _calendar_create(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._calendar_or_refuse().create(device, message)

    def _calendar_save(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._calendar_or_refuse().save(device, message)

    def _calendar_propose(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._calendar_or_refuse().propose(device, message)

    def _calendar_remove(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._calendar_or_refuse().remove(device, message)

    def _calendar_withdraw(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._calendar_or_refuse().withdraw(device, message)

    def _calendar_discard(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return self._calendar_or_refuse().discard(device, message)

    def snapshot(self) -> dict[str, Any]:
        """The status every paired device sees, sealed per device."""
        stop = self._stops.status()
        return {
            "type": "status",
            "stopped": stop is not None,
            "stop": None
            if stop is None
            else {"stop_id": stop.stop_id, "reason": stop.reason, "engaged_at": stop.engaged_at},
            "pending_approvals": len(self._gateway.list_pending()),
            "site_verified": self._policy.site_verified(),
            "remote_r2": self._policy.remote_r2(),
        }

    _HANDLERS: ClassVar[dict[str, Callable[[Dispatcher, str, dict[str, Any]], dict[str, Any]]]] = {
        "approvals.list": _list,
        "approvals.options": _options,
        "approvals.approve": _approve,
        "approvals.deny": _deny,
        "stop.engage": _engage,
        "stop.resume.options": _resume_options,
        "stop.resume": _resume,
        "status.get": _status,
        "jobs.status": _jobs_status,
        "jobs.read": _jobs_read,
        "jobs.cancel": _jobs_cancel,
        "jobs.state": _jobs_state,
        "jobs.page": _jobs_page,
        "jobs.guide": _jobs_guide,
        "jobs.done": _jobs_done,
        "brief.get": _brief_get,
        "voice.status": _voice_status,
        "voice.hear": _voice_hear,
        "voice.speak": _voice_speak,
        "voice.part": _voice_part,
        "receipts.list": _receipts_list,
        "receipts.add": _receipts_add,
        "receipts.get": _receipts_get,
        "receipts.save": _receipts_save,
        "receipts.read": _receipts_read,
        "expenses.report": _expenses_report,
        "calendar.list": _calendar_list,
        "calendar.suggest": _calendar_suggest,
        "calendar.create": _calendar_create,
        "calendar.save": _calendar_save,
        "calendar.propose": _calendar_propose,
        "calendar.remove": _calendar_remove,
        "calendar.withdraw": _calendar_withdraw,
        "calendar.discard": _calendar_discard,
    }
