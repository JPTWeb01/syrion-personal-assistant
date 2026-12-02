"""Reading a project's repository to refresh its note (ADR-0035, part 6b-2).

The owner records, at the PC, the folder that holds their code projects (``syrion projects set
PATH``). A project note names its repository with one frontmatter line, ``repo: DevQuiz``, a
folder inside that one. One R0 tool, ``projects.read_repo``, runs after the owner approves its
card and reads, from the repository's last commit and through git only:

- the README at the top (``README.md``, ``README`` or ``README.txt``, any case),
- the roadmap (``ROADMAP.md`` at the top or in ``docs/``), and
- the subjects of the last 20 commits.

Nothing else is read: never the working folder, so uncommitted and ignored files (``.env``,
``private/``, ``node_modules/``, build output) can't be seen; never ``.git`` internals beyond what
these git commands print. Git runs offline (no transport allowed), without hooks, a shell or a
console window, like Job Finder's reads (ADR-0031). A file or commit subject that matches a
secret pattern is left out, and the result says so.

Everything read is untrusted text (X3): cleaned, capped and later fenced as data for the local
model that drafts the note's new sections.
"""

from __future__ import annotations

import os
import re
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
from syrion_runtime.tools.cloud import find_secret
from syrion_runtime.tools.job_finder import GIT_TIMEOUT_S, GitError, GitRunner, make_git
from syrion_runtime.tools.paths import FileRefused
from syrion_runtime.tools.untrusted import clean_text

TOOL = "projects.read_repo"
SOURCE = "code"
ROOT_KEY = "projects_path"
OWNER = "owner"
COMMITS = 20
MAX_DOC_BYTES = 256 * 1024  # a README or roadmap larger than this is left out
DOC_CHARS = 12_000  # what is kept of each, for the model's context
SUBJECT_CHARS = 200
MAX_NAME = 200  # the repo: value
MAX_DEPTH = 4  # folders below the projects folder

README_NAMES = ("readme.md", "readme", "readme.txt")
ROADMAP_PATHS = ("ROADMAP.md", "docs/ROADMAP.md", "roadmap.md", "docs/roadmap.md")
NO_FOLDER = "no such folder in your projects folder"
_SHA1 = re.compile(r"^[0-9a-f]{40}$")
_REPO_LINE = re.compile(r"^repo\s*:\s*(.*?)\s*$", re.IGNORECASE)

# No transport at all: the read never touches the network.
run_git_offline = make_git(())


