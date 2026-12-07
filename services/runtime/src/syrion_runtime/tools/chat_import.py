"""Importing ChatGPT and Claude exports into the vault (6c, ADR-0034).

``syrion import chats FILE`` runs at the PC only, like ``syrion vault set``: whoever runs commands
there already holds that authority, and no HTTP route or tool imports anything.

The export is untrusted data. Only its ``conversations.json`` is read, never extracted to disk,
and at most ``MAX_EXPORT_BYTES`` of it. Each conversation becomes one note (or a few parts, when
it is long) in ``05_Archive/AI Chats/ChatGPT`` or ``.../Claude``:

- **Never overwriting.** A conversation whose id is already in the folder is left alone, so the
  same export can be imported again; a new name that exists already is refused by the
  exclusive create.
- **Secret-scanned.** A conversation in which the cloud tools' detector finds a key, token or
  private key is not written at all. The export still has it.
- **Inert text.** Each message sits in a fenced block, so Obsidian never loads an image, embeds a
  page or follows a link from it, and nothing in a message can add frontmatter or headings.
- **Text only.** Images, files and attachments are left out and say so.
- **Audited by count** (``chats.imported``): the provider and how many were written or left out,
  never titles or text.

The notes are PRIVATE and stay out of everything until the owner turns the ``chatgpt`` or
``claude`` source on (ADR-0029); both start off.

Claude's newer exports come as several ZIPs. Besides ``conversations``, two more are read the same
way (ADR-0034, 2026-12-07): ``projects/*.json`` become one note per project (its description,
instructions and documents) in ``.../Claude/Projects``, and ``memories/*.json`` one note of what
Claude remembers in ``.../Claude/Memories``. Claude's own example project is left out. A memory
note is named by a hash of its text, so a changed memory adds a new note and an unchanged one is
left alone.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import zipfile
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from syrion_runtime.tools import fs
from syrion_runtime.tools.cloud import find_secret
from syrion_runtime.tools.paths import FileRefused, PathPolicy
from syrion_runtime.tools.untrusted import clean_text
from syrion_runtime.tools.vault import (
    ARCHIVE_SOURCES,
    CHATS_FOLDER,
    Vault,
    VaultStore,
    hidden_name,
    restricted_name,
)

Provider = Literal["chatgpt", "claude"]
Kind = Literal["conversations", "projects", "memories"]
EXPORT_MEMBER = "conversations.json"
EXTRA_FOLDERS: dict[str, str] = {"projects": "Projects", "memories": "Memories"}  # in .../Claude
MAX_EXTRA_FILES = 10_000
NAME_ONLY = "The export has only this project's name: no description, instructions or documents.\n"
MAX_EXPORT_BYTES = 512 * 1024 * 1024
MAX_CONVERSATIONS = 50_000
MAX_MESSAGE_CHARS = 200_000
MAX_WALK = 100_000  # nodes followed in one ChatGPT conversation
PART_BYTES = 900 * 1024  # under the note tools' 1 MiB read limit
TITLE_CHARS = 60
SPEAKERS = {"chatgpt": "ChatGPT", "claude": "Claude"}
_ID = re.compile(r"[^0-9A-Za-z_-]")
_NAME_BAD = re.compile(r'[<>:"/\\|?*#^\[\]%{}`~$!]')
_KNOWN_ID = re.compile(r"\(([0-9A-Za-z_-]{8})\)(?: part \d+)?\.md$", re.IGNORECASE)
_TILDES = re.compile(r"~{3,}")
_MARKUP = re.compile(r"[\[\]<>]")  # no link, image, embed or HTML tag can form in a heading
_STEM = re.compile(
    r"^(?:\d{4}-\d{2}-\d{2}|undated) (.+) \(([0-9A-Za-z_-]{8})\)(?: part \d+)?\.md$",
    re.IGNORECASE,
)


class ImportRefused(ValueError):  # noqa: N818 - a refusal, like FileRefused
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class Message:
    role: Literal["user", "assistant"]
    text: str
    created: datetime | None


@dataclass(frozen=True, slots=True)
class Conversation:
    provider: Provider
    id: str
    title: str
    created: datetime | None
    updated: datetime | None
    messages: tuple[Message, ...]


@dataclass(frozen=True, slots=True)
class Section:
    heading: str
    text: str


@dataclass(frozen=True, slots=True)
class Project:
    id: str
    name: str
    created: datetime | None
    updated: datetime | None
    starter: bool  # Claude's own example project
    sections: tuple[Section, ...]


@dataclass(frozen=True, slots=True)
class Memory:
    id: str  # a hash of the text, so a changed memory is a new note
    sections: tuple[Section, ...]


@dataclass
class ImportResult:
    provider: Provider
    kind: Kind = "conversations"
    conversations: int = 0  # items read: conversations, projects or memory files
    written: int = 0  # conversations
    notes: int = 0  # files, counting parts
    already: int = 0
    secret: int = 0
    empty: int = 0
    unreadable: int = 0
    starter: int = 0
    folder: str = ""
    names: list[str] = field(default_factory=list)  # for a dry run's preview; never audited

    def audit_data(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "kind": self.kind,
            "conversations": self.conversations,
            "written": self.written,
            "notes": self.notes,
            "already": self.already,
            "secret": self.secret,
            "empty": self.empty,
            "unreadable": self.unreadable,
            "starter": self.starter,
        }


# -- reading the export -----------------------------------------------------------------------


def _read_member(path: str) -> bytes:
    with zipfile.ZipFile(path) as archive:
        members = [
            info
            for info in archive.infolist()
            if not info.is_dir()
            and info.filename.replace("\\", "/").rsplit("/", 1)[-1].casefold() == EXPORT_MEMBER
        ]
        if not members:
            raise ImportRefused("no_conversations", f"the ZIP has no {EXPORT_MEMBER}")
        member = min(members, key=lambda info: info.filename.count("/"))
        if member.file_size > MAX_EXPORT_BYTES:
            raise ImportRefused("too_large", f"{EXPORT_MEMBER} is larger than 512 MB")
        with archive.open(member) as stream:
            data = stream.read(MAX_EXPORT_BYTES + 1)  # a size the header lied about stops here
    if len(data) > MAX_EXPORT_BYTES:
        raise ImportRefused("too_large", f"{EXPORT_MEMBER} is larger than 512 MB")
    return data


def read_export(path: str) -> list[Any]:
    """The conversations list from an export ZIP, or from its conversations.json."""
    try:
        if zipfile.is_zipfile(path):
            data = _read_member(path)
        else:
            if os.path.getsize(path) > MAX_EXPORT_BYTES:
                raise ImportRefused("too_large", "the file is larger than 512 MB")
            with open(path, "rb") as file:
                data = file.read(MAX_EXPORT_BYTES + 1)
    except (OSError, zipfile.BadZipFile, RuntimeError) as error:
        raise ImportRefused("unreadable", type(error).__name__) from None
    try:
        items = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ImportRefused("not_an_export", f"{EXPORT_MEMBER} is not JSON") from None
    if not isinstance(items, list):
        raise ImportRefused("not_an_export", f"{EXPORT_MEMBER} is not a list of conversations")
    if len(items) > MAX_CONVERSATIONS:
        raise ImportRefused("too_many", f"more than {MAX_CONVERSATIONS} conversations")
    return items


def _extra_kind(name: str) -> str | None:
    parts = name.replace("\\", "/").split("/")
    if len(parts) < 2 or not parts[-1].casefold().endswith(".json"):
        return None
    folder = parts[-2].casefold()
    return folder if folder in EXTRA_FOLDERS else None


def read_claude_extra(path: str) -> tuple[Kind, list[Any]]:
    """The projects or the memories from one of Claude's export ZIPs, each file parsed (or None)."""
    try:
        with zipfile.ZipFile(path) as archive:
            found: dict[str, list[zipfile.ZipInfo]] = {}
            for info in archive.infolist():
                kind = None if info.is_dir() else _extra_kind(info.filename)
                if kind is not None:
                    found.setdefault(kind, []).append(info)
            if not found:
                raise ImportRefused(
                    "no_conversations", f"the ZIP has no {EXPORT_MEMBER}, projects or memories"
                )
            if len(found) > 1:
                raise ImportRefused("not_an_export", "the ZIP has both projects and memories")
            kind, members = next(iter(found.items()))
            if len(members) > MAX_EXTRA_FILES:
                raise ImportRefused("too_many", f"more than {MAX_EXTRA_FILES} files")
            left = MAX_EXPORT_BYTES
            items: list[Any] = []
            for member in sorted(members, key=lambda info: info.filename):
                with archive.open(member) as stream:
                    data = stream.read(left + 1)  # a size the header lied about stops here
                left -= len(data)
                if left < 0:
                    raise ImportRefused("too_large", f"the {kind} are larger than 512 MB")
                try:
                    items.append(json.loads(data.decode("utf-8-sig")))
                except (UnicodeDecodeError, ValueError, RecursionError):
                    items.append(None)
    except (OSError, zipfile.BadZipFile, RuntimeError) as error:
        raise ImportRefused("unreadable", type(error).__name__) from None
    return ("projects" if kind == "projects" else "memories"), items


