"""Open a file or folder so that what is read is exactly what was checked (ADR-0014).

Every operation goes through one handle:

1. The last name is opened without following it, so a symlink or junction there is refused.
2. The operating system reports where the opened handle really is (GetFinalPathNameByHandleW on
   Windows, /proc/self/fd on Linux). That must equal the requested path, so a link or junction in
   any parent folder, an 8.3 short name or a mount point is refused.
3. The content or the listing is then read through that same handle. Swapping a folder for a
   junction after the check cannot redirect the read.

A file with more than one hard link is refused too: another name for it could sit outside the
allowed folders.
"""

from __future__ import annotations

import os
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal

from syrion_runtime.tools.paths import NATIVE, FileRefused

EntryKind = Literal["file", "directory", "link", "other"]


@dataclass(frozen=True, slots=True)
class Entry:
    name: str
    kind: EntryKind
    size: int | None  # files only


@dataclass(frozen=True, slots=True)
class _Info:
    directory: bool
    regular: bool
    link: bool
    links: int
    size: int


def _check_same_place(final: str, requested: str) -> None:
    if NATIVE.key(final) != NATIVE.key(requested):
        raise FileRefused("moved", "the path leads somewhere else (a link, junction or alias)")


if sys.platform == "win32":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _GENERIC_READ = 0x80000000
    _FILE_SHARE_READ = 0x1
    _FILE_SHARE_WRITE = 0x2
    _OPEN_EXISTING = 3
    _FILE_FLAG_BACKUP_SEMANTICS = 0x02000000  # needed to open a folder
    _FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000  # open a link itself, never its target
    _FILE_ATTRIBUTE_DIRECTORY = 0x10
    _FILE_ATTRIBUTE_REPARSE_POINT = 0x400
    _FILE_FULL_DIRECTORY_INFO = 14  # FILE_INFO_BY_HANDLE_CLASS.FileFullDirectoryInfo
    _ERROR_NO_MORE_FILES = 18
    _INVALID_HANDLE: int = wintypes.HANDLE(-1).value or 0
    _ERRORS: dict[int, Literal["not_found", "access_denied", "busy", "link"]] = {
        2: "not_found",  # ERROR_FILE_NOT_FOUND
        3: "not_found",  # ERROR_PATH_NOT_FOUND
        123: "not_found",  # ERROR_INVALID_NAME
        5: "access_denied",
        32: "busy",  # ERROR_SHARING_VIOLATION
        33: "busy",  # ERROR_LOCK_VIOLATION
        1920: "link",  # ERROR_CANT_ACCESS_FILE (an unsupported reparse point)
    }

    class _FileInfo(ctypes.Structure):
        _fields_ = (
            ("attributes", wintypes.DWORD),
            ("created", wintypes.FILETIME),
            ("accessed", wintypes.FILETIME),
            ("written", wintypes.FILETIME),
            ("volume", wintypes.DWORD),
            ("size_high", wintypes.DWORD),
            ("size_low", wintypes.DWORD),
            ("links", wintypes.DWORD),
            ("index_high", wintypes.DWORD),
            ("index_low", wintypes.DWORD),
        )

    _CreateFileW = _kernel32.CreateFileW
    _CreateFileW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    _CreateFileW.restype = wintypes.HANDLE
    _CloseHandle = _kernel32.CloseHandle
    _CloseHandle.argtypes = (wintypes.HANDLE,)
    _CloseHandle.restype = wintypes.BOOL
    _GetFileInformationByHandle = _kernel32.GetFileInformationByHandle
    _GetFileInformationByHandle.argtypes = (wintypes.HANDLE, ctypes.POINTER(_FileInfo))
    _GetFileInformationByHandle.restype = wintypes.BOOL
    _GetFileInformationByHandleEx = _kernel32.GetFileInformationByHandleEx
    _GetFileInformationByHandleEx.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    )
    _GetFileInformationByHandleEx.restype = wintypes.BOOL
    _GetFinalPathNameByHandleW = _kernel32.GetFinalPathNameByHandleW
    _GetFinalPathNameByHandleW.argtypes = (
        wintypes.HANDLE,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
    )
    _GetFinalPathNameByHandleW.restype = wintypes.DWORD

    def _refuse_last_error(what: str) -> FileRefused:
        error = ctypes.get_last_error()
        return FileRefused(_ERRORS.get(error, "io_error"), f"{what} failed (Windows error {error})")

    class _Handle:
        def __init__(self, path: str, directory: bool) -> None:
            # Others may keep reading and writing, but not rename or delete it while it is open.
            flags = _FILE_FLAG_OPEN_REPARSE_POINT | _FILE_FLAG_BACKUP_SEMANTICS
            share = _FILE_SHARE_READ | (_FILE_SHARE_WRITE if directory else 0)
            handle = _CreateFileW(path, _GENERIC_READ, share, None, _OPEN_EXISTING, flags, None)
            if handle in (None, _INVALID_HANDLE):
                raise _refuse_last_error("open")
            self._handle: int = handle

        def close(self) -> None:
            if self._handle != _INVALID_HANDLE:
                _CloseHandle(self._handle)
                self._handle = _INVALID_HANDLE

        def info(self) -> _Info:
            info = _FileInfo()
            if not _GetFileInformationByHandle(self._handle, ctypes.byref(info)):
                raise _refuse_last_error("stat")
            attributes = info.attributes
            directory = bool(attributes & _FILE_ATTRIBUTE_DIRECTORY)
            link = bool(attributes & _FILE_ATTRIBUTE_REPARSE_POINT)
            return _Info(
                directory=directory,
                regular=not directory and not link,
                link=link,
                links=info.links,
                size=(info.size_high << 32) | info.size_low,
            )

        def final_path(self) -> str:
            buffer = ctypes.create_unicode_buffer(32768)
            length = _GetFinalPathNameByHandleW(self._handle, buffer, len(buffer), 0)
            if not 0 < length < len(buffer):
                raise _refuse_last_error("locate")
            final = buffer.value
            if final.startswith("\\\\?\\UNC\\"):
                raise FileRefused("moved", "the path leads to a network share")
            return final.removeprefix("\\\\?\\")

        def read(self, limit: int) -> bytes:
            fd = msvcrt.open_osfhandle(self._handle, os.O_RDONLY | os.O_BINARY)
            try:
                return _read_fd(fd, limit)
            finally:
                os.close(fd)  # also closes the handle
                self._handle = _INVALID_HANDLE

        def entries(self, limit: int) -> tuple[list[Entry], bool]:
            # Enumerated through this handle, never by path again.
            buffer = (ctypes.c_ulonglong * 8192)()  # 64 KiB, 8-byte aligned
            raw = memoryview(buffer).cast("B")
            found: list[Entry] = []
            while True:
                if not _GetFileInformationByHandleEx(
                    self._handle, _FILE_FULL_DIRECTORY_INFO, buffer, ctypes.sizeof(buffer)
                ):
                    if ctypes.get_last_error() == _ERROR_NO_MORE_FILES:
                        return found, False
                    raise _refuse_last_error("list")
                offset = 0
                while True:
                    entry = _parse_entry(raw, offset)
                    if entry is not None:
                        if len(found) == limit:
                            return found, True
                        found.append(entry)
                    step = int.from_bytes(raw[offset : offset + 4], "little")
                    if step == 0:
                        break
                    offset += step

    def _parse_entry(raw: memoryview, offset: int) -> Entry | None:
        """One FILE_FULL_DIR_INFO record."""
        size = int.from_bytes(raw[offset + 40 : offset + 48], "little", signed=True)
        attributes = int.from_bytes(raw[offset + 56 : offset + 60], "little")
        name_bytes = int.from_bytes(raw[offset + 60 : offset + 64], "little")
        name = bytes(raw[offset + 68 : offset + 68 + name_bytes]).decode("utf-16-le")
        if name in (".", ".."):
            return None
        if attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
            return Entry(name, "link", None)
        if attributes & _FILE_ATTRIBUTE_DIRECTORY:
            return Entry(name, "directory", None)
        return Entry(name, "file", size)

