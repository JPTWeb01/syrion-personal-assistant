"""Where the relay is and whether the runtime talks to it (ADR-0025). Off by default.

Both live in ``runtime_meta``, set only by ``syrion relay enable|disable``. The relay's host name is
also the RP ID of the passkeys paired devices register, so it can't change while any are paired.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

from sqlalchemy import Connection, Engine, delete, func, insert, select, update

from syrion_runtime.storage.models import RelayDevice, RuntimeMeta

URL_KEY = "relay_url"
ENABLED_KEY = "relay_enabled"
DEFAULT_URL = "https://syrion.josepaulotimbang.com"
TOKEN_SECRET = "relay-token"  # noqa: S105 - the name of a Credential Manager entry


class RelayConfigError(Exception):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class RelayConfig:
    url: str  # an https origin, no path
    enabled: bool

    @property
    def rp_id(self) -> str:
        host = urlsplit(self.url).hostname
        if host is None:  # checked by check_url
            raise RelayConfigError("bad_url", "no host name")
        return host

    @property
    def origin(self) -> str:
        return self.url


def check_url(url: str) -> str:
    """An https origin with a host name and nothing else, lower-cased."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        raise RelayConfigError("bad_url", "not a URL") from None
    host = parts.hostname
    if (
        parts.scheme != "https"
        or not host
        or "." not in host
        or host.replace(".", "").isdigit()
        or parts.username is not None
        or parts.password is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise RelayConfigError(
            "bad_url", "the relay must be an https:// address with a host name and no path"
        )
    return f"https://{host}" + (f":{port}" if port not in (None, 443) else "")


def _get(connection: Connection, key: str) -> str | None:
    return connection.execute(
        select(RuntimeMeta.value).where(RuntimeMeta.key == key)
    ).scalar_one_or_none()


def _set(connection: Connection, key: str, value: str) -> None:
    if _get(connection, key) is None:
        connection.execute(insert(RuntimeMeta).values(key=key, value=value))
    else:
        connection.execute(update(RuntimeMeta).where(RuntimeMeta.key == key).values(value=value))


def load(engine: Engine) -> RelayConfig | None:
    """The configured relay, or None if ``syrion relay enable`` never ran."""
    with engine.connect() as connection:
        url = _get(connection, URL_KEY)
        enabled = _get(connection, ENABLED_KEY)
    if url is None:
        return None
    return RelayConfig(url, enabled == "1")


def enable(engine: Engine, url: str | None) -> RelayConfig:
    with engine.begin() as connection:
        current = _get(connection, URL_KEY)
        wanted = check_url(url) if url is not None else (current or DEFAULT_URL)
        if current is not None and wanted != current:
            paired = connection.execute(
                select(func.count())
                .select_from(RelayDevice)
                .where(RelayDevice.revoked_at.is_(None))
            ).scalar_one()
            if paired:
                raise RelayConfigError(
                    "devices_paired",
                    "revoke the paired devices first: their passkeys belong to the old relay",
                )
        _set(connection, URL_KEY, wanted)
        _set(connection, ENABLED_KEY, "1")
    return RelayConfig(wanted, True)


def disable(engine: Engine) -> bool:
    """Stop talking to the relay. Returns whether it was enabled. Paired devices stay paired."""
    with engine.begin() as connection:
        was = _get(connection, ENABLED_KEY) == "1"
        connection.execute(delete(RuntimeMeta).where(RuntimeMeta.key == ENABLED_KEY))
    return was


REMOTE_R2_KEY = "relay_remote_r2"


def remote_r2(engine: Engine) -> bool:
    """Whether a paired device may approve high-risk (R2) operations. No by default (ADR-0027)."""
    with engine.connect() as connection:
        return _get(connection, REMOTE_R2_KEY) == "1"


def set_remote_r2(engine: Engine, allowed: bool) -> bool:
    """Set it from the PC's command line only. Returns whether it changed."""
    with engine.begin() as connection:
        was = _get(connection, REMOTE_R2_KEY) == "1"
        if allowed:
            _set(connection, REMOTE_R2_KEY, "1")
        else:
            connection.execute(delete(RuntimeMeta).where(RuntimeMeta.key == REMOTE_R2_KEY))
    return was != allowed
