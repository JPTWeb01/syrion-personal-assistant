"""Keeping the search index in step with the vault and the past chats (ADR-0033).

Only a source Chat may search is indexed. A pass reads every note the vault source covers through
the same checked handles and rules as ``obsidian.search`` (no hidden or RESTRICTED folder, no
RESTRICTED note by frontmatter or content, inside the vault, allowed by the path policy), hashes
it and re-splits only the notes whose SHA-256 changed. A note that is gone, or has become
RESTRICTED, leaves the index. A source whose switch is off, or expired, is forgotten.

Job Finder (6d-2) is read from its clone's last fetched commit, only when that commit changed
since the last pass; a match, lesson or guide that is no longer there leaves the index. The code
projects (ADR-0054) are read the same way: each repository again only when its last commit changed.
Mail (ADR-0064) is read from the Mail agent's store: every message but Suspicious ones, again when
its text, summary or verdict changed; mail that was deleted or became Suspicious leaves the index.

Embeddings come afterwards, in small batches, and only while no chat reply is running, so
indexing never slows the owner down. Without the embedding model the passages wait, and search
uses their words alone.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

from sqlalchemy import Engine, func, select

from syrion_runtime.chat.store import ChatStore
from syrion_runtime.llm.errors import LLMError
from syrion_runtime.search.chunks import split_conversation, split_note, split_text
from syrion_runtime.search.index import DocInfo, IndexFull, SearchIndex
from syrion_runtime.search.jobs import JobsSource
from syrion_runtime.search.permission import INDEXED, ChatSearchPermission
from syrion_runtime.sources import Sources
from syrion_runtime.storage.models import Conversation, StoredMessage
from syrion_runtime.tools import fs
from syrion_runtime.tools.paths import FileRefused, PathPolicy
from syrion_runtime.tools.vault import (
    NoteClass,
    Vault,
    VaultStore,
    archive_source,
    content_class,
    hidden_name,
    restricted_name,
)

if TYPE_CHECKING:
    from syrion_runtime.mail.store import MailStore
    from syrion_runtime.search.code import CodeSource

log = logging.getLogger(__name__)

READ_LIMIT = 1024 * 1024
MAX_NOTES = 5000
MAX_FOLDER_ENTRIES = 2000
NOTE_SUFFIX = ".md"
EMBED_BATCH = 16
PASS_EVERY_S = 600.0
NOMIC_PREFIXES = ("search_document: ", "search_query: ")


# -- embeddings ---------------------------------------------------------------------------------


class EmbedProvider(Protocol):
    """What the embedder needs from Ollama (OllamaProvider has both)."""

    def installed(self) -> set[str]: ...  # pragma: no cover - a protocol

    def embed(self, model: str, texts: list[str]) -> list[list[float]]: ...  # pragma: no cover


class Embedder:
    def __init__(self, provider: EmbedProvider, model: str) -> None:
        self._provider = provider
        self.model = model
        nomic = model.split(":", 1)[0].endswith("nomic-embed-text")
        self._doc_prefix, self._query_prefix = NOMIC_PREFIXES if nomic else ("", "")

    def available(self) -> bool:
        try:
            names = self._provider.installed()
        except LLMError:
            return False
        wanted = self.model if ":" in self.model else f"{self.model}:latest"
        return self.model in names or wanted in names

    def documents(self, texts: list[str]) -> list[list[float]]:
        return self._provider.embed(self.model, [self._doc_prefix + t for t in texts])

    def query(self, question: str) -> list[float] | None:
        """The question's embedding, or None to search by words alone."""
        try:
            return self._provider.embed(self.model, [self._query_prefix + question])[0]
        except LLMError:
            return None


# -- the vault ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NoteRead:
    sha256: str
    size: int
    mtime: int
    classification: NoteClass
    text: str