else:

    def _final_path_of(fd: int) -> str:
        if sys.platform == "darwin":  # pragma: no cover - CI and the owner's PC never take this
            import fcntl

            raw = fcntl.fcntl(fd, 50, bytes(1024))  # F_GETPATH
            return raw.split(b"\0", 1)[0].decode()
        return os.readlink(f"/proc/self/fd/{fd}")

    class _Handle:
        def __init__(self, path: str, directory: bool) -> None:
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
            if directory:
                flags |= os.O_DIRECTORY
            try:
                self._fd = os.open(path, flags)
            except OSError as error:
                refused = _refuse_os_error(error, directory)
                if refused.code == "not_a_directory" and _is_symlink(path):
                    # Linux reports ENOTDIR, not ELOOP, for O_NOFOLLOW | O_DIRECTORY on a link.
                    # The open already failed; this only names the reason.
                    refused = FileRefused("link", "the folder is a symbolic link")
                raise refused from None

        def close(self) -> None:
            if self._fd >= 0:
                os.close(self._fd)
                self._fd = -1

        def info(self) -> _Info:
            st = os.fstat(self._fd)
            return _Info(
                directory=stat.S_ISDIR(st.st_mode),
                regular=stat.S_ISREG(st.st_mode),
                link=stat.S_ISLNK(st.st_mode),
                links=st.st_nlink,
                size=st.st_size,
            )

        def final_path(self) -> str:
            return _final_path_of(self._fd)

        def read(self, limit: int) -> bytes:
            return _read_fd(self._fd, limit)

        def entries(self, limit: int) -> tuple[list[Entry], bool]:
            found: list[Entry] = []
            with os.scandir(self._fd) as listing:
                for item in listing:
                    if len(found) == limit:
                        return found, True
                    if item.is_symlink():
                        found.append(Entry(item.name, "link", None))
                    elif item.is_dir(follow_symlinks=False):
                        found.append(Entry(item.name, "directory", None))
                    elif item.is_file(follow_symlinks=False):
                        size = item.stat(follow_symlinks=False).st_size
                        found.append(Entry(item.name, "file", size))
                    else:
                        found.append(Entry(item.name, "other", None))
            return found, False

    def _is_symlink(path: str) -> bool:
        try:
            return stat.S_ISLNK(os.lstat(path).st_mode)
        except OSError:
            return False

    def _refuse_os_error(error: OSError, directory: bool) -> FileRefused:
        import errno

        codes: dict[int, Literal["not_found", "access_denied", "link", "not_a_directory"]] = {
            errno.ENOENT: "not_found",
            errno.EACCES: "access_denied",
            errno.EPERM: "access_denied",
            errno.ELOOP: "link",
            errno.ENOTDIR: "not_a_directory" if directory else "not_found",
        }
        return FileRefused(codes.get(error.errno or 0, "io_error"), error.strerror or "")


