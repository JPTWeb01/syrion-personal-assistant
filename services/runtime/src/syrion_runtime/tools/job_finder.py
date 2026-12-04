"""Job Finder's results, read through git and never changed (ADR-0031).

Job Finder runs on GitHub every morning and pushes ``data/matches.json`` to its repository. The
owner records the local clone at the PC with ``syrion jobs set PATH``. One R0 tool,
``jobfinder.read``, runs after the owner approves its card:

1. ``git fetch`` brings the newest ``main`` into the clone's ``refs/remotes/origin/main``. That
   updates only git's own copy of the remote; the files in the folder, the checked-out branch and
   the index are never touched. If the fetch fails (offline, sign-in expired, timeout), the read
   carries on from the last fetched copy and says so.
2. ``git cat-file`` reads ``data/matches.json`` from that commit, and with it the newest daily
   report and the study guides (``job_finder_docs``, part 8a-2a). ``profile.json`` and
   ``seen.json`` are never read.

Git runs without a shell, with a timeout, with hooks and fsmonitor switched off, without a console
window and without ever asking for a password (a sign-in window would block a background runtime).
Its error text never reaches the dashboard; only a short code does.

Everything in the file comes from job postings and from Job Finder's own models, so it is untrusted
data (threat X3): it is shown as plain text, never followed or obeyed, and nothing in it can start,
approve or widen an operation (S-10). Only known fields are kept, each with a type and a length
limit; invisible and control characters are removed, and a link must be https.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Engine, delete, insert, select, update

from syrion_runtime.audit.chain import append_event
from syrion_runtime.gateway import OperationFields, OperationRequest, RiskTier, ToolSpec
from syrion_runtime.sources import Sources
from syrion_runtime.storage.models import RuntimeMeta
from syrion_runtime.tools import fs
from syrion_runtime.tools.job_finder_docs import (
    GUIDE_NAME,
    GUIDES_DIR,
    MAX_DOC_BYTES,
    MAX_GUIDES,
    REPORT_NAME,
    REPORTS_DIR,
    parse_guide,
    parse_report,
)
from syrion_runtime.tools.paths import FileRefused
from syrion_runtime.tools.untrusted import clean_text

TOOL = "jobfinder.read"
SOURCE = "jobs"
REPO_KEY = "jobfinder_path"
OWNER = "owner"
BRANCH = "main"
REF = f"refs/remotes/origin/{BRANCH}"
MATCHES_PATH = "data/matches.json"
MAX_MATCHES_BYTES = 4 * 1024 * 1024
MAX_MATCHES = 1000
FETCH_TIMEOUT_S = 60
GIT_TIMEOUT_S = 20
BRIEF_TOP = 5

# Git settings forced on every call: no hooks (a fetch runs reference-transaction), no fsmonitor
# helper, no pager and no submodules. Only https may reach the network (see make_git).
_GIT_FLAGS = (
    "-c",
    f"core.hooksPath={os.devnull}",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.pager=cat",
    "-c",
    "submodule.recurse=false",
)
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")
_SHA1 = re.compile(r"^[0-9a-f]{40}$")


class JobRefused(ValueError):  # noqa: N818 - a refusal, like NoteRefused
    """Reading Job Finder refused. ``code`` is stable; the detail never quotes git's output."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


# -- git --------------------------------------------------------------------------------------


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"  # never ask on a console
    env["GCM_INTERACTIVE"] = "never"  # Git Credential Manager: never open a sign-in window
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env.pop("SSH_ASKPASS", None)
    return env


GitRunner = Callable[[str, list[str], float], bytes]


class GitError(Exception):
    """git exited with an error or timed out; its stderr stays in the runtime."""

    def __init__(self, stderr: str, *, timed_out: bool = False) -> None:
        super().__init__("git failed")
        self.stderr = stderr
        self.timed_out = timed_out


def make_git(protocols: tuple[str, ...] = ("https",)) -> GitRunner:
    """A git runner that may only use these transports. Tests allow ``file`` for a local origin."""
    allowed = tuple(arg for name in protocols for arg in ("-c", f"protocol.{name}.allow=always"))

    def run(repo: str, args: list[str], timeout: float) -> bytes:
        """Run git in repo with the forced settings. Raises GitError; never uses a shell."""
        git = shutil.which("git")
        if git is None:
            raise JobRefused("no_git", "git isn't installed or isn't on PATH")
        flags = 0
        if sys.platform == "win32":  # no console window flashes up
            flags = subprocess.CREATE_NO_WINDOW
        command = [git, "-C", repo, *_GIT_FLAGS, "-c", "protocol.allow=never", *allowed, *args]
        try:
            done = subprocess.run(  # noqa: S603 - fixed program and arguments, no shell
                command,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=timeout,
                env=_git_env(),
                check=False,
                creationflags=flags,
            )
        except subprocess.TimeoutExpired:
            raise GitError("", timed_out=True) from None
        except OSError as error:
            raise GitError(str(error)) from None
        if done.returncode != 0:
            raise GitError(done.stderr.decode("utf-8", "replace"))
        return done.stdout

    return run


