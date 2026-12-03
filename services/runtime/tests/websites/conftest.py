"""A database, a clock and a probe that never touches the network."""

from __future__ import annotations

import pytest
from sqlalchemy import Engine

from syrion_runtime.websites.probe import ProbeError, ProbeResult
from syrion_runtime.websites.service import WebsiteService
from tests.tools.conftest import base, data_dir, engine

__all__ = ["base", "data_dir", "engine"]

DAY = 86400
NOW = 1_800_000_000


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> int:
        return self.now


class FakeProbe:
    """Answers each URL with what the test set; up with a 90-day padlock by default."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self.answers: dict[str, ProbeResult | ProbeError] = {}
        self.calls: list[str] = []

    def up(self, url: str, days: int = 90, status: int = 200) -> None:
        self.answers[url] = ProbeResult(status, 120, self._clock.now + days * DAY + 60)

    def fetch(self, url: str) -> ProbeResult:
        self.calls.append(url)
        answer = self.answers.get(url)
        if answer is None:
            return ProbeResult(200, 120, self._clock.now + 90 * DAY + 60)
        if isinstance(answer, ProbeError):
            raise answer
        return answer


class Verifier:
    def __init__(self) -> None:
        self.challenges: list[str] = []
        self.refuse = False

    def verify_approval(self, connection: object, bundle: str, credential: object) -> str:
        from syrion_runtime.gateway.errors import ApprovalError

        self.challenges.append(bundle)
        if self.refuse:
            raise ApprovalError("verification_failed", "assertion rejected")
        return "passkey:laptop"


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def probe(clock: Clock) -> FakeProbe:
    return FakeProbe(clock)


@pytest.fixture
def stop() -> list[bool]:
    return [False]


@pytest.fixture
def verifier() -> Verifier:
    return Verifier()


@pytest.fixture
def websites(engine: Engine, probe: FakeProbe, clock: Clock, stop: list[bool]) -> WebsiteService:
    return WebsiteService(engine, probe, stopped=lambda: stop[0], clock=clock)  # type: ignore[arg-type]
