"""The owner's code projects as documents for Chat search (ADR-0054).

Which repositories: those named by a ``repo:`` line in a project note directly in ``03_Projects``
(ADR-0035), resolved inside the projects folder set at the PC exactly as the note refresh resolves
them: no links or junctions, nothing outside the folder, the repository's top folder only. Finished
projects are kept, because "what did I build that with?" is still worth asking about them;
RESTRICTED notes are skipped, as everywhere.

What is read, from the repository's last commit (``HEAD``) and through git only:

- an overview: the project's name, its note, its last commit, its files counted by language and
  where its dependency files are;
- the dependency files (``package.json``, ``pyproject.toml``, ``requirements*.txt``,
  ``composer.json``, ``Cargo.toml``, ``go.mod`` and the like) up to three folders down, outside
  ``node_modules``, ``vendor``, build output and hidden folders; the common ones are summarised
  into their dependencies and versions;
- the Markdown files at the top and directly in ``docs/``, and the decision records in
  ``docs/decisions``, ``docs/adr`` or ``docs/adrs``;
- the subjects of the last 30 commits.

Never the working folder, so an uncommitted or ignored file (``.env``, ``private/``) can't be seen;
never source code; never the network (git runs offline, without hooks, a shell or a console
window). A file over 256 KiB is left out, and so is any file or commit subject that matches a
secret pattern. Everything is untrusted text (X3): cleaned here and fenced again when Chat uses it.
"""

from __future__ import annotations

import hashlib
import json
import posixpath
import tomllib
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from syrion_runtime.brief.sections import PROJECTS, frontmatter, stem, title
from syrion_runtime.search.chunks import SEP, Passage, split_note, split_text
from syrion_runtime.search.indexer import VaultReader
from syrion_runtime.sources import Sources
from syrion_runtime.tools.cloud import find_secret
from syrion_runtime.tools.job_finder import GIT_TIMEOUT_S, GitError
from syrion_runtime.tools.project_repo import (
    MAX_DOC_BYTES,
    SOURCE,
    SUBJECT_CHARS,
    ProjectRefused,
    ProjectsStore,
    RepoReader,
    repo_line,
    repo_names,
)
from syrion_runtime.tools.untrusted import clean_text

MAX_REPOS = 30
MAX_DOCS_PER_REPO = 150
MAX_DECISIONS = 100
MAX_TREE_ENTRIES = 50_000
MANIFEST_DEPTH = 3  # folders below the repository's top
COMMITS = 30
MAX_DEPENDENCIES = 80  # per list, so one huge manifest can't crowd out the rest
RAW_CHARS = 12_000  # what is kept of a dependency file that isn't summarised

OVERVIEW = "@overview"
COMMITS_DOC = "@commits"

MANIFESTS = frozenset(
    {
        "package.json",
        "pyproject.toml",
        "requirements.txt",
        "requirements-dev.txt",
        "pipfile",
        "setup.cfg",
        "composer.json",
        "cargo.toml",
        "go.mod",
        "gemfile",
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
        "pubspec.yaml",
        "deno.json",
        "dockerfile",
        "docker-compose.yml",
        "docker-compose.yaml",
        "compose.yaml",
        "compose.yml",
    }
)
SKIPPED_FOLDERS = frozenset(
    {
        "node_modules",
        "vendor",
        "dist",
        "build",
        "out",
        "target",
        "venv",
        "env",
        "site-packages",
        "__pycache__",
        "coverage",
    }
)
DECISION_FOLDERS = ("docs/decisions", "docs/adr", "docs/adrs")
LANGUAGES = {
    ".py": "Python",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".php": "PHP",
    ".go": "Go",
    ".rs": "Rust",
    ".java": "Java",
    ".kt": "Kotlin",
    ".cs": "C#",
    ".cpp": "C++",
    ".cc": "C++",
    ".hpp": "C++",
    ".c": "C",
    ".h": "C",
    ".rb": "Ruby",
    ".swift": "Swift",
    ".dart": "Dart",
    ".vue": "Vue",
    ".svelte": "Svelte",
    ".html": "HTML",
    ".css": "CSS",
    ".scss": "CSS",
    ".sql": "SQL",
    ".ps1": "PowerShell",
    ".sh": "Shell",
    ".ipynb": "Jupyter notebooks",
    ".lua": "Lua",
    ".r": "R",
}


