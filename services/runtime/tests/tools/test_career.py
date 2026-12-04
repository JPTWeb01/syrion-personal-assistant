"""The application tracker (ADR-0041): its notes, its read tool, the career agent and the brief."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from syrion_runtime.agents.registry import AgentRegistry
from syrion_runtime.career_agent import AGENT_ID, CareerAgent
from syrion_runtime.gateway import ExecutionError, PermissionGateway, ProposalError, ToolRegistry
from syrion_runtime.search.indexer import VaultReader
from syrion_runtime.sources import Sources
from syrion_runtime.tools.career import (
    FOLDER,
    FOLLOW_UP_DAYS,
    TOOL,
    Application,
    CareerRefused,
    application_note,
    applications_section,
    career_tools,
    check_new,
    file_name,
    parse_application,
    status_edits,
)
from syrion_runtime.tools.note_backups import NoteBackups
from syrion_runtime.tools.notes import note_tools
from syrion_runtime.tools.paths import PathPolicy
from syrion_runtime.tools.roots import RootStore
from syrion_runtime.tools.vault import VaultStore
from tests.gateway.support import FakeClock, FakeVerifier, evidence_for
from tests.search.conftest import sources

from .conftest import file_proposal

__all__ = ["sources"]

TODAY = date(2026, 12, 3)
OLD = (TODAY - timedelta(days=FOLLOW_UP_DAYS)).isoformat()

ACME = f"""---
type: application
company: "Acme"
role: "Backend Developer"
status: applied
applied: {OLD}
updated: {OLD}
link: "https://jobs.example/acme"
job_id: "job-1"
---
# Backend Developer at Acme

