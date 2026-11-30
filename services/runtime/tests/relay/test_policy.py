"""The PC's remote rules: deny by default, and every refusal in the audit log (ADR-0027)."""

from __future__ import annotations

from sqlalchemy import Engine

from syrion_runtime.audit import iter_events
from syrion_runtime.relay_client import config as relay_config
from syrion_runtime.relay_client.policy import RelayPolicy
from tests.gateway.support import FakeClock


def test_without_a_monitor_the_site_is_unverified(engine: Engine) -> None:
    policy = RelayPolicy(engine, FakeClock())
    assert policy.site_verified() is False
    assert policy.remote_r2() is False
    relay_config.set_remote_r2(engine, True)
    assert policy.remote_r2() is True


def test_refusals_and_site_checks_are_audited(engine: Engine) -> None:
    policy = RelayPolicy(engine, FakeClock())
    policy.refused("d" * 32, "local_only", ["a" * 32])
    policy.record("relay.site_checked", {"state": "ok"})
    with engine.connect() as connection:
        events = [(e.type, e.actor, e.data) for e in iter_events(connection)]
    assert events == [
        ("relay.refused", "relay:" + "d" * 32, {"code": "local_only", "approval_ids": ["a" * 32]}),
        ("relay.site_checked", "runtime", {"state": "ok"}),
    ]
