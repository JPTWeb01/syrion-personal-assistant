"""Paired devices: their rows, their envelope keys and their sequence numbers (ADR-0025).

A sequence number is stored before the message it belongs to is acted on (inbound) or sent
(outbound), so a crash can leave a gap but never reuse or accept a number twice. A database
trigger keeps every counter from going backwards.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Engine, select, update

from syrion_runtime.audit.chain import append_event
from syrion_runtime.auth.service import OWNER
from syrion_runtime.credentials import SecretStore
from syrion_runtime.relay_client.crypto import CryptoError, EnvelopeKeys
from syrion_runtime.relay_client.pairing import device_secret_name
from syrion_runtime.storage.models import Passkey, RelayDevice


class DeviceError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class DeviceInfo:
    id: str
    label: str
    passkey_id: str
    created_at: int
    revoked_at: int | None


class DeviceStore:
    def __init__(
        self,
        engine: Engine,
        secrets: SecretStore,
        *,
        clock: Callable[[], datetime],
    ) -> None:
        self._engine = engine
        self._secrets = secrets
        self._clock = clock

    def _now(self) -> int:
        return int(self._clock().timestamp())

    def devices(self, *, include_revoked: bool = False) -> list[DeviceInfo]:
        query = select(
            RelayDevice.id,
            RelayDevice.label,
            RelayDevice.passkey_id,
            RelayDevice.created_at,
            RelayDevice.revoked_at,
        ).order_by(RelayDevice.created_at, RelayDevice.id)
        if not include_revoked:
            query = query.where(RelayDevice.revoked_at.is_(None))
        with self._engine.connect() as connection:
            return [DeviceInfo(*row) for row in connection.execute(query).all()]

    def active_ids(self) -> list[str]:
        return [device.id for device in self.devices()]

    def is_active(self, device: str) -> bool:
        with self._engine.connect() as connection:
            return (
                connection.execute(
                    select(RelayDevice.id).where(
                        RelayDevice.id == device, RelayDevice.revoked_at.is_(None)
                    )
                ).first()
                is not None
            )

    def keys(self, device: str) -> EnvelopeKeys | None:
        """The device's keys if it is paired and active, else None."""
        if not self.is_active(device):
            return None
        secret = self._secrets.get(device_secret_name(device))
        if secret is None:
            return None
        try:
            return EnvelopeKeys.from_bytes(secret.reveal())
        except CryptoError:
            return None

    def in_seq(self, device: str) -> int:
        with self._engine.connect() as connection:
            seq = connection.execute(
                select(RelayDevice.in_seq).where(RelayDevice.id == device)
            ).scalar_one_or_none()
        return -1 if seq is None else seq

    def accept_in(self, device: str, seq: int) -> bool:
        """Record ``seq`` as accepted; False if it is not above the last one (a replay)."""
        with self._engine.begin() as connection:
            changed = connection.execute(
                update(RelayDevice)
                .where(
                    RelayDevice.id == device,
                    RelayDevice.revoked_at.is_(None),
                    RelayDevice.in_seq < seq,
                )
                .values(in_seq=seq)
            ).rowcount
        return changed == 1

    def reserve_out(self, device: str, count: int, *, status: bool = False) -> int:
        """Reserve ``count`` outbound sequence numbers; returns the first."""
        column = RelayDevice.status_seq if status else RelayDevice.out_seq
        with self._engine.begin() as connection:
            current = connection.execute(
                select(column).where(RelayDevice.id == device, RelayDevice.revoked_at.is_(None))
            ).scalar_one_or_none()
            if current is None:
                raise DeviceError("not_found")
            connection.execute(
                update(RelayDevice)
                .where(RelayDevice.id == device)
                .values({column.key: current + count})
            )
        return current + 1

    def revoke(self, device: str, *, actor: str = OWNER) -> None:
        """Revoke the device and its passkey, and forget its keys. The relay drops it next sync."""
        now = self._now()
        with self._engine.begin() as connection:
            row = connection.execute(
                select(RelayDevice.passkey_id).where(
                    RelayDevice.id == device, RelayDevice.revoked_at.is_(None)
                )
            ).first()
            if row is None:
                raise DeviceError("not_found")
            connection.execute(
                update(RelayDevice).where(RelayDevice.id == device).values(revoked_at=now)
            )
            # Its passkey goes in the same transaction: it can sign nothing from now on.
            connection.execute(
                update(Passkey)
                .where(Passkey.id == row.passkey_id, Passkey.revoked_at.is_(None))
                .values(revoked_at=now)
            )
            append_event(
                connection,
                ts=now,
                type="relay.device_revoked",
                actor=actor,
                data={"device": device, "passkey": row.passkey_id},
            )
        self._secrets.remove(device_secret_name(device))