## Notes
- Salary 90k, spoke to Dana
"""


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def career_vault(vault: Path) -> Path:
    folder = vault / "02_Areas" / "Career" / "Applications"
    _write(folder / "Acme - Backend Developer.md", ACME)
    _write(
        folder / "Globex - QA.md",
        "---\ncompany: Globex\nrole: QA\nstatus: Interview\napplied: 2026-12-01\n---\n",
    )
    _write(folder / "Odd.md", "---\nstatus: ghosted\n---\nno company line\n")
    _write(folder / "Secret.md", "---\nclassification: restricted\nstatus: offer\n---\n")
    _write(folder / "Old" / "Nested.md", "---\nstatus: offer\n---\n")
    return vault


@pytest.fixture
def vaults(engine: Engine, store: RootStore, career_vault: Path) -> VaultStore:
    vaults = VaultStore(engine, store)
    vaults.set(career_vault)
    return vaults


@pytest.fixture
def reader(store: RootStore, vaults: VaultStore, sources: Sources) -> VaultReader:
    return VaultReader(PathPolicy(store.views, protected=store.protected), vaults, sources)


@pytest.fixture
def backups(data_dir: Path) -> NoteBackups:
    return NoteBackups(data_dir)


@pytest.fixture
def gateway(
    engine: Engine,
    store: RootStore,
    vaults: VaultStore,
    sources: Sources,
    reader: VaultReader,
    backups: NoteBackups,
) -> PermissionGateway:
    policy = PathPolicy(store.views, protected=store.protected)
    return PermissionGateway(
        engine,
        registry=ToolRegistry(
            [
                *career_tools(vaults, reader, today=lambda: TODAY),
                *note_tools(policy, vaults, sources, backups),
            ]
        ),
        verifier=FakeVerifier(),
        clock=FakeClock(),
        agents=AgentRegistry(),
    )


@pytest.fixture
def agent(
    gateway: PermissionGateway, vaults: VaultStore, reader: VaultReader, backups: NoteBackups
) -> CareerAgent:
    return CareerAgent(gateway, vaults, reader, backups, today=lambda: TODAY)


def _run(gateway: PermissionGateway, agent: CareerAgent, pending: Any) -> dict[str, Any]:
    gateway.approve(
        pending.approval_id, pending.operation_hash, evidence_for(pending.operation_hash)
    )
    return agent.execute(pending)


def _folder(vault: Path) -> Path:
    return vault / "02_Areas" / "Career" / "Applications"


# -- the notes ----------------------------------------------------------------------------------


def test_an_application_note_is_parsed_from_its_frontmatter_only() -> None:
    application = parse_application(f"{FOLDER}/Acme - Backend Developer.md", "a" * 64, ACME)
    assert application.company == "Acme"
    assert application.role == "Backend Developer"
    assert application.status == "applied"
    assert application.link == "https://jobs.example/acme"
    assert application.job_id == "job-1"
    assert application.status_line == "status: applied"
    assert application.follow_up(TODAY) is True
    assert application.follow_up(TODAY - timedelta(days=1)) is False
    assert "Dana" not in json.dumps(application.public(TODAY))


def test_odd_values_are_cleaned() -> None:
    text = (
        '---\ncompany: "Evil‮ Corp"\nrole: Dev\nstatus: Offer\n'
        'applied: 2026-13-45\nlink: "javascript:alert(1)"\n---\n'
    )
    application = parse_application(f"{FOLDER}/x.md", "a" * 64, text)
    assert application.company == "Evil Corp"
    assert application.status == "offer"
    assert application.applied is None
    assert application.link is None
    unknown = parse_application(f"{FOLDER}/Odd.md", "a" * 64, "---\nstatus: ghosted\n---\n")
    assert unknown.status == "other"
    assert unknown.role == "Odd"  # the note's name when there is no role line


def test_a_new_note_is_safe_whatever_was_typed() -> None:
    new = check_new(
        company='Ac"me [[Home]]',
        role="Dev/Ops: Lead?",
        applied=TODAY.isoformat(),
        link="https://jobs.example/1",
        location="Ottawa",
        score=81,
        job_id="job-9",
        today=TODAY,
    )
    path, text = application_note(new)
    assert path == f"{FOLDER}/Ac me Home - Dev Ops Lead.md"
    assert 'company: "Ac\'me [[Home]]"' in text
    assert '# Dev/Ops: Lead? at Ac"me [ [Home]]' in text
    assert "status: applied" in text
    assert "score: 81" in text
    assert "source: Job Finder" in text
    assert text.endswith("## Notes\n")
    reparsed = parse_application(path, "a" * 64, text)
    assert (reparsed.company, reparsed.role, reparsed.job_id) == (
        "Ac'me [[Home]]",
        "Dev/Ops: Lead?",
        "job-9",
    )


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"company": ""}, "invalid_params"),
        ({"applied": "03/12/2026"}, "invalid_params"),
        ({"applied": (TODAY + timedelta(days=1)).isoformat()}, "invalid_date"),
        ({"applied": "2024-01-01"}, "invalid_date"),
        ({"link": "http://jobs.example"}, "invalid_link"),
        ({"score": 101}, "invalid_params"),
    ],
)
def test_bad_fields_are_refused(fields: dict[str, Any], code: str) -> None:
    values: dict[str, Any] = {
        "company": "Acme",
        "role": "Dev",
        "applied": TODAY.isoformat(),
        "link": None,
        "location": "",
        "score": None,
        "job_id": "",
    }
    with pytest.raises(CareerRefused) as refused:
        check_new(**(values | fields), today=TODAY)
    assert refused.value.code == code


def test_a_name_with_nothing_left_is_refused() -> None:
    with pytest.raises(CareerRefused, match="invalid_params"):
        file_name("???", "...")


def test_status_edits() -> None:
    application = parse_application(f"{FOLDER}/a.md", "a" * 64, ACME)
    assert status_edits(application, "interview", TODAY) == [
        {"old": "status: applied", "new": "status: interview"},
        {"old": f"updated: {OLD}", "new": f"updated: {TODAY.isoformat()}"},
    ]
    no_updated = parse_application(f"{FOLDER}/b.md", "a" * 64, "---\nstatus: applied\n---\n")
    assert status_edits(no_updated, "offer", TODAY) == [
        {"old": "status: applied", "new": f"status: offer\nupdated: {TODAY.isoformat()}"}
    ]
    with pytest.raises(CareerRefused, match="same_status"):
        status_edits(application, "applied", TODAY)
    with pytest.raises(CareerRefused, match="invalid_status"):
        status_edits(application, "hired", TODAY)
    bare = parse_application(f"{FOLDER}/c.md", "a" * 64, "no frontmatter")
    with pytest.raises(CareerRefused, match="no_status_line"):
        status_edits(bare, "offer", TODAY)


# -- the read tool and the brief ----------------------------------------------------------------


def test_the_read_runs_after_approval(gateway: PermissionGateway, career_vault: Path) -> None:
    pending = gateway.propose(file_proposal(TOOL, _folder(career_vault), agent_id=AGENT_ID))
    gateway.approve(
        pending.approval_id, pending.operation_hash, evidence_for(pending.operation_hash)
    )
    result = gateway.execute(pending.approval_id, pending.operation_hash, AGENT_ID)
    names = [a["path"].rsplit("/", 1)[-1] for a in result["applications"]]
    # Restricted notes and subfolders are skipped; newest first.
    assert names == ["Globex - QA.md", "Acme - Backend Developer.md", "Odd.md"]
    acme = result["applications"][1]
    assert acme["follow_up"] is True
    assert "Dana" not in json.dumps(result)


def test_the_read_tool_is_pc_only_and_takes_nothing(
    gateway: PermissionGateway, career_vault: Path, sources: Sources
) -> None:
    assert gateway.local_only(TOOL)
    with pytest.raises(ProposalError, match="invalid_params"):
        gateway.propose(
            file_proposal(TOOL, _folder(career_vault), agent_id=AGENT_ID, params={"x": 1})
        )
    with pytest.raises(ProposalError, match="vault_moved"):
        gateway.propose(file_proposal(TOOL, career_vault, agent_id=AGENT_ID))
    with pytest.raises(ProposalError, match="not_allowed"):
        gateway.propose(file_proposal(TOOL, _folder(career_vault), agent_id="jobs"))
    sources.disable("vault", actor="owner")
    with pytest.raises(ProposalError, match="source_off"):
        gateway.propose(file_proposal(TOOL, _folder(career_vault), agent_id=AGENT_ID))


def test_the_brief_counts_without_names(reader: VaultReader) -> None:
    section = applications_section(reader, TODAY)
    assert section == {
        "state": "ok",
        "total": 3,
        "statuses": {
            "applied": 1,
            "interview": 1,
            "offer": 0,
            "rejected": 0,
            "withdrawn": 0,
            "other": 1,
        },
        "follow_up": 1,
        "more": False,
    }
    assert "Acme" not in json.dumps(section)


def test_the_brief_without_the_folder_or_the_vault(
    reader: VaultReader, career_vault: Path, sources: Sources
) -> None:
    for note in _folder(career_vault).glob("**/*.md"):
        note.unlink()
    (_folder(career_vault) / "Old").rmdir()
    _folder(career_vault).rmdir()
    assert applications_section(reader, TODAY) == {"state": "unavailable", "code": "no_folder"}
    sources.disable("vault", actor="owner")
    assert applications_section(reader, TODAY) == {"state": "unavailable", "code": "no_vault"}


# -- the career agent ---------------------------------------------------------------------------


def test_log_a_job_from_job_finder(
    gateway: PermissionGateway, agent: CareerAgent, career_vault: Path
) -> None:
    pending = agent.propose_applied(
        company="Initech",
        role="Python Developer",
        link="https://jobs.example/initech",
        location="Ottawa, ON",
        score=77,
        job_id="job-7",
    )
    assert pending.operation.tool == "obsidian.create_note"
    assert pending.operation.agent_id == AGENT_ID
    assert "Approve it on this PC" in pending.operation.risks
    assert not (_folder(career_vault) / "Initech - Python Developer.md").exists()
    _run(gateway, agent, pending)
    text = (_folder(career_vault) / "Initech - Python Developer.md").read_text(encoding="utf-8")
    assert f"applied: {TODAY.isoformat()}" in text
    assert 'job_id: "job-7"' in text


def test_the_same_job_twice_is_refused(agent: CareerAgent, gateway: PermissionGateway) -> None:
    with pytest.raises(ProposalError, match="exists"):
        agent.propose_applied(company="Acme", role="Backend Developer")
    _run(gateway, agent, agent.propose_read())
    with pytest.raises(CareerRefused, match="already_logged"):
        agent.propose_applied(company="Acme", role="Another title", job_id="job-1")


def test_a_manual_log_and_its_date(
    gateway: PermissionGateway, agent: CareerAgent, career_vault: Path
) -> None:
    _run(gateway, agent, agent.propose_read())
    pending = agent.propose_applied(company="Hooli", role="SRE", applied="2026-11-20")
    _run(gateway, agent, pending)
    text = (_folder(career_vault) / "Hooli - SRE.md").read_text(encoding="utf-8")
    assert "applied: 2026-11-20" in text
    assert "source: manual" in text
    shown = agent.shown()
    assert shown is not None
    assert shown[0]["company"] == "Hooli"  # added to the kept list without a new read


def test_no_folder_no_note(agent: CareerAgent, career_vault: Path) -> None:
    for note in _folder(career_vault).glob("**/*.md"):
        note.unlink()
    (_folder(career_vault) / "Old").rmdir()
    _folder(career_vault).rmdir()
    with pytest.raises(CareerRefused, match="no_career_folder"):
        agent.propose_read()
    with pytest.raises(CareerRefused, match="no_career_folder"):
        agent.propose_applied(company="Hooli", role="SRE")
    assert not _folder(career_vault).exists()  # never made


def test_change_a_status_with_a_backup(
    gateway: PermissionGateway, agent: CareerAgent, career_vault: Path, backups: NoteBackups
) -> None:
    with pytest.raises(CareerRefused, match="not_loaded"):
        agent.propose_status(f"{FOLDER}/Acme - Backend Developer.md", "interview")
    result = _run(gateway, agent, agent.propose_read())
    assert all("kept" not in a for a in result["applications"])  # the lines stay on the runtime
    path = f"{FOLDER}/Acme - Backend Developer.md"
    pending = agent.propose_status(path, "interview")
    assert pending.operation.tool == "obsidian.edit_note"
    _run(gateway, agent, pending)
    text = (_folder(career_vault) / "Acme - Backend Developer.md").read_text(encoding="utf-8")
    assert "status: interview" in text
    assert f"updated: {TODAY.isoformat()}" in text
    assert "Salary 90k" in text  # the rest of the note is untouched
    assert backups.list()
    shown = agent.shown()
    assert shown is not None
    acme = next(a for a in shown if a["path"] == path)
    assert (acme["status"], acme["follow_up"]) == ("interview", False)
    # A second change uses the new version, without loading again.
    _run(gateway, agent, agent.propose_status(path, "offer"))
    assert "status: offer" in (_folder(career_vault) / "Acme - Backend Developer.md").read_text(
        encoding="utf-8"
    )


def test_a_note_changed_since_the_load_is_not_overwritten(
    gateway: PermissionGateway, agent: CareerAgent, career_vault: Path
) -> None:
    _run(gateway, agent, agent.propose_read())
    pending = agent.propose_status(f"{FOLDER}/Acme - Backend Developer.md", "rejected")
    note = _folder(career_vault) / "Acme - Backend Developer.md"
    note.write_text(ACME + "- edited on the phone\n", encoding="utf-8")
    with pytest.raises(ExecutionError, match="changed"):
        _run(gateway, agent, pending)
    assert "status: applied" in note.read_text(encoding="utf-8")


def test_the_registry_allows_the_career_agent_only_its_tools() -> None:
    registry = AgentRegistry()
    spec = registry.get(AGENT_ID)
    assert spec is not None
    assert spec.tools == {
        TOOL,
        "career.read_gaps",
        "career.read_prep",
        "career.read_stack_prep",
        "obsidian.create_note",
        "obsidian.edit_note",
    }
    assert not registry.allows(AGENT_ID, "obsidian.move_note")
    assert not registry.allows(AGENT_ID, "cloud.chat")


def test_an_application_without_lines_is_kept_whole() -> None:
    application = Application(
        path="a.md",
        sha256="a" * 64,
        company="A",
        role="B",
        status="applied",
        applied=None,
        updated=None,
        link=None,
        status_line=None,
        updated_line=None,
    )
    assert application.follow_up(TODAY) is False
