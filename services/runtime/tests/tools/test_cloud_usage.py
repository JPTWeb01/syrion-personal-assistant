"""Cloud usage and limits (ADR-0023): counted before each send, refused over a limit, never text."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, insert, select
from sqlalchemy.exc import IntegrityError

from syrion_runtime.audit.chain import iter_events
from syrion_runtime.llm import LLMError, ModelRegistry
from syrion_runtime.llm.registry import DEFAULT_MODELS
from syrion_runtime.storage.database import create_db_engine, upgrade_to_head
from syrion_runtime.storage.models import CloudUsage
from syrion_runtime.tools.cloud import CloudRefused
from syrion_runtime.tools.cloud_usage import (
    DAY_SECONDS,
    CloudUsageLedger,
    Limits,
    Totals,
    charge_micro_usd,
    month_start,
    refusal,
)

GROQ = "openai/gpt-oss-120b"
GEMINI = "gemini-3.8-flash"
LITE = "gemini-3.5-flash-lite"
START = 1_796_000_000.0  # 2026-11-30, mid-month in every time zone


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    url = f"sqlite:///{(tmp_path / 'usage.db').as_posix()}"
    upgrade_to_head(url)
    engine = create_db_engine(url)
    yield engine
    engine.dispose()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def ledger(engine: Engine, clock: Clock) -> CloudUsageLedger:
    return CloudUsageLedger(engine, ModelRegistry(), clock=clock)


REGISTRY = ModelRegistry()


def _estimate(prompt: int = 100, reply: int = 50, cost: int = 7) -> dict[str, int]:
    return {"prompt_tokens": prompt, "max_reply_tokens": reply, "paid_cost_micro_usd": cost}


def _send(ledger: CloudUsageLedger, model: str = GROQ, key: str = "a", **estimate: Any) -> None:
    spec = REGISTRY.get(model)
    ledger.reserve(spec, key.ljust(64, "0"), _estimate(**estimate))


def _rows(engine: Engine) -> list[Any]:
    with engine.connect() as connection:
        return list(connection.execute(select(CloudUsage).order_by(CloudUsage.id)).all())


# -- the defaults ---------------------------------------------------------------------------------


def test_every_cloud_model_has_published_free_limits_and_defaults_below_them() -> None:
    cloud = [m for m in DEFAULT_MODELS if m.cloud]
    assert {m.name: (m.free_requests_per_day, m.free_tokens_per_day) for m in cloud} == {
        GROQ: (1000, 200_000),
        "openai/gpt-oss-20b": (1000, 200_000),
        LITE: (500, None),
        GEMINI: (20, None),
    }
    for m in cloud:
        assert m.limits_checked
        assert m.default_daily_requests == m.free_requests_per_day * 9 // 10
        assert 0 < m.default_daily_requests < m.free_requests_per_day
        if m.free_tokens_per_day is not None:
            assert m.default_daily_tokens is not None
            assert m.default_daily_tokens < m.free_tokens_per_day
    assert REGISTRY.get(GEMINI).default_daily_requests == 18


def test_the_defaults_until_the_owner_changes_them(ledger: CloudUsageLedger) -> None:
    assert ledger.limits(REGISTRY.get(GROQ)) == Limits(900, 180_000, 0, changed=False)
    assert ledger.limits(REGISTRY.get(GEMINI)) == Limits(18, None, 0, changed=False)


# -- requests and tokens in the last 24 hours ----------------------------------------------------


def test_the_daily_request_limit_refuses_the_next_send(
    ledger: CloudUsageLedger, engine: Engine
) -> None:
    ledger.set_limits(GEMINI, daily_requests=2)
    _send(ledger, GEMINI, "a")
    _send(ledger, GEMINI, "b")
    with pytest.raises(CloudRefused) as refused:
        _send(ledger, GEMINI, "c")
    assert refused.value.code == "daily_limit"
    assert "2 requests in 24 hours" in refused.value.detail
    assert "free tier allows 20" in refused.value.detail
    with pytest.raises(CloudRefused):  # the check before a card says the same
        ledger.check(REGISTRY.get(GEMINI), _estimate())
    assert len(_rows(engine)) == 2  # a refused send is not counted
    _send(ledger, LITE, "d")  # each model has its own limit


def test_a_send_stops_counting_24_hours_later(ledger: CloudUsageLedger, clock: Clock) -> None:
    ledger.set_limits(GEMINI, daily_requests=1)
    _send(ledger, GEMINI, "a")
    clock.now += DAY_SECONDS - 1
    with pytest.raises(CloudRefused):
        _send(ledger, GEMINI, "b")
    assert ledger.summary().models[3].next_free_at == int(START) + DAY_SECONDS
    clock.now += 1
    _send(ledger, GEMINI, "b")


def test_a_zero_limit_switches_a_model_off(ledger: CloudUsageLedger) -> None:
    ledger.set_limits(GROQ, daily_requests=0)
    with pytest.raises(CloudRefused, match="daily_limit"):
        _send(ledger, GROQ)


def test_tokens_count_the_estimate_until_the_send_finishes(
    ledger: CloudUsageLedger, engine: Engine
) -> None:
    ledger.set_limits(GROQ, daily_tokens=1000)
    spec = REGISTRY.get(GROQ)
    _send(ledger, GROQ, "a", prompt=300, reply=500)  # reserved at 800
    with pytest.raises(CloudRefused) as refused:
        _send(ledger, GROQ, "b", prompt=100, reply=150)
    assert "1000 tokens in 24 hours (800 used" in refused.value.detail
    ledger.finish(
        spec,
        "a".ljust(64, "0"),
        outcome="ok",
        error_code=None,
        prompt_tokens=280,
        completion_tokens=20,
        reply_chars=60,
    )
    _send(ledger, GROQ, "b", prompt=100, reply=150)  # 300 used + 250 fits
    first = _rows(engine)[0]
    assert (first.outcome, first.prompt_tokens, first.completion_tokens) == ("ok", 280, 20)
    assert first.finished_at == int(START)


def test_no_token_limit_counts_requests_only(ledger: CloudUsageLedger) -> None:
    _send(ledger, LITE, "a", prompt=5_000_000, reply=1)
    _send(ledger, LITE, "b", prompt=5_000_000, reply=1)


def test_unknown_counts_are_estimated_never_zero(ledger: CloudUsageLedger, engine: Engine) -> None:
    spec = REGISTRY.get(GROQ)
    _send(ledger, GROQ, "a", prompt=120, reply=500)
    ledger.finish(
        spec,
        "a".ljust(64, "0"),
        outcome="cancelled",
        error_code=None,
        prompt_tokens=None,
        completion_tokens=None,
        reply_chars=10,
    )
    _send(ledger, GROQ, "b")
    ledger.finish(
        spec,
        "b".ljust(64, "0"),
        outcome="error",
        error_code="rate_limited",
        prompt_tokens=None,
        completion_tokens=None,
        reply_chars=0,
    )
    a, b = _rows(engine)
    assert (a.outcome, a.prompt_tokens, a.completion_tokens) == ("cancelled", 120, 4)
    assert (b.outcome, b.error_code, b.completion_tokens) == ("error", "rate_limited", 0)
    day = ledger.summary().models[0].day
    assert (day.requests, day.failed, day.rate_limited) == (2, 1, 1)


def test_one_operation_is_counted_once(ledger: CloudUsageLedger) -> None:
    _send(ledger, GROQ, "a")
    with pytest.raises(LLMError, match="approval_required"):
        _send(ledger, GROQ, "a")


def test_two_sends_at_once_cannot_both_take_the_last_slot(
    ledger: CloudUsageLedger, engine: Engine
) -> None:
    ledger.set_limits(GROQ, daily_requests=1)
    barrier = threading.Barrier(8)
    outcomes: list[str] = []

    def send(n: int) -> None:
        barrier.wait()
        try:
            _send(ledger, GROQ, str(n))
            outcomes.append("sent")
        except CloudRefused as error:
            outcomes.append(error.code)

    threads = [threading.Thread(target=send, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["daily_limit"] * 7 + ["sent"]
    assert len(_rows(engine)) == 1


# -- the spending cap -----------------------------------------------------------------------------


def test_the_free_tier_is_charged_nothing_so_a_zero_cap_refuses_nothing(
    ledger: CloudUsageLedger, engine: Engine
) -> None:
    spec = REGISTRY.get(GEMINI)
    assert charge_micro_usd(spec, 12_345) == 0
    _send(ledger, GEMINI, "a", cost=12_345)
    (row,) = _rows(engine)
    assert (row.tier, row.paid_equivalent_micro_usd, row.charged_micro_usd) == ("free", 12_345, 0)


def test_the_spending_cap_refuses_what_would_go_past_it() -> None:
    spec = REGISTRY.get(GEMINI)
    limits = Limits(18, None, spend_cap_micro_usd=500_000, changed=True)
    assert charge_micro_usd(spec, 300_000, tier="paid") == 300_000
    assert refusal(spec, limits, Totals(), 200_000, tokens=10, charge=300_000) is None
    refused = refusal(spec, limits, Totals(), 200_001, tokens=10, charge=300_000)
    assert refused is not None
    assert refused.code == "spend_cap"
    assert "$0.5 spending cap" in refused.detail
    zero = Limits(18, None, 0, changed=False)
    assert refusal(spec, zero, Totals(), 0, tokens=10, charge=1) is not None


def test_the_database_refuses_a_free_tier_charge_or_a_paid_tier(engine: Engine) -> None:
    row = {
        "operation_hash": "f" * 64,
        "at": 1,
        "finished_at": None,
        "provider": "gemini",
        "model": GEMINI,
        "outcome": "reserved",
        "error_code": None,
        "prompt_tokens": 1,
        "completion_tokens": 1,
        "paid_equivalent_micro_usd": 5,
    }
    for bad in ({"tier": "free", "charged_micro_usd": 5}, {"tier": "paid", "charged_micro_usd": 5}):
        with pytest.raises(IntegrityError), engine.begin() as connection:
            connection.execute(insert(CloudUsage).values(**row, **bad))


def test_the_month_starts_on_the_first_at_midnight_on_this_pc() -> None:
    start = month_start(START)
    assert start <= START < start + 31 * DAY_SECONDS
    assert month_start(start) == start
    assert month_start(start - 1) < start


# -- changing the limits --------------------------------------------------------------------------


def test_changing_and_resetting_limits_is_audited(ledger: CloudUsageLedger, engine: Engine) -> None:
    changed = ledger.set_limits(GROQ, daily_requests=50, spend_cap_micro_usd=0)
    assert changed == Limits(50, 180_000, 0, changed=True)
    assert ledger.set_limits(GROQ, no_token_limit=True) == Limits(50, None, 0, changed=True)
    assert ledger.reset_limits(GROQ) == Limits(900, 180_000, 0, changed=False)
    with engine.connect() as connection:
        events = [e for e in iter_events(connection) if e.type == "cloud.limits_changed"]
    assert [e.actor for e in events] == ["owner"] * 3
    assert events[0].data == {
        "provider": "groq",
        "model": GROQ,
        "old": {"daily_requests": 900, "daily_tokens": 180_000, "spend_cap_micro_usd": 0},
        "new": {
            "daily_requests": 50,
            "daily_tokens": 180_000,
            "spend_cap_micro_usd": 0,
            "default": False,
        },
    }
    assert events[2].data["new"]["default"] is True


@pytest.mark.parametrize(
    "change",
    [
        {"daily_requests": -1},
        {"daily_tokens": 10_000_001},
        {"spend_cap_micro_usd": -5},
        {"spend_cap_micro_usd": 1_000_000_001},
    ],
)
def test_impossible_limits_are_refused(ledger: CloudUsageLedger, change: dict[str, int]) -> None:
    with pytest.raises(ValueError, match="must be between"):
        ledger.set_limits(GROQ, **change)
    assert ledger.limits(REGISTRY.get(GROQ)).changed is False


def test_a_local_model_has_no_cloud_limits(ledger: CloudUsageLedger) -> None:
    with pytest.raises(LLMError, match="not a cloud model"):
        ledger.set_limits("qwen3:8b", daily_requests=5)


# -- the usage page's numbers ---------------------------------------------------------------------


def test_the_summary_is_real_counts_per_model(ledger: CloudUsageLedger, clock: Clock) -> None:
    empty = ledger.summary()
    assert [m.spec.name for m in empty.models] == [GROQ, "openai/gpt-oss-20b", LITE, GEMINI]
    assert all(m.day == Totals() and m.month == Totals() for m in empty.models)
    assert all(m.next_free_at is None for m in empty.models)
    _send(ledger, GROQ, "a", prompt=10, reply=5, cost=3)
    clock.now += DAY_SECONDS + 1
    _send(ledger, GROQ, "b", prompt=20, reply=5, cost=4)
    groq = ledger.summary().models[0]
    assert (groq.day.requests, groq.day.tokens, groq.day.paid_equivalent_micro_usd) == (1, 25, 4)
    assert groq.month.requests == 2 or month_start(clock.now) > START  # a new month started
    assert groq.limits.daily_requests == 900
