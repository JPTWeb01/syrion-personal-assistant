"""Serve the built dashboard from the runtime's own origin (SECURITY §12).

Same-origin serving keeps the passkey RP ID (``localhost``) and the session cookie off any other
origin. Pages get a strict CSP: Next.js inlines a few bootstrap scripts, so each HTML file's CSP
allows exactly those scripts by SHA-256 and nothing else inline.

Passkeys for RP ID ``localhost`` only work from ``http://localhost``, so page requests to
``127.0.0.1`` are redirected there. API requests are never redirected.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
from collections.abc import Iterable
from functools import cache
from pathlib import Path

import anyio
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_HTML_KEY = "syrion.html_file"
_INLINE_SCRIPT = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.DOTALL)

BASE_HEADERS = {
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "x-frame-options": "DENY",
    "cross-origin-opener-policy": "same-origin",
    "permissions-policy": (
        "camera=(), microphone=(self), geolocation=(), payment=(), usb=(), "
        "publickey-credentials-get=(self), publickey-credentials-create=(self)"
    ),
}
API_CSP = "default-src 'none'; frame-ancestors 'none'"


def inline_script_hashes(html: str) -> list[str]:
    """CSP sources for each inline script in one HTML file, by SHA-256."""
    return [
        "'sha256-" + base64.b64encode(hashlib.sha256(body.encode()).digest()).decode() + "'"
        for body in _INLINE_SCRIPT.findall(html)
    ]


def csp(script_hashes: Iterable[str]) -> str:
    """A page CSP that allows the site's own scripts and exactly these inline ones."""
    script_src = " ".join(["'self'", *script_hashes])
    return (
        f"default-src 'none'; script-src {script_src}; "
        "style-src 'self'; img-src 'self' data:; font-src 'self'; "
        "connect-src 'self'; manifest-src 'self'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    )


@cache
def page_csp(path: Path, mtime_ns: int) -> str:
    """The CSP for one HTML file. Cached per file version (``mtime_ns`` busts it on rebuild)."""
    del mtime_ns
    return csp(inline_script_hashes(path.read_text(encoding="utf-8")))


class DashboardFiles(StaticFiles):
    def __init__(self, directory: Path, port: int) -> None:
        super().__init__(directory=directory, html=True)
        self._canonical = f"localhost:{port}"

    async def get_response(self, path: str, scope: Scope) -> Response:
        if scope["path"] == "/api" or scope["path"].startswith("/api/"):
            return JSONResponse({"error": "not_found"}, status_code=404)
        host = Headers(scope=scope).get("host", "").lower()
        if host != self._canonical:
            query = scope.get("query_string", b"").decode("latin-1")
            target = f"http://{self._canonical}{scope['path']}" + (f"?{query}" if query else "")
            return RedirectResponse(target, status_code=307)
        response = await super().get_response(path, scope)
        html = scope.pop(_HTML_KEY, None)
        # Starlette builds the 404 page's response directly, not through file_response.
        if (
            html is None
            and isinstance(response, FileResponse)
            and response.stat_result
            and str(response.path).endswith(".html")
        ):
            html = (Path(response.path), response.stat_result.st_mtime_ns)
        if html is not None:
            # Also on a 304: the browser applies a revalidation's headers to the cached page, so a
            # 304 without the page CSP would leave the page under the deny-all API CSP.
            csp = await anyio.to_thread.run_sync(page_csp, *html)
            response.headers["content-security-policy"] = csp
            response.headers["cache-control"] = "no-cache"
        return response

    def file_response(
        self,
        full_path: str | os.PathLike[str],
        stat_result: os.stat_result,
        scope: Scope,
        status_code: int = 200,
    ) -> Response:
        """Note which HTML file answered, whether Starlette sends it (200/404) or a 304."""
        if str(full_path).endswith(".html"):
            scope[_HTML_KEY] = (Path(full_path), stat_result.st_mtime_ns)
        return super().file_response(full_path, stat_result, scope, status_code)


class SecurityHeadersMiddleware:
    """Baseline headers on every response; API responses also get a deny-all CSP."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in BASE_HEADERS.items():
                    headers.setdefault(name, value)
                headers.setdefault("content-security-policy", API_CSP)
                if scope["path"].startswith("/api/"):
                    headers.setdefault("cache-control", "no-store")
            await send(message)

        await self.app(scope, receive, with_headers)
