"""The Google sign-in and the Gmail client (ADR-0064), against a fake Google."""

from __future__ import annotations

import json
import pickle
import threading
import urllib.request
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest

from syrion_runtime.credentials import MemorySecretStore, Secret
from syrion_runtime.mail import google as g
from tests.mail.conftest import ACCESS, CLIENT, DECOY, REFRESH, FakeGoogle, raw_message


def _gmail(fake: FakeGoogle) -> g.Gmail:
    google, gmail = fake.transports()
    return g.Gmail(g.SignIn(CLIENT, REFRESH), g.Google(transport=google), transport=gmail)


def test_the_client_comes_only_from_a_desktop_app_file() -> None:
    file = {"installed": {"client_id": CLIENT.client_id, "client_secret": CLIENT.client_secret}}
    assert g.client_from_file(json.dumps(file)) == CLIENT
    for bad in ("not json", json.dumps({"web": file["installed"]}), json.dumps([])):
        with pytest.raises(g.MailError) as error:
            g.client_from_file(bad)
        assert error.value.code == "bad_client"
    with pytest.raises(g.MailError):
        g.check_client("someone@example.com", "GOCSPX-secret_1234")


def test_the_sign_in_never_shows_or_pickles_its_secrets() -> None:
    sign_in = g.SignIn(CLIENT, REFRESH)
    assert REFRESH not in repr(sign_in)
    assert CLIENT.client_secret not in repr(sign_in)
    with pytest.raises(TypeError):
        pickle.dumps(sign_in)


def test_the_sign_in_is_kept_whole_in_the_secret_store() -> None:
    store = MemorySecretStore()
    assert g.load_sign_in(store) is None
    g.save_sign_in(store, g.SignIn(CLIENT, REFRESH))
    loaded = g.load_sign_in(store)
    assert loaded is not None
    assert (loaded.client, loaded.refresh_token) == (CLIENT, REFRESH)
    assert g.remove_sign_in(store) is True
    assert g.load_sign_in(store) is None


def test_a_damaged_sign_in_is_refused() -> None:
    store = MemorySecretStore()
    store.set(g.SECRET_NAME, Secret(b'{"client_id": "x"}'))
    with pytest.raises(g.MailError) as error:
        g.load_sign_in(store)
    assert error.value.code == "bad_sign_in"


def test_the_sign_in_page_asks_for_read_only_with_pkce() -> None:
    pkce = g.new_pkce()
    query = parse_qs(urlsplit(g.authorize_url(CLIENT, "http://127.0.0.1:5555", pkce)).query)
    assert query["scope"] == [g.SCOPE]
    assert query["code_challenge_method"] == ["S256"]
    assert query["code_challenge"] == [pkce.challenge]
    assert query["state"] == [pkce.state]
    assert pkce.verifier not in g.authorize_url(CLIENT, "http://127.0.0.1:5555", pkce)


@pytest.mark.parametrize(
    "scope",
    [
        "https://www.googleapis.com/auth/gmail.modify",
        f"{g.SCOPE} https://mail.google.com/",
        f"{g.SCOPE} https://www.googleapis.com/auth/gmail.send",
    ],
)
def test_more_than_read_only_is_refused(scope: str) -> None:
    with pytest.raises(g.MailError) as error:
        g.check_scope(scope)
    assert error.value.code in ("too_much_access", "no_read_access")


def _answer(listener: g.LoopbackListener, query: str) -> None:
    def send() -> None:
        with urllib.request.urlopen(f"{listener.redirect_uri}/?{query}", timeout=5) as page:  # noqa: S310 - a local test address
            page.read()

    threading.Thread(target=send, daemon=True).start()


def test_the_listener_returns_the_code_for_this_sign_in_only() -> None:
    pkce = g.new_pkce()
    listener = g.LoopbackListener()
    _answer(listener, f"code=abc123&state={pkce.state}&scope={g.SCOPE}")
    assert listener.wait(pkce, timeout_s=5) == "abc123"

    listener = g.LoopbackListener()
    _answer(listener, "code=abc123&state=someone-elses")
    with pytest.raises(g.MailError) as error:
        listener.wait(pkce, timeout_s=5)
    assert error.value.code == "sign_in_mismatch"

    listener = g.LoopbackListener()
    _answer(listener, f"error=access_denied&state={pkce.state}")
    with pytest.raises(g.MailError) as error:
        listener.wait(pkce, timeout_s=5)
    assert error.value.code == "sign_in_refused"


def test_the_code_is_exchanged_with_the_verifier(fake: FakeGoogle) -> None:
    google, _ = fake.transports()
    pkce = g.new_pkce()
    token = g.Google(transport=google).exchange(CLIENT, "abc123", "http://127.0.0.1:5555", pkce)
    assert token == REFRESH
    assert fake.forms[-1]["code_verifier"] == [pkce.verifier]
    fake.scope = "https://mail.google.com/"
    with pytest.raises(g.MailError) as error:
        g.Google(transport=google).exchange(CLIENT, "abc123", "http://127.0.0.1:5555", pkce)
    assert error.value.code == "too_much_access"


def test_an_ended_sign_in_says_to_connect_again(fake: FakeGoogle) -> None:
    fake.token_status, fake.token_error = 400, "invalid_grant"
    with pytest.raises(g.MailError) as error:
        _gmail(fake).profile()
    assert error.value.code == "signed_out"


def test_the_access_token_is_reused_until_it_runs_out(fake: FakeGoogle) -> None:
    gmail = _gmail(fake)
    gmail.profile()
    gmail.profile()
    assert fake.calls.count("POST /token") == 1


def test_gmail_reads_the_profile_the_recent_ids_and_a_message(fake: FakeGoogle) -> None:
    fake.add(raw_message("a1"))
    fake.add(raw_message("b2"))
    gmail = _gmail(fake)
    assert gmail.profile() == g.Profile(DECOY, "1000")
    assert gmail.recent(14) == ["b2", "a1"]
    message = gmail.message("a1")
    assert message is not None
    assert message["id"] == "a1"
    assert gmail.message("ffff") is None
    with pytest.raises(g.MailError):
        gmail.message("../send")


def test_new_mail_since_a_history_id_and_an_expired_history(fake: FakeGoogle) -> None:
    fake.add(raw_message("a1"))
    fake.add(raw_message("b2"))
    fake.history_id = "1005"
    assert _gmail(fake).added_since("1000") == (["a1", "b2"], "1005")
    fake.history_gone = True
    with pytest.raises(g.HistoryExpiredError):
        _gmail(fake).added_since("1000")


def test_offline_and_refusals_have_their_own_codes(fake: FakeGoogle) -> None:
    fake.gmail_status = 403
    with pytest.raises(g.MailError) as error:
        _gmail(fake).profile()
    assert error.value.code == "forbidden"
    fake.offline = True
    with pytest.raises(g.MailError) as error:
        _gmail(fake).profile()
    assert error.value.code == "google_offline"


def test_no_proxy_or_redirect_is_followed() -> None:
    def redirect(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(302, headers={"Location": "https://evil.example/"})

    with pytest.raises(g.MailError) as error:
        g.Http(g.GMAIL, transport=httpx2.MockTransport(redirect), timeout_s=5).request(
            "GET", "/x", token=ACCESS
        )
    assert error.value.code == "google_error"


def test_revoke_ends_the_sign_in_at_google(fake: FakeGoogle) -> None:
    google, _ = fake.transports()
    assert g.Google(transport=google).revoke(g.SignIn(CLIENT, REFRESH)) is True
    assert fake.revoked == [REFRESH]
