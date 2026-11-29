"""S-11, the log part: API keys and other secrets are masked before anything is logged.

The dashboard bundle part is a CI step after the build; relay storage is tested in Phase 5.
"""

from __future__ import annotations

import logging
import sys

import pytest

from syrion_runtime.logging_setup import REDACTED, RedactingFilter, redact


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("password=hunter2", "hunter2"),
        ('{"api_key": "abc123xyz"}', "abc123xyz"),
        ("Authorization: Bearer eyJhbGciOi.payload.sig", "eyJhbGciOi.payload.sig"),
        ("DATABASE_URL=mysql://user:s3cret@host/db", "s3cret"),
        ("connecting to mysql://user:s3cret@host/db", "s3cret"),
        ("key gsk_" + "a" * 40, "gsk_" + "a" * 40),
        ("token: t0k3n-value", "t0k3n-value"),
    ],
)
def test_secrets_are_masked(text: str, secret: str) -> None:
    result = redact(text)
    assert secret not in result
    assert REDACTED in result


def test_plain_text_is_unchanged() -> None:
    assert redact("runtime started on 127.0.0.1:8765") == "runtime started on 127.0.0.1:8765"


def test_filter_masks_formatted_arguments() -> None:
    record = logging.LogRecord("t", logging.INFO, __file__, 1, "login %s", ("password=x1",), None)
    RedactingFilter().filter(record)
    assert record.getMessage() == f"login password={REDACTED}"


def test_filter_masks_exception_text() -> None:
    try:
        raise RuntimeError("token=leaked")
    except RuntimeError:
        record = logging.LogRecord("t", logging.ERROR, __file__, 1, "boom", None, sys.exc_info())
    RedactingFilter().filter(record)
    assert record.exc_text is not None
    assert "leaked" not in record.exc_text