@dataclass(frozen=True, slots=True)
class CodeRepo:
    name: str  # the repo: value, with "/" between folders
    path: str  # the resolved repository folder
    commit: str  # HEAD
    note: str  # the project note naming it
    title: str  # the project's name, from its note


@dataclass(frozen=True, slots=True)
class CodeDoc:
    path: str  # "<repo>:<path in the repository>", or "<repo>:@overview" / "<repo>:@commits"
    sha256: str
    passages: tuple[Passage, ...]


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _skipped(path: str) -> bool:
    """Inside a hidden, dependency or build folder: never read, never counted."""
    folders = path.split("/")[:-1]
    return any(f.startswith(".") or f.casefold() in SKIPPED_FOLDERS for f in folders)


def is_manifest(path: str) -> bool:
    """A dependency file no more than ``MANIFEST_DEPTH`` folders down."""
    if path.count("/") > MANIFEST_DEPTH:
        return False
    name = posixpath.basename(path).casefold()
    return name in MANIFESTS or (name.startswith("requirements") and name.endswith(".txt"))


# -- summarising dependency files ---------------------------------------------------------------


def _deps(label: str, items: Iterable[str]) -> str:
    listed = [clean_text(i, 200) for i in items if isinstance(i, str) and i.strip()]
    if not listed:
        return ""
    more = len(listed) - MAX_DEPENDENCIES
    shown = ", ".join(listed[:MAX_DEPENDENCIES]) + (f" and {more} more" if more > 0 else "")
    return f"{label}: {shown}"


def _versions(table: object) -> list[str]:
    if not isinstance(table, dict):
        return []
    return [f"{n} {v}" if isinstance(v, str) else str(n) for n, v in table.items()]


def _package_json(data: dict[str, Any]) -> list[str]:
    workspaces = data.get("workspaces")
    scripts = data.get("scripts")
    return [
        f"Package name: {data['name']}" if isinstance(data.get("name"), str) else "",
        f"Description: {data['description']}" if isinstance(data.get("description"), str) else "",
        _deps("Engines", _versions(data.get("engines"))),
        _deps("Workspaces", workspaces if isinstance(workspaces, list) else []),
        _deps("Scripts", scripts.keys() if isinstance(scripts, dict) else []),
        _deps("Dependencies", _versions(data.get("dependencies"))),
        _deps("Development dependencies", _versions(data.get("devDependencies"))),
        _deps("Peer dependencies", _versions(data.get("peerDependencies"))),
    ]


def _pyproject(data: dict[str, Any]) -> list[str]:
    found = data.get("project")
    project: dict[str, Any] = found if isinstance(found, dict) else {}
    lines = [
        f"Package name: {project['name']}" if isinstance(project.get("name"), str) else "",
        f"Description: {project['description']}"
        if isinstance(project.get("description"), str)
        else "",
        f"Python: {project['requires-python']}"
        if isinstance(project.get("requires-python"), str)
        else "",
        _deps("Dependencies", project.get("dependencies") or []),
    ]
    optional = project.get("optional-dependencies")
    if isinstance(optional, dict):
        for group, items in optional.items():
            if isinstance(items, list):
                lines.append(_deps(f"Optional dependencies ({group})", items))
    groups = data.get("dependency-groups")
    if isinstance(groups, dict):
        for group, items in groups.items():
            if isinstance(items, list):
                lines.append(_deps(f"Dependency group {group}", items))
    build = data.get("build-system")
    if isinstance(build, dict) and isinstance(build.get("requires"), list):
        lines.append(_deps("Build system", build["requires"]))
    tools = data.get("tool")
    if isinstance(tools, dict):
        lines.append(_deps("Tools configured", tools.keys()))
        poetry = tools.get("poetry")
        if isinstance(poetry, dict):
            lines.append(_deps("Poetry dependencies", _versions(poetry.get("dependencies"))))
    return lines


