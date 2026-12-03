"""One look at a site's home page over HTTPS (ADR-0039).

Only ``https://<host>`` on port 443, never a path, a login or a second page. The host is resolved
first and every address it resolves to must be public: private, loopback, link-local, shared and
reserved ranges are refused before connecting, and the address actually connected to is checked
again, so a name can't point Syrion at the PC itself or the home network (SSRF, DNS rebinding).

The certificate is verified as a browser would (the system's trusted roots and the host name).
Its expiry date is read from it. One ``GET /`` is sent and only the status line is read; redirects
are not followed. Nothing is sent but the request line, the host and Syrion's user agent.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from syrion_runtime import __version__

PORT = 443
TIMEOUT = 10.0  # seconds, for connecting and for each read
MAX_HEAD = 8192  # bytes read while waiting for the status line
MAX_URL = 270
_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
_STATUS = re.compile(rb"^HTTP/1\.[01] (\d{3})")
# X509_V_ERR_CERT_HAS_EXPIRED
_EXPIRED = 10


class ProbeError(Exception):
    """A refusal or a failed check, with a short code the page explains."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class ProbeResult:
    status: int  # the HTTP status of GET /
    ms: int  # from connecting to the status line
    not_after: int  # when the certificate expires, Unix seconds


def normalize(text: str) -> str:
    """``https://<host>`` from what the owner typed, or ProbeError.

    A bare name gets ``https://``; ``http://``, a port other than 443, a user name, a path other
    than ``/``, a query, an IP address or a name without a dot are refused.
    """
    text = text.strip()
    if len(text) > MAX_URL:
        raise ProbeError("bad_url")
    if "://" not in text:
        text = f"https://{text}"
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise ProbeError("bad_url") from None
    if parts.scheme.lower() != "https":
        raise ProbeError("not_https")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ProbeError("bad_url")
    if parts.path not in ("", "/"):
        raise ProbeError("home_only")
    if port not in (None, PORT):
        raise ProbeError("bad_port")
    host = (parts.hostname or "").rstrip(".")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ProbeError("no_ip_address")
    try:
        host = host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise ProbeError("bad_url") from None
    labels = host.split(".")
    if len(labels) < 2 or not all(_LABEL.match(label) for label in labels) or len(host) > 253:
        raise ProbeError("bad_url")
    if labels[-1].isdigit():
        raise ProbeError("bad_url")
    return f"https://{host}"


def host_of(url: str) -> str:
    return url.removeprefix("https://")


def is_public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


Resolver = Callable[[str], list[str]]
Connector = Callable[[str, float], socket.socket]


def resolve(host: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, PORT, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise ProbeError("dns") from None
    seen: list[str] = []
    for info in infos:
        address = str(info[4][0])
        if address not in seen:
            seen.append(address)
    return seen


def connect(address: str, timeout: float) -> socket.socket:
    return socket.create_connection((address, PORT), timeout=timeout)


class Probe:
    def __init__(
        self,
        *,
        resolver: Resolver = resolve,
        connector: Connector = connect,
        context: ssl.SSLContext | None = None,
        timeout: float = TIMEOUT,
    ) -> None:
        self._resolve = resolver
        self._connect = connector
        self._context = context or _context()
        self._timeout = timeout

    def fetch(self, url: str) -> ProbeResult:
        host = host_of(normalize(url))
        addresses = self._resolve(host)
        if not addresses:
            raise ProbeError("dns")
        if not all(is_public(address) for address in addresses):
            raise ProbeError("blocked_address")
        started = time.monotonic()
        raw = self._open(addresses)
        try:
            peer = raw.getpeername()[0]
            if not is_public(str(peer)):
                raise ProbeError("blocked_address")
            try:
                tls = self._context.wrap_socket(raw, server_hostname=host)
            except ssl.SSLCertVerificationError as error:
                expired = getattr(error, "verify_code", None) == _EXPIRED
                raise ProbeError("certificate_expired" if expired else "certificate") from None
            except TimeoutError:
                raise ProbeError("timeout") from None
            except (ssl.SSLError, OSError):
                raise ProbeError("tls") from None
            with tls:
                not_after = _not_after(tls.getpeercert())
                status = self._status(tls, host)
        finally:
            raw.close()
        return ProbeResult(status, int((time.monotonic() - started) * 1000), not_after)

    def _open(self, addresses: list[str]) -> socket.socket:
        failed = "unreachable"
        for address in addresses:
            try:
                return self._connect(address, self._timeout)
            except TimeoutError:
                failed = "timeout"
            except OSError:
                continue
        raise ProbeError(failed)

    def _status(self, tls: ssl.SSLSocket, host: str) -> int:
        request = (
            f"GET / HTTP/1.1\r\nHost: {host}\r\n"
            f"User-Agent: syrion-runtime/{__version__} (website check)\r\n"
            "Accept: text/html\r\nConnection: close\r\n\r\n"
        )
        head = b""
        try:
            tls.sendall(request.encode("ascii"))
            while b"\r\n" not in head and len(head) < MAX_HEAD:
                chunk = tls.recv(1024)
                if not chunk:
                    break
                head += chunk
        except TimeoutError:
            raise ProbeError("timeout") from None
        except OSError:
            raise ProbeError("unreachable") from None
        match = _STATUS.match(head)
        if match is None:
            raise ProbeError("bad_response")
        return int(match.group(1))


def _context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def _not_after(cert: dict[str, Any] | None) -> int:
    value = (cert or {}).get("notAfter")
    if not isinstance(value, str):
        raise ProbeError("certificate")
    try:
        return int(ssl.cert_time_to_seconds(value))
    except ValueError:
        raise ProbeError("certificate") from None
