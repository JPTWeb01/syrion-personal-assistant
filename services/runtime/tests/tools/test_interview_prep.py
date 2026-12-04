"""The interview prep page (ADR-0043, ADR-0044): the reads, the matching, the agent and the note."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from syrion_runtime.career_agent import CareerAgent
from syrion_runtime.gateway import (
    ExecutionError,
    OperationProposal,
    PermissionGateway,
    ProposalError,
    ToolRegistry,
)
from syrion_runtime.search.indexer import VaultReader
from syrion_runtime.sources import Sources
from syrion_runtime.study_plan import StudyPlan, StudyTopic
from syrion_runtime.tools.career import CareerRefused, career_tools
from syrion_runtime.tools.interview_prep import (
    MAX_PROJECTS,
    PREP_FOLDER,
    STACK_TARGET,
    STACK_TOOL,
    TOOL,
    Prep,
    matching_guides,
    matching_projects,
    mentioned,
    pick_prep,
    prep_note,
    prep_tools,
    stack_prep_tools,
    study_topics,
    tech_terms,
    typed_stack,
)
from syrion_runtime.tools.job_finder import JobFinderReader, JobFinderStore, JobRefused
from syrion_runtime.tools.note_backups import NoteBackups
from syrion_runtime.tools.notes import note_tools
from syrion_runtime.tools.paths import PathPolicy
from syrion_runtime.tools.roots import RootStore
from syrion_runtime.tools.vault import VaultStore
from tests.gateway.support import FakeClock, FakeVerifier, evidence_for
from tests.search.conftest import sources
from tests.tools.jobfinder_support import JobFinderRepo, git, jobrepo, local_git, match

__all__ = ["jobrepo", "sources"]

TODAY = date(2026, 12, 3)
APPLICATIONS = "02_Areas/Career/Applications"
GUIDE = (
    b"# Study guide\n\n## FastAPI basics\n\nRoutes and dependencies.\n\n"
    b"## Testing\n\nPytest fixtures.\n\n## Go channels\n\nConcurrency.\n"
)
MATCHES = [
    match(
        "a",
        company="Initech",
        title="Backend Developer",
        gaps=["No Kubernetes"],
        research={
            "company_summary": "Makes TPS reports.\nBased in Austin.",
            "tech_stack": ["FastAPI", "Go", "Kubernetes", "fastapi", "C"],
            "facts": [{"fact": "Founded 1999 [[secret]]", "source": "https://initech.example"}],
        },
        interview={
            "questions": [
                {"type": "technical", "question": "Why FastAPI?", "talking_points": ["Speed"]}
            ],
            "ask_them": ["How big is the team?"],
        },
    ),
    match("b", company="Other"),
]


def _application(name: str, status: str, job_id: str = "") -> str:
    line = f"job_id: {job_id}\n" if job_id else ""
    return (
        f"---\ntype: application\ncompany: {name}\nrole: Backend Developer\nstatus: {status}\n"
        f"applied: 2026-12-01\nupdated: 2026-12-02\n{line}---\n"
    )


@pytest.fixture
def clone(jobrepo: JobFinderRepo) -> Path:
    jobrepo.push(MATCHES, files={"guides/syrion.md": GUIDE})
    return jobrepo.make_clone()


@pytest.fixture
def jobstore(engine: Engine, clone: Path, jobrepo: JobFinderRepo, data_dir: Path) -> JobFinderStore:
    jobstore = JobFinderStore(engine, git=local_git, protected=(str(data_dir),))
    url = git(clone, "remote", "get-url", "origin")
    jobrepo.use_https_origin("https://github.com/example/job-finder.git")
    jobstore.set(clone)
    git(clone, "remote", "set-url", "origin", url)
    return jobstore


@pytest.fixture
def notes(vault: Path) -> Path:
    folder = vault / "02_Areas" / "Career" / "Applications"
    folder.mkdir(parents=True)
    (folder / "Initech - Backend Developer.md").write_text(
        _application("Initech", "interview", "a"), encoding="utf-8"
    )
    (folder / "Other - Backend Developer.md").write_text(
        _application("Other", "applied", "b"), encoding="utf-8"
    )
    (folder / "Manual - Backend Developer.md").write_text(
        _application("Manual", "interview"), encoding="utf-8"
    )
    projects = vault / "03_Projects"
    projects.mkdir()
    (projects / "Syrion.md").write_text(
        "# Syrion\nFastAPI, Go and Kubernetes.\n## Next\n- [ ] Ship 8b-3\n", encoding="utf-8"
    )
    (projects / "Blog.md").write_text("# Blog\nA fastapi site.\n", encoding="utf-8")
    (projects / "Old.md").write_text("---\nstatus: done\n---\n# Old\nFastAPI.\n", encoding="utf-8")
    (projects / "Secret.md").write_text(
        "---\nclassification: restricted\n---\nFastAPI", encoding="utf-8"
    )
    (projects / "Garden.md").write_text("# Garden\nI go outside.\n", encoding="utf-8")
    return vault


@pytest.fixture
def vaults(engine: Engine, store: RootStore, notes: Path) -> VaultStore:
    vaults = VaultStore(engine, store)
    vaults.set(notes)
    return vaults


@pytest.fixture
def reader(store: RootStore, vaults: VaultStore, sources: Sources) -> VaultReader:
    return VaultReader(PathPolicy(store.views, protected=store.protected), vaults, sources)


@pytest.fixture
def gateway(
    engine: Engine,
    store: RootStore,
    vaults: VaultStore,
    reader: VaultReader,
    sources: Sources,
    jobstore: JobFinderStore,
    data_dir: Path,
) -> PermissionGateway:
    policy = PathPolicy(store.views, protected=store.protected)
    return PermissionGateway(
        engine,
        registry=ToolRegistry(
            [
                *career_tools(vaults, reader),
                *prep_tools(jobstore, sources, reader, JobFinderReader(local_git)),
                *stack_prep_tools(jobstore, sources, reader, JobFinderReader(local_git)),
                *note_tools(policy, vaults, sources, NoteBackups(data_dir)),
            ]
        ),
        verifier=FakeVerifier(),
        clock=FakeClock(),
    )


@pytest.fixture
def agent(
    gateway: PermissionGateway, vaults: VaultStore, reader: VaultReader, jobstore: JobFinderStore
) -> CareerAgent:
    return CareerAgent(gateway, vaults, reader, jobfinder=jobstore, today=lambda: TODAY)


def _run(gateway: PermissionGateway, agent: CareerAgent, pending: Any) -> dict[str, Any]:
    gateway.approve(
        pending.approval_id, pending.operation_hash, evidence_for(pending.operation_hash)
    )
    return agent.execute(pending)


def _loaded(gateway: PermissionGateway, agent: CareerAgent) -> None:
    _run(gateway, agent, agent.propose_read())


# -- matching -----------------------------------------------------------------------------------


def test_tech_terms_are_kept_once_and_skip_one_letter() -> None:
    assert tech_terms(["FastAPI", "Go", "fastapi", "C", " "]) == ["FastAPI", "Go"]


def test_short_names_match_their_case_and_whole_words_only() -> None:
    terms = ["Go", "FastAPI", "Node.js"]
    assert mentioned("I go outside", terms) == []
    assert mentioned("Written in Go.", terms) == ["Go"]
    assert mentioned("a fastapi site, node.js too", terms) == ["FastAPI", "Node.js"]
    assert mentioned("Gopher and FastAPIx", terms) == []


def test_project_notes_mentioning_the_stack(reader: VaultReader) -> None:
    found = matching_projects(reader, ["FastAPI", "Go", "Kubernetes"])
    assert found == [
        {
            "note": "03_Projects/Syrion.md",
            "name": "Syrion",
            "status": None,
            "next": "Ship 8b-3",
            "techs": ["FastAPI", "Go", "Kubernetes"],
        },
        {"note": "03_Projects/Blog.md", "name": "Blog", "status": None, "next": None,
         "techs": ["FastAPI"]},
    ]  # fmt: skip


def test_project_notes_are_capped(reader: VaultReader, notes: Path) -> None:
    for n in range(MAX_PROJECTS + 2):
        (notes / "03_Projects" / f"P{n}.md").write_text("FastAPI", encoding="utf-8")
    assert len(matching_projects(reader, ["FastAPI"]) or []) == MAX_PROJECTS


def test_no_projects_without_the_vault(reader: VaultReader, sources: Sources) -> None:
    sources.disable("vault", actor="owner")
    assert matching_projects(reader, ["FastAPI"]) is None


def test_guide_sections_mentioning_the_stack() -> None:
    guides = [
        {
            "project": "syrion",
            "sections": [
                {"title": "FastAPI basics", "text": "Routes."},
                {"title": "Testing", "text": "Pytest."},
                {"title": "Deploy", "text": "With Go."},
            ],
        },
        {"project": "blog", "sections": [{"title": "CSS", "text": "Grid."}]},
    ]
    assert matching_guides(guides, ["FastAPI", "Go"]) == [
        {"project": "syrion", "sections": ["FastAPI basics", "Deploy"]}
    ]


def test_a_match_no_longer_there_is_refused() -> None:
    with pytest.raises(JobRefused) as refused:
        pick_prep({"matches": [{"id": "b"}]}, "a", lambda _: [])
    assert refused.value.code == "gone"


def test_study_topics_touching_the_stack() -> None:
    topics = ["Kubernetes basics", "GraphQL", "Go"]
    assert study_topics(topics, ["Kubernetes", "Go", "FastAPI"]) == ("Kubernetes basics", "Go")


# -- the card -----------------------------------------------------------------------------------


def test_prepare_reads_one_match_the_projects_and_guides(
    gateway: PermissionGateway, agent: CareerAgent
) -> None:
    _loaded(gateway, agent)
    pending = agent.propose_prep(f"{APPLICATIONS}/Initech - Backend Developer.md")
    assert pending.operation.tool == TOOL
    assert pending.operation.params == {"job_id": "a"}
    assert gateway.local_only(TOOL)
    result = _run(gateway, agent, pending)
    job = result["job"]
    assert (job["company"], job["title"]) == ("Initech", "Backend Developer")
    assert job["questions"][0]["talking_points"] == ["Speed"]
    assert [p["name"] for p in result["projects"]] == ["Syrion", "Blog"]
    assert result["guides"] == [
        {"project": "syrion", "sections": ["FastAPI basics", "Go channels"]}
    ]
    assert result["vault"] is True
    assert "Other" not in json.dumps(result)
    prep = agent.last_prep()
    assert prep is not None
    assert (prep.company, prep.path) == (
        "Initech",
        f"{APPLICATIONS}/Initech - Backend Developer.md",
    )


def test_prepare_needs_a_loaded_interview_from_job_finder(
    gateway: PermissionGateway, agent: CareerAgent
) -> None:
    with pytest.raises(CareerRefused) as refused:
        agent.propose_prep(f"{APPLICATIONS}/Initech - Backend Developer.md")
    assert refused.value.code == "not_loaded"
    _loaded(gateway, agent)
    for name, code in (("Manual", "no_research"), ("Other", "not_interview")):
        with pytest.raises(CareerRefused) as refused:
            agent.propose_prep(f"{APPLICATIONS}/{name} - Backend Developer.md")
        assert refused.value.code == code


def test_prepare_is_refused_with_job_finder_off_or_moved(
    gateway: PermissionGateway,
    agent: CareerAgent,
    sources: Sources,
    jobstore: JobFinderStore,
    tmp_path: Path,
) -> None:
    _loaded(gateway, agent)
    path = f"{APPLICATIONS}/Initech - Backend Developer.md"
    alone = CareerAgent(gateway, agent._vaults, agent._reader, today=lambda: TODAY)
    alone._kept = agent.kept()
    with pytest.raises(JobRefused) as refused:
        alone.propose_prep(path)
    assert refused.value.code == "no_repo"
    pending = agent.propose_prep(path)
    sources.disable("jobs", actor="owner")
    with pytest.raises(ExecutionError, match="switched off"):
        _run(gateway, agent, pending)
    with pytest.raises(ProposalError):
        agent.propose_prep(path)


# -- the note -----------------------------------------------------------------------------------


def _prep(**read: Any) -> Prep:
    job = {
        "id": "a",
        "url": "https://jobs.example/a",
        "company_summary": "Makes TPS reports.\nBased in Austin.",
        "facts": [{"fact": "Founded 1999 [[secret]]", "source": "https://initech.example"}],
        "tech_stack": ["FastAPI", "Go"],
        "questions": [
            {"type": "technical", "question": "Why FastAPI?", "talking_points": ["Speed"]}
        ],
        "ask_them": ["How big is the team? ![x](y)"],
        "gaps": ["No Kubernetes"],
    }
    return Prep(
        path=f"{APPLICATIONS}/Initech - Backend Developer.md",
        company="Initech",
        role="Backend Developer",
        day=TODAY,
        read={"job": job, "projects": [{"name": "Syrion", "techs": ["FastAPI", "Go"]}], **read},
        study=("Go",),
    )


def test_the_note_is_plain_text_with_a_checkbox_per_question() -> None:
    text = prep_note(_prep(guides=[{"project": "syrion", "sections": ["FastAPI basics"]}]))
    assert text.startswith('---\ntype: interview-prep\ncompany: "Initech"\n')
    assert "# Interview prep: Initech - Backend Developer" in text
    assert "Makes TPS reports.\nBased in Austin." in text
    assert "- Founded 1999 [ [secret]] (https://initech.example)" in text
    assert "- [ ] (technical) Why FastAPI?\n    - Speed" in text
    assert "- [ ] How big is the team? ! [x](y)" in text
    assert "- Syrion: FastAPI, Go" in text
    assert "- Guide syrion: FastAPI basics" in text
    assert "- This week's study plan: Go" in text
    assert text.endswith("## My answers\n\n")
    assert "[[" not in text
    assert "![" not in text


def test_saving_needs_a_prep_and_the_folder_and_never_overwrites(
    gateway: PermissionGateway, agent: CareerAgent, notes: Path
) -> None:
    agent._plan = StudyPlan(
        day=TODAY,
        week="2026-W49",
        since="2026-11-27",
        considered=1,
        recent=1,
        topics=(StudyTopic(name="Kubernetes", matches=1, why="", steps=()),),
        guides=(),
        left_out=0,
        by="model",
        fallback=None,
    )
    with pytest.raises(CareerRefused) as refused:
        agent.propose_prep_note()
    assert refused.value.code == "no_prep"
    _loaded(gateway, agent)
    _run(gateway, agent, agent.propose_prep(f"{APPLICATIONS}/Initech - Backend Developer.md"))
    prep = agent.last_prep()
    assert prep is not None
    assert prep.study == ("Kubernetes",)
    with pytest.raises(CareerRefused) as refused:
        agent.propose_prep_note()
    assert refused.value.code == "no_interview_folder"
    (notes / PREP_FOLDER).mkdir(parents=True)
    pending = agent.propose_prep_note()
    assert pending.operation.tool == "obsidian.create_note"
    _run(gateway, agent, pending)
    saved = notes / PREP_FOLDER / "Initech - Backend Developer.md"
    assert "- This week's study plan: Kubernetes" in saved.read_text(encoding="utf-8")
    with pytest.raises(ProposalError, match="exists"):
        agent.propose_prep_note()


# -- an interview logged by hand (ADR-0044) -----------------------------------------------------

MANUAL = f"{APPLICATIONS}/Manual - Backend Developer.md"


def test_the_typed_stack_is_cleaned_and_kept_once() -> None:
    assert typed_stack([" FastAPI ", "Go", "fastapi", "Node  js"]) == ["FastAPI", "Go", "Node js"]


@pytest.mark.parametrize(
    "stack",
    [
        [],
        "FastAPI",
        ["x"] * 31,
        ["C"],
        ["a" * 61],
        [3],
        ["Fast\nAPI"],
        ["sk-" + "a" * 24],
        ["password: hunter2"],
    ],
)
def test_a_stack_that_is_not_a_list_of_short_techs_is_refused(stack: object) -> None:
    with pytest.raises(CareerRefused) as refused:
        typed_stack(stack)
    assert refused.value.code == "invalid_stack"


def test_stack_prep_reads_the_projects_and_guides_but_no_match(
    gateway: PermissionGateway, agent: CareerAgent
) -> None:
    _loaded(gateway, agent)
    pending = agent.propose_stack_prep(MANUAL, ["FastAPI", "Go", "go"])
    assert pending.operation.tool == STACK_TOOL
    assert pending.operation.target == STACK_TARGET
    assert pending.operation.params == {"stack": ["FastAPI", "Go"]}
    assert gateway.local_only(STACK_TOOL)
    result = _run(gateway, agent, pending)
    assert result["stack"] == ["FastAPI", "Go"]
    assert [p["name"] for p in result["projects"]] == ["Syrion", "Blog"]
    assert result["guides_state"] == "ok"
    assert result["guides"] == [
        {"project": "syrion", "sections": ["FastAPI basics", "Go channels"]}
    ]
    assert "Initech" not in json.dumps(result)
    assert "TPS" not in json.dumps(result)
    prep = agent.last_prep()
    assert prep is not None
    assert (prep.company, prep.path) == ("Manual", MANUAL)


def test_stack_prep_leaves_the_guides_out_without_job_finder(
    gateway: PermissionGateway, agent: CareerAgent, sources: Sources, jobstore: JobFinderStore
) -> None:
    _loaded(gateway, agent)
    sources.disable("jobs", actor="owner")
    result = _run(gateway, agent, agent.propose_stack_prep(MANUAL, ["FastAPI"]))
    assert (result["guides_state"], result["guides"]) == ("off", [])
    assert [p["name"] for p in result["projects"]] == ["Blog", "Syrion"]
    jobstore.clear()
    result = _run(gateway, agent, agent.propose_stack_prep(MANUAL, ["FastAPI"]))
    assert (result["guides_state"], result["guides"]) == ("not_set", [])


def test_stack_prep_needs_an_interview_and_a_clean_stack(
    gateway: PermissionGateway, agent: CareerAgent
) -> None:
    with pytest.raises(CareerRefused) as refused:
        agent.propose_stack_prep(MANUAL, ["FastAPI"])
    assert refused.value.code == "not_loaded"
    _loaded(gateway, agent)
    with pytest.raises(CareerRefused) as refused:
        agent.propose_stack_prep(f"{APPLICATIONS}/Other - Backend Developer.md", ["FastAPI"])
    assert refused.value.code == "not_interview"
    with pytest.raises(CareerRefused) as refused:
        agent.propose_stack_prep(MANUAL, [])
    assert refused.value.code == "invalid_stack"


@pytest.mark.parametrize(
    ("target", "params"),
    [
        (STACK_TARGET, {"stack": ["FastAPI", "fastapi"]}),
        (STACK_TARGET, {"stack": ["FastAPI"], "job_id": "a"}),
        ("02_Areas", {"stack": ["FastAPI"]}),
    ],
)
def test_the_tool_refuses_a_stack_that_was_not_cleaned(
    gateway: PermissionGateway, target: str, params: dict[str, Any]
) -> None:
    with pytest.raises(ProposalError):
        gateway.propose(
            OperationProposal(
                agent_id="career",
                tool=STACK_TOOL,
                target=target,
                params=params,
                scope="x",
                data_read="x",
                data_written_or_sent="x",
                destination="this PC",
                expected_result="x",
                risks="x",
            )
        )


def test_a_hand_logged_prep_saves_with_empty_sections_to_fill(
    gateway: PermissionGateway, agent: CareerAgent, notes: Path
) -> None:
    _loaded(gateway, agent)
    _run(gateway, agent, agent.propose_stack_prep(MANUAL, ["FastAPI", "Go"]))
    (notes / PREP_FOLDER).mkdir(parents=True)
    _run(gateway, agent, agent.propose_prep_note())
    text = (notes / PREP_FOLDER / "Manual - Backend Developer.md").read_text(encoding="utf-8")
    assert text.startswith('---\ntype: interview-prep\ncompany: "Manual"\n')
    assert "job_id" not in text
    assert "Logged by hand, so there is no company research." in text
    assert "## Tech stack\n\nFastAPI, Go\n" in text
    assert "- Syrion: FastAPI, Go" in text
    assert "- Guide syrion: FastAPI basics, Go channels" in text
    assert "## Questions they may ask\n\n- [ ] \n" in text
    assert "## Questions to ask them\n\n- [ ] \n" in text
    assert text.endswith("## My answers\n\n")
    with pytest.raises(ProposalError, match="exists"):
        agent.propose_prep_note()