class ProjectRefused(ValueError):  # noqa: N818 - a refusal, like NoteRefused
    """Reading a project refused. ``code`` is stable; the detail never quotes git's output."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def _now() -> datetime:
    return datetime.now(UTC)


def _inside(path: str, folder: str) -> bool:
    """Whether path is folder itself or below it, compared as Windows does (case-insensitive)."""
    path, folder = os.path.normcase(path), os.path.normcase(folder)
    return path == folder or path.startswith(os.path.join(folder, ""))


def repo_line(text: str) -> str | None:
    """The ``repo:`` value in the note's frontmatter, or None. Only a block that starts on the
    first line with ``---`` and closes counts, as for ``classification``."""
    lines = text.lstrip("﻿").splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:40]:
        if line.strip() in ("---", "..."):
            return None
        found = _REPO_LINE.match(line)
        if found:
            value = found.group(1).strip().strip("'\"").strip()
            return value or None
    return None


def repo_names(value: str) -> tuple[str, ...]:
    """A ``repo:`` value as folder names below the projects folder. Refuses anything odd."""
    if not value or len(value) > MAX_NAME:
        raise ProjectRefused("invalid_repo", "name a folder inside your projects folder")
    names = tuple(n for n in re.split(r"[\\/]", value.strip()) if n)
    if not names or len(names) > MAX_DEPTH:
        raise ProjectRefused("invalid_repo", "name a folder inside your projects folder")
    for name in names:
        if (
            name in (".", "..")
            or name.startswith(".")
            or ":" in name
            or name != name.strip()
            or name.endswith(".")
            or any(c in name for c in '<>"|?*')
            or any(ord(c) < 32 for c in name)
        ):
            raise ProjectRefused("invalid_repo", "name a folder inside your projects folder")
    return names


class ProjectsStore:
    """The folder holding the owner's code projects, in ``runtime_meta``. Set only at the PC."""

    def __init__(
        self,
        engine: Engine,
        *,
        clock: Callable[[], datetime] = _now,
        protected: tuple[str, ...] = (),
    ) -> None:
        self._engine = engine
        self._clock = clock
        self._protected = protected

    def get(self) -> str | None:
        with self._engine.connect() as connection:
            value = connection.execute(
                select(RuntimeMeta.value).where(RuntimeMeta.key == ROOT_KEY)
            ).scalar_one_or_none()
        return value or None

    def set(self, path: str | os.PathLike[str]) -> str:
        try:
            real = fs.real_directory(os.fspath(path))
        except FileRefused as error:
            raise ProjectRefused(error.code, error.detail) from None
        for folder in self._protected:
            protected = os.path.realpath(folder)
            if _inside(real, protected) or _inside(protected, real):
                raise ProjectRefused(
                    "protected", "that holds or is inside Syrion's own data folder"
                )
        now = int(self._clock().timestamp())
        with self._engine.begin() as connection:
            exists = connection.execute(
                select(RuntimeMeta.key).where(RuntimeMeta.key == ROOT_KEY)
            ).scalar_one_or_none()
            if exists is None:
                connection.execute(insert(RuntimeMeta).values(key=ROOT_KEY, value=real))
            else:
                connection.execute(
                    update(RuntimeMeta).where(RuntimeMeta.key == ROOT_KEY).values(value=real)
                )
            append_event(connection, ts=now, type="projects.set", actor=OWNER, data={})
        return real

    def clear(self) -> bool:
        now = int(self._clock().timestamp())
        with self._engine.begin() as connection:
            removed = connection.execute(
                delete(RuntimeMeta).where(RuntimeMeta.key == ROOT_KEY)
            ).rowcount
            if removed:
                append_event(connection, ts=now, type="projects.cleared", actor=OWNER, data={})
        return bool(removed)


def _doc(data: bytes | None, name: str) -> dict[str, Any]:
    """One file read for the model: its text, or why it was left out."""
    if data is None:
        return {"name": name, "found": False, "text": "", "left_out": None}
    text = data.decode("utf-8", "replace").replace("\r\n", "\n")
    if find_secret([text]) is not None:
        return {"name": name, "found": True, "text": "", "left_out": "secret"}
    return {
        "name": name,
        "found": True,
        "text": clean_text(text, DOC_CHARS, lines=True),
        "left_out": None,
    }