def _composer(data: dict[str, Any]) -> list[str]:
    return [
        f"Package name: {data['name']}" if isinstance(data.get("name"), str) else "",
        _deps("Requires", _versions(data.get("require"))),
        _deps("Development requires", _versions(data.get("require-dev"))),
    ]


def _requirements(text: str) -> list[str]:
    items = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line and not line.startswith("-"):
            items.append(line)
    return [_deps("Requirements", items)]


def manifest_text(path: str, text: str) -> str:
    """A dependency file as plain lines: summarised when its format is known, else its text."""
    name = posixpath.basename(path).casefold()
    lines: list[str] = []
    try:
        if name in ("package.json", "deno.json"):
            data = json.loads(text)
            lines = _package_json(data) if isinstance(data, dict) else []
        elif name == "composer.json":
            data = json.loads(text)
            lines = _composer(data) if isinstance(data, dict) else []
        elif name == "pyproject.toml":
            lines = _pyproject(tomllib.loads(text))
        elif name.startswith("requirements") and name.endswith(".txt"):
            lines = _requirements(text)
    except (ValueError, tomllib.TOMLDecodeError):
        lines = []
    kept = [line for line in lines if line]
    if kept:
        return "\n".join(kept)
    return clean_text(text, RAW_CHARS, lines=True)


# -- the source ---------------------------------------------------------------------------------


