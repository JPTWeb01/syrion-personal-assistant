"""The relay's runtime routes (ADR-0024, ADR-0025). The runtime only ever calls out.

Every call carries the device token as a Bearer token and no Origin header. Nothing here logs a
request or response body: they are ciphertext or sealed blobs, and the token never leaves this
module except in the header.
"""

from __future__ import annotations

from typing import Any

import httpx2

from syrion_runtime import __version__
from syrion_runtime.credentials import Secret
from syrion_runtime.relay_client.crypto import b64url

MAX_ENVELOPES_PER_POST = 25  # the relay's limit


class RelayError(Exception):
    """The relay refused a call or could not be reached. ``code`` is safe to log."""

    def __init__(self, code: str, status: int | None = None) -> None:
        super().__init__(code if status is None else f"{code} ({status})")
        self.code = code
        self.status = status


class RelayHttp:
    def __init__(
        self,
        url: str,
        token: Secret,
        *,
        transport: httpx2.BaseTransport | None = None,
        timeout_s: float = 15.0,
    ) -> None:
        # trust_env=False: no proxy from the environment sees the token.
        self._client = httpx2.Client(
            base_url=url,
            timeout=httpx2.Timeout(timeout_s, connect=5.0),
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            headers={
                "Authorization": f"Bearer {b64url(token.reveal())}",
                "User-Agent": f"syrion-runtime/{__version__}",
                "Accept": "application/json",
            },
        )

    def close(self) -> None:
        self._client.close()

    def _call(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = self._client.request(method, path, **kwargs)
        except httpx2.TimeoutException:
            raise RelayError("timeout") from None
        except httpx2.TransportError:
            raise RelayError("unreachable") from None
        if response.status_code == 204:
            return None
        if response.status_code not in (200, 201):
            code = "http_error"
            try:
                body = response.json()
                if isinstance(body, dict) and isinstance(body.get("error"), str):
                    code = body["error"][:64]
            except ValueError:
                pass
            raise RelayError(code, response.status_code)
        try:
            return response.json()
        except ValueError:
            raise RelayError("bad_response", response.status_code) from None

    @staticmethod
    def _dict(value: Any) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise RelayError("bad_response")
        return value

    def read_inbox(self) -> tuple[list[dict[str, Any]], bool, bool]:
        """(items of {id, envelope}, more, remote_active)."""
        page = self._dict(self._call("GET", "/api/runtime/inbox", params={"after": "0"}))
        items = page.get("envelopes")
        if not isinstance(items, list):
            raise RelayError("bad_response")
        return items, page.get("more") is True, page.get("remote_active") is True

    def ack_inbox(self, ids: list[int]) -> None:
        if ids:
            self._call("POST", "/api/runtime/inbox/ack", json={"ids": ids})

    def post_outbox(self, envelopes: list[dict[str, Any]]) -> None:
        for start in range(0, len(envelopes), MAX_ENVELOPES_PER_POST):
            batch = envelopes[start : start + MAX_ENVELOPES_PER_POST]
            self._call("POST", "/api/runtime/outbox", json={"envelopes": batch})

    def put_status(self, envelope: dict[str, Any]) -> None:
        self._call("PUT", "/api/runtime/status", json={"envelope": envelope})

    def put_credentials(self, credentials: list[dict[str, str]]) -> None:
        self._call("PUT", "/api/runtime/credentials", json={"credentials": credentials})

    def put_devices(self, devices: list[str]) -> None:
        self._call("PUT", "/api/runtime/devices", json={"devices": devices})

    def put_token_hash(self, token_hash: str) -> None:
        self._call("PUT", "/api/runtime/token", json={"token_hash": token_hash})

    def read_pairings(self) -> list[dict[str, Any]]:
        items = self._dict(self._call("GET", "/api/runtime/pair")).get("pairings")
        if not isinstance(items, list):
            raise RelayError("bad_response")
        return [item for item in items if isinstance(item, dict)]

    def answer_pairing(self, pair_id: str, reply: str) -> None:
        self._call("PUT", "/api/runtime/pair", json={"id": pair_id, "reply": reply})

    def delete_pairing(self, pair_id: str) -> None:
        self._call("POST", "/api/runtime/pair/delete", json={"id": pair_id})
