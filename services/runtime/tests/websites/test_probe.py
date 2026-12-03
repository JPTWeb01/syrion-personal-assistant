"""One look at a home page (ADR-0039): HTTPS only, public addresses only, the status line only."""

from __future__ import annotations

import socket
import ssl
from typing import Any

import pytest

from syrion_runtime.websites.probe import Probe, ProbeError, is_public, normalize

NOT_AFTER = "Jan 10 12:00:00 2027 GMT"


@pytest.mark.parametrize(
    ("text", "url"),
    [
        ("pamangan.com", "https://pamangan.com"),
        ("https://Pamangan.COM/", "https://pamangan.com"),
        ("  https://www.example.ca  ", "https://www.example.ca"),
        ("https://example.com:443", "https://example.com"),
        ("https://bücher.de", "https://xn--bcher-kva.de"),
    ],
)
def test_normalize_keeps_only_the_https_home_page(text: str, url: str) -> None:
    assert normalize(text) == url


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("http://example.com", "not_https"),
        ("ftp://example.com", "not_https"),
        ("https://example.com/admin", "home_only"),
        ("https://example.com:8443", "bad_port"),
        ("https://user:pw@example.com", "bad_url"),
        ("https://example.com/?q=1", "bad_url"),
        ("https://127.0.0.1", "no_ip_address"),
        ("https://[::1]", "no_ip_address"),
        ("https://localhost", "bad_url"),
        ("https://exa_mple.com", "bad_url"),
        ("https://-bad.com", "bad_url"),
        ("https://" + "a" * 300 + ".com", "bad_url"),
        ("https://", "bad_url"),
    ],
)
def test_normalize_refuses_anything_else(text: str, code: str) -> None:
    with pytest.raises(ProbeError) as refused:
        normalize(text)
    assert refused.value.code == code


@pytest.mark.parametrize(
    ("address", "public"),
    [
        ("93.184.216.34", True),
        ("2606:2800:220:1:248:1893:25c8:1946", True),
        ("127.0.0.1", False),
        ("10.0.0.5", False),
        ("192.168.1.10", False),
        ("172.16.0.1", False),
        ("169.254.169.254", False),
        ("100.64.0.1", False),
        ("0.0.0.0", False),  # noqa: S104 - an address checked, not bound
        ("::1", False),
        ("fe80::1%12", False),
        ("fc00::1", False),
        ("::ffff:192.168.1.1", False),
        ("224.0.0.1", False),
        ("not an address", False),
    ],
)
def test_only_public_addresses_are_allowed(address: str, public: bool) -> None:
    assert is_public(address) is public


class FakeTls:
    def __init__(self, reply: bytes, cert: dict[str, Any] | None) -> None:
        self._reply = reply
        self._cert = cert
        self.sent = b""

    def __enter__(self) -> FakeTls:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def getpeercert(self) -> dict[str, Any] | None:
        return self._cert

    def sendall(self, data: bytes) -> None:
        self.sent += data

    def recv(self, size: int) -> bytes:
        out, self._reply = self._reply[:size], self._reply[size:]
        return out


class FakeContext:
    def __init__(self, tls: FakeTls | None = None, error: Exception | None = None) -> None:
        self.tls = tls
        self.error = error
        self.hosts: list[str | None] = []

    def wrap_socket(self, raw: object, server_hostname: str | None = None) -> FakeTls:
        self.hosts.append(server_hostname)
        if self.error is not None:
            raise self.error
        assert self.tls is not None
        return self.tls


class FakeSocket:
    def __init__(self, peer: str) -> None:
        self._peer = peer
        self.closed = False

    def getpeername(self) -> tuple[str, int]:
        return (self._peer, 443)

    def close(self) -> None:
        self.closed = True


def _probe(
    addresses: list[str],
    context: FakeContext,
    *,
    peer: str | None = None,
    failing: tuple[str, ...] = (),
) -> tuple[Probe, list[str]]:
    connected: list[str] = []

    def connector(address: str, timeout: float) -> socket.socket:
        connected.append(address)
        if address in failing:
            raise ConnectionRefusedError
        return FakeSocket(peer or address)  # type: ignore[return-value]

    probe = Probe(
        resolver=lambda host: addresses,
        connector=connector,
        context=context,  # type: ignore[arg-type]
    )
    return probe, connected


