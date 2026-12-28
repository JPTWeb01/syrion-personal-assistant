"""The agent registry (ADR-0036): every agent Syrion runs and the tools it may propose.

Deny by default: the gateway refuses a proposal (``not_allowed``) from an agent that isn't here,
or for a tool that isn't in that agent's allowlist, and checks again before an approved operation
runs. A subagent has an id of its own (``jobs.helper``), so it is unknown here until it is added
with its own allowlist, and it can never use its parent's approval (S-08, S-13).

The risk tier and the approval still come from the tool and the owner; an allowlist only narrows
what an agent may ask for.
"""

from __future__ import annotations

from dataclasses import dataclass

from syrion_runtime.calendar_agent.tools import ADD_TOOL as CALENDAR_ADD
from syrion_runtime.calendar_agent.tools import REMOVE_TOOL as CALENDAR_REMOVE
from syrion_runtime.tools.career import TOOL as CAREER_READ
from syrion_runtime.tools.cloud import TOOL as CLOUD_CHAT
from syrion_runtime.tools.interview_prep import STACK_TOOL as CAREER_STACK_PREP
from syrion_runtime.tools.interview_prep import TOOL as CAREER_PREP
from syrion_runtime.tools.job_finder import TOOL as JOBFINDER_READ
from syrion_runtime.tools.job_finder_run import TOOL as JOBFINDER_RUN
from syrion_runtime.tools.notes import (
    CREATE_TOOL,
    EDIT_TOOL,
    MOVE_TOOL,
    READ_INBOX_TOOL,
    READ_TOOL,
    SEARCH_TOOL,
)
from syrion_runtime.tools.project_repo import TOOL as PROJECTS_READ_REPO
from syrion_runtime.tools.project_review import TOOL as PROJECTS_REVIEW
from syrion_runtime.tools.repo_status import TOOL as DEVELOPER_REPO_STATUS
from syrion_runtime.tools.study_gaps import TOOL as CAREER_GAPS
from syrion_runtime.tools.study_progress import TOOL as LEARNING_READ_STUDY
from syrion_runtime.tools.tasks import TOOL as PRODUCTIVITY_READ_TASKS


@dataclass(frozen=True, slots=True)
class AgentSpec:
    id: str
    name: str
    description: str
    tools: frozenset[str]  # what it may propose through the gateway
    reads: tuple[str, ...] = ()  # what it reads under a standing permission instead