def detect(items: list[Any]) -> Provider:
    for item in items:
        if isinstance(item, dict):
            if isinstance(item.get("mapping"), dict):
                return "chatgpt"
            if isinstance(item.get("chat_messages"), list):
                return "claude"
    raise ImportRefused("not_an_export", "neither a ChatGPT nor a Claude export")


def _time(value: object) -> datetime | None:
    try:
        if isinstance(value, int | float) and not isinstance(value, bool):
            return datetime.fromtimestamp(float(value), UTC)
        if isinstance(value, str) and value:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    except (ValueError, OverflowError, OSError):
        return None
    return None


def _id(value: object) -> str:
    return _ID.sub("", value)[:64] if isinstance(value, str) else ""


def _text(value: object) -> str:
    if isinstance(value, str):
        value = value.replace("\r\n", "\n").replace("\t", "    ")  # clean_text drops tabs
    return clean_text(value, MAX_MESSAGE_CHARS, lines=True)


def _chatgpt_message(node: object) -> Message | None:
    if not isinstance(node, dict) or not isinstance(node.get("message"), dict):
        return None
    message = node["message"]
    author = message.get("author")
    role = author.get("role") if isinstance(author, dict) else None
    if role not in ("user", "assistant"):
        return None  # system, tool and the like
    metadata = message.get("metadata")
    if isinstance(metadata, dict) and metadata.get("is_visually_hidden_from_conversation"):
        return None
    content = message.get("content")
    if not isinstance(content, dict):
        return None
    kind = content.get("content_type")
    pieces: list[str] = []
    if kind in ("text", "multimodal_text"):
        parts = content.get("parts")
        for part in parts if isinstance(parts, list) else ():
            if isinstance(part, str):
                pieces.append(part)
            elif isinstance(part, dict):
                pieces.append("[an image or file, left out]")
    elif kind == "code":
        code = content.get("text")
        pieces.append(code if isinstance(code, str) else "")
    else:
        return None  # reasoning, browsing results, memory and other internals
    text = _text("\n\n".join(p for p in pieces if p))
    if not text:
        return None
    return Message(role, text, _time(message.get("create_time")))


