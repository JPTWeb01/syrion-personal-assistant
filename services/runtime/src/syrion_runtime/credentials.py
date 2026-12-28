"""Cloud API keys in Windows Credential Manager (SECURITY §11, ADR-0021).

A key is stored as a generic credential named ``Syrion/<provider>`` in the vault of the Windows
account that runs Syrion, persisted on this PC only (it never roams with a profile). It is set and
removed with ``syrion keys`` at the PC, never through the dashboard, and is never written to a file,
a log, the database or an error message. ``ApiKey`` hides its value from ``repr`` and ``str`` so a
stray log line or traceback can't show it.

The owner's GitHub token for starting Job Finder runs (ADR-0045) is kept the same way, as
``Syrion/github``: a fine-grained token for one repository with only Actions read and write.

Credential Manager exists only on Windows. Elsewhere there is no store, so cloud providers report
that no key is set.

The relay client (ADR-0025) keeps its secrets the same way, as raw bytes: the device token
(``Syrion/relay-token``) and the two envelope keys of each paired device
(``Syrion/relay-device-<id>``). ``SecretStore`` takes only those names, and one more: the Mail
agent's sign-in to the owner's decoy Gmail account (ADR-0064), ``Syrion/mail-google``, holding the
OAuth client's id and secret and the refresh token Google gave for read-only access.
"""

from __future__ import annotations

import ctypes
import re
import sys
from typing import Protocol

PROVIDERS: tuple[str, ...] = ("groq", "gemini", "github")
TARGET_PREFIX = "Syrion/"

# Printable ASCII, no spaces or quotes. Every provider's key fits; anything else is a paste error.
_KEY_PATTERN = re.compile(r"^[A-Za-z0-9_.~+/=-]{20,256}$")


# The relay client's secrets: the device token and one entry per paired device; and the Mail
# agent's and the Calendar agent's Google sign-ins (ADR-0064, ADR-0067).
_SECRET_NAME = re.compile(r"^(relay-(token|device-[0-9a-f]{32})|mail-google|calendar-google)$")
# Google allows refresh tokens up to 512 bytes, plus the client's id and secret; Credential
# Manager holds at most 2,560 bytes in one generic credential.
MAX_SECRET = 2048


class KeyStoreError(Exception):
    """A store refused or failed. The message never contains a key."""


class ApiKey:
    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = check_key(value)

    def reveal(self) -> str:
        """The key itself, only for handing straight to the provider's SDK."""
        return self._value

    def __repr__(self) -> str:
        return "ApiKey(<hidden>)"

    __str__ = __repr__

    def __eq__(self, other: object) -> bool:
        return isinstance(other, ApiKey) and other._value == self._value

    def __hash__(self) -> int:
        return hash(self._value)

    def __reduce__(self) -> str | tuple[object, ...]:
        raise TypeError("an API key can't be pickled: it would land in a file in plain text")


def check_provider(provider: str) -> str:
    if provider not in PROVIDERS:
        raise KeyStoreError(f"unknown provider {provider!r} (known: {', '.join(PROVIDERS)})")
    return provider


def check_key(value: str) -> str:
    value = value.strip()
    if not _KEY_PATTERN.fullmatch(value):
        raise KeyStoreError(
            "that does not look like an API key (20 to 256 letters, digits or _.~+/=-, no spaces)"
        )
    return value


class KeyStore(Protocol):
    def get(self, provider: str) -> ApiKey | None: ...

    def set(self, provider: str, key: ApiKey) -> None: ...

    def remove(self, provider: str) -> bool: ...


class MemoryKeyStore:
    """Keys in memory: for tests, and the store used where Credential Manager doesn't exist."""

    def __init__(self, keys: dict[str, ApiKey] | None = None, *, writable: bool = True) -> None:
        self._keys = dict(keys or {})
        self._writable = writable

    def get(self, provider: str) -> ApiKey | None:
        return self._keys.get(check_provider(provider))

    def set(self, provider: str, key: ApiKey) -> None:
        if not self._writable:
            raise KeyStoreError("API keys can be stored only in Windows Credential Manager")
        self._keys[check_provider(provider)] = key

    def remove(self, provider: str) -> bool:
        if not self._writable:
            raise KeyStoreError("API keys can be stored only in Windows Credential Manager")
        return self._keys.pop(check_provider(provider), None) is not None


def check_secret_name(name: str) -> str:
    if not _SECRET_NAME.fullmatch(name):
        raise KeyStoreError("not a Syrion secret name")
    return name


class Secret:
    """Raw secret bytes, hidden from ``repr`` and ``str`` like ``ApiKey``."""

    __slots__ = ("_value",)

    def __init__(self, value: bytes) -> None:
        if not 16 <= len(value) <= MAX_SECRET:
            raise KeyStoreError(f"a secret is 16 to {MAX_SECRET} bytes")
        self._value = bytes(value)

    def reveal(self) -> bytes:
        return self._value

    def __repr__(self) -> str:
        return "Secret(<hidden>)"

    __str__ = __repr__

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Secret) and other._value == self._value

    def __hash__(self) -> int:
        return hash(self._value)

    def __reduce__(self) -> str | tuple[object, ...]:
        raise TypeError("a secret can't be pickled: it would land in a file in plain text")


class SecretStore(Protocol):
    def get(self, name: str) -> Secret | None: ...

    def set(self, name: str, secret: Secret) -> None: ...

    def remove(self, name: str) -> bool: ...


