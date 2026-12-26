"""What an answer was given (ADR-0033): stored with the answer and shown under it.

Only where each passage came from is kept, never its text, so turning a source's search off and
forgetting its passages leaves no copy of them in the chat history.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass

MAX_CITATIONS = 12


@dataclass(frozen=True, slots=True)
class Citation:
    n: int  # the SOURCE number the model saw
    source: str  # "vault", "chats", "jobs", "code" or "mail"
    # The note's path in the vault, the conversation's id, "match/<id>" and so on, or
    # "<repo>:<path in the repository>".
    path: str
    heading: str


def citations_json(citations: Sequence[Citation]) -> str | None:
    if not citations:
        return None
    return json.dumps(
        [
            {"n": c.n, "source": c.source, "path": c.path, "heading": c.heading}
            for c in citations[:MAX_CITATIONS]
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def citations_from_json(raw: str | None) -> tuple[Citation, ...]:
    if not raw:
        return ()
    try:
        data = json.loads(raw)
        return tuple(
            Citation(int(d["n"]), str(d["source"]), str(d["path"]), str(d["heading"]))
            for d in data[:MAX_CITATIONS]
        )
    except (ValueError, TypeError, KeyError):
        return ()
