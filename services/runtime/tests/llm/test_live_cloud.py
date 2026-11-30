"""Against the real Groq and Gemini. Off unless SYRION_CLOUD_TESTS=1 (never in CI).

It reads the keys from this account's Credential Manager (``syrion keys set``) and never changes
them. Each test sends only the fixed sentence below, never anything of the owner's, and asks for a
few tokens, so it spends a tiny part of the free daily quota. It calls the providers directly: in
the runtime the router refuses every cloud request until approval cards exist (Phase 4b).
"""

from __future__ import annotations

import os
import sys

import pytest

from syrion_runtime import credentials
from syrion_runtime.llm import (
    ChatMessage,
    ChatRequest,
    GeminiProvider,
    GroqProvider,
    LLMError,
    ModelRegistry,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("SYRION_CLOUD_TESTS") != "1" or sys.platform != "win32",
    reason="set SYRION_CLOUD_TESTS=1 on Windows, with keys set, to run",
)

FIXED_PROMPT = "Reply with the single word: ok"


@pytest.mark.parametrize(
    ("cls", "model"),
    [(GroqProvider, "openai/gpt-oss-20b"), (GeminiProvider, "gemini-3.5-flash-lite")],
)
def test_a_fixed_prompt_gets_a_reply(
    cls: type[GroqProvider] | type[GeminiProvider], model: str
) -> None:
    keys = credentials.WindowsKeyStore()  # type: ignore[attr-defined]
    provider = cls(keys)
    if not provider.health().ok:
        pytest.skip(f"no {provider.label} key: syrion keys set {provider.name}")
    request = ChatRequest(
        messages=(ChatMessage(role="user", content=FIXED_PROMPT),), model=model, max_tokens=256
    )
    try:
        chunks = list(provider.stream(ModelRegistry().get(model), request))
    except LLMError as error:
        if error.code == "rate_limited":
            pytest.skip(error.detail)
        raise
    reply = "".join(c.content for c in chunks).lower()
    assert "ok" in reply
    assert chunks[-1].done
    assert chunks[-1].usage.prompt_tokens > 0
