"""Runtime settings, read from environment variables prefixed ``SYRION_``.

Secrets never live here. They are read from Windows Credential Manager when a later phase needs
them (see docs/SECURITY.md).
"""

from __future__ import annotations

import ipaddress
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_data_dir() -> Path:
    return Path.home() / ".syrion"


# services/runtime/src/syrion_runtime/settings.py -> the repository root
_REPO_DASHBOARD = Path(__file__).resolve().parents[4] / "apps" / "dashboard" / "out"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SYRION_", env_file=None, extra="ignore")

    host: str = "127.0.0.1"
    port: int = Field(default=8765, ge=1024, le=65535)
    data_dir: Path = Field(default_factory=_default_data_dir)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    # Origins allowed to call the API from a browser. The dashboard dev server is added only when
    # explicitly configured.
    allowed_origins: list[str] = Field(default_factory=list)
    # The built dashboard (``npm run build`` in apps/dashboard), served at the runtime's own
    # origin so passkeys and the session cookie stay same-origin. Defaults to the repository build.
    dashboard_dir: Path | None = None
    # Ollama on this PC. Only a loopback address is accepted (ADR-0018).
    ollama_url: str = "http://127.0.0.1:11434"
    # How long Ollama keeps a model loaded after a request (ARCHITECTURE §6: short, to free VRAM).
    ollama_keep_alive: str = Field(default="5m", pattern=r"^(0|[1-9][0-9]{0,3}[smh])$")
    # Chat search's embedding model in Ollama (ADR-0033); without it, search is by words alone.
    search_embed_model: str = Field(
        default="nomic-embed-text", pattern=r"^[a-z0-9][a-z0-9._:/-]{0,127}$"
    )
    # Whether the index is kept up to date in the background; tests turn it off.
    search_worker: bool = True
    # Whether ticked websites are checked on their timers (ADR-0039); tests turn it off.
    website_timer: bool = True
    # Whether the decoy Gmail account is checked every 15 minutes (ADR-0064); tests turn it off.
    mail_timer: bool = True
    # Whether uploaded receipts are read in the background (ADR-0065); tests turn it off.
    receipts_reader: bool = True
    # Whether approved calendar cards are run in the background (ADR-0067); tests turn it off.
    # Opening the Calendar page runs them too.
    calendar_timer: bool = True
    # The speech-to-text model (ADR-0051): base.en is fast on the processor, small.en more accurate.
    voice_model: Literal["base.en", "small.en"] = "base.en"
    # Whether a backup is made each day into the folder from `syrion backup set` (ADR-0052); tests
    # turn it off.
    backup_timer: bool = True
    # Whether the wake word listener may run when its switch is on (ADR-0058); tests turn it off.
    wake_listener: bool = True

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

    @field_validator("ollama_url")
    @classmethod
    def _ollama_on_this_pc(cls, value: str) -> str:
        from syrion_runtime.llm.ollama import check_loopback_url

        return check_loopback_url(value)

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

    @property
    def rp_id(self) -> str:
        """The WebAuthn relying party. Passkeys are bound to it, so it must never change."""
        return "localhost"

    @property
    def webauthn_origins(self) -> list[str]:
        """Origins a passkey ceremony may come from: this runtime on ``localhost``, plus any
        configured ``localhost`` dev server. ``127.0.0.1`` cannot use the ``localhost`` RP ID."""
        extra = sorted(o for o in self.allowed_origins if urlsplit(o).hostname == self.rp_id)
        return [f"http://{self.rp_id}:{self.port}", *extra]

    @property
    def dashboard_path(self) -> Path | None:
        path = self.dashboard_dir or _REPO_DASHBOARD
        return path if (path / "index.html").is_file() else None


@lru_cache
def get_settings() -> Settings:
    return Settings()
