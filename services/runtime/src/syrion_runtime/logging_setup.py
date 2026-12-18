"""Logging with secret redaction.

Every record passes through ``RedactingFilter`` before it is written, so a secret that reaches a log
call by mistake is masked instead of stored (docs/SECURITY.md: never log passwords or API keys).
"""

from __future__ import annotations

import logging
import logging.handlers
import re
from pathlib import Path
from typing import Final

REDACTED: Final = "[REDACTED]"

# Log files (the tray's, and the windowless runtime's, ADR-0060) are capped (T-21): each rolls over
# at LOG_MAX_BYTES and keeps LOG_BACKUPS old files, so it never uses more than about 20 MB of the
# data folder.
LOG_MAX_BYTES: Final = 5 * 1024 * 1024
LOG_BACKUPS: Final = 3

_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    # Authorization headers carry "<scheme> <credential>": mask everything after the colon.
    re.compile(r"(?i)(\"?(?:proxy-)?authorization\"?\s*[:=]\s*\"?)([^\"\r\n]+)"),
    # key=value / key: value / "key": "value" for sensitive key names
    re.compile(
        r"(?i)(\"?(?:password|passwd|pwd|secret|token|api[_-]?key|cookie|"
        r"database_url|dsn|private[_-]?key)\"?\s*[:=]\s*\"?)([^\s\",;&]+)"
    ),
    # Bearer tokens
    re.compile(r"(?i)(bearer\s+)([A-Za-z0-9._~+/=-]+)"),
    # Credentials inside URLs: scheme://user:password@host
    re.compile(r"(://[^:/\s@]+:)([^@\s/]+)(@)"),
    # Common provider key shapes
    re.compile(r"()(gsk_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{30,}|sk-[A-Za-z0-9_-]{20,})"),
)


def redact(text: str) -> str:
    for pattern in _PATTERNS:
        text = pattern.sub(
            lambda m: m.group(1) + REDACTED + (m.group(3) if m.lastindex == 3 else ""), text
        )
    return text


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        record.msg = redact(message)
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True


def configure_logging(level: str, file: Path | None = None) -> None:
    """Logs to stderr, or to ``file`` for a process with no console (the tray), size-capped."""
    handler: logging.Handler = (
        logging.StreamHandler()
        if file is None
        else logging.handlers.RotatingFileHandler(
            file, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8"
        )
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(RedactingFilter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uv_logger = logging.getLogger(name)
        uv_logger.handlers[:] = []
        uv_logger.propagate = True