class VaultReader:
    """The vault as ``obsidian.search`` sees it, for the index."""

    def __init__(self, policy: PathPolicy, vaults: VaultStore, sources: Sources) -> None:
        self._policy = policy
        self._vaults = vaults
        self._sources = sources

    def vault(self) -> Vault | None:
        if not self._sources.enabled("vault"):
            return None
        return self._vaults.get()

    def _skip_folder(self, vault: Vault, path: str, name: str) -> bool:
        if hidden_name(name) or restricted_name(name) or self._policy.hidden(path):
            return True
        try:
            self._policy.check(path)
        except FileRefused:
            return True
        names = self._vaults.relative(vault, path)
        if names is None:
            return True
        return self._archive_off(names)

    def _archive_off(self, names: Sequence[str]) -> bool:
        """Inside an imported-chats folder whose source is off (ADR-0034)."""
        archive = archive_source(names)
        return archive is not None and not self._sources.enabled(archive)

    def notes(self, vault: Vault) -> Iterator[tuple[str, str]]:
        """(relative path with "/", absolute path) of every note, depth first, in name order."""
        flavour = self._policy.flavour
        try:
            self._policy.check(vault.path)
        except FileRefused:
            return
        pending = [vault.path]
        seen = 0
        while pending:
            folder = pending.pop()
            try:
                entries, _ = fs.list_directory(folder, MAX_FOLDER_ENTRIES)
            except FileRefused:
                continue
            folders: list[str] = []
            for entry in sorted(entries, key=lambda e: e.name.casefold()):
                path = flavour.join(folder, entry.name)
                if entry.kind == "directory":
                    if not self._skip_folder(vault, path, entry.name):
                        folders.append(path)
                    continue
                if (
                    entry.kind != "file"
                    or hidden_name(entry.name)
                    or not entry.name.casefold().endswith(NOTE_SUFFIX)
                ):
                    continue
                names = self._vaults.relative(vault, path)
                if not names:
                    continue
                seen += 1
                if seen > MAX_NOTES:
                    return
                yield "/".join(names), path
            pending.extend(reversed(folders))

    def folder_notes(self, vault: Vault, relative: str) -> list[str] | None:
        """The notes directly in one folder (relative paths with "/"), in name order.

        None when the folder isn't there or may not be read: hidden, restricted, refused by the
        roots, or an imported-chats folder whose source is off. Checked as the walk checks them.
        """
        path = self.absolute(vault, relative)
        if path is None:
            return None
        names = [n for n in relative.split("/") if n]
        if any(hidden_name(n) or restricted_name(n) for n in names) or self._archive_off(names):
            return None
        if self._policy.hidden(path):
            return None
        try:
            self._policy.check(path)
            entries, _ = fs.list_directory(path, MAX_FOLDER_ENTRIES)
        except FileRefused:
            return None
        found: list[str] = []
        for entry in sorted(entries, key=lambda e: e.name.casefold()):
            if (
                entry.kind == "file"
                and not hidden_name(entry.name)
                and entry.name.casefold().endswith(NOTE_SUFFIX)
            ):
                found.append("/".join([*names, entry.name]))
        return found

    def absolute(self, vault: Vault, relative: str) -> str | None:
        names = [n for n in relative.split("/") if n]
        if not names or any(n in (".", "..") for n in names):
            return None
        path = vault.path
        for name in names:
            path = self._policy.flavour.join(path, name)
        return path if self._vaults.relative(vault, path) == tuple(names) else None

    def read(self, vault: Vault, relative: str) -> NoteRead | None:
        """The note, checked as ``obsidian.read_note`` checks it; None when it may not be used."""
        path = self.absolute(vault, relative)
        if path is None:
            return None
        names = relative.split("/")
        if any(hidden_name(n) for n in names) or any(restricted_name(n) for n in names[:-1]):
            return None
        if self._archive_off(names):
            return None
        if not names[-1].casefold().endswith(NOTE_SUFFIX):
            return None
        try:
            self._policy.check(path)
            data = fs.read_file(path, READ_LIMIT + 1)
        except FileRefused:
            return None
        if len(data) > READ_LIMIT:
            return None
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            return None
        classification = content_class(text)
        if classification is NoteClass.RESTRICTED:
            return None
        try:
            mtime = int(os.stat(path).st_mtime)
        except OSError:
            mtime = 0
        return NoteRead(hashlib.sha256(data).hexdigest(), len(data), mtime, classification, text)


