from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from sqlalchemy import Engine

from syrion_runtime.auth import PasskeyAuth
from syrion_runtime.auth.service import MultiRPApprovalVerifier
from syrion_runtime.brief.service import BriefService
from syrion_runtime.credentials import MemorySecretStore, Secret
from syrion_runtime.expenses.service import ExpensesService
from syrion_runtime.gateway import EmergencyStops, PermissionGateway, ToolRegistry
from syrion_runtime.relay_client.calendar import RemoteCalendar
from syrion_runtime.relay_client.client import RelayClient
from syrion_runtime.relay_client.devices import DeviceStore
from syrion_runtime.relay_client.dispatch import ChatFactory, Dispatcher
from syrion_runtime.relay_client.http import RelayHttp
from syrion_runtime.relay_client.jobs import RemoteJobs
from syrion_runtime.relay_client.pairing import Paired, PairingService
from syrion_runtime.relay_client.receipts import RemoteReceipts
from syrion_runtime.relay_client.voice import RemoteVoice
from syrion_runtime.storage.database import create_db_engine, upgrade_to_head
from tests.auth.authenticator import SoftAuthenticator
from tests.auth.test_service import _register
from tests.gateway.support import DELETE_TOOL, LOCAL_WRITE_TOOL, READ_TOOL, FakeClock

from .support import RELAY, RP_ID, TOKEN, FakeRelay, SimPhone

LOCAL_ORIGIN = "http://localhost:8765"


@dataclass
class FakePolicy:
    """The PC's remote rules, set by each test. The site counts as verified unless a test says."""

    site: bool = True
    r2: bool = False
    refusals: list[tuple[str, str, list[str]]] = field(default_factory=list)

    def site_verified(self) -> bool:
        return self.site

    def remote_r2(self) -> bool:
        return self.r2

    def refused(self, device: str, code: str, approval_ids: list[str]) -> None:
        self.refusals.append((device, code, approval_ids))


@dataclass
class World:
    engine: Engine
    clock: FakeClock
    secrets: MemorySecretStore
    local: PasskeyAuth
    remote: PasskeyAuth
    laptop: SoftAuthenticator
    devices: DeviceStore
    pairing: PairingService
    gateway: PermissionGateway
    stops: EmergencyStops
    relay: FakeRelay
    http: RelayHttp
    enabled: list[bool] = field(default_factory=lambda: [True])
    chat_factory: ChatFactory | None = None
    jobs: RemoteJobs | None = None
    brief: BriefService | None = None
    voice: RemoteVoice | None = None
    receipts: RemoteReceipts | None = None
    expenses: ExpensesService | None = None
    calendar: RemoteCalendar | None = None
    policy: FakePolicy = field(default_factory=FakePolicy)
    _client: RelayClient | None = None

    @property
    def now(self) -> int:
        return int(self.clock().timestamp())

    @property
    def client(self) -> RelayClient:
        if self._client is None:
            dispatcher = Dispatcher(
                gateway=self.gateway,
                stops=self.stops,
                remote=self.remote,
                devices=self.devices,
                chat_factory=self.chat_factory,
                policy=self.policy,
                on_status=lambda device: self.client.status_changed(device),
                jobs=self.jobs,
                brief=self.brief,
                voice=self.voice,
                receipts=self.receipts,
                expenses=self.expenses,
                calendar=self.calendar,
            )
            self._client = RelayClient(
                http=self.http,
                devices=self.devices,
                remote=self.remote,
                dispatcher=dispatcher,
                pairing=self.pairing,
                clock=self.clock,
                enabled=lambda: self.enabled[0],
            )
        return self._client

    def poll(self) -> float:
        return asyncio.run(self.client.poll())

    def reply_for(self, phone: SimPhone) -> dict[str, object]:
        assert phone.secret is not None
        blob = self.relay.pairings[phone.secret.pair_id]["reply"]
        assert blob is not None
        return phone.read_reply(blob)

    def request_pairing(self, phone: SimPhone) -> None:
        """Start a pairing on the PC and let the phone scan it and answer through the relay."""
        status = self.pairing.start()
        assert status.url is not None
        self.relay.phone_pairs(*phone.scan(status.url))
        self.poll()

    def confirm(self, code: str) -> Paired:
        credential = self.laptop.login(self.pairing.confirm_options())
        return self.pairing.confirm(code, credential)

    def pair(self, phone: SimPhone) -> Paired:
        self.request_pairing(phone)
        assert self.reply_for(phone)["stage"] == "key"
        paired = self.confirm(phone.code())
        self.poll()  # delivers "paired" and pushes the new device and passkey
        assert self.reply_for(phone)["stage"] == "paired"
        return paired

    def send(self, phone: SimPhone, message: dict[str, object]) -> list[dict[str, object]]:
        """The phone sends one message; returns what it reads back after one poll."""
        self.relay.phone_sends(phone.seal(message, ts=self.now))
        before = len(self.relay.outbox)
        self.poll()
        return phone.read(self.relay.outbox[before:], now=self.now)


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    url = f"sqlite:///{(tmp_path / 'relay.db').as_posix()}"
    upgrade_to_head(url)
    engine = create_db_engine(url)
    yield engine
    engine.dispose()


@pytest.fixture
def world(engine: Engine, secret_store: MemorySecretStore) -> Iterator[World]:
    clock = FakeClock()
    local = PasskeyAuth(engine, rp_id="localhost", origins=[LOCAL_ORIGIN], clock=clock)
    remote = PasskeyAuth(engine, rp_id=RP_ID, origins=[RELAY], clock=clock)
    laptop = SoftAuthenticator()
    _register(local, laptop)
    verifier = MultiRPApprovalVerifier(local, remote)
    devices = DeviceStore(engine, secret_store, clock=clock)
    relay = FakeRelay()
    http = RelayHttp(RELAY, Secret(TOKEN), transport=relay.transport())
    holder: list[World] = []
    pairing = PairingService(
        engine,
        local=local,
        remote=remote,
        relay_origin=RELAY,
        secrets=secret_store,
        clock=clock,
        on_paired=lambda: holder[0].client.changed(),
    )
    world = World(
        engine=engine,
        clock=clock,
        secrets=secret_store,
        local=local,
        remote=remote,
        laptop=laptop,
        devices=devices,
        pairing=pairing,
        gateway=PermissionGateway(
            engine,
            registry=ToolRegistry([READ_TOOL, DELETE_TOOL, LOCAL_WRITE_TOOL]),
            verifier=verifier,
            clock=clock,
        ),
        stops=EmergencyStops(engine, verifier=verifier, clock=clock),
        relay=relay,
        http=http,
    )
    holder.append(world)
    yield world
    http.close()