class MemorySecretStore:
    """Secrets in memory: for tests, and where Credential Manager doesn't exist."""

    def __init__(self, *, writable: bool = True) -> None:
        self._secrets: dict[str, Secret] = {}
        self._writable = writable

    def get(self, name: str) -> Secret | None:
        return self._secrets.get(check_secret_name(name))

    def set(self, name: str, secret: Secret) -> None:
        if not self._writable:
            raise KeyStoreError("secrets can be stored only in Windows Credential Manager")
        self._secrets[check_secret_name(name)] = secret

    def remove(self, name: str) -> bool:
        if not self._writable:
            raise KeyStoreError("secrets can be stored only in Windows Credential Manager")
        return self._secrets.pop(check_secret_name(name), None) is not None


if sys.platform == "win32":
    from ctypes import wintypes

    _CRED_TYPE_GENERIC = 1
    _CRED_PERSIST_LOCAL_MACHINE = 2
    _ERROR_NOT_FOUND = 1168
    _USER = "syrion"

    class _Credential(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    _advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    _CredReadW = _advapi.CredReadW
    _CredReadW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.POINTER(_Credential)),
    ]
    _CredReadW.restype = wintypes.BOOL
    _CredWriteW = _advapi.CredWriteW
    _CredWriteW.argtypes = [ctypes.POINTER(_Credential), wintypes.DWORD]
    _CredWriteW.restype = wintypes.BOOL
    _CredDeleteW = _advapi.CredDeleteW
    _CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    _CredDeleteW.restype = wintypes.BOOL
    _CredFree = _advapi.CredFree
    _CredFree.argtypes = [ctypes.c_void_p]
    _CredFree.restype = None

    def _failed(what: str) -> KeyStoreError:
        code = ctypes.get_last_error()
        return KeyStoreError(f"Credential Manager could not {what} (Windows error {code})")

    class WindowsKeyStore:
        """The current Windows account's Credential Manager vault."""

        def get(self, provider: str) -> ApiKey | None:
            target = TARGET_PREFIX + check_provider(provider)
            found = ctypes.POINTER(_Credential)()
            if not _CredReadW(target, _CRED_TYPE_GENERIC, 0, ctypes.byref(found)):
                if ctypes.get_last_error() == _ERROR_NOT_FOUND:
                    return None
                raise _failed("read the key")
            try:
                credential = found.contents
                raw = ctypes.string_at(credential.CredentialBlob, credential.CredentialBlobSize)
            finally:
                _CredFree(found)
            try:
                return ApiKey(raw.decode("utf-8"))
            except (UnicodeDecodeError, KeyStoreError):
                raise KeyStoreError(
                    f"the stored {provider} key is not valid; set it again with "
                    f"`syrion keys set {provider}`"
                ) from None

        def set(self, provider: str, key: ApiKey) -> None:
            target = TARGET_PREFIX + check_provider(provider)
            blob = key.reveal().encode("utf-8")
            buffer = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
            credential = _Credential(
                Type=_CRED_TYPE_GENERIC,
                TargetName=target,
                Comment=f"Syrion {provider} API key",
                CredentialBlobSize=len(blob),
                CredentialBlob=ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)),
                Persist=_CRED_PERSIST_LOCAL_MACHINE,
                UserName=_USER,
            )
            try:
                if not _CredWriteW(ctypes.byref(credential), 0):
                    raise _failed("save the key")
            finally:
                ctypes.memset(buffer, 0, len(blob))

        def remove(self, provider: str) -> bool:
            target = TARGET_PREFIX + check_provider(provider)
            if _CredDeleteW(target, _CRED_TYPE_GENERIC, 0):
                return True
            if ctypes.get_last_error() == _ERROR_NOT_FOUND:
                return False
            raise _failed("remove the key")

    class WindowsSecretStore:
        """Relay and Mail secrets in the current Windows account's Credential Manager vault."""

        def get(self, name: str) -> Secret | None:
            target = TARGET_PREFIX + check_secret_name(name)
            found = ctypes.POINTER(_Credential)()
            if not _CredReadW(target, _CRED_TYPE_GENERIC, 0, ctypes.byref(found)):
                if ctypes.get_last_error() == _ERROR_NOT_FOUND:
                    return None
                raise _failed("read the secret")
            try:
                credential = found.contents
                raw = ctypes.string_at(credential.CredentialBlob, credential.CredentialBlobSize)
            finally:
                _CredFree(found)
            try:
                return Secret(raw)
            except KeyStoreError:
                raise KeyStoreError(f"the stored secret {name} is not valid") from None

        def set(self, name: str, secret: Secret) -> None:
            target = TARGET_PREFIX + check_secret_name(name)
            blob = secret.reveal()
            buffer = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
            credential = _Credential(
                Type=_CRED_TYPE_GENERIC,
                TargetName=target,
                Comment="Syrion secret",
                CredentialBlobSize=len(blob),
                CredentialBlob=ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)),
                Persist=_CRED_PERSIST_LOCAL_MACHINE,
                UserName=_USER,
            )
            try:
                if not _CredWriteW(ctypes.byref(credential), 0):
                    raise _failed("save the secret")
            finally:
                ctypes.memset(buffer, 0, len(blob))

        def remove(self, name: str) -> bool:
            target = TARGET_PREFIX + check_secret_name(name)
            if _CredDeleteW(target, _CRED_TYPE_GENERIC, 0):
                return True
            if ctypes.get_last_error() == _ERROR_NOT_FOUND:
                return False
            raise _failed("remove the secret")


def default_secret_store() -> SecretStore:
    """Credential Manager on Windows; elsewhere a read-only store with nothing in it."""
    if sys.platform == "win32":
        return WindowsSecretStore()
    return MemorySecretStore(writable=False)


def default_key_store() -> KeyStore:
    """Credential Manager on Windows; elsewhere a read-only store with no keys."""
    if sys.platform == "win32":
        return WindowsKeyStore()
    return MemoryKeyStore(writable=False)