# -- the worker ---------------------------------------------------------------------------------


@dataclass
class IndexStatus:
    running: bool = False
    last_pass: int | None = None
    embedding_model: str = ""
    embedding_available: bool = False
    full: bool = False
    error: str | None = None
    notes_seen: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


class Activity:
    """Chat replies in progress; indexing waits while there are any."""

    def __init__(self) -> None:
        self._count = 0
        self._lock = threading.Lock()

    @contextlib.contextmanager
    def replying(self) -> Iterator[None]:
        with self._lock:
            self._count += 1
        try:
            yield
        finally:
            with self._lock:
                self._count -= 1

    def busy(self) -> bool:
        with self._lock:
            return self._count > 0


class Indexer:
    def __init__(
        self,
        *,
        engine: Engine,
        index: SearchIndex,
        permission: ChatSearchPermission,
        reader: VaultReader,
        chats: ChatStore,
        embedder: Embedder,
        stopped: Callable[[], bool],
        activity: Activity,
        jobs: JobsSource | None = None,
        code: CodeSource | None = None,
        mail: MailStore | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._engine = engine
        self._mail = mail
        self._jobs = jobs
        self._jobs_commit: str | None = None  # what the jobs index was last built from
        self._code = code
        self._code_commits: dict[str, str] = {}  # repository name -> the commit it was read at
        self.index = index
        self._permission = permission
        self._reader = reader
        self._chats = chats
        self.embedder = embedder
        self._stopped = stopped
        self._activity = activity
        self._clock = clock
        self.status = IndexStatus(embedding_model=embedder.model)
        self._wake = threading.Event()
        self._quit = threading.Event()
        self._pass_lock = threading.Lock()
        self._thread: threading.Thread | None = None

    # -- running -----------------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="syrion-index", daemon=True)
            self._thread.start()

    def close(self) -> None:
        self._quit.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
            self._thread = None

    def request(self) -> None:
        """Run a pass soon (a switch changed, or the owner asked for a rebuild)."""
        self._wake.set()

    def _loop(self) -> None:
        while not self._quit.is_set():
            try:
                self.run_pass()
            except Exception as error:  # noqa: BLE001 - the worker keeps going; reported by type
                log.warning("index pass failed: %s", type(error).__name__)
                self.status.error = type(error).__name__
            self._wake.wait(PASS_EVERY_S)
            self._wake.clear()

    def _yield(self) -> bool:
        """Wait while a chat reply runs. False when the pass should end."""
        while self._activity.busy():
            if self._quit.wait(0.5):
                return False
        return not self._quit.is_set() and not self._stopped()

    # -- one pass ----------------------------------------------------------------------------

    def run_pass(self) -> None:
        with self._pass_lock:
            if self._stopped():
                return
            self.status.running = True
            self.status.error = None
            try:
                self._permission.expire()
                for source in INDEXED:
                    if not self._permission.allowed(source):
                        if self.index.documents(source):
                            self.index.clear(source)
                        if source == "jobs":
                            self._jobs_commit = None
                        elif source == "code":
                            self._code_commits = {}
                        continue
                    if source == "vault":
                        self._index_vault()
                    elif source == "chats":
                        self._index_chats()
                    elif source == "jobs":
                        self._index_jobs()
                    elif source == "mail":
                        self._index_mail()
                    else:
                        self._index_code()
                self._embed()
                self.status.last_pass = int(self._clock())
            finally:
                self.status.running = False

    def rebuild(self) -> None:
        """Forget everything; the next pass starts over."""
        with self._pass_lock:
            self.index.clear()
            self.status.full = False
            self._jobs_commit = None
            self._code_commits = {}
        self.request()

    def _put(self, source: str, path: str, **values: object) -> bool:
        try:
            self.index.put(source, path, **values)  # type: ignore[arg-type]
        except IndexFull:
            self.status.full = True
            return False
        return True

    def _index_vault(self) -> None:
        vault = self._reader.vault()
        known = self.index.documents("vault")
        if vault is None:
            self.index.clear("vault")
            return
        seen: set[str] = set()
        self.status.full = False
        for relative, _ in self._reader.notes(vault):
            if not self._yield():
                return
            seen.add(relative)
            self.refresh_note(vault, relative, known.get(relative))
        self.status.notes_seen = len(seen)
        self.index.remove("vault", [p for p in known if p not in seen])

    def refresh_note(self, vault: Vault, relative: str, known: DocInfo | None = None) -> bool:
        """Index one note again if it changed. False when it may no longer be used (it is
        removed then)."""
        note = self._reader.read(vault, relative)
        if note is None:
            self.index.remove("vault", [relative])
            return False
        info = known if known is not None else self.index.documents("vault").get(relative)
        if info is not None and info.sha256 == note.sha256:
            if (info.size, info.mtime) != (note.size, note.mtime):
                self.index.touch("vault", relative, size=note.size, mtime=note.mtime)
            return True
        title = relative.rsplit("/", 1)[-1][: -len(NOTE_SUFFIX)]
        return self._put(
            "vault",
            relative,
            sha256=note.sha256,
            size=note.size,
            mtime=note.mtime,
            classification=note.classification.value.lower(),
            passages=split_note(title, note.text),
        )

    def _index_chats(self) -> None:
        known = self.index.documents("chats")
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(
                    Conversation.id,
                    Conversation.updated_at,
                    func.count(StoredMessage.id),
                    func.max(StoredMessage.id),
                )
                .outerjoin(StoredMessage, StoredMessage.conversation_id == Conversation.id)
                .group_by(Conversation.id)
            ).all()
        current = {r[0] for r in rows}
        for conversation_id, updated_at, count, last in rows:
            if not self._yield():
                return
            stamp = hashlib.sha256(f"{updated_at}:{count}:{last}".encode()).hexdigest()
            info = known.get(conversation_id)
            if info is not None and info.sha256 == stamp:
                continue
            try:
                summary, messages = self._chats.get(conversation_id)
            except Exception:  # noqa: BLE001 - deleted meanwhile
                log.debug("conversation gone while indexing")
                continue
            turns: list[tuple[str, str]] = []
            question: str | None = None
            for m in messages:
                if m.role == "user":
                    question = m.content
                elif question is not None and m.status != "error" and m.content.strip():
                    turns.append((question, m.content))
                    question = None
            self._put(
                "chats",
                conversation_id,
                sha256=stamp,
                size=sum(len(q) + len(a) for q, a in turns),
                mtime=int(updated_at),
                classification="private",
                passages=split_conversation(summary.title, turns),
            )
        self.index.remove("chats", [p for p in known if p not in current])

    def _index_mail(self) -> None:
        known = self.index.documents("mail")
        if self._mail is None:
            self.index.clear("mail")
            return
        current: set[str] = set()
        for message in self._mail.for_index():
            if not self._yield():
                return
            current.add(message.id)
            body = f"{message.summary}\n\n{message.text}" if message.summary else message.text
            stamp = hashlib.sha256(
                f"{message.verdict}\0{message.subject}\0{body}".encode()
            ).hexdigest()
            info = known.get(message.id)
            if info is not None and info.sha256 == stamp:
                continue
            sender = message.sender_name or message.sender_address
            self._put(
                "mail",
                message.id,
                sha256=stamp,
                size=len(body),
                mtime=int(message.received_at),
                classification="private",
                passages=split_text(f"{sender}: {message.subject}", body),
            )
        self.index.remove("mail", [p for p in known if p not in current])

    def mail_current(self, message_id: str) -> bool:
        """A mail passage may still be used: the message is stored and isn't Suspicious."""
        if self._mail is None:
            return False
        message = self._mail.get(message_id)
        return message is not None and message.verdict != "suspicious"

    def _index_jobs(self) -> None:
        repo = self._jobs.repo() if self._jobs is not None else None
        commit = self._jobs.commit(repo) if self._jobs is not None and repo else None
        if self._jobs is None or repo is None or commit is None:
            self.index.clear("jobs")
            self._jobs_commit = None
            return
        known = self.index.documents("jobs")
        if commit == self._jobs_commit and known:
            return
        docs = self._jobs.documents(repo)
        if docs is None:
            self.index.clear("jobs")
            self._jobs_commit = None
            return
        now = int(self._clock())
        complete = True
        for doc in docs:
            if not self._yield():
                return
            info = known.get(doc.path)
            if info is not None and info.sha256 == doc.sha256:
                continue
            complete = (
                self._put(
                    "jobs",
                    doc.path,
                    sha256=doc.sha256,
                    size=sum(len(p.text) for p in doc.passages),
                    mtime=now,
                    classification="private",
                    passages=doc.passages,
                )
                and complete
            )
        current = {d.path for d in docs}
        self.index.remove("jobs", [p for p in known if p not in current])
        self._jobs_commit = commit if complete else None

    def _index_code(self) -> None:
        code = self._code
        repos = code.repos() if code is not None else None
        if code is None or repos is None:
            self.index.clear("code")
            self._code_commits = {}
            return
        known = self.index.documents("code")
        current: set[str] = set()
        for repo in repos:
            if not self._yield():
                return
            prefix = f"{repo.name}:"
            kept = {p for p in known if p.startswith(prefix)}
            if self._code_commits.get(repo.name) == repo.commit and kept:
                current |= kept
                continue
            now = int(self._clock())
            complete = True
            for doc in code.documents(repo):
                if not self._yield():
                    return
                current.add(doc.path)
                info = known.get(doc.path)
                if info is not None and info.sha256 == doc.sha256:
                    continue
                complete = (
                    self._put(
                        "code",
                        doc.path,
                        sha256=doc.sha256,
                        size=sum(len(p.text) for p in doc.passages),
                        mtime=now,
                        classification="private",
                        passages=doc.passages,
                    )
                    and complete
                )
            if complete:
                self._code_commits[repo.name] = repo.commit
            else:
                self._code_commits.pop(repo.name, None)
        self.index.remove("code", [p for p in known if p not in current])
        names = {r.name for r in repos}
        self._code_commits = {n: c for n, c in self._code_commits.items() if n in names}

    def code_current(self) -> bool:
        """The code projects may still be used: their sources are on and the folder is set."""
        return self._code is not None and self._code.root() is not None

    def jobs_current(self) -> bool:
        """Job Finder may still be used: its source is on and its clone is still recorded."""
        return self._jobs is not None and self._jobs.repo() is not None

    def _embed(self) -> None:
        if not self.index.unembedded(1):
            if self.index.stats().embedded and not self.status.embedding_available:
                self.status.embedding_available = self.embedder.available()
            return
        available = self.embedder.available()
        self.status.embedding_available = available
        if not available:
            return
        while self._yield():
            batch = self.index.unembedded(EMBED_BATCH)
            if not batch:
                return
            try:
                vectors = self.embedder.documents([f"{h}\n{t}" for _, h, t in batch])
            except LLMError as error:
                self.status.error = error.code
                return
            self.index.set_embeddings(
                [(cid, v) for (cid, _, _), v in zip(batch, vectors, strict=True)]
            )
