"""The Research agent (ADR-0048, part 7h): a question answered from your own notes first.

It runs in-process like the other agents (SECURITY §4: no HTTP route proposes or executes).
Asking reads under the standing Chat search switches, as Chat does (ADR-0033), so it needs no
card: Chat search finds the passages, only the local model reads them, and nothing leaves the PC.

It may propose two things and nothing else (S-08):
- ``cloud.chat`` with the question alone, never the passages or the local answer, when the owner
  asks the cloud too. The card is the chat's own (ADR-0022): every message shown in full, its
  classification, its cost, approved by passkey, sent once. The cloud answers from its own
  knowledge; it doesn't browse the web.
- ``obsidian.create_note`` to save the last answer in ``04_Resources/Research``, never
  overwriting. The folder must already be there: Syrion never makes folders.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime
from typing import Any

from syrion_runtime.chat.cloud import CloudChat
from syrion_runtime.gateway import (
    ApprovalError,
    ApprovalStatus,
    OperationProposal,
    PendingApproval,
    PermissionGateway,
)
from syrion_runtime.llm.errors import LLMError
from syrion_runtime.project_refresh import DraftRefused, DraftRouter, check_local
from syrion_runtime.research import (
    BUDGET_CHARS,
    RESEARCH_FOLDER,
    CloudAnswer,
    Research,
    build_request,
    clean_answer,
    clean_question,
    research_note,
    research_path,
    sources_of,
)
from syrion_runtime.search.indexer import Activity, VaultReader
from syrion_runtime.search.retrieve import Retrieval, Retriever
from syrion_runtime.tools.cloud import TOOL as CLOUD_TOOL
from syrion_runtime.tools.notes import CREATE_TOOL, NoteRefused, check_create
from syrion_runtime.tools.vault import VaultStore

AGENT_ID = "research"
PC_ONLY = " Approve it on this PC; a phone can't approve research notes."


class ResearchRefused(NoteRefused):
    """A research request refused: same stable codes and quoting rules as the note tools."""


def _local_today() -> date:
    return datetime.now().astimezone().date()


class ResearchAgent:
    def __init__(
        self,
        gateway: PermissionGateway,
        vaults: VaultStore,
        vault_reader: VaultReader,
        cloud: CloudChat,
        *,
        stopped: Callable[[], bool] = lambda: False,
        today: Callable[[], date] = _local_today,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._gateway = gateway
        self._vaults = vaults
        self._reader = vault_reader
        self._cloud = cloud
        self._stopped = stopped
        self._today = today
        self._clock = clock
        self._lock = threading.Lock()
        self._router: DraftRouter | None = None
        self._retriever: Retriever | None = None
        self._activity: Activity | None = None
        self._kept: Research | None = None
        # The question each waiting cloud card was made for, by its asked_at.
        self._asked: dict[str, int] = {}

    def attach(
        self, router: DraftRouter, retriever: Retriever | None, activity: Activity | None
    ) -> None:
        """The local AI's router (only the local model answers) and Chat search."""
        self._router = router
        self._retriever = retriever
        self._activity = activity

    # -- asking: no card, nothing leaves the PC -------------------------------------------------

    def ask(self, question: object) -> dict[str, Any]:
        if self._stopped():
            raise ResearchRefused("stopped", "Syrion is stopped; resume it first")
        asked = clean_question(question)
        if not asked:
            raise ResearchRefused("empty_question", "type a question")
        retrieval = self._search(asked)
        if retrieval.note == "off":
            raise ResearchRefused("search_off", "turn on a source in Settings → Chat search")
        answer, fallback = "", None
        if retrieval.found:
            answer, fallback = self._answer(asked, retrieval)
        research = Research(
            question=asked,
            day=self._today(),
            asked_at=int(self._clock()),
            answer=answer,
            sources=sources_of(retrieval),
            note=retrieval.note,
            fallback=fallback,
        )
        with self._lock:
            self._kept = research
        return research.public()

    def _search(self, question: str) -> Retrieval:
        if self._retriever is None:
            return Retrieval(note="off")
        retrieve = self._retriever.retrieve
        if self._activity is None:
            return retrieve(
                question,
                budget_chars=BUDGET_CHARS,
                remote=False,
                conversation_id=None,
                actor=f"agent:{AGENT_ID}",
            )
        with self._activity.replying():  # no index pass in the middle of a search
            return retrieve(
                question,
                budget_chars=BUDGET_CHARS,
                remote=False,
                conversation_id=None,
                actor=f"agent:{AGENT_ID}",
            )

    def _answer(self, question: str, retrieval: Retrieval) -> tuple[str, str | None]:
        if self._router is None:
            return "", "no_model"
        try:
            check_local(self._router)
            result = self._router.chat(build_request(question, retrieval))
        except DraftRefused as refused:
            return "", refused.code
        except LLMError as error:
            return "", error.code
        answer = clean_answer(result.content)
        return (answer, None) if answer else ("", "no_answer")

    def kept(self) -> dict[str, Any] | None:
        with self._lock:
            return None if self._kept is None else self._kept.public()

    def _last(self) -> Research:
        with self._lock:
            kept = self._kept
        if kept is None:
            raise ResearchRefused("not_asked", "ask a question first")
        return kept

    # -- proposals ------------------------------------------------------------------------------

    def propose_cloud(self, model: str, public: bool) -> PendingApproval:
        """The chat's own cloud card, carrying the last question and nothing else."""
        research = self._last()
        if self._router is None:
            raise ResearchRefused("no_model", "the local AI isn't running")
        spec = self._router.registry.get(model)
        proposal = self._cloud.propose(
            spec=spec,
            history=(),
            new_message=research.question,
            classification="PUBLIC" if public else "PRIVATE",
            history_mode="new",
            conversation_id=None,
        )
        with self._lock:
            self._asked[proposal.pending.approval_id] = research.asked_at
        return proposal.pending

    def propose_save(self) -> PendingApproval:
        """Save the last answer as a new note in 04_Resources/Research; never overwrites."""
        research = self._last()
        vault = self._vaults.get()
        if vault is None:
            raise ResearchRefused("no_vault", "run `syrion vault set PATH` at the PC")
        if self._reader.vault() is None:
            raise ResearchRefused("source_off", "the vault is switched off in Settings")
        folder = self._reader.absolute(vault, RESEARCH_FOLDER)
        if (
            folder is None
            or not os.path.isdir(folder)
            or self._reader.folder_notes(vault, RESEARCH_FOLDER) is None
        ):
            raise ResearchRefused(
                "no_research_folder", f"create the {RESEARCH_FOLDER} folder first"
            )
        relative = research_path(research)
        target = self._reader.absolute(vault, relative)
        if target is None:
            raise ResearchRefused("invalid_path", "the question doesn't make a usable note name")
        text = research_note(research)
        check_create({"text": text})
        lines = text.count("\n")
        return self._gateway.propose(
            OperationProposal(
                agent_id=AGENT_ID,
                tool=CREATE_TOOL,
                target=target,
                params={"text": text},
                scope=f"Save your research: a new note {relative}",
                data_read="Nothing",
                data_written_or_sent=(
                    f"A new note in your vault with the text shown ({lines} lines): the question, "
                    "the answers and the paths of the passages used. Nothing leaves the PC, but "
                    "Syncthing copies the note to your phone."
                ),
                destination=f"{relative} in your vault",
                expected_result=f"New research note {relative}",
                risks=(
                    "None beyond the new note. It is refused if a note with that name exists, so "
                    "nothing is overwritten." + PC_ONLY
                ),
            )
        )

    # -- what runs once approved ---------------------------------------------------------------

    def status(self, pending: PendingApproval) -> tuple[ApprovalStatus, datetime] | None:
        record = self._gateway.get(pending.approval_id)
        return None if record is None else (record.status, record.expires_at)

    def execute(self, pending: PendingApproval) -> dict[str, Any]:
        if pending.operation.tool != CLOUD_TOOL:
            return self._gateway.execute(pending.approval_id, pending.operation_hash, AGENT_ID)
        with self._lock:
            asked_at = self._asked.pop(pending.approval_id, None)
        model = str(pending.operation.params.get("model", ""))
        parts: list[str] = []
        code: str | None = None
        try:
            for chunk in self._cloud.send(pending):
                parts.append(chunk.content)
        except ApprovalError:
            raise  # nothing was sent; the gateway audited the refusal
        except Exception as error:  # noqa: BLE001 - what was sent stays sent; say how it ended
            code = str(getattr(error, "code", "") or "tool_error")[:64]
        answer = CloudAnswer(model, clean_answer("".join(parts)), code)
        with self._lock:
            if self._kept is not None and self._kept.asked_at == asked_at:
                self._kept = replace(self._kept, cloud=answer)
            kept = self._kept
        return {"research": kept.public() if kept is not None else None}

    def cancel(self, pending: PendingApproval, reason: str, *, actor: str) -> None:
        with self._lock:
            self._asked.pop(pending.approval_id, None)
        self._gateway.cancel(pending.approval_id, reason, actor=actor)