def parse_chatgpt(item: object) -> Conversation | None:
    if not isinstance(item, dict) or not isinstance(item.get("mapping"), dict):
        return None
    mapping: dict[str, Any] = item["mapping"]
    chain: list[Any] = []
    node_id = item.get("current_node")
    seen: set[str] = set()
    while isinstance(node_id, str) and node_id in mapping and node_id not in seen:
        if len(seen) >= MAX_WALK:
            break
        seen.add(node_id)
        node = mapping[node_id]
        chain.append(node)
        node_id = node.get("parent") if isinstance(node, dict) else None
    if not chain:  # no current branch recorded: every message, in time order
        chain = sorted(mapping.values(), key=_sort_key, reverse=True)
    messages = tuple(m for node in reversed(chain) if (m := _chatgpt_message(node)) is not None)
    return Conversation(
        "chatgpt",
        _id(item.get("conversation_id")) or _id(item.get("id")),
        clean_text(item.get("title"), 300),
        _time(item.get("create_time")),
        _time(item.get("update_time")),
        messages,
    )


def _sort_key(node: object) -> float:
    if isinstance(node, dict) and isinstance(node.get("message"), dict):
        value = node["message"].get("create_time")
        if isinstance(value, int | float) and not isinstance(value, bool):
            return float(value)
    return 0.0


