"""LangSmith tracing stays off (ADR-0036).

LangGraph brings LangChain's tracing client, LangSmith, which sends every run to LangChain's cloud
when tracing is switched on in the environment. Syrion never wants that: what its agents read is
the owner's private data. ``force_tracing_off`` sets every switch LangSmith reads to off and
removes any LangSmith or LangChain key from this process, so even a stray setting can't send a
trace. It runs when the runtime starts and again before each graph is built.
"""

from __future__ import annotations

import os

OFF = {
    "LANGSMITH_TRACING": "false",
    "LANGSMITH_TRACING_V2": "false",
    "LANGCHAIN_TRACING": "false",
    "LANGCHAIN_TRACING_V2": "false",
    "LANGSMITH_OTEL_ENABLED": "false",
}
KEYS = ("LANGSMITH_API_KEY", "LANGCHAIN_API_KEY", "LANGSMITH_ENDPOINT", "LANGCHAIN_ENDPOINT")


def force_tracing_off() -> None:
    for name, value in OFF.items():
        os.environ[name] = value
    for name in KEYS:
        os.environ.pop(name, None)
