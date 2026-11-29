from __future__ import annotations

import pytest
from pydantic import ValidationError

from syrion_runtime.settings import Settings


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "127.0.0.2"])
def test_loopback_host_is_allowed(host: str) -> None:
    assert Settings(host=host).host == host


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.10", "::", "localhost", "example.com"])  # noqa: S104
def test_non_loopback_host_is_refused(host: str) -> None:
    with pytest.raises(ValidationError):
        Settings(host=host)


def test_configured_origin_is_added() -> None:
    settings = Settings(allowed_origins=["http://localhost:3000"])
    assert "http://localhost:3000" in settings.effective_origins


def test_environment_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYRION_PORT", "9000")
    assert Settings().port == 9000