run_git = make_git()


def _fetch_problem(error: GitError) -> str:
    """A short code for why the fetch failed. Git's own words stay in the runtime."""
    if error.timed_out:
        return "timeout"
    text = error.stderr.casefold()
    if any(
        word in text
        for word in ("authentication", "could not read username", "terminal prompts disabled")
    ):
        return "sign_in"
    if any(word in text for word in ("could not resolve host", "unable to access", "timed out")):
        return "offline"
    return "fetch_failed"


# -- the recorded clone -----------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(UTC)


def _same_folder(a: str, b: str) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


class JobFinderStore:
    """Where Job Finder's clone is, in ``runtime_meta``. Set and cleared only at the PC."""

    def __init__(
        self,
        engine: Engine,
        *,
        git: GitRunner = run_git,
        clock: Callable[[], datetime] = _now,
        protected: tuple[str, ...] = (),
    ) -> None:
        self._engine = engine
        self._git = git
        self._clock = clock
        self._protected = protected

    def get(self) -> str | None:
        with self._engine.connect() as connection:
            value = connection.execute(
                select(RuntimeMeta.value).where(RuntimeMeta.key == REPO_KEY)
            ).scalar_one_or_none()
        return value or None

    def set(self, path: str | os.PathLike[str]) -> str:
        """Check the folder is the top of a git clone with an https origin, then record it."""
        try:
            real = fs.real_directory(os.fspath(path))
        except FileRefused as error:
            raise JobRefused(error.code, error.detail) from None
        for folder in self._protected:
            if _same_folder(real, folder) or real.casefold().startswith(
                os.path.join(os.path.realpath(folder), "").casefold()
            ):
                raise JobRefused("protected", "that is inside Syrion's own data folder")
        try:
            top = self._git(real, ["rev-parse", "--show-toplevel"], GIT_TIMEOUT_S)
            origin = self._git(real, ["remote", "get-url", "origin"], GIT_TIMEOUT_S)
        except GitError:
            raise JobRefused("not_a_clone", "that isn't a git clone with an origin") from None
        if not _same_folder(top.decode("utf-8", "replace").strip(), real):
            raise JobRefused("not_a_clone", "choose the clone's top folder")
        if not origin.decode("utf-8", "replace").strip().startswith("https://"):
            raise JobRefused("not_https", "the clone's origin must be an https:// address")
        now = int(self._clock().timestamp())
        with self._engine.begin() as connection:
            exists = connection.execute(
                select(RuntimeMeta.key).where(RuntimeMeta.key == REPO_KEY)
            ).scalar_one_or_none()
            if exists is None:
                connection.execute(insert(RuntimeMeta).values(key=REPO_KEY, value=real))
            else:
                connection.execute(
                    update(RuntimeMeta).where(RuntimeMeta.key == REPO_KEY).values(value=real)
                )
            append_event(connection, ts=now, type="jobfinder.set", actor=OWNER, data={})
        return real

    def clear(self) -> bool:
        now = int(self._clock().timestamp())
        with self._engine.begin() as connection:
            removed = connection.execute(
                delete(RuntimeMeta).where(RuntimeMeta.key == REPO_KEY)
            ).rowcount
            if removed:
                append_event(connection, ts=now, type="jobfinder.cleared", actor=OWNER, data={})
        return bool(removed)


# -- cleaning untrusted text ------------------------------------------------------------------


