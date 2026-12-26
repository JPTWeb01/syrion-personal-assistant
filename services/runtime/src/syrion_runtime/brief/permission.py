"""The brief's standing permission (ADR-0036): what the morning brief may read, for 90 days.

Like Chat search's switches (ADR-0033): one ``runtime_meta`` row each, ``brief.<name>``; turning
one on needs a fresh passkey assertion on the PC and lasts 90 days; turning one off is always
allowed; every change is audited as ``brief.enabled``, ``brief.disabled`` or ``brief.expired``.

``jobs`` needs the Job Finder source on, ``inbox``, ``projects`` and ``deadlines`` the vault
source. ``websites`` (ADR-0039) needs no source: it reads Syrion's own record of the last
check of each ticked site. ``review`` (ADR-0040) needs the code source: it shows each project's
name and commit count from this week's review on the Notes page, kept in memory.
``applications`` (ADR-0041) needs the vault source: it counts the application notes in
``02_Areas/Career/Applications`` by status, never naming a company or a role. ``study``
(ADR-0042) needs the Job Finder source: it shows the topic names of this week's study plan on the
Applications page, kept in memory. ``repos`` (ADR-0046) needs the code source: it shows the
names and counts of the repositories that need a look from today's check on the Developer page,
kept in memory, never a branch or a file name. ``mail`` (ADR-0064) needs the Mail source: it
counts the last 24 hours' mail (Suspicious, Caution, needing a reply, bills) and, on the PC only,
lists the subjects of mail needing a reply or a bill, never a Suspicious one. ``phone`` says
whether the brief is shown on a paired phone too.
"""

from __future__ import annotations

from typing import ClassVar, Literal

from syrion_runtime.search.permission import SearchSwitch, StandingPermission

BriefName = Literal[
    "jobs",
    "inbox",
    "projects",
    "deadlines",
    "websites",
    "review",
    "applications",
    "study",
    "repos",
    "mail",
    "phone",
]
SECTIONS: tuple[str, ...] = (
    "jobs",
    "inbox",
    "projects",
    "deadlines",
    "websites",
    "review",
    "applications",
    "study",
    "repos",
    "mail",
)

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
            "websites",
            "Websites",
            "The brief may show the last check of the sites ticked on the Websites page",
        ),
        SearchSwitch(
            "review",
            "Projects this week",
            "The brief may show each project's name and commit count from this week's review",
        ),
        SearchSwitch(
            "applications",
            "Applications",
            "The brief may count your application notes by status, never naming a company",
        ),
        SearchSwitch(
            "study",
            "Study this week",
            "The brief may show the topic names of this week's study plan",
        ),
        SearchSwitch(
            "repos",
            "Repos needing attention",
            "The brief may show the names and counts of repositories with unfinished work from "
            "today's check",
        ),
        SearchSwitch(
            "mail",
            "Mail",
            "The brief may count the last day's mail and, on this PC only, list the subjects of "
            "mail needing a reply or a bill",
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
        "review": "code",
        "applications": "vault",
        "study": "jobs",
        "repos": "code",
        "mail": "mail",
    }
    ENABLE_TYPE = "syrion.brief.enable"

    def allowed_sections(self) -> dict[str, bool]:
        states = {s.switch.name: s.on for s in self.states()}
        return {name: states[name] for name in (*SECTIONS, "phone")}