class CodeSource:
    """The repositories Chat search may read, and what it reads in each."""

    def __init__(
        self,
        store: ProjectsStore,
        sources: Sources,
        vault_reader: VaultReader,
        reader: RepoReader | None = None,
    ) -> None:
        self._store = store
        self._sources = sources
        self._vault_reader = vault_reader
        self._reader = reader or RepoReader()

    def root(self) -> str | None:
        """The projects folder, while the code and vault sources are on; else None."""
        if not self._sources.enabled(SOURCE):
            return None
        if self._vault_reader.vault() is None:
            return None
        return self._store.get()

    def repos(self) -> list[CodeRepo] | None:
        """Every repository a project note names, or None when code can't be read at all."""
        root = self.root()
        vault = self._vault_reader.vault()
        if root is None or vault is None:
            return None
        listed = self._vault_reader.folder_notes(vault, PROJECTS)
        if listed is None:
            return []
        repos: list[CodeRepo] = []
        seen: set[str] = set()
        for note_path in listed:
            note = self._vault_reader.read(vault, note_path)
            if note is None:
                continue
            value = repo_line(note.text)
            if value is None:
                continue
            try:
                names = repo_names(value)
                path = self._reader.resolve(root, value)
            except ProjectRefused:
                continue
            key = path.casefold()
            if key in seen:
                continue
            commit = self.commit(path)
            if commit is None:
                continue
            seen.add(key)
            name = frontmatter(note.text).get("title") or title(note.text, stem(note_path))
            repos.append(
                CodeRepo(
                    name="/".join(names),
                    path=path,
                    commit=commit,
                    note=note_path,
                    title=clean_text(name, 120) or names[-1],
                )
            )
            if len(repos) >= MAX_REPOS:
                break
        return repos

    def commit(self, path: str) -> str | None:
        try:
            out = self._reader.git(
                path, ["rev-parse", "--verify", "--quiet", "HEAD^{commit}"], GIT_TIMEOUT_S
            )
        except GitError:
            return None
        sha = out.decode("ascii", "replace").strip()
        return sha if len(sha) == 40 and all(c in "0123456789abcdef" for c in sha) else None

    # -- reading one repository ------------------------------------------------------------------

    def _tree(self, repo: CodeRepo) -> list[tuple[str, int]]:
        """Every file at the commit: (path with "/", size), in git's order."""
        try:
            out = self._reader.git(
                repo.path, ["ls-tree", "-r", "-l", "-z", repo.commit], GIT_TIMEOUT_S
            )
        except GitError:
            return []
        files: list[tuple[str, int]] = []
        for entry in out.decode("utf-8", "replace").split("\0"):
            info, _, path = entry.partition("\t")
            parts = info.split()
            if len(parts) == 4 and parts[1] == "blob" and parts[3].isdigit():
                files.append((path, int(parts[3])))
                if len(files) >= MAX_TREE_ENTRIES:
                    break
        return files

    def _blob(self, repo: CodeRepo, path: str, size: int) -> str | None:
        if size > MAX_DOC_BYTES:
            return None
        try:
            data = self._reader.git(
                repo.path, ["cat-file", "blob", f"{repo.commit}:{path}"], GIT_TIMEOUT_S
            )
        except GitError:
            return None
        text = data.decode("utf-8", "replace").replace("\r\n", "\n")
        if find_secret([text]) is not None:
            return None
        return text

    def _commit_lines(self, repo: CodeRepo) -> tuple[str, str]:
        """The last commits as lines, newest first, and the newest one's day."""
        try:
            out = self._reader.git(
                repo.path,
                ["log", f"-{COMMITS}", "--no-color", "--format=%h%x1f%cs%x1f%s%x1e", repo.commit],
                GIT_TIMEOUT_S,
            )
        except GitError:
            return "", ""
        lines: list[str] = []
        newest = ""
        for record in out.decode("utf-8", "replace").split("\x1e"):
            fields = record.strip().split("\x1f")
            if len(fields) != 3:
                continue
            short, day, subject = fields
            newest = newest or clean_text(day, 10)
            if find_secret([subject]) is not None:
                continue
            lines.append(
                f"- {clean_text(day, 10)} {clean_text(short, 12)}: "
                f"{clean_text(subject, SUBJECT_CHARS)}"
            )
        return "\n".join(lines), newest

    def documents(self, repo: CodeRepo) -> list[CodeDoc]:
        files = self._tree(repo)
        visible = [(p, s) for p, s in files if not _skipped(p)]
        manifests = [(p, s) for p, s in visible if is_manifest(p)]
        top_docs = [(p, s) for p, s in visible if "/" not in p and p.casefold().endswith(".md")]
        docs_folder = [
            (p, s)
            for p, s in visible
            if p.count("/") == 1 and p.startswith("docs/") and p.casefold().endswith(".md")
        ]
        decisions = [
            (p, s)
            for p, s in visible
            if posixpath.dirname(p).casefold() in DECISION_FOLDERS and p.casefold().endswith(".md")
        ][:MAX_DECISIONS]

        out: list[CodeDoc] = []
        commits, newest = self._commit_lines(repo)
        languages = Counter(
            LANGUAGES[ext]
            for p, _ in visible
            if (ext := posixpath.splitext(p)[1].casefold()) in LANGUAGES
        )
        overview = "\n".join(
            line
            for line in (
                f"Code project {repo.title}, in the repository folder {repo.name}.",
                f"Its project note: {repo.note}.",
                f"Last commit: {newest} ({repo.commit[:7]})." if newest else "",
                _deps(
                    "Files by language",
                    (f"{name} {count}" for name, count in languages.most_common(10)),
                ),
                _deps("Dependency files", (p for p, _ in manifests)),
            )
            if line
        )
        out.append(self._doc(repo, OVERVIEW, split_text(f"{repo.title}{SEP}Overview", overview)))
        if commits:
            out.append(
                self._doc(
                    repo,
                    COMMITS_DOC,
                    split_text(f"{repo.title}{SEP}Recent commits", f"Recent commits:\n{commits}"),
                )
            )
        for path, size in manifests:
            text = self._blob(repo, path, size)
            if text is None:
                continue
            body = f"Dependency file {path} of {repo.title}.\n{manifest_text(path, text)}"
            out.append(self._doc(repo, path, split_text(f"{repo.title}{SEP}{path}", body)))
        for path, size in [*top_docs, *docs_folder, *decisions]:
            if len(out) >= MAX_DOCS_PER_REPO:
                break
            text = self._blob(repo, path, size)
            if text is None:
                continue
            out.append(self._doc(repo, path, split_note(f"{repo.title}{SEP}{path}", text)))
        return out[:MAX_DOCS_PER_REPO]

    @staticmethod
    def _doc(repo: CodeRepo, path: str, passages: list[Passage]) -> CodeDoc:
        text = "\n".join(f"{p.heading}\n{p.text}" for p in passages)
        return CodeDoc(f"{repo.name}:{path}", _sha(text), tuple(passages))
