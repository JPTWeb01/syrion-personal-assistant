"""Path policy for file tools (SECURITY §4, ADR-0014): which paths an agent may name at all.

A target must already be a plain canonical absolute path: no ``..`` or ``.``, no doubled or
trailing separator, no UNC or ``\\\\?\\`` prefix, no alternate data stream, no device name, and no
name Windows would silently change (a trailing dot or space). It must lie inside an active
PRIVATE root and outside every RESTRICTED root and the runtime's own data.

These rules are textual. syrion_runtime.tools.fs then proves, through the opened handle, that the
file or folder really lives at that exact path, so links, junctions, short names and swaps are
caught there.
"""

from __future__ import annotations

import ntpath
import posixpath
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

IS_WINDOWS = sys.platform == "win32"
MAX_PATH_CHARS = 1024

FileCode = Literal[
    "invalid_path",
    "outside_roots",
    "restricted",
    "runtime_data",
    "not_found",
    "access_denied",
    "busy",
    "link",
    "hard_link",
    "moved",
    "not_a_file",
    "not_a_directory",
    "too_large",
    "not_text",
    "exists",
    "changed",
    "io_error",
]

_DRIVE = re.compile(r"^[A-Za-z]:\\")
_FORBIDDEN_CHARS = frozenset('<>:"|?*\\/')
_DEVICES = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$", "CLOCK$"}
    | {f"{port}{digit}" for port in ("COM", "LPT") for digit in "0123456789¹²³"}
)


class FileRefused(ValueError):  # noqa: N818 - a refusal, like the gateway's errors
    """A file tool refused a path or its content. ``code`` is stable; the detail is for logs."""

    def __init__(self, code: FileCode, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code: FileCode = code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class Flavour:
    """Windows or POSIX path syntax. Tests use both on any platform."""

    windows: bool

    @property
    def sep(self) -> str:
        return "\\" if self.windows else "/"

    def key(self, path: str) -> str:
        """The comparison form: case-insensitive on Windows, like NTFS."""
        return ntpath.normcase(path) if self.windows else posixpath.normcase(path)

    def inside(self, path: str, root: str) -> bool:
        """True when path is root or below it. Both must already be canonical."""
        path_key, root_key = self.key(path), self.key(root)
        return path_key == root_key or path_key.startswith(root_key.rstrip(self.sep) + self.sep)

    def join(self, folder: str, name: str) -> str:
        return folder.rstrip(self.sep) + self.sep + name


NATIVE = Flavour(windows=IS_WINDOWS)


def _check_name(name: str) -> None:
    if name in ("", ".", ".."):
        raise FileRefused("invalid_path", "empty, '.' or '..' segment")
    if any(c in _FORBIDDEN_CHARS or ord(c) < 32 for c in name):
        raise FileRefused("invalid_path", "a name contains a reserved character such as ':'")
    if name[-1] in ". ":
        raise FileRefused("invalid_path", "a name ends with a dot or a space")
    if name.split(".", 1)[0].rstrip(" ").upper() in _DEVICES:
        raise FileRefused("invalid_path", "a name is a reserved device name")


def components(path: str, flavour: Flavour = NATIVE) -> tuple[str, tuple[str, ...]]:
    """Split a canonical absolute path into its anchor and names, or refuse it.

    The anchor is ``C:`` on Windows and the empty string on POSIX.
    """
    if not 1 <= len(path) <= MAX_PATH_CHARS:
        raise FileRefused("invalid_path", f"paths are 1 to {MAX_PATH_CHARS} characters")
    if flavour.windows:
        if path.startswith(("\\\\", "//", "\\??\\")):
            raise FileRefused("invalid_path", "UNC and device paths are not allowed")
        if "/" in path:
            raise FileRefused("invalid_path", "use backslashes")
        if not _DRIVE.match(path):
            raise FileRefused("invalid_path", "use an absolute path such as C:\\Vault\\note.md")
        anchor, rest = path[:2].upper(), path[3:]
    else:
        if not path.startswith("/") or path.startswith("//"):
            raise FileRefused("invalid_path", "use an absolute path")
        anchor, rest = "", path[1:]
    if not rest:
        return anchor, ()
    names = tuple(rest.split(flavour.sep))
    for name in names:
        _check_name(name)
    return anchor, names


@dataclass(frozen=True, slots=True)
class RootView:
    """What the policy needs to know about one allowed folder."""

    path: str
    restricted: bool


class PathPolicy:
    """Decides whether a canonical path may be touched, from the roots active right now."""

    def __init__(
        self,
        roots: Callable[[], Sequence[RootView]],
        protected: Sequence[str] = (),
        flavour: Flavour = NATIVE,
    ) -> None:
        self._roots = roots
        self._protected = tuple(protected)
        self.flavour = flavour

    def check(self, target: str) -> RootView:
        """Return the PRIVATE root that allows target, or raise FileRefused."""
        components(target, self.flavour)
        for protected in self._protected:
            if self.flavour.inside(target, protected):
                raise FileRefused("runtime_data", "the runtime's own data is never readable")
        roots = self._roots()
        if any(r.restricted and self.flavour.inside(target, r.path) for r in roots):
            raise FileRefused("restricted", "inside a RESTRICTED folder")
        allowed = [r for r in roots if not r.restricted and self.flavour.inside(target, r.path)]
        if not allowed:
            raise FileRefused("outside_roots", "not inside an allowed folder")
        return max(allowed, key=lambda r: len(r.path))

    def hidden(self, path: str) -> bool:
        """True for a folder a listing must leave out: a RESTRICTED root or runtime data."""
        key = self.flavour.key(path)
        restricted = (r.path for r in self._roots() if r.restricted)
        return any(self.flavour.key(p) == key for p in (*restricted, *self._protected))
