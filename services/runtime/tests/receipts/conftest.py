"""Pictures and fake local models for the Receipts tests (ADR-0065)."""

from __future__ import annotations

import datetime as dt
import io
import json
from collections.abc import Callable

import pytest
from PIL import Image
from sqlalchemy import Engine

from syrion_runtime.llm import ChatRequest, ModelRegistry, ModelSpec
from syrion_runtime.llm.guard import Fit
from syrion_runtime.llm.types import ChatResult
from syrion_runtime.receipts.service import ReceiptsService
from tests.tools.conftest import base, data_dir, engine

__all__ = ["base", "data_dir", "engine"]

NOW = 1_800_000_000
TODAY = dt.date(2026, 12, 27)
FITS = Fit(ok=True, loaded=False, reason="fits")

GOOD = {
    "merchant": "Corner Grocer",
    "date": "2026-12-20",
    "currency": "CAD",
    "subtotal": 20.0,
    "gst": 1.0,
    "pst": None,
    "hst": None,
    "tip": None,
    "total": 21.0,
    "payment": "debit",
    "category": "groceries",
    "items": [{"name": "Apples", "amount": 8.5}, {"name": "Bread", "amount": 11.5}],
}


def photo(
    width: int = 600,
    height: int = 900,
    *,
    fmt: str = "JPEG",
    mode: str = "RGB",
    color: tuple[int, ...] = (200, 30, 30),
    exif: Image.Exif | None = None,
) -> bytes:
    picture = Image.new(mode, (width, height), color)
    buffer = io.BytesIO()
    if exif is not None:
        picture.save(buffer, fmt, exif=exif)
    else:
        picture.save(buffer, fmt)
    return buffer.getvalue()


class FakeModels:
    """Local models that answer with what the test sets, or a good reading."""

    def __init__(self) -> None:
        self.registry = ModelRegistry()
        self.answers: list[str | Exception] = []
        self.requests: list[ChatRequest] = []
        self.fit = FITS
        self.installed_names: set[str] | None = None

    def installed(self) -> set[str] | None:
        return self.installed_names

    def assess(self, specs: list[ModelSpec]) -> dict[str, Fit]:
        return {s.name: self.fit for s in specs}

    def chat(self, request: ChatRequest) -> ChatResult:
        self.requests.append(request)
        answer = self.answers.pop(0) if self.answers else json.dumps(GOOD)
        if isinstance(answer, Exception):
            raise answer
        return ChatResult(model=request.model or "", provider="ollama", content=answer)


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> int:
        return self.now


MakeService = Callable[..., ReceiptsService]


@pytest.fixture
def models() -> FakeModels:
    return FakeModels()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def stopped() -> list[bool]:
    return [False]


@pytest.fixture
def make_service(
    engine: Engine, models: FakeModels, clock: Clock, stopped: list[bool]
) -> MakeService:
    def make(*, with_models: bool = True) -> ReceiptsService:
        return ReceiptsService(
            engine,
            stopped=lambda: stopped[0],
            models=models if with_models else None,
            clock=clock,
            today=lambda: TODAY,
        )

    return make