def _claude_message(raw: object) -> Message | None:
    if not isinstance(raw, dict):
        return None
    sender = raw.get("sender")
    role: Literal["user", "assistant"]
    if sender == "human":
        role = "user"
    elif sender == "assistant":
        role = "assistant"
    else:
        return None
    pieces: list[str] = []
    content = raw.get("content")
    if isinstance(content, list) and content:
        for part in content:
            if (
                isinstance(part, dict)
                and part.get("type") == "text"
                and isinstance(part.get("text"), str)
            ):
                pieces.append(part["text"])
    elif isinstance(raw.get("text"), str):
        pieces.append(raw["text"])
    extra = sum(len(raw[key]) for key in ("attachments", "files") if isinstance(raw.get(key), list))
    if extra:
        pieces.append(f"[{extra} attached {'file' if extra == 1 else 'files'}, left out]")
    text = _text("\n\n".join(p for p in pieces if p))
    if not text:
        return None
    return Message(role, text, _time(raw.get("created_at")))


def parse_claude(item: object) -> Conversation | None:
    if not isinstance(item, dict) or not isinstance(item.get("chat_messages"), list):
        return None
    messages = tuple(m for raw in item["chat_messages"] if (m := _claude_message(raw)) is not None)
    return Conversation(
        "claude",
        _id(item.get("uuid")),
        clean_text(item.get("name"), 300),
        _time(item.get("created_at")),
        _time(item.get("updated_at")),
        messages,
    )


def _section(heading: str, value: object) -> Section | None:
    text = _text(value)
    return Section(heading, text) if text else None


def parse_project(item: object) -> Project | None:
    if not isinstance(item, dict) or not isinstance(item.get("docs", []), list):
        return None
    sections = [
        _section("Description", item.get("description")),
        _section("Instructions", item.get("prompt_template")),
    ]
    for doc in item.get("docs", []):
        if isinstance(doc, dict):
            name = clean_text(doc.get("filename"), 200) or "Untitled"
            sections.append(_section(f"Document: {name}", doc.get("content")))
    return Project(
        _id(item.get("uuid")),
        clean_text(item.get("name"), 300),
        _time(item.get("created_at")),
        _time(item.get("updated_at")),
        item.get("is_starter_project") is True,
        tuple(s for s in sections if s is not None),
    )


def _project_label(project_id: str, names: dict[str, str]) -> str:
    return names.get(_id(project_id)[:8].casefold()) or f"project {_id(project_id)[:8]}"


_PROJECT_PATH = re.compile(r"^/?projects/([0-9A-Za-z_-]+)(/.*)?$")