@dataclass(frozen=True, slots=True)
class RepoReader:
    git: GitRunner = run_git_offline

    def resolve(self, root: str, value: str) -> str:
        """The repository folder a ``repo:`` value names: inside root, no links, a git top."""
        names = repo_names(value)
        path = root
        for name in names:
            path = os.path.join(path, name)
        try:
            fs.check_directory(path)  # refuses a missing folder and any link or junction
            real = os.path.realpath(path, strict=True)
        except FileRefused as error:
            if error.code == "not_found":
                raise ProjectRefused("repo_not_found", NO_FOLDER) from None
            raise ProjectRefused("repo_link", "that goes through a link or junction") from None
        except OSError:
            raise ProjectRefused("repo_not_found", NO_FOLDER) from None
        if not _inside(real, root) or os.path.normcase(real) == os.path.normcase(root):
            raise ProjectRefused("outside_projects", "that isn't inside your projects folder")
        try:
            top = self.git(real, ["rev-parse", "--show-toplevel"], GIT_TIMEOUT_S)
        except GitError:
            raise ProjectRefused("not_a_repo", "that folder isn't a git repository") from None
        top_path = os.path.realpath(top.decode("utf-8", "replace").strip())
        if os.path.normcase(top_path) != os.path.normcase(real):
            raise ProjectRefused("not_a_repo", "name the repository's top folder")
        return real

    def _blob(self, repo: str, sha: str, path: str, size: int) -> bytes | None:
        if size > MAX_DOC_BYTES:
            return None
        try:
            return self.git(repo, ["cat-file", "blob", f"{sha}:{path}"], GIT_TIMEOUT_S)
        except GitError:
            return None

    def _listing(self, repo: str, sha: str, folder: str = "") -> dict[str, tuple[str, int]]:
        """The files directly in folder at the commit, by lower-case name: (path, size)."""
        args = ["ls-tree", "-l", "-z", sha] + ([f"{folder}/"] if folder else [])
        try:
            out = self.git(repo, args, GIT_TIMEOUT_S)
        except GitError:
            return {}
        files: dict[str, tuple[str, int]] = {}
        for entry in out.decode("utf-8", "replace").split("\0"):
            info, _, path = entry.partition("\t")
            parts = info.split()
            if len(parts) == 4 and parts[1] == "blob" and parts[3].isdigit():
                files[path.rsplit("/", 1)[-1].casefold()] = (path, int(parts[3]))
        return files

    def read(self, repo: str) -> dict[str, Any]:
        try:
            commit = self.git(repo, ["rev-parse", "--verify", "--quiet", "HEAD^{commit}"], 10)
        except GitError:
            raise ProjectRefused("no_commits", "the repository has no commits yet") from None
        sha = commit.decode("ascii", "replace").strip()
        if not _SHA1.match(sha):
            raise ProjectRefused("no_commits", "the repository has no commits yet")
        top = self._listing(repo, sha)
        docs = self._listing(repo, sha, "docs")
        readme: dict[str, Any] = _doc(None, "README")
        for name in README_NAMES:
            if name in top:
                path, size = top[name]
                readme = _doc(self._blob(repo, sha, path, size), path)
                if size > MAX_DOC_BYTES:
                    readme["left_out"] = "too_large"
                break
        roadmap: dict[str, Any] = _doc(None, "ROADMAP.md")
        for candidate in ROADMAP_PATHS:
            folder, _, name = candidate.rpartition("/")
            found = (docs if folder else top).get(name.casefold())
            if found is not None:
                path, size = found
                roadmap = _doc(self._blob(repo, sha, path, size), path)
                if size > MAX_DOC_BYTES:
                    roadmap["left_out"] = "too_large"
                break
        commits, secret = self._commits(repo, sha)
        return {
            "commit": sha,
            "readme": readme,
            "roadmap": roadmap,
            "commits": commits,
            "commits_left_out": secret,
        }

    def _commits(self, repo: str, sha: str) -> tuple[list[dict[str, str]], int]:
        """The last commits' short hash, date and subject; subjects with a secret left out."""
        try:
            out = self.git(
                repo,
                ["log", f"-{COMMITS}", "--no-color", "--format=%h%x1f%cs%x1f%s%x1e", sha],
                GIT_TIMEOUT_S,
            )
        except GitError:
            return [], 0
        commits: list[dict[str, str]] = []
        secret = 0
        for record in out.decode("utf-8", "replace").split("\x1e"):
            fields = record.strip().split("\x1f")
            if len(fields) != 3:
                continue
            short, date, subject = fields
            if find_secret([subject]) is not None:
                secret += 1
                continue
            commits.append(
                {
                    "commit": clean_text(short, 12),
                    "date": clean_text(date, 10),
                    "subject": clean_text(subject, SUBJECT_CHARS),
                }
            )
        return commits, secret


def project_tools(
    store: ProjectsStore, sources: Sources, reader: RepoReader | None = None
) -> list[ToolSpec]:
    reader = reader or RepoReader()

    def repo_for(operation: OperationFields) -> str:
        root = store.get()
        if root is None:
            raise ProjectRefused("no_projects", "run `syrion projects set PATH` at the PC")
        if not sources.enabled(SOURCE):
            raise ProjectRefused("code_off", "Code projects are switched off in Settings")
        if set(operation.params) != {"repo"} or not isinstance(operation.params["repo"], str):
            raise ProjectRefused("invalid_params", "this tool takes the repo name")
        repo = reader.resolve(root, operation.params["repo"])
        if os.path.normcase(repo) != os.path.normcase(operation.target):
            raise ProjectRefused(
                "repo_moved", "the repository's folder changed since this was proposed"
            )
        return repo

    def validate(operation: OperationFields) -> None:
        repo_for(operation)

    def execute(operation: OperationRequest) -> dict[str, Any]:
        repo = repo_for(operation)
        return {"repo": operation.params["repo"], **reader.read(repo)}

    return [ToolSpec(TOOL, RiskTier.R0, reversible=True, validate=validate, execute=execute)]
