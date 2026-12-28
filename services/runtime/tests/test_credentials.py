"""API keys (SECURITY §11, ADR-0021): checked on the way in, never shown, and tests never touch the
real Credential Manager."""

from __future__ import annotations

import os
import pickle
import sys

import pytest

from syrion_runtime import credentials
from syrion_runtime.credentials import ApiKey, KeyStoreError, MemoryKeyStore

KEY = "gsk_" + "x" * 40


def test_an_api_key_never_shows_its_value() -> None:
    key = ApiKey(KEY)
    for text in (repr(key), str(key), f"{key}", f"{key!r}", repr([key]), repr({"k": key})):
        assert KEY not in text
        assert "hidden" in text
    assert key.reveal() == KEY


def test_an_api_key_can_not_be_pickled_into_a_file() -> None:
    with pytest.raises(TypeError):
        pickle.dumps(ApiKey(KEY))


def test_pasted_whitespace_is_trimmed() -> None:
    assert ApiKey(f"  {KEY}\n").reveal() == KEY


@pytest.mark.parametrize(
    "bad", ["", "short", "has space " + "x" * 30, "x" * 257, '"' + "x" * 30, "ключ" * 10]
)
def test_things_that_are_not_keys_are_refused_without_echoing_them(bad: str) -> None:
    with pytest.raises(KeyStoreError) as caught:
        ApiKey(bad)
    if bad.strip():
        assert bad.strip() not in str(caught.value)


def test_unknown_providers_are_refused() -> None:
    store = MemoryKeyStore()
    for call in (lambda: store.get("openai"), lambda: store.set("openai", ApiKey(KEY))):
        with pytest.raises(KeyStoreError, match="unknown provider"):
            call()


def test_memory_store_round_trip() -> None:
    store = MemoryKeyStore()
    assert store.get("groq") is None
    store.set("groq", ApiKey(KEY))
    assert store.get("groq") == ApiKey(KEY)
    assert store.get("gemini") is None
    assert store.remove("groq") is True
    assert store.remove("groq") is False


def test_a_read_only_store_refuses_changes() -> None:
    store = MemoryKeyStore(writable=False)
    with pytest.raises(KeyStoreError):
        store.set("groq", ApiKey(KEY))
    with pytest.raises(KeyStoreError):
        store.remove("groq")


def test_tests_get_the_in_memory_store(key_store: MemoryKeyStore) -> None:
    assert credentials.default_key_store() is key_store


@pytest.mark.skipif(sys.platform == "win32", reason="Credential Manager exists on Windows")
def test_elsewhere_there_is_no_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()  # the autouse fixture's patch
    store = credentials.default_key_store()
    assert store.get("groq") is None
    with pytest.raises(KeyStoreError, match="Credential Manager"):
        store.set("groq", ApiKey(KEY))


@pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("SYRION_CREDMAN_TESTS") != "1",
    reason="set SYRION_CREDMAN_TESTS=1 on Windows to use the real Credential Manager",
)
def test_windows_credential_manager_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    """Under a test prefix, so a real Syrion key is never read, replaced or removed."""
    monkeypatch.setattr(credentials, "TARGET_PREFIX", "SyrionTest/")
    store = credentials.WindowsKeyStore()  # type: ignore[attr-defined]
    store.remove("groq")
    try:
        assert store.get("groq") is None
        store.set("groq", ApiKey(KEY))
        assert store.get("groq") == ApiKey(KEY)
        store.set("groq", ApiKey(KEY + "y"))
        assert store.get("groq") == ApiKey(KEY + "y")
        assert store.remove("groq") is True
        assert store.get("groq") is None
        assert store.remove("groq") is False
    finally:
        store.remove("groq")


# -- relay secrets (ADR-0025) ------------------------------------------------------------------

DEVICE_NAME = "relay-device-" + "ab" * 16


def test_a_secret_never_shows_its_value() -> None:
    secret = credentials.Secret(b"\x01" * 32)
    assert "\x01" not in repr(secret)
    assert "\x01" not in str(secret)
    with pytest.raises(TypeError):
        pickle.dumps(secret)


@pytest.mark.parametrize("size", [0, 15, 2049])
def test_secrets_have_sane_sizes(size: int) -> None:
    with pytest.raises(KeyStoreError):
        credentials.Secret(b"x" * size)


@pytest.mark.parametrize(
    "name",
    [
        "groq",
        "relay-",
        "relay-device-",
        "relay-device-" + "AB" * 16,
        "relay-tokens",
        "x",
        "mail",
        "mail-google2",
        "mail-gmail",
        "calendar",
        "calendar-google2",
    ],
)
def test_only_relay_and_mail_secret_names_are_allowed(name: str) -> None:
    store = credentials.MemorySecretStore()
    with pytest.raises(KeyStoreError):
        store.get(name)
    with pytest.raises(KeyStoreError):
        store.set(name, credentials.Secret(b"x" * 32))


def test_the_mail_sign_in_has_a_secret_name_of_its_own() -> None:
    store = credentials.MemorySecretStore()
    store.set("mail-google", credentials.Secret(b"m" * 600))
    assert store.get("mail-google") == credentials.Secret(b"m" * 600)
    store.set("calendar-google", credentials.Secret(b"c" * 600))
    assert store.get("calendar-google") == credentials.Secret(b"c" * 600)


def test_memory_secret_store_round_trip() -> None:
    store = credentials.MemorySecretStore()
    assert store.get("relay-token") is None
    store.set("relay-token", credentials.Secret(b"t" * 32))
    store.set(DEVICE_NAME, credentials.Secret(b"d" * 64))
    assert store.get("relay-token") == credentials.Secret(b"t" * 32)
    assert store.remove(DEVICE_NAME) is True
    assert store.remove(DEVICE_NAME) is False
    read_only = credentials.MemorySecretStore(writable=False)
    with pytest.raises(KeyStoreError):
        read_only.set("relay-token", credentials.Secret(b"t" * 32))


@pytest.mark.skipif(
    sys.platform != "win32" or os.environ.get("SYRION_CREDMAN_TESTS") != "1",
    reason="set SYRION_CREDMAN_TESTS=1 on Windows to use the real Credential Manager",
)
def test_windows_secret_store_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(credentials, "TARGET_PREFIX", "SyrionTest/")
    store = credentials.WindowsSecretStore()  # type: ignore[attr-defined]
    store.remove(DEVICE_NAME)
    try:
        assert store.get(DEVICE_NAME) is None
        secret = credentials.Secret(bytes(range(64)))
        store.set(DEVICE_NAME, secret)
        assert store.get(DEVICE_NAME) == secret
        assert store.remove(DEVICE_NAME) is True
        assert store.get(DEVICE_NAME) is None
    finally:
        store.remove(DEVICE_NAME)
