"""Passkey enrollment, login, sessions and their audit trail (SECURITY §7)."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import Engine, select, text

from syrion_runtime.audit import verify_chain
from syrion_runtime.auth import AuthError, PasskeyAuth, PasskeyInfo
from syrion_runtime.auth.service import (
    CHALLENGE_TTL,
    ENROLLMENT_TTL,
    MAX_CHALLENGES,
    MAX_FAILURES,
    SESSION_IDLE,
    SESSION_MAX,
    TOUCH_INTERVAL,
    normalize_code,
)
from syrion_runtime.storage.models import AuditEvent, Passkey, Session
from tests.gateway.support import FakeClock

from .authenticator import UP, SoftAuthenticator, b64url


def _register(auth: PasskeyAuth, device: SoftAuthenticator, label: str = "Laptop") -> PasskeyInfo:
    code = auth.create_enrollment().code
    ceremony = auth.begin_registration(code)
    return auth.finish_registration(ceremony.challenge_id, device.register(ceremony.options), label)


def _login(auth: PasskeyAuth, device: SoftAuthenticator, **knobs: Any) -> str:
    ceremony = auth.begin_login()
    return auth.finish_login(ceremony.challenge_id, device.login(ceremony.options, **knobs)).token


def _refused(code: str) -> pytest.RaisesExc[AuthError]:
    return pytest.raises(AuthError, match=f"^{code}$")


def _events(engine: Engine) -> list[tuple[str, str, dict[str, Any] | None]]:
    with engine.connect() as connection:
        rows = connection.execute(
            select(AuditEvent.type, AuditEvent.actor, AuditEvent.data).order_by(AuditEvent.seq)
        )
        return [(t, a, json.loads(d) if d else None) for t, a, d in rows]


def _types(engine: Engine) -> list[str]:
    return [event[0] for event in _events(engine)]


# -- happy path -------------------------------------------------------------------------------


def test_enroll_login_and_use_a_session(auth: PasskeyAuth, engine: Engine) -> None:
    device = SoftAuthenticator()
    passkey = _register(auth, device)
    token = _login(auth, device)
    session = auth.authenticate(token)
    assert session is not None
    assert session.passkey_id == passkey.id
    assert session.passkey_label == "Laptop"
    assert _types(engine) == ["auth.enrollment_created", "auth.passkey_registered", "auth.login"]
    with engine.connect() as connection:
        assert verify_chain(connection).ok


def test_registration_options_demand_a_verified_discoverable_passkey(auth: PasskeyAuth) -> None:
    options = auth.begin_registration(auth.create_enrollment().code).options
    assert options["rp"] == {"id": "localhost", "name": "Syrion"}
    assert options["attestation"] == "none"
    assert options["authenticatorSelection"]["residentKey"] == "required"
    assert options["authenticatorSelection"]["userVerification"] == "required"
    assert options["timeout"] == 60_000


def test_login_options_require_user_verification(auth: PasskeyAuth) -> None:
    options = auth.begin_login().options
    assert options["rpId"] == "localhost"
    assert options["userVerification"] == "required"
    assert options["allowCredentials"] == []


def test_the_owner_keeps_one_user_handle(auth: PasskeyAuth) -> None:
    first = auth.begin_registration(auth.create_enrollment().code).options["user"]["id"]
    second = auth.begin_registration(auth.create_enrollment().code).options["user"]["id"]
    assert first == second


def test_existing_passkeys_are_excluded_from_new_registrations(auth: PasskeyAuth) -> None:
    device = SoftAuthenticator()
    _register(auth, device)
    options = auth.begin_registration(auth.create_enrollment().code).options
    assert [c["id"] for c in options["excludeCredentials"]] == [b64url(device.credential_id)]


def test_revoked_passkeys_stay_excluded_because_they_cannot_return(auth: PasskeyAuth) -> None:
    device = SoftAuthenticator()
    passkey = _register(auth, device)
    _register(auth, SoftAuthenticator(), "Phone")
    auth.revoke_passkey(passkey.id, keep_one=True)
    options = auth.begin_registration(auth.create_enrollment().code).options
    assert b64url(device.credential_id) in [c["id"] for c in options["excludeCredentials"]]
    ceremony = auth.begin_registration(auth.create_enrollment().code)
    with _refused("already_registered"):
        auth.finish_registration(ceremony.challenge_id, device.register(ceremony.options), "Again")


def test_only_hashes_and_public_keys_are_stored(auth: PasskeyAuth, engine: Engine) -> None:
    device = SoftAuthenticator()
    code = auth.create_enrollment().code
    ceremony = auth.begin_registration(code)
    auth.finish_registration(ceremony.challenge_id, device.register(ceremony.options), "Laptop")
    token = _login(auth, device)
    with engine.connect() as connection:
        dump = "\n".join(connection.connection.dbapi_connection.iterdump())  # type: ignore[union-attr]
    assert code.replace("-", "") not in dump
    assert token not in dump
    assert hashlib.sha256(token.encode()).hexdigest() in dump


# -- enrollment codes -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("entered", "expected"),
    [
        ("ABCDE-FGHJK", "ABCDEFGHJK"),
        ("abcde fghjk", "ABCDEFGHJK"),
        (" abcdefghjk ", "ABCDEFGHJK"),
        ("0O1IL-23456", "0011123456"),  # look-alikes read as digits
        ("ABCDE-FGHJ", None),
        ("ABCDE-FGHJKM", None),
        ("ABCDE-FGHJU", None),  # U is not in the alphabet
        ("x" * 40, None),
        ("", None),
    ],
)
def test_codes_are_normalized(entered: str, expected: str | None) -> None:
    assert normalize_code(entered) == expected


def test_a_code_is_formatted_for_reading(auth: PasskeyAuth, clock: FakeClock) -> None:
    created = auth.create_enrollment()
    assert len(created.code) == 11
    assert created.code[5] == "-"
    assert created.expires_at == int(clock.now.timestamp()) + ENROLLMENT_TTL


def test_a_wrong_code_is_refused_and_logged(auth: PasskeyAuth, engine: Engine) -> None:
    auth.create_enrollment()
    with _refused("invalid_code"):
        auth.begin_registration("AAAAA-AAAAA")
    assert _events(engine)[-1] == (
        "auth.enrollment_refused",
        "unknown-client",
        {"code": "invalid_code"},
    )


def test_an_expired_code_is_refused(auth: PasskeyAuth, clock: FakeClock) -> None:
    code = auth.create_enrollment().code
    clock.advance(seconds=ENROLLMENT_TTL)
    with _refused("invalid_code"):
        auth.begin_registration(code)


def test_a_new_code_cancels_the_old_one(auth: PasskeyAuth) -> None:
    old = auth.create_enrollment().code
    new = auth.create_enrollment().code
    with _refused("invalid_code"):
        auth.begin_registration(old)
    auth.begin_registration(new)


def test_a_code_registers_one_passkey(auth: PasskeyAuth) -> None:
    code = auth.create_enrollment().code
    first, second = auth.begin_registration(code), auth.begin_registration(code)
    auth.finish_registration(first.challenge_id, SoftAuthenticator().register(first.options), "A")
    with _refused("invalid_code"):
        auth.finish_registration(
            second.challenge_id, SoftAuthenticator().register(second.options), "B"
        )
    assert len(auth.list_passkeys()) == 1


def test_a_code_that_expires_mid_ceremony_is_refused(auth: PasskeyAuth, clock: FakeClock) -> None:
    code = auth.create_enrollment().code
    clock.advance(seconds=ENROLLMENT_TTL - 30)
    ceremony = auth.begin_registration(code)
    clock.advance(seconds=60)  # challenge still valid, code no longer
    with _refused("invalid_code"):
        auth.finish_registration(
            ceremony.challenge_id, SoftAuthenticator().register(ceremony.options), "A"
        )


@pytest.mark.parametrize("label", ["", "   ", "x" * 65, "tab\there"])
def test_bad_labels_are_refused(auth: PasskeyAuth, label: str) -> None:
    ceremony = auth.begin_registration(auth.create_enrollment().code)
    with _refused("invalid_label"):
        auth.finish_registration(
            ceremony.challenge_id, SoftAuthenticator().register(ceremony.options), label
        )


def test_the_same_authenticator_cannot_register_twice(auth: PasskeyAuth) -> None:
    device = SoftAuthenticator()
    _register(auth, device)
    with _refused("already_registered"):
        _register(auth, device)


# -- registration checks ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "knobs",
    [
        {"origin": "http://evil.example"},
        {"origin": "http://127.0.0.1:8765"},
        {"rp_id": "evil.example"},
        {"flags": UP | 0x40},  # no user verification
        {"challenge": b64url(b"\x00" * 32)},
    ],
    ids=["foreign-origin", "other-own-origin", "wrong-rp", "no-uv", "wrong-challenge"],
)
def test_bad_registrations_are_refused(
    auth: PasskeyAuth, engine: Engine, knobs: dict[str, Any]
) -> None:
    ceremony = auth.begin_registration(auth.create_enrollment().code)
    credential = SoftAuthenticator().register(ceremony.options, **knobs)
    with _refused("verification_failed"):
        auth.finish_registration(ceremony.challenge_id, credential, "Laptop")
    assert auth.list_passkeys() == []
    assert _types(engine)[-1] == "auth.enrollment_refused"


@pytest.mark.parametrize(
    "credential",
    [{}, {"rawId": 5}, {"id": "x", "rawId": "x", "type": "public-key", "response": {}}],
)
def test_malformed_registrations_are_refused(auth: PasskeyAuth, credential: dict[str, Any]) -> None:
    ceremony = auth.begin_registration(auth.create_enrollment().code)
    with _refused("verification_failed"):
        auth.finish_registration(ceremony.challenge_id, credential, "Laptop")


# -- challenges -------------------------------------------------------------------------------


def test_a_replayed_login_is_refused(auth: PasskeyAuth, engine: Engine) -> None:
    device = SoftAuthenticator()
    _register(auth, device)
    ceremony = auth.begin_login()
    credential = device.login(ceremony.options)
    auth.finish_login(ceremony.challenge_id, credential)
    with _refused("invalid_challenge"):
        auth.finish_login(ceremony.challenge_id, credential)
    assert _events(engine)[-1][2] == {"code": "invalid_challenge"}


def test_a_failed_attempt_still_burns_the_challenge(auth: PasskeyAuth) -> None:
    device = SoftAuthenticator()
    _register(auth, device)
    ceremony = auth.begin_login()
    with _refused("verification_failed"):
        auth.finish_login(ceremony.challenge_id, device.login(ceremony.options, origin="http://x"))
    with _refused("invalid_challenge"):
        auth.finish_login(ceremony.challenge_id, device.login(ceremony.options))


def test_an_expired_challenge_is_refused(auth: PasskeyAuth, clock: FakeClock) -> None:
    device = SoftAuthenticator()
    _register(auth, device)
    ceremony = auth.begin_login()
    clock.advance(seconds=CHALLENGE_TTL)
    with _refused("invalid_challenge"):
        auth.finish_login(ceremony.challenge_id, device.login(ceremony.options))


def test_a_registration_challenge_cannot_be_used_to_log_in(auth: PasskeyAuth) -> None:
    device = SoftAuthenticator()
    _register(auth, device)
    ceremony = auth.begin_registration(auth.create_enrollment().code)
    with _refused("invalid_challenge"):
        auth.finish_login(ceremony.challenge_id, device.login(ceremony.options))


@pytest.mark.parametrize("challenge_id", ["", "nope", "A" * 32, "0" * 33, None, 7])
def test_malformed_challenge_ids_are_refused(auth: PasskeyAuth, challenge_id: Any) -> None:
    with _refused("invalid_challenge"):
        auth.finish_login(challenge_id, {})


def test_challenge_creation_is_capped(auth: PasskeyAuth, clock: FakeClock) -> None:
    for _ in range(MAX_CHALLENGES):
        auth.begin_login()
    with _refused("rate_limited"):
        auth.begin_login()
    clock.advance(seconds=61)
    auth.begin_login()


def test_old_challenges_are_cleaned_up(auth: PasskeyAuth, engine: Engine, clock: FakeClock) -> None:
    auth.begin_login()
    clock.advance(hours=2)
    auth.begin_login()
    with engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM auth_challenges")).scalar() == 1


# -- login checks -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "knobs",
    [
        {"origin": "http://evil.example"},
        {"rp_id": "evil.example"},
        {"flags": UP},  # no user verification
        {"challenge": b64url(b"\x01" * 32)},
        {"key": ec.generate_private_key(ec.SECP256R1())},
    ],
    ids=["wrong-origin", "wrong-rp", "no-uv", "wrong-challenge", "wrong-key"],
)
def test_bad_logins_are_refused(auth: PasskeyAuth, engine: Engine, knobs: dict[str, Any]) -> None:
    device = SoftAuthenticator()
    _register(auth, device)
    with _refused("verification_failed"):
        _login(auth, device, **knobs)
    assert _events(engine)[-1] == (
        "auth.login_failed",
        "unknown-client",
        {"code": "verification_failed"},
    )
    with engine.connect() as connection:
        assert connection.execute(select(Session)).first() is None


def test_a_counter_going_backwards_is_refused(auth: PasskeyAuth, engine: Engine) -> None:
    device = SoftAuthenticator()
    _register(auth, device)
    _login(auth, device)
    _login(auth, device)  # stored counter is now 2
    with _refused("verification_failed"):
        _login(auth, device, counter=1)
    with _refused("verification_failed"):
        _login(auth, device, counter=2)
    with engine.connect() as connection:
        assert connection.execute(select(Passkey.sign_count)).scalar() == 2


def test_two_logins_racing_on_one_counter_cannot_both_win(
    auth: PasskeyAuth, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    device = SoftAuthenticator()
    _register(auth, device)
    import syrion_runtime.auth.service as service

    real_verify = service.verify_authentication_response

    def verify_then_lose_the_race(**kwargs: Any) -> Any:
        verified = real_verify(**kwargs)
        # Another login with the same counter commits between verification and the update.
        with engine.begin() as connection:
            connection.execute(text("UPDATE passkeys SET sign_count = sign_count + 1"))
        return verified

    monkeypatch.setattr(service, "verify_authentication_response", verify_then_lose_the_race)
    with _refused("verification_failed"):
        _login(auth, device)
    with engine.connect() as connection:
        assert connection.execute(select(Session)).first() is None


def test_a_passkey_revoked_mid_login_gets_no_session(
    auth: PasskeyAuth, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    device = SoftAuthenticator()
    _register(auth, device)
    import syrion_runtime.auth.service as service

    real_verify = service.verify_authentication_response

    def verify_then_get_revoked(**kwargs: Any) -> Any:
        verified = real_verify(**kwargs)
        with engine.begin() as connection:
            connection.execute(text("UPDATE passkeys SET revoked_at = 1"))
        return verified

    monkeypatch.setattr(service, "verify_authentication_response", verify_then_get_revoked)
    with _refused("verification_failed"):
        _login(auth, device)
    with engine.connect() as connection:
        assert connection.execute(select(Session)).first() is None


def test_authenticators_without_a_counter_still_work(auth: PasskeyAuth) -> None:
    device = SoftAuthenticator()
    _register(auth, device)
    _login(auth, device, counter=0)
    _login(auth, device, counter=0)


def test_an_unknown_passkey_is_refused(auth: PasskeyAuth) -> None:
    _register(auth, SoftAuthenticator())
    with _refused("unknown_passkey"):
        _login(auth, SoftAuthenticator())


@pytest.mark.parametrize("raw_id", [None, 5, "!!!", "A" * 1401])
def test_malformed_credential_ids_are_refused(auth: PasskeyAuth, raw_id: Any) -> None:
    device = SoftAuthenticator()
    _register(auth, device)
    ceremony = auth.begin_login()
    credential = device.login(ceremony.options)
    credential["rawId"] = raw_id
    with pytest.raises(AuthError, match=r"^(verification_failed|unknown_passkey)$"):
        auth.finish_login(ceremony.challenge_id, credential)


# -- sessions ---------------------------------------------------------------------------------


def test_forged_and_missing_tokens_have_no_session(auth: PasskeyAuth) -> None:
    device = SoftAuthenticator()
    _register(auth, device)
    token = _login(auth, device)
    for forged in [None, "", token[:-1] + ("A" if token[-1] != "A" else "B"), token * 4]:
        assert auth.authenticate(forged) is None
    assert auth.authenticate(token) is not None


def test_sessions_end_when_idle(auth: PasskeyAuth, engine: Engine, clock: FakeClock) -> None:
    device = SoftAuthenticator()
    _register(auth, device)
    token = _login(auth, device)
    clock.advance(seconds=SESSION_IDLE - 1)
    assert auth.authenticate(token) is not None  # activity extends the idle window
    clock.advance(seconds=SESSION_IDLE - 1)
    assert auth.authenticate(token) is not None
    clock.advance(seconds=SESSION_IDLE)
    assert auth.authenticate(token) is None
    assert auth.authenticate(token) is None
    assert _events(engine)[-1] == (
        "auth.session_ended",
        "runtime",
        {"passkey": auth.list_passkeys()[0].id, "reason": "idle"},
    )
    assert _types(engine).count("auth.session_ended") == 1


def test_sessions_end_after_eight_hours_however_busy(
    auth: PasskeyAuth, engine: Engine, clock: FakeClock
) -> None:
    device = SoftAuthenticator()
    _register(auth, device)
    token = _login(auth, device)
    for _ in range(SESSION_MAX // 600 - 1):
        clock.advance(seconds=600)
        assert auth.authenticate(token) is not None
    clock.advance(seconds=600)
    assert auth.authenticate(token) is None
    assert _events(engine)[-1][2] == {"passkey": auth.list_passkeys()[0].id, "reason": "expired"}


def test_the_idle_deadline_never_passes_the_absolute_one(
    auth: PasskeyAuth, clock: FakeClock
) -> None:
    device = SoftAuthenticator()
    _register(auth, device)
    token = _login(auth, device)
    first = auth.authenticate(token)
    assert first is not None
    assert first.idle_expires_at == first.created_at + SESSION_IDLE
    assert first.expires_at == first.created_at + SESSION_MAX
    for _ in range(SESSION_MAX // 600 - 1):
        clock.advance(seconds=600)
        late = auth.authenticate(token)
    assert late is not None
    assert late.idle_expires_at == late.expires_at


def test_last_seen_is_written_at_most_once_a_minute(
    auth: PasskeyAuth, engine: Engine, clock: FakeClock
) -> None:
    device = SoftAuthenticator()
    _register(auth, device)
    token = _login(auth, device)
    start = int(clock.now.timestamp())

    def last_seen() -> int:
        with engine.connect() as connection:
            return int(connection.execute(select(Session.last_seen_at)).scalar_one())

    clock.advance(seconds=TOUCH_INTERVAL - 1)
    auth.authenticate(token)
    assert last_seen() == start
    clock.advance(seconds=1)
    auth.authenticate(token)
    assert last_seen() == start + TOUCH_INTERVAL


def test_logout_ends_the_session(auth: PasskeyAuth, engine: Engine) -> None:
    device = SoftAuthenticator()
    _register(auth, device)
    token = _login(auth, device)
    auth.logout(token)
    assert auth.authenticate(token) is None
    auth.logout(token)  # a second logout is harmless and not logged again
    auth.logout(None)
    auth.logout("x" * 200)
    assert _types(engine).count("auth.logout") == 1
    assert _events(engine)[-1][1] == "owner"


def test_ended_sessions_cannot_be_revived(auth: PasskeyAuth, engine: Engine) -> None:
    device = SoftAuthenticator()
    _register(auth, device)
    auth.logout(_login(auth, device))
    with engine.begin() as connection, pytest.raises(Exception, match="illegal session change"):
        connection.execute(text("UPDATE sessions SET ended_at = NULL"))


# -- passkeys ---------------------------------------------------------------------------------


def test_revoking_a_passkey_ends_its_sessions(auth: PasskeyAuth, engine: Engine) -> None:
    laptop, phone = SoftAuthenticator(), SoftAuthenticator()
    lost = _register(auth, laptop, "Laptop")
    _register(auth, phone, "Phone")
    laptop_token, phone_token = _login(auth, laptop), _login(auth, phone)
    assert auth.revoke_passkey(lost.id, keep_one=True) == 1
    assert auth.authenticate(laptop_token) is None
    assert auth.authenticate(phone_token) is not None
    with _refused("unknown_passkey"):
        _login(auth, laptop)
    assert _events(engine)[-2] == (
        "auth.passkey_revoked",
        "owner",
        {"passkey": lost.id, "sessions_ended": 1},
    )
    revoked = {p.id: p.revoked_at for p in auth.list_passkeys()}
    assert revoked[lost.id] is not None


def test_the_dashboard_cannot_revoke_the_last_passkey(auth: PasskeyAuth) -> None:
    only = _register(auth, SoftAuthenticator())
    with _refused("last_passkey"):
        auth.revoke_passkey(only.id, keep_one=True)
    assert auth.revoke_passkey(only.id, keep_one=False) == 0  # the CLI can


@pytest.mark.parametrize("passkey_id", ["nope", "0" * 32])
def test_revoking_an_unknown_passkey_is_refused(auth: PasskeyAuth, passkey_id: str) -> None:
    _register(auth, SoftAuthenticator())
    _register(auth, SoftAuthenticator())
    with _refused("not_found"):
        auth.revoke_passkey(passkey_id, keep_one=False)


def test_a_passkey_is_revoked_once(auth: PasskeyAuth) -> None:
    passkey = _register(auth, SoftAuthenticator())
    auth.revoke_passkey(passkey.id, keep_one=False)
    with _refused("not_found"):
        auth.revoke_passkey(passkey.id, keep_one=False)


def test_a_revoked_passkey_cannot_be_reinstated(auth: PasskeyAuth, engine: Engine) -> None:
    passkey = _register(auth, SoftAuthenticator())
    auth.revoke_passkey(passkey.id, keep_one=False)
    with engine.begin() as connection, pytest.raises(Exception, match="illegal passkey change"):
        connection.execute(text("UPDATE passkeys SET revoked_at = NULL"))


# -- rate limit -------------------------------------------------------------------------------


def test_repeated_failures_pause_login(auth: PasskeyAuth, engine: Engine, clock: FakeClock) -> None:
    device = SoftAuthenticator()
    _register(auth, device)
    for _ in range(MAX_FAILURES):
        with _refused("unknown_passkey"):
            _login(auth, SoftAuthenticator())
    logged = len(_events(engine))
    with _refused("rate_limited"):
        auth.begin_login()
    with _refused("rate_limited"):
        auth.begin_registration("AAAAA-AAAAA")
    assert len(_events(engine)) == logged  # the pause itself is not logged
    clock.advance(seconds=5 * 60)
    _login(auth, device)


def test_enrollment_failures_count_towards_the_pause(auth: PasskeyAuth) -> None:
    for _ in range(MAX_FAILURES):
        with _refused("invalid_code"):
            auth.begin_registration("AAAAA-AAAAA")
    with _refused("rate_limited"):
        auth.begin_login()