def _tls(reply: bytes = b"HTTP/1.1 200 OK\r\nServer: x\r\n\r\n") -> FakeTls:
    return FakeTls(reply, {"notAfter": NOT_AFTER})


def test_a_working_site_gives_its_status_and_padlock_date() -> None:
    tls = _tls()
    context = FakeContext(tls)
    probe, connected = _probe(["93.184.216.34"], context)
    result = probe.fetch("https://example.com")
    assert result.status == 200
    assert result.not_after == int(ssl.cert_time_to_seconds(NOT_AFTER))
    assert connected == ["93.184.216.34"]
    assert context.hosts == ["example.com"]  # the certificate is checked for the name
    request = tls.sent.decode()
    assert request.startswith("GET / HTTP/1.1\r\nHost: example.com\r\n")
    assert "Cookie" not in request
    assert "Authorization" not in request


def test_a_name_pointing_at_the_pc_or_home_network_is_refused_before_connecting() -> None:
    for addresses in (["127.0.0.1"], ["93.184.216.34", "192.168.1.5"], ["::1"]):
        probe, connected = _probe(addresses, FakeContext(_tls()))
        with pytest.raises(ProbeError) as refused:
            probe.fetch("https://example.com")
        assert refused.value.code == "blocked_address"
        assert connected == []


def test_the_address_connected_to_is_checked_again() -> None:
    probe, _ = _probe(["93.184.216.34"], FakeContext(_tls()), peer="10.0.0.1")
    with pytest.raises(ProbeError) as refused:
        probe.fetch("https://example.com")
    assert refused.value.code == "blocked_address"


def test_the_next_address_is_tried_when_one_fails() -> None:
    probe, connected = _probe(
        ["2606:2800:220:1:248:1893:25c8:1946", "93.184.216.34"],
        FakeContext(_tls()),
        failing=("2606:2800:220:1:248:1893:25c8:1946",),
    )
    assert probe.fetch("https://example.com").status == 200
    assert connected == ["2606:2800:220:1:248:1893:25c8:1946", "93.184.216.34"]


def test_nothing_answering_is_unreachable() -> None:
    probe, _ = _probe(["93.184.216.34"], FakeContext(_tls()), failing=("93.184.216.34",))
    with pytest.raises(ProbeError) as refused:
        probe.fetch("https://example.com")
    assert refused.value.code == "unreachable"


def test_an_expired_or_wrong_padlock_is_down() -> None:
    expired = ssl.SSLCertVerificationError("certificate verify failed: certificate has expired")
    expired.verify_code = 10
    wrong = ssl.SSLCertVerificationError("certificate verify failed: Hostname mismatch")
    wrong.verify_code = 62
    for error, code in ((expired, "certificate_expired"), (wrong, "certificate")):
        probe, _ = _probe(["93.184.216.34"], FakeContext(error=error))
        with pytest.raises(ProbeError) as refused:
            probe.fetch("https://example.com")
        assert refused.value.code == code


def test_an_error_page_still_gives_its_status() -> None:
    probe, _ = _probe(["93.184.216.34"], FakeContext(_tls(b"HTTP/1.1 503 Busy\r\n\r\n")))
    assert probe.fetch("https://example.com").status == 503


def test_something_that_isnt_http_is_a_bad_response() -> None:
    probe, _ = _probe(["93.184.216.34"], FakeContext(_tls(b"SSH-2.0-OpenSSH\r\n")))
    with pytest.raises(ProbeError) as refused:
        probe.fetch("https://example.com")
    assert refused.value.code == "bad_response"


def test_a_name_that_doesnt_resolve() -> None:
    probe = Probe(resolver=lambda host: [], context=FakeContext(_tls()))  # type: ignore[arg-type]
    with pytest.raises(ProbeError) as refused:
        probe.fetch("https://example.com")
    assert refused.value.code == "dns"


def test_a_redirect_is_not_followed() -> None:
    reply = b"HTTP/1.1 301 Moved\r\nLocation: http://169.254.169.254/\r\n\r\n"
    tls = _tls(reply)
    probe, connected = _probe(["93.184.216.34"], FakeContext(tls))
    assert probe.fetch("https://example.com").status == 301
    assert connected == ["93.184.216.34"]
