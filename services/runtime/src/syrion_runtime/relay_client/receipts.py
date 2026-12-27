"""Receipts on a paired phone, through the relay (ADR-0065).

The phone's camera or photos, the PC's Receipts agent: the same upload, list, check and confirm as
on the PC's Receipts page. Sealed messages hold at most 32 KiB, so a picture travels in parts of at
most ``PART_BYTES``, as a voice recording does (ADR-0059):

  receipts.list                             the newest receipts and this month's confirmed total
  receipts.add {upload, part, parts, picture}
                                            one part of a picture (JPEG, PNG or WebP, base64url);
                                            the part that completes it is answered with
                                            ``{receipt, duplicate}``, the others with ``{received}``
  receipts.get {id}                         one receipt's fields, without its picture
  receipts.save {id, ...fields, confirm}    the owner's corrections, as on the PC
  receipts.read {id}                        read it again

The phone shrinks a photo before sending it; the PC cleans it again like any upload. Parts wait in
memory for at most ``KEEP_SECONDS``, one picture per device. Deleting and viewing the stored picture
stay on the PC.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field

from syrion_runtime.api.receipts import ReceiptChange, full, listing
from syrion_runtime.receipts.service import ReceiptsError, ReceiptsService
from syrion_runtime.relay_client.crypto import CryptoError, b64url_decode

PART_BYTES = 22 * 1024  # inside one sealed message with room to spare, as for voice
MAX_PARTS = 40  # 880 KiB: the phone shrinks a photo well below this
KEEP_SECONDS = 120.0
LIST_LIMIT = 30  # receipts in one answer, well inside one sealed message
_ID = r"^[0-9a-f]{32}$"


class RemoteReceiptsError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _Add(BaseModel):
    upload: str = Field(pattern=_ID)
    part: int = Field(ge=0, lt=MAX_PARTS)
    parts: int = Field(ge=1, le=MAX_PARTS)
    picture: str = Field(min_length=1, max_length=-(-PART_BYTES // 3) * 4)


class _Id(BaseModel):
    id: str = Field(pattern=_ID)


@dataclass
class _Upload:
    upload: str
    parts: list[bytes | None]
    at: float


class RemoteReceipts:
    def __init__(
        self, receipts: ReceiptsService, *, monotonic: Callable[[], float] = time.monotonic
    ) -> None:
        self._receipts = receipts
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._uploads: dict[str, _Upload] = {}

    def _forget_old(self) -> None:
        now = self._monotonic()
        for device in [d for d, u in self._uploads.items() if now - u.at > KEEP_SECONDS]:
            del self._uploads[device]

    def _call(self, action: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        try:
            return action()
        except ReceiptsError as error:
            raise RemoteReceiptsError(error.code) from None

    def list(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return listing(self._receipts, limit=LIST_LIMIT).model_dump(mode="json")

    def add(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        body = _Add.model_validate(
            {k: message.get(k) for k in ("upload", "part", "parts", "picture")}
        )
        if body.part >= body.parts:
            raise ValueError("part out of range")
        try:
            data = b64url_decode(body.picture, max_chars=len(body.picture))
        except CryptoError:
            raise ValueError("picture is not base64url") from None
        if not data or len(data) > PART_BYTES:
            raise ValueError("bad part size")
        with self._lock:
            self._forget_old()
            upload = self._uploads.get(device)
            if upload is None or upload.upload != body.upload or len(upload.parts) != body.parts:
                # A new picture replaces one this device left unfinished.
                upload = _Upload(body.upload, [None] * body.parts, self._monotonic())
                self._uploads[device] = upload
            upload.parts[body.part] = data
            if any(part is None for part in upload.parts):
                return {"received": body.part}
            del self._uploads[device]
            picture = b"".join(part for part in upload.parts if part is not None)

        def add() -> dict[str, Any]:
            stored, duplicate = self._receipts.add(picture, source="phone", actor=f"relay:{device}")
            return {"receipt": full(stored).model_dump(mode="json"), "duplicate": duplicate}

        return self._call(add)

    def get(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        body = _Id.model_validate({"id": message.get("id")})
        return self._call(lambda: full(self._receipts.get(body.id)).model_dump(mode="json"))

    def save(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        body = _Id.model_validate({"id": message.get("id")})
        change = ReceiptChange.model_validate(
            {k: v for k, v in message.items() if k not in ("type", "rid", "id")}
        )
        try:
            fields = change.fields()
        except ValueError:
            raise RemoteReceiptsError("bad_date") from None
        return self._call(
            lambda: full(
                self._receipts.save(
                    body.id, fields, confirm=change.confirm, actor=f"relay:{device}"
                )
            ).model_dump(mode="json")
        )

    def read(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        body = _Id.model_validate({"id": message.get("id")})
        return self._call(lambda: full(self._receipts.read_again(body.id)).model_dump(mode="json"))
