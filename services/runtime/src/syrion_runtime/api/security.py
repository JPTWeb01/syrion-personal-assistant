"""Host and Origin validation for the local API (docs/SECURITY.md S-15).

A page on any website can make the browser send requests to 127.0.0.1. DNS rebinding can also make
a hostile name resolve to 127.0.0.1. Both are stopped here, before routing:

- The ``Host`` header must be a loopback name with the runtime's port.
- If an ``Origin`` header is present, it must be one of the configured origins.

This is pure ASGI middleware so it also covers WebSocket handshakes added in later phases.
"""

from __future__ import annotations

import json
from collections.abc import Iterable

from starlette.types import ASGIApp, Receive, Scope, Send


class LocalOnlyMiddleware:
    def __init__(
        self, app: ASGIApp, *, allowed_hosts: Iterable[str], allowed_origins: Iterable[str]
    ) -> None:
        self.app = app
        self.allowed_hosts = frozenset(h.lower() for h in allowed_hosts)
        self.allowed_origins = frozenset(o.lower().rstrip("/") for o in allowed_origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        host = headers.get("host", "").lower()
        origin = headers.get("origin")

        if host not in self.allowed_hosts:
            await self._reject(scope, send, "invalid_host")
            return
        if origin is not None and origin.lower().rstrip("/") not in self.allowed_origins:
            await self._reject(scope, send, "invalid_origin")
            return

        await self.app(scope, receive, send)

    @staticmethod
    async def _reject(scope: Scope, send: Send, code: str) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        body = json.dumps({"error": code}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 403,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