def _read_fd(fd: int, limit: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while total <= limit:
        chunk = os.read(fd, min(1 << 16, limit + 1 - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    if total > limit:
        raise FileRefused("too_large", f"larger than {limit} bytes")
    return b"".join(chunks)


@contextmanager
def _opened(path: str, *, directory: bool) -> Iterator[_Handle]:
    handle = _Handle(path, directory)
    try:
        info = handle.info()
        if info.link:
            raise FileRefused("link", "the path is a link or junction")
        if directory and not info.directory:
            raise FileRefused("not_a_directory")
        if not directory and not info.regular:
            raise FileRefused("not_a_file")
        if not directory and info.links > 1:
            raise FileRefused("hard_link", "the file has another name elsewhere")
        _check_same_place(handle.final_path(), path)
        yield handle
    finally:
        handle.close()


def check_file(path: str) -> None:
    with _opened(path, directory=False):
        pass


def check_directory(path: str) -> None:
    with _opened(path, directory=True):
        pass


def read_file(path: str, limit: int) -> bytes:
    with _opened(path, directory=False) as handle:
        return handle.read(limit)


def list_directory(path: str, limit: int) -> tuple[list[Entry], bool]:
    """Up to limit entries, never following links, and whether more were left out."""
    with _opened(path, directory=True) as handle:
        return handle.entries(limit)


def real_directory(path: str) -> str:
    """The canonical path of an existing folder, for adding a root. Links here are resolved once,
    by the owner, and the stored path is the real one."""
    try:
        real = os.path.realpath(path, strict=True)
    except OSError as error:
        raise FileRefused("not_found", error.strerror or "") from None
    check_directory(real)
    return real