AGENTS: tuple[AgentSpec, ...] = (
    AgentSpec(
        "chat",
        "Chat",
        "Answers you with a local model; sends a message to a cloud model only after you "
        "approve it",
        frozenset({CLOUD_CHAT}),
        reads=("Chat search switches",),
    ),
    AgentSpec(
        "notes",
        "Notes",
        "Reads, searches and proposes changes to your vault notes, suggests folders for the "
        "phone inbox, reads a project's repository to refresh its note, and reviews the "
        "week's commits across your projects",
        frozenset(
            {
                READ_TOOL,
                SEARCH_TOOL,
                CREATE_TOOL,
                EDIT_TOOL,
                MOVE_TOOL,
                READ_INBOX_TOOL,
                PROJECTS_READ_REPO,
                PROJECTS_REVIEW,
            }
        ),
    ),
    AgentSpec(
        "jobs",
        "Jobs",
        "Reads Job Finder's newest results from GitHub after you approve it, and starts a fresh "
        "Job Finder run there after you approve that on this PC; never applies",
        frozenset({JOBFINDER_READ, JOBFINDER_RUN}),
    ),
    AgentSpec(
        "career",
        "Career",
        "Tracks your job applications as notes in 02_Areas/Career/Applications: logs one you "
        "applied to and changes its status after you approve it on this PC, and plans a week of "
        "study from Job Finder's gaps with the local model only, and gathers an interview's prep "
        "from Job Finder's research, or the stack you type, and your project notes. Never applies",
        frozenset(
            {CAREER_READ, CAREER_GAPS, CAREER_PREP, CAREER_STACK_PREP, CREATE_TOOL, EDIT_TOOL}
        ),
    ),
    AgentSpec(
        "developer",
        "Developer",
        "Checks the state of the repositories your project notes name, after you approve it on "
        "this PC: branch, changed and untracked file counts, unpushed commits, stashes and extra "
        "worktrees, read offline through git. Changes nothing",
        frozenset({DEVELOPER_REPO_STATUS}),
    ),
    AgentSpec(
        "productivity",
        "Productivity",
        "Gathers the Next list of each project note on the Tasks page after you approve it on "
        "this PC, and moves an item you mark done to the note's Done list after you approve that "
        "edit. Nothing else in a note is changed",
        frozenset({PRODUCTIVITY_READ_TASKS, EDIT_TOOL}),
    ),
    AgentSpec(
        "research",
        "Research",
        "Answers a question from your own notes and chats with the local model, citing them; "
        "sends only the question to a cloud model after you approve it, and saves an answer as "
        "a note in 04_Resources/Research after you approve that on this PC",
        frozenset({CLOUD_CHAT, CREATE_TOOL}),
        reads=("Chat search switches",),
    ),
    AgentSpec(
        "insights",
        "Business Intelligence",
        "Counts the last 7 days from Syrion's own records: website uptime and response times, "
        "model use, cards by agent, tasks done, applications by status and commits per project; "
        "saves them as a note in 04_Reviews after you approve it on this PC",
        frozenset({CREATE_TOOL}),
        reads=("Syrion's own records",),
    ),
    AgentSpec(
        "learning",
        "Learning",
        "Shows how far you are through each study plan in 02_Areas/Career/Study and ticks a step "
        "after you approve it on this PC, and quizzes you on a note you pick with the local model "
        "only. Writes nothing for the quiz",
        frozenset({LEARNING_READ_STUDY, EDIT_TOOL, READ_TOOL}),
    ),
    AgentSpec(
        "brief",
        "Morning brief",
        "Puts together your day: new job matches, notes waiting in the phone inbox, each "
        "project's next step and how your applications stand. Proposes nothing",
        frozenset(),
        reads=("Morning brief switches",),
    ),
    AgentSpec(
        "mail",
        "Mail",
        "Reads the decoy Gmail account every 15 minutes while the Mail source is on, flags "
        "suspicious mail with its reasons, and sorts and summarises the rest with a local model "
        "only. Read-only: never sends, deletes, opens a link or downloads an attachment",
        frozenset(),
        reads=("Mail source",),
    ),
    AgentSpec(
        "receipts",
        "Receipts",
        "Reads the receipts you upload on the PC or your phone with a local vision model only, "
        "fills in the shop, date, taxes and total in Canadian dollars, and flags anything that "
        "doesn't add up. Nothing counts until you check and confirm it",
        frozenset(),
        reads=("Uploaded receipts",),
    ),
    AgentSpec(
        "expenses",
        "Expenses",
        "Adds up your confirmed receipts in Canadian dollars by day, week, pay period or month, "
        "by category, against a budget if you set one. It only counts; it never changes a receipt",
        frozenset(),
        reads=("Confirmed receipts",),
    ),
    AgentSpec(
        "calendar",
        "Calendar",
        "Suggests events from what you type on the Calendar page or in Chat, warns of clashes, "
        "and adds each one to the Syrion calendar in your decoy Google account only after you "
        "approve its card",
        frozenset({CALENDAR_ADD, CALENDAR_REMOVE}),
        reads=("Free/busy times of the calendars the decoy can see",),
    ),
)


class AgentRegistry:
    def __init__(self, agents: tuple[AgentSpec, ...] = AGENTS) -> None:
        self._agents: dict[str, AgentSpec] = {}
        for agent in agents:
            if agent.id in self._agents:
                raise ValueError(f"agent {agent.id!r} registered twice")
            self._agents[agent.id] = agent

    def get(self, agent_id: str) -> AgentSpec | None:
        return self._agents.get(agent_id)

    def all(self) -> list[AgentSpec]:
        return list(self._agents.values())

    def allows(self, agent_id: str, tool: str) -> bool:
        agent = self._agents.get(agent_id)
        return agent is not None and tool in agent.tools
