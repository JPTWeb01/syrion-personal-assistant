"""The brief's standing permission (ADR-0036): what the morning brief may read, for 90 days.

Like Chat search's switches (ADR-0033): one ``runtime_meta`` row each, ``brief.<name>``; turning
one on needs a fresh passkey assertion on the PC and lasts 90 days; turning one off is always
allowed; every change is audited as ``brief.enabled``, ``brief.disabled`` or ``brief.expired``.

``jobs`` needs the Job Finder source on, ``inbox``, ``projects`` and ``deadlines`` the vault
source. ``phone`` says whether the brief is shown on a paired phone too.
"""

from __future__ import annotations

from typing import ClassVar, Literal

from syrion_runtime.search.permission import SearchSwitch, StandingPermission

BriefName = Literal["jobs", "inbox", "projects", "deadlines", "phone"]
SECTIONS: tuple[str, ...] = ("jobs", "inbox", "projects", "deadlines")

SWITCHES: dict[str, SearchSwitch] = {
    s.name: s
    for s in (
        SearchSwitch(
            "jobs",
            "Job Finder",
            "The brief may read the new matches from Job Finder's last fetched results",
        ),
        SearchSwitch(
            "inbox",
            "Phone inbox",
            "The brief may list the notes waiting in 00_Inbox/Mobile",
        ),
        SearchSwitch(
            "projects",
            "Project notes",
            "The brief may read the first Next item of each note in 03_Projects",
        ),
        SearchSwitch(
            "deadlines",
            "Deadlines",
            "The brief may read the dates and names in 02_Areas/Renewals.md, never amounts",
        ),
        SearchSwitch(
            "phone",
            "Also on my phone",
            "A paired phone may show the brief through the relay",
        ),
    )
}


class BriefPermission(StandingPermission):
    PREFIX = "brief"
    SWITCHES = SWITCHES
    NEEDS: ClassVar[dict[str, str]] = {
        "jobs": "jobs",
        "inbox": "vault",
        "projects": "vault",
        "deadlines": "vault",
    }
    ENABLE_TYPE = "syrion.brief.enable"

    def allowed_sections(self) -> dict[str, bool]:
        states = {s.switch.name: s.on for s in self.states()}
        return {name: states[name] for name in (*SECTIONS, "phone")}
