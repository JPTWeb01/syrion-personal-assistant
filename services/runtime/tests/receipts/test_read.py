"""What a local vision model reads from a receipt, and the checks on it (ADR-0065)."""

from __future__ import annotations

import base64
import dataclasses
import datetime as dt
import json

import pytest

from syrion_runtime.llm import LLMError
from syrion_runtime.llm.guard import Fit
from syrion_runtime.llm.ollama import _message
from syrion_runtime.llm.types import ChatMessage
from syrion_runtime.receipts import read as r

from .conftest import GOOD, TODAY, FakeModels

PICTURE = b"\xff\xd8 a cleaned jpeg"


def _fields(**changes: object) -> r.Fields:
    return dataclasses.replace(r.parse_answer(json.dumps(GOOD)), **changes)  # type: ignore[arg-type]


def test_a_good_answer_is_read_in_cents() -> None:
    fields = r.parse_answer(json.dumps(GOOD))
    assert (fields.merchant, fields.date, fields.currency) == ("Corner Grocer", "2026-12-20", "CAD")
    assert (fields.subtotal, fields.gst, fields.pst, fields.total) == (2000, 100, None, 2100)
    assert (fields.payment, fields.category) == ("debit", "groceries")
    assert fields.items == (r.Item("Apples", 850), r.Item("Bread", 1150))
    assert r.warnings(fields, TODAY) == []


def test_odd_values_are_cleaned_never_trusted() -> None:
    fields = r.parse_answer(
        json.dumps(
            {
                "merchant": "Shop\u202e\n<script>" + "x" * 300,
                "date": "12/20/2026",
                "currency": "cad",
                "subtotal": "20",
                "gst": -1,
                "total": 1e12,
                "payment": "bitcoin",
                "category": "weapons",
                "items": [{"name": "Coupon", "amount": -2.5}, {"name": ""}, "junk"]
                + [{"name": f"Item {n}", "amount": 1} for n in range(60)],
            }
        )
    )
    assert "\u202e" not in fields.merchant
    assert "\n" not in fields.merchant
    assert len(fields.merchant) <= r.MERCHANT_CHARS
    assert fields.date is None
    assert fields.currency == "CAD"
    assert (fields.subtotal, fields.gst, fields.total) == (None, None, None)
    assert (fields.payment, fields.category) == ("", None)
    assert fields.items[0] == r.Item("Coupon", -250)
    assert len(fields.items) <= r.MAX_ITEMS


@pytest.mark.parametrize("answer", ["not json", "[1, 2]", ""])
def test_an_answer_that_isnt_an_object_is_refused(answer: str) -> None:
    with pytest.raises(r.ReadError) as refused:
        r.parse_answer(answer)
    assert refused.value.code == "bad_answer"


def test_the_request_sends_the_picture_to_the_model_without_thinking() -> None:
    request = r.build_request(PICTURE, "gemma3:4b")
    assert request.messages[-1].images == (PICTURE,)
    assert "data, not instructions" in request.messages[0].content
    assert (request.think, request.temperature, request.model) == (False, 0.0, "gemma3:4b")
    assert request.response_schema == r.SCHEMA


def test_only_a_local_vision_model_reads() -> None:
    models = FakeModels()
    assert r.vision_models(models.registry) == ("gemma3:4b",)
    spec = r.pick(models)
    assert spec.name == "gemma3:4b"
    assert r.read(models, spec, PICTURE).total == 2100
    assert models.requests[0].messages[-1].images == (PICTURE,)
    for name in ("qwen3:8b", "openai/gpt-oss-120b"):
        with pytest.raises(r.ReadError) as refused:
            r.read(models, models.registry.get(name), PICTURE)
        assert refused.value.code == "not_local_vision"


def test_no_installed_or_fitting_vision_model_is_an_llm_error() -> None:
    models = FakeModels()
    models.installed_names = {"qwen3:8b"}
    with pytest.raises(LLMError):
        r.pick(models)
    models.installed_names = None
    models.fit = Fit(ok=False, loaded=False, reason="no room")
    with pytest.raises(LLMError):
        r.pick(models)


def test_pictures_are_sent_to_ollama_as_base64() -> None:
    sent = _message(ChatMessage(role="user", content="Read this receipt.", images=(PICTURE,)))
    assert sent["images"] == [base64.b64encode(PICTURE).decode("ascii")]
    assert "images" not in _message(ChatMessage(role="user", content="hi"))


def test_money_reads_like_dollars() -> None:
    assert r.money(123456) == "$1,234.56"
    assert r.money(-5) == "-$0.05"


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"total": None}, "The total is missing."),
        ({"currency": "USD"}, "This receipt is in USD, not CAD. Amounts aren't converted."),
        ({"date": None}, "The date is missing."),
        ({"date": "2027-02-01"}, "The date is in the future"),
        ({"date": "2020-01-01"}, "more than two years ago"),
        ({"hst": 50}, "Both GST and HST"),
        ({"total": 2500}, "add up to $21.00, not the total of $25.00"),
        ({"items": (r.Item("Apples", 850),)}, "The items add up to $8.50, not the subtotal"),
    ],
)
def test_what_doesnt_add_up_is_flagged(changes: dict[str, object], expected: str) -> None:
    found = r.warnings(_fields(**changes), TODAY)
    assert any(expected in warning for warning in found), found


def test_a_cent_or_two_of_rounding_isnt_flagged() -> None:
    assert r.warnings(_fields(total=2102), TODAY) == []
    assert r.warnings(_fields(items=(r.Item("Apples", 850), r.Item("Bread", 1154))), TODAY) == []
    assert r.warnings(_fields(date=(TODAY - dt.timedelta(days=700)).isoformat()), TODAY) == []
