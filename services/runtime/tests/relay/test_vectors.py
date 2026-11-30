"""The shared crypto vectors are current: regenerating them changes nothing (ADR-0026)."""

from __future__ import annotations

from tests.relay import make_vectors


def test_the_committed_vectors_match_the_runtime() -> None:
    committed = make_vectors.OUT.read_text(encoding="utf-8")
    assert committed == make_vectors.render(), (
        "Run `uv run python -m tests.relay.make_vectors` and commit the result."
    )


def test_every_reject_has_a_distinct_reason_to_fail() -> None:
    vectors = make_vectors.generate()
    codes = {item["error"] for item in vectors["rejects"]}
    assert codes == {
        "bad_envelope",
        "wrong_kind",
        "bad_encoding",
        "forged",
        "replayed",
        "stale",
        "bad_message",
    }
    assert {item["error"] for item in vectors["pairing"]["rejects"]} == {
        "forged",
        "bad_message",
        "bad_encoding",
    }
