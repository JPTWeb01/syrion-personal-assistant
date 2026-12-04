"""The morning brief on a paired phone (ADR-0036), as one sealed message.

The phone asks with ``brief.get {refresh?}``; the PC answers with the same brief the dashboard
shows, only while the brief's ``phone`` switch is on (``phone_off``). It is cut down to fit one
message under the relay's limit: project items first, then inbox names, then job matches, then
deadlines, then websites, then this week's projects, then study topics, then repos needing
attention, and says so with ``trimmed``. The Applications section is counts only, so it is
never cut.
"""

from __future__ import annotations

import copy
import json
from typing import Any

from syrion_runtime.brief.service import BriefRefused, BriefService
from syrion_runtime.relay_client.jobs import PAGE_BYTES, RemoteJobsError


def _size(value: object) -> int:
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def fit(brief: dict[str, Any], limit: int = PAGE_BYTES) -> dict[str, Any]:
    if _size(brief) <= limit:
        return {**brief, "trimmed": False}
    out = copy.deepcopy(brief)
    for section, key in (
        ("projects", "items"),
        ("inbox", "notes"),
        ("jobs", "top"),
        ("deadlines", "items"),
        ("websites", "items"),
        ("review", "items"),
        ("study", "topics"),
        ("repos", "items"),
    ):
        items = out.get(section, {}).get(key)
        while isinstance(items, list) and items and _size(out) > limit:
            items.pop()
    return {**out, "trimmed": True}


class RemoteBrief:
    def __init__(self, service: BriefService) -> None:
        self._service = service

    def get(self, refresh: object) -> dict[str, Any]:
        try:
            brief = self._service.get(refresh=refresh is True, remote=True)
        except BriefRefused as refused:
            raise RemoteJobsError(refused.code) from None
        return {"brief": fit(brief)}