def parse_memory(item: object, names: dict[str, str] | None = None) -> Memory | None:
    """What Claude remembers: from all chats, for each project, and its memory files.

    ``names`` maps a project's eight-character id to its name, from the projects already imported.
    """
    if not isinstance(item, dict):
        return None
    names = names or {}
    sections = [_section("What Claude remembers from your chats", item.get("conversations_memory"))]
    projects = item.get("project_memories")
    for project_id, text in projects.items() if isinstance(projects, dict) else ():
        sections.append(_section(f"Project memory: {_project_label(project_id, names)}", text))
    files = item.get("memory_files")
    for file in files if isinstance(files, list) else ():
        if not isinstance(file, dict):
            continue
        path = clean_text(file.get("path"), 300) or "untitled"
        if (match := _PROJECT_PATH.match(path)) is not None:
            path = f"projects/{_project_label(match[1], names)}{match[2] or ''}"
        sections.append(_section(f"Memory file: {path}", file.get("content")))
    kept = tuple(s for s in sections if s is not None)
    digest = hashlib.sha256(
        json.dumps([[s.heading, s.text] for s in kept], ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return Memory(digest[:8], kept)


def conversations(items: list[Any], provider: Provider) -> Iterator[Conversation | None]:
    parse = parse_chatgpt if provider == "chatgpt" else parse_claude
    for item in items:
        yield parse(item)


# -- writing the notes ------------------------------------------------------------------------


def _day(when: datetime | None) -> str:
    return when.strftime("%Y-%m-%d") if when else "undated"


def _stamp(when: datetime | None) -> str:
    return when.strftime("%Y-%m-%d %H:%M UTC") if when else "no time"


def _heading(text: str) -> str:
    """One line of heading text in which no Markdown link, image, embed or tag can form."""
    return " ".join(_MARKUP.sub(" ", text).split()).lstrip("#").strip()


def note_title(conversation: Conversation) -> str:
    return _heading(conversation.title) or "Untitled"


def _stem(when: datetime | None, title: str, short_id: str) -> str:
    """``2026-11-03 Title words (abcd1234)``: safe on Windows, Android and in Obsidian links."""
    name = _NAME_BAD.sub(" ", title)
    name = " ".join(name.split())[:TITLE_CHARS].strip(" .") or "Untitled"
    return f"{_day(when)} {name} ({short_id[:8]})"


def file_stem(conversation: Conversation) -> str:
    return _stem(conversation.created, note_title(conversation), conversation.id)


def _fence(text: str) -> str:
    longest = max((len(m.group()) for m in _TILDES.finditer(text)), default=2)
    return "~" * max(3, longest + 1)


def _message_block(conversation: Conversation, message: Message) -> str:
    speaker = "You" if message.role == "user" else SPEAKERS[conversation.provider]
    fence = _fence(message.text)
    return f"## {speaker} · {_stamp(message.created)}\n\n{fence}text\n{message.text}\n{fence}\n"


def _section_block(section: Section) -> str:
    fence = _fence(section.text)
    return f"## {_heading(section.heading) or 'Untitled'}\n\n{fence}text\n{section.text}\n{fence}\n"


def _assemble(front: list[str], title: str, intro: str, blocks: list[str]) -> list[str]:
    """Frontmatter, title and intro over the blocks, split into parts each under PART_BYTES."""
    parts: list[list[str]] = [[]]
    size = 0
    for block in blocks:
        length = len(block.encode("utf-8"))
        if parts[-1] and size + length > PART_BYTES - 4096:
            parts.append([])
            size = 0
        parts[-1].append(block)
        size += length
    out: list[str] = []
    for number, part in enumerate(parts, start=1):
        label = f" (part {number} of {len(parts)})" if len(parts) > 1 else ""
        head = "---\n" + "".join(f"{line}\n" for line in front) + "---\n"
        out.append(f"{head}# {title}{label}\n\n{intro}\n\n" + "\n".join(part))
    return out


def render(conversation: Conversation, imported: datetime) -> list[str]:
    """The note's text, or several parts each under PART_BYTES."""
    day = imported.strftime("%Y-%m-%d")
    return _assemble(
        [
            "classification: private",
            f"source: {conversation.provider}",
            f"conversation: {conversation.id}",
            f"created: {_day(conversation.created)}",
            f"updated: {_day(conversation.updated)}",
            f"imported: {day}",
        ],
        note_title(conversation),
        f"Imported from {SPEAKERS[conversation.provider]} on {day}. Each message is kept as "
        "plain text: links and images in it are never opened.",
        [_message_block(conversation, m) for m in conversation.messages],
    )


def render_project(project: Project, imported: datetime) -> list[str]:
    day = imported.strftime("%Y-%m-%d")
    return _assemble(
        [
            "classification: private",
            "source: claude",
            f"project: {project.id}",
            f"created: {_day(project.created)}",
            f"updated: {_day(project.updated)}",
            f"imported: {day}",
        ],
        _heading(project.name) or "Untitled",
        f"A Claude project, imported on {day}: its description, instructions and documents, "
        "kept as plain text. Links and images in it are never opened.",
        [_section_block(s) for s in project.sections] or [NAME_ONLY],
    )


def render_memory(memory: Memory, imported: datetime) -> list[str]:
    day = imported.strftime("%Y-%m-%d")
    return _assemble(
        ["classification: private", "source: claude", f"memory: {memory.id}", f"imported: {day}"],
        f"What Claude remembered on {day}",
        f"Claude's memory, imported on {day}, kept as plain text. Links and images in it are "
        "never opened.",
        [_section_block(s) for s in memory.sections],
    )


def memory_stem(memory: Memory, imported: datetime) -> str:
    return _stem(imported, "Claude memory", memory.id)


def project_stem(project: Project) -> str:
    return _stem(project.created, _heading(project.name) or "Untitled", project.id)


def _known_ids(folder: str) -> set[str]:
    try:
        entries, _ = fs.list_directory(folder, 1_000_000)
    except FileRefused:
        return set()
    known: set[str] = set()
    for entry in entries:
        match = _KNOWN_ID.search(entry.name)
        if match and entry.kind == "file":
            known.add(match.group(1).casefold())
    return known


def _project_names(folder: str) -> dict[str, str]:
    """Each imported project's eight-character id and name, from the notes' file names."""
    try:
        entries, _ = fs.list_directory(folder, 1_000_000)
    except FileRefused:
        return {}
    names: dict[str, str] = {}
    for entry in entries:
        match = _STEM.match(entry.name)
        if match and entry.kind == "file":
            names[match[2].casefold()] = match[1]
    return names


def target_folder(
    vaults: VaultStore, policy: PathPolicy, provider: Provider, below: str | None = None
) -> tuple[Vault, str]:
    """``<vault>/05_Archive/AI Chats/<Provider>[/<below>]``, checked like a note write."""
    vault = vaults.get()
    if vault is None:
        raise ImportRefused("no_vault", "run `syrion vault set PATH` first")
    path = vault.path
    for name in (*CHATS_FOLDER, ARCHIVE_SOURCES[provider], *((below,) if below else ())):
        path = vaults.flavour.join(path, name)
    names = vaults.relative(vault, path) or ()
    if any(hidden_name(n) or restricted_name(n) for n in names):
        raise ImportRefused("restricted", "the archive folder is hidden or RESTRICTED")
    try:
        policy.check(path)
    except FileRefused as error:
        raise ImportRefused(error.code, error.detail) from None
    return vault, path


def _make_folders(vaults: VaultStore, vault: Vault, folder: str) -> None:
    """Create the archive folders one by one, each checked to be a real folder (no link)."""
    names = vaults.relative(vault, folder) or ()
    path = vault.path
    for name in names:
        path = vaults.flavour.join(path, name)
        if not os.path.lexists(path):
            try:
                os.mkdir(path)
            except FileExistsError:
                pass
            except OSError as error:
                raise ImportRefused("io_error", error.strerror or "") from None
        try:
            fs.check_directory(path)
        except FileRefused as error:
            raise ImportRefused(error.code, error.detail) from None


def import_chats(
    items: list[Any],
    vaults: VaultStore,
    policy: PathPolicy,
    *,
    dry_run: bool = False,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    on_progress: Callable[[int], None] | None = None,
) -> ImportResult:
    provider = detect(items)
    vault, folder = target_folder(vaults, policy, provider)
    result = ImportResult(provider, folder=folder)
    known = _known_ids(folder) if os.path.isdir(folder) else set()
    made = False
    imported = clock()
    for n, conversation in enumerate(conversations(items, provider), start=1):
        result.conversations += 1
        if on_progress is not None and n % 500 == 0:
            on_progress(n)
        if conversation is None or len(conversation.id) < 8:
            result.unreadable += 1
            continue
        if conversation.id[:8].casefold() in known:
            result.already += 1
            continue
        if not conversation.messages:
            result.empty += 1
            continue
        texts = render(conversation, imported)
        if find_secret(texts) is not None:
            result.secret += 1
            continue
        known.add(conversation.id[:8].casefold())
        made = _place(result, vaults, vault, file_stem(conversation), texts, dry_run, made)
    return result


def import_claude_extra(
    kind: Kind,
    items: list[Any],
    vaults: VaultStore,
    policy: PathPolicy,
    *,
    dry_run: bool = False,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> ImportResult:
    """Claude's projects or memories, one note each, in ``.../Claude/Projects`` or ``/Memories``."""
    if kind == "conversations":
        raise ImportRefused("not_an_export", "conversations go through import_chats")
    vault, folder = target_folder(vaults, policy, "claude", EXTRA_FOLDERS[kind])
    result = ImportResult("claude", kind, folder=folder)
    known = _known_ids(folder) if os.path.isdir(folder) else set()
    names: dict[str, str] = {}
    if kind == "memories":
        _, projects = target_folder(vaults, policy, "claude", EXTRA_FOLDERS["projects"])
        names = _project_names(projects) if os.path.isdir(projects) else {}
    made = False
    imported = clock()
    for item in items:
        result.conversations += 1
        if kind == "projects":
            project = parse_project(item)
            if project is None or len(project.id) < 8:
                result.unreadable += 1
                continue
            if project.starter:
                result.starter += 1
                continue
            short, sections = project.id[:8], project.sections
            texts, stem = render_project(project, imported), project_stem(project)
        else:
            memory = parse_memory(item, names)
            if memory is None:
                result.unreadable += 1
                continue
            short, sections = memory.id, memory.sections
            texts, stem = render_memory(memory, imported), memory_stem(memory, imported)
        if short.casefold() in known:
            result.already += 1
            continue
        if kind == "memories" and not sections:  # a project with only a name still names it
            result.empty += 1
            continue
        if find_secret(texts) is not None:
            result.secret += 1
            continue
        known.add(short.casefold())
        made = _place(result, vaults, vault, stem, texts, dry_run, made)
    return result


def _place(
    result: ImportResult,
    vaults: VaultStore,
    vault: Vault,
    stem: str,
    texts: list[str],
    dry_run: bool,
    made: bool,
) -> bool:
    """Count or write one item's notes into ``result.folder``; returns whether it exists now."""
    names = (
        [f"{stem}.md"]
        if len(texts) == 1
        else [f"{stem} part {k}.md" for k in range(1, len(texts) + 1)]
    )
    if dry_run:
        result.written += 1
        result.notes += len(texts)
        if len(result.names) < 10:
            result.names.extend(names[:1])
        return made
    if not made:
        _make_folders(vaults, vault, result.folder)
    wrote = _write_all(vaults, result.folder, names, texts)
    if wrote:
        result.written += 1
        result.notes += wrote
    else:
        result.already += 1
    return True


def _write_all(vaults: VaultStore, folder: str, names: Iterable[str], texts: list[str]) -> int:
    """Write each part; a name that exists is left alone. Returns how many were written."""
    wrote = 0
    for name, text in zip(names, texts, strict=True):
        try:
            fs.write_new_file(vaults.flavour.join(folder, name), text.encode("utf-8"))
        except FileRefused as error:
            if error.code == "exists":
                continue
            raise ImportRefused(error.code, error.detail) from None
        wrote += 1
    return wrote
