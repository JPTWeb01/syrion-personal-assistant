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
"""

from __future__ import annotations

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
EXPORT_MEMBER = "conversations.json"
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


@dataclass
class ImportResult:
    provider: Provider
    conversations: int = 0
    written: int = 0  # conversations
    notes: int = 0  # files, counting parts
    already: int = 0
    secret: int = 0
    empty: int = 0
    unreadable: int = 0
    folder: str = ""
    names: list[str] = field(default_factory=list)  # for a dry run's preview; never audited

    def audit_data(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "conversations": self.conversations,
            "written": self.written,
            "notes": self.notes,
            "already": self.already,
            "secret": self.secret,
            "empty": self.empty,
            "unreadable": self.unreadable,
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


def conversations(items: list[Any], provider: Provider) -> Iterator[Conversation | None]:
    parse = parse_chatgpt if provider == "chatgpt" else parse_claude
    for item in items:
        yield parse(item)


# -- writing the notes ------------------------------------------------------------------------


def _day(when: datetime | None) -> str:
    return when.strftime("%Y-%m-%d") if when else "undated"


def _stamp(when: datetime | None) -> str:
    return when.strftime("%Y-%m-%d %H:%M UTC") if when else "no time"


def note_title(conversation: Conversation) -> str:
    title = " ".join(conversation.title.split()).lstrip("#").strip()
    return title or "Untitled"


def file_stem(conversation: Conversation) -> str:
    """``2026-11-03 Title words (abcd1234)``: safe on Windows, Android and in Obsidian links."""
    name = _NAME_BAD.sub(" ", note_title(conversation))
    name = " ".join(name.split())[:TITLE_CHARS].strip(" .") or "Untitled"
    return f"{_day(conversation.created)} {name} ({conversation.id[:8]})"


def _fence(text: str) -> str:
    longest = max((len(m.group()) for m in _TILDES.finditer(text)), default=2)
    return "~" * max(3, longest + 1)


def _message_block(conversation: Conversation, message: Message) -> str:
    speaker = "You" if message.role == "user" else SPEAKERS[conversation.provider]
    fence = _fence(message.text)
    return f"## {speaker} · {_stamp(message.created)}\n\n{fence}text\n{message.text}\n{fence}\n"


def render(conversation: Conversation, imported: datetime) -> list[str]:
    """The note's text, or several parts each under PART_BYTES."""
    title = note_title(conversation)
    provider = SPEAKERS[conversation.provider]
    blocks = [_message_block(conversation, m) for m in conversation.messages]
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
        head = (
            "---\n"
            "classification: private\n"
            f"source: {conversation.provider}\n"
            f"conversation: {conversation.id}\n"
            f"created: {_day(conversation.created)}\n"
            f"updated: {_day(conversation.updated)}\n"
            f"imported: {imported.strftime('%Y-%m-%d')}\n"
            "---\n"
            f"# {title}{label}\n\n"
            f"Imported from {provider} on {imported.strftime('%Y-%m-%d')}. Each message is kept as "
            "plain text: links and images in it are never opened.\n\n"
        )
        out.append(head + "\n".join(part))
    return out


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


def target_folder(vaults: VaultStore, policy: PathPolicy, provider: Provider) -> tuple[Vault, str]:
    """``<vault>/05_Archive/AI Chats/<Provider>``, checked like a note write."""
    vault = vaults.get()
    if vault is None:
        raise ImportRefused("no_vault", "run `syrion vault set PATH` first")
    path = vault.path
    for name in (*CHATS_FOLDER, ARCHIVE_SOURCES[provider]):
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
        stem = file_stem(conversation)
        names = (
            [f"{stem}.md"]
            if len(texts) == 1
            else [f"{stem} part {k}.md" for k in range(1, len(texts) + 1)]
        )
        known.add(conversation.id[:8].casefold())
        if dry_run:
            result.written += 1
            result.notes += len(texts)
            if len(result.names) < 10:
                result.names.extend(names[:1])
            continue
        if not made:
            _make_folders(vaults, vault, folder)
            made = True
        wrote = _write_all(vaults, folder, names, texts)
        if wrote:
            result.written += 1
            result.notes += wrote
        else:
            result.already += 1
    return result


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
