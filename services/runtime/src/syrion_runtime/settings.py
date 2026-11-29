"""Runtime settings, read from environment variables prefixed ``SYRION_``.

Secrets never live here. They are read from Windows Credential Manager when a later phase needs
them (see docs/SECURITY.md).
"""

from __future__ import annotations

import ipaddress
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_data_dir() -> Path:
    return Path.home() / ".syrion"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SYRION_", env_file=None, extra="ignore")

    host: str = "127.0.0.1"
    port: int = Field(default=8765, ge=1024, le=65535)
    data_dir: Path = Field(default_factory=_default_data_dir)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    # Origins allowed to call the API from a browser. The dashboard dev server is added only when
    # explicitly configured.
    allowed_origins: list[str] = Field(default_factory=list)

    @field_validator("host")
    @classmethod
    def _loopback_only(cls, value: str) -> str:
        """The API must never listen on a public or LAN interface (docs/SECURITY.md S-15)."""
        try:
            address = ipaddress.ip_address(value)
        except ValueError as exc:
            raise ValueError("host must be a loopback IP address, not a name") from exc
        if not address.is_loopback:
            raise ValueError("host must be a loopback address (127.0.0.1 or ::1)")
        return value

    @property
    def database_path(self) -> Path:
        return self.data_dir / "syrion.db"

    @property
    def database_url(self) -> str:
        return f"sqlite:///{self.database_path.as_posix()}"

    @property
    def allowed_hosts(self) -> frozenset[str]:
        """Host header values accepted by the API (DNS rebinding protection)."""
        hosts = {"127.0.0.1", "localhost", "[::1]"}
        return frozenset({*hosts, *(f"{h}:{self.port}" for h in hosts)})

    @property
    def effective_origins(self) -> frozenset[str]:
        own = {f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"}
        return frozenset({*own, *self.allowed_origins})


@lru_cache
def get_settings() -> Settings:
    return Settings()