def _texts(value: object, count: int, limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    found = (clean_text(item, limit, lines=True) for item in value[:count])
    return [text for text in found if text]


def _https(value: object) -> str | None:
    url = clean_text(value, 2000)
    return url if url.startswith("https://") and " " not in url else None


def _date(value: object) -> str | None:
    text = clean_text(value, 40)
    return text[:10] if _DATE.match(text) else None


def _score(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, min(100, value))


def _questions(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    questions = []
    for item in value[:20]:
        if not isinstance(item, dict):
            continue
        question = clean_text(item.get("question"), 600, lines=True)
        if question:
            questions.append(
                {
                    "type": clean_text(item.get("type"), 40),
                    "question": question,
                    "talking_points": _texts(item.get("talking_points"), 10, 600),
                }
            )
    return questions


def _facts(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    facts = []
    for item in value[:20]:
        if isinstance(item, dict) and (fact := clean_text(item.get("fact"), 600, lines=True)):
            facts.append({"fact": fact, "source": _https(item.get("source"))})
    return facts


def _mapping(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def clean_match(raw: object) -> dict[str, Any] | None:
    """One match with only known fields, typed and limited. None when it has no id or title."""
    if not isinstance(raw, dict):
        return None
    match_id = clean_text(raw.get("id"), 300)
    title = clean_text(raw.get("title"), 300)
    if not match_id or not title:
        return None
    research = _mapping(raw.get("research"))
    interview = _mapping(raw.get("interview"))
    return {
        "id": match_id,
        "title": title,
        "company": clean_text(raw.get("company"), 200),
        "location": clean_text(raw.get("location"), 200),
        "remote": raw.get("remote") is True,
        "contract": raw.get("contract") is True,
        "job_type": clean_text(raw.get("job_type"), 60),
        "salary": clean_text(raw.get("salary"), 200),
        "source": clean_text(raw.get("source"), 60),
        "bucket": clean_text(raw.get("bucket"), 60),
        "posted": _date(raw.get("posted")),
        "found": _date(raw.get("found")),
        "url": _https(raw.get("url")),
        "score": _score(raw.get("score")),
        "eligible": raw.get("eligible") is not False,
        "why": _texts(raw.get("why"), 10, 600),
        "gaps": _texts(raw.get("gaps"), 10, 600),
        "score_reason": clean_text(raw.get("score_reason"), 1000, lines=True),
        "company_summary": clean_text(research.get("company_summary"), 2000, lines=True),
        "tech_stack": _texts(research.get("tech_stack"), 30, 80),
        "facts": _facts(research.get("facts")),
        "letter_subject": clean_text(raw.get("letter_subject"), 300),
        "letter": clean_text(raw.get("letter"), 8000, lines=True),
        "questions": _questions(interview.get("questions")),
        "ask_them": _texts(interview.get("ask_them"), 10, 600),
    }


def parse_matches(data: bytes) -> tuple[list[dict[str, Any]], int]:
    """The cleaned matches, best first, and how many entries were skipped as unreadable."""
    try:
        raw = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise JobRefused("bad_data", f"{MATCHES_PATH} isn't valid JSON") from None
    if not isinstance(raw, list):
        raise JobRefused("bad_data", f"{MATCHES_PATH} isn't a list of matches")
    matches: list[dict[str, Any]] = []
    seen: set[str] = set()
    skipped = 0
    for item in raw[:MAX_MATCHES]:
        match = clean_match(item)
        if match is None or match["id"] in seen:
            skipped += 1
            continue
        seen.add(match["id"])
        matches.append(match)
    skipped += max(0, len(raw) - MAX_MATCHES)
    matches.sort(key=lambda m: (-m["score"], m["found"] or "", m["id"]))
    return matches, skipped


def brief(matches: list[dict[str, Any]]) -> dict[str, Any]:
    """The newest run's matches: the day Job Finder found them, how many, and the best few."""
    days = sorted({m["found"] for m in matches if m["found"]})
    if not days:
        return {"date": None, "new": 0, "top": []}
    latest = days[-1]
    fresh = [m for m in matches if m["found"] == latest and m["eligible"]]
    return {"date": latest, "new": len(fresh), "top": [m["id"] for m in fresh[:BRIEF_TOP]]}


# -- reading ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class JobFinderReader:
    git: GitRunner = run_git

    def fetch(self, repo: str) -> str | None:
        """Update the clone's copy of origin/main. A problem code, or None when it worked."""
        try:
            self.git(
                repo,
                [
                    "fetch",
                    "--quiet",
                    "--no-tags",
                    "--no-recurse-submodules",
                    "--no-write-fetch-head",
                    "origin",
                    f"+refs/heads/{BRANCH}:{REF}",
                ],
                FETCH_TIMEOUT_S,
            )
        except GitError as error:
            return _fetch_problem(error)
        return None

    def _commit(self, repo: str) -> str:
        """The clone's last fetched origin/main; refused before the first download."""
        try:
            commit = self.git(
                repo, ["rev-parse", "--verify", "--quiet", f"{REF}^{{commit}}"], GIT_TIMEOUT_S
            )
        except GitError:
            raise JobRefused("not_fetched", "the clone has no copy of origin/main yet") from None
        sha = commit.decode("ascii", "replace").strip()
        if not _SHA1.match(sha):
            raise JobRefused("not_fetched", "the clone has no copy of origin/main yet")
        return sha

    def guides(self, repo: str) -> list[dict[str, Any]]:
        """Only the study guides at the clone's last fetched origin/main; no match is read."""
        return self._guides(repo, self._commit(repo))

    def read(self, repo: str) -> dict[str, Any]:
        """The matches at the clone's last fetched origin/main."""
        sha = self._commit(repo)
        try:
            when = self.git(repo, ["show", "-s", "--format=%cI", sha], GIT_TIMEOUT_S)
            size = self.git(repo, ["cat-file", "-s", f"{sha}:{MATCHES_PATH}"], GIT_TIMEOUT_S)
        except GitError:
            raise JobRefused("no_matches", f"{MATCHES_PATH} isn't in the newest commit") from None
        try:
            length = int(size.strip())
        except ValueError:
            raise JobRefused("no_matches", f"{MATCHES_PATH} can't be read") from None
        if length > MAX_MATCHES_BYTES:
            raise JobRefused("too_large", f"{MATCHES_PATH} is over {MAX_MATCHES_BYTES} bytes")
        try:
            data = self.git(repo, ["cat-file", "blob", f"{sha}:{MATCHES_PATH}"], GIT_TIMEOUT_S)
        except GitError:
            raise JobRefused("no_matches", f"{MATCHES_PATH} can't be read") from None
        matches, skipped = parse_matches(data)
        return {
            "commit": sha,
            "committed": clean_text(when.decode("utf-8", "replace"), 40),
            "matches": matches,
            "skipped": skipped,
            "brief": brief(matches),
            "report": self._report(repo, sha),
            "guides": self._guides(repo, sha),
        }

    def _listing(self, repo: str, sha: str, folder: str) -> list[tuple[str, int]]:
        """The files directly in ``folder`` at the commit, with their sizes; empty if none."""
        try:
            out = self.git(repo, ["ls-tree", "-l", "-z", sha, f"{folder}/"], GIT_TIMEOUT_S)
        except GitError:
            return []
        files = []
        for entry in out.decode("utf-8", "replace").split("\0"):
            info, _, path = entry.partition("\t")
            parts = info.split()
            if len(parts) == 4 and parts[1] == "blob" and parts[3].isdigit():
                files.append((path, int(parts[3])))
        return files

    def _blob(self, repo: str, sha: str, path: str) -> bytes | None:
        try:
            return self.git(repo, ["cat-file", "blob", f"{sha}:{path}"], GIT_TIMEOUT_S)
        except GitError:
            return None

    def _report(self, repo: str, sha: str) -> dict[str, Any] | None:
        """The newest daily report's lesson and search summary; None without one."""
        reports = sorted(
            (found.group(1), path, size)
            for path, size in self._listing(repo, sha, REPORTS_DIR)
            if (found := REPORT_NAME.match(path))
        )
        if not reports:
            return None
        date, path, size = reports[-1]
        data = self._blob(repo, sha, path) if size <= MAX_DOC_BYTES else None
        return parse_report(data, date) if data is not None else None

    def _guides(self, repo: str, sha: str) -> list[dict[str, Any]]:
        """Each project's study guide, by name. README.md is the folder's own note."""
        guides: list[dict[str, Any]] = []
        for path, size in sorted(self._listing(repo, sha, GUIDES_DIR)):
            if len(guides) == MAX_GUIDES:
                break
            found = GUIDE_NAME.match(path)
            if found is None or found.group(1).casefold() == "readme" or size > MAX_DOC_BYTES:
                continue
            data = self._blob(repo, sha, path)
            guide = parse_guide(data, found.group(1)) if data is not None else None
            if guide is not None:
                guides.append(guide)
        return guides


def job_finder_tools(
    store: JobFinderStore, sources: Sources, reader: JobFinderReader | None = None
) -> list[ToolSpec]:
    reader = reader or JobFinderReader()

    def repo_for(target: str) -> str:
        repo = store.get()
        if repo is None:
            raise JobRefused("no_repo", "run `syrion jobs set PATH` at the PC")
        if not sources.enabled(SOURCE):
            raise JobRefused("source_off", "Job Finder is switched off in Settings")
        if target != repo:
            raise JobRefused("moved", "Job Finder's folder changed since this was proposed")
        return repo

    def validate(operation: OperationFields) -> None:
        if operation.params:
            raise JobRefused("invalid_params", "this tool takes no parameters")
        repo_for(operation.target)

    def execute(operation: OperationRequest) -> dict[str, Any]:
        repo = repo_for(operation.target)
        problem = reader.fetch(repo)
        result = reader.read(repo)
        return {"fetched": problem is None, "fetch_problem": problem, **result}

    return [ToolSpec(TOOL, RiskTier.R0, reversible=True, validate=validate, execute=execute)]
