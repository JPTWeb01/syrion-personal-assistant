"""The relay's release: the dashboard files Hostinger serves, their hashes and headers (ADR-0027).

The deploy workflow runs ``python -m syrion_runtime.relay_client.release OUT --origin ... --commit
... --manifest PATH`` on the static export. It writes the docroot's ``.htaccess`` and the manifest:
the SHA-256 of every file the site serves and the CSP its pages must carry. The manifest is
published as a GitHub release asset, and the integrity monitor (``integrity.py``) compares what
the site serves with that copy, never with anything Hostinger holds.

One CSP covers every page: Apache can't vary a header per file without a block per file, so it
allows the inline scripts of all pages by SHA-256, and still nothing else inline.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from syrion_runtime.api.dashboard import BASE_HEADERS, csp, inline_script_hashes
from syrion_runtime.relay_client.config import RelayConfigError, check_url

MANIFEST_VERSION = 1
MAX_FILES = 2000
HSTS = "max-age=31536000"
# Relative paths a static export produces. No segment starts with a dot, so no dotfiles and no
# "..", and nothing Apache would interpret.
_SEGMENT = r"[A-Za-z0-9_\-][A-Za-z0-9_.\-]*"
_PATH = re.compile(rf"^{_SEGMENT}(?:/{_SEGMENT})*$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_COMMIT = re.compile(r"^[0-9a-f]{40}$")


class ReleaseError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Release:
    commit: str
    origin: str
    csp: str
    files: Mapping[str, str]  # relative path -> SHA-256 hex

    def manifest(self) -> dict[str, Any]:
        return {
            "version": MANIFEST_VERSION,
            "commit": self.commit,
            "origin": self.origin,
            "csp": self.csp,
            "files": dict(sorted(self.files.items())),
        }

    @classmethod
    def from_manifest(cls, data: object) -> Release:
        """A manifest read back, checked field by field. Raises ReleaseError."""
        if not isinstance(data, dict) or data.get("version") != MANIFEST_VERSION:
            raise ReleaseError("not a version 1 manifest")
        commit, origin, policy, files = (
            data.get("commit"),
            data.get("origin"),
            data.get("csp"),
            data.get("files"),
        )
        if not isinstance(commit, str) or not _COMMIT.fullmatch(commit):
            raise ReleaseError("bad commit")
        try:
            if not isinstance(origin, str) or check_url(origin) != origin:
                raise ReleaseError("bad origin")
        except RelayConfigError:
            raise ReleaseError("bad origin") from None
        if not isinstance(policy, str) or not policy.startswith("default-src 'none';"):
            raise ReleaseError("bad csp")
        if not isinstance(files, dict) or not 1 <= len(files) <= MAX_FILES:
            raise ReleaseError("bad file list")
        for path, digest in files.items():
            if not isinstance(path, str) or not _PATH.fullmatch(path):
                raise ReleaseError("bad path")
            if not isinstance(digest, str) or not _HEX64.fullmatch(digest):
                raise ReleaseError("bad digest")
        return cls(commit=commit, origin=origin, csp=policy, files=dict(files))


def build(out: Path, *, origin: str, commit: str) -> Release:
    """Hash every file of the export (``.htaccess`` files excluded) and work out the CSP."""
    if not _COMMIT.fullmatch(commit):
        raise ReleaseError("the commit must be a full 40-character SHA-1")
    try:
        origin = check_url(origin)
    except RelayConfigError as error:
        raise ReleaseError(error.detail) from None
    files: dict[str, str] = {}
    hashes: set[str] = set()
    for file in sorted(out.rglob("*")):
        if not file.is_file() or file.name == ".htaccess":
            continue
        relative = file.relative_to(out).as_posix()
        if not _PATH.fullmatch(relative):
            raise ReleaseError(f"unexpected file in the export: {relative!r}")
        data = file.read_bytes()
        files[relative] = hashlib.sha256(data).hexdigest()
        if file.suffix == ".html":
            hashes.update(inline_script_hashes(data.decode("utf-8")))
    if "index.html" not in files:
        raise ReleaseError("no index.html: is this the static export?")
    if len(files) > MAX_FILES:
        raise ReleaseError("too many files")
    return Release(commit=commit, origin=origin, csp=csp(sorted(hashes)), files=files)


def htaccess(release: Release) -> str:
    """The docroot's ``.htaccess``. ``api/`` has its own, from ``services/relay/public/api``."""
    headers = {
        "Strict-Transport-Security": HSTS,
        **{_title(name): value for name, value in BASE_HEADERS.items()},
        "Content-Security-Policy": release.csp,
    }
    lines = [
        f"# Written by the deploy for commit {release.commit}.",
        "# Edits on the server are overwritten by the next deploy.",
        "Options -Indexes -MultiViews",
        "DirectoryIndex index.html",
        "ErrorDocument 403 /404.html",
        "ErrorDocument 404 /404.html",
        "",
        "RewriteEngine On",
        "# HTTPS only, to this host only.",
        "RewriteCond %{HTTPS} !=on",
        f"RewriteRule ^ {release.origin}%{{REQUEST_URI}} [R=301,L]",
        "# No dotfiles, and no PHP outside api/ (whose own .htaccess replaces these rules).",
        r"RewriteRule (^|/)\. - [F]",
        r"RewriteRule \.php$ - [F]",
        "",
        *(f'Header always set {name} "{value}"' for name, value in headers.items()),
        "",
        '<FilesMatch "\\.(html|txt)$">',
        '    Header set Cache-Control "no-cache"',
        "</FilesMatch>",
        "",
    ]
    return "\n".join(lines)


# Next.js names every file under _next/static by its content, so it can be cached for good.
STATIC_HTACCESS = 'Header set Cache-Control "public, max-age=31536000, immutable"\n'


def _title(name: str) -> str:
    return "-".join(part.capitalize() for part in name.split("-"))


def write(out: Path, *, origin: str, commit: str, manifest: Path) -> Release:
    release = build(out, origin=origin, commit=commit)
    for value in (release.csp, *BASE_HEADERS.values()):
        if '"' in value or "\n" in value:
            raise ReleaseError("a header value can't be quoted for Apache")
    (out / ".htaccess").write_text(htaccess(release), encoding="utf-8", newline="\n")
    static = out / "_next" / "static"
    if static.is_dir():
        (static / ".htaccess").write_text(STATIC_HTACCESS, encoding="utf-8", newline="\n")
    manifest.write_text(
        json.dumps(release.manifest(), indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    return release


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the relay site's .htaccess and manifest")
    parser.add_argument("out", type=Path, help="the dashboard's static export (apps/dashboard/out)")
    parser.add_argument("--origin", required=True, help="the site's https origin")
    parser.add_argument("--commit", required=True, help="the commit being deployed")
    parser.add_argument("--manifest", type=Path, required=True, help="where to write the manifest")
    args = parser.parse_args(argv)
    try:
        release = write(args.out, origin=args.origin, commit=args.commit, manifest=args.manifest)
    except (ReleaseError, OSError, ValueError) as error:
        sys.stderr.write(f"release: {error}\n")
        return 1
    sys.stdout.write(f"release: {len(release.files)} files for {release.origin}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
