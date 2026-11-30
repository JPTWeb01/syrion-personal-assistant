"""The relay site's release: the manifest and the .htaccess the deploy writes (ADR-0027)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from syrion_runtime.api.dashboard import inline_script_hashes
from syrion_runtime.relay_client.release import (
    STATIC_HTACCESS,
    Release,
    ReleaseError,
    build,
    htaccess,
    main,
)

ORIGIN = "https://syrion.example.com"
COMMIT = "a" * 40


@pytest.fixture
def out(tmp_path: Path) -> Path:
    out = tmp_path / "out"
    (out / "pair").mkdir(parents=True)
    (out / "_next" / "static" / "chunks").mkdir(parents=True)
    (out / "index.html").write_text(
        "<html><script>self.a=1</script><script src='/_next/x.js'></script></html>"
    )
    (out / "pair" / "index.html").write_text("<html><script>self.b=2</script></html>")
    (out / "pair" / "index.txt").write_text("rsc payload")
    (out / "_next" / "static" / "chunks" / "app-1f2e.js").write_text("console.log(1)")
    return out


def test_the_manifest_hashes_every_file_and_allows_every_inline_script(out: Path) -> None:
    release = build(out, origin=ORIGIN, commit=COMMIT)
    assert sorted(release.files) == [
        "_next/static/chunks/app-1f2e.js",
        "index.html",
        "pair/index.html",
        "pair/index.txt",
    ]
    assert release.files["pair/index.txt"] == hashlib.sha256(b"rsc payload").hexdigest()
    for page in ("index.html", "pair/index.html"):
        for source in inline_script_hashes((out / page).read_text()):
            assert source in release.csp
    assert release.csp.startswith("default-src 'none'; script-src 'self' 'sha256-")
    assert "connect-src 'self'" in release.csp
    assert "unsafe-inline" not in release.csp


def test_the_manifest_round_trips(out: Path) -> None:
    release = build(out, origin=ORIGIN, commit=COMMIT)
    assert Release.from_manifest(json.loads(json.dumps(release.manifest()))) == release


def test_htaccess_files_are_not_in_the_manifest(out: Path) -> None:
    (out / ".htaccess").write_text("old")
    assert ".htaccess" not in build(out, origin=ORIGIN, commit=COMMIT).files


@pytest.mark.parametrize("name", [".env", "x.php~", "a b.html"])
def test_an_unexpected_file_stops_the_build(out: Path, name: str) -> None:
    (out / name).write_text("x")
    with pytest.raises(ReleaseError):
        build(out, origin=ORIGIN, commit=COMMIT)


def test_the_build_needs_a_real_export_commit_and_origin(out: Path, tmp_path: Path) -> None:
    with pytest.raises(ReleaseError):
        build(tmp_path / "missing", origin=ORIGIN, commit=COMMIT)
    with pytest.raises(ReleaseError):
        build(out, origin=ORIGIN, commit="main")
    with pytest.raises(ReleaseError):
        build(out, origin="http://syrion.example.com", commit=COMMIT)


def _manifest(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "version": 1,
        "commit": COMMIT,
        "origin": ORIGIN,
        "csp": "default-src 'none'; script-src 'self'",
        "files": {"index.html": "0" * 64},
    }
    data.update(changes)
    return data


@pytest.mark.parametrize(
    "changes",
    [
        {"version": 2},
        {"commit": "abc"},
        {"origin": "https://evil.example.com/path"},
        {"csp": "script-src *"},
        {"files": {}},
        {"files": {"../config.php": "0" * 64}},
        {"files": {".htaccess": "0" * 64}},
        {"files": {"/etc/passwd": "0" * 64}},
        {"files": {"index.html": "xyz"}},
    ],
)
def test_a_bad_manifest_is_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(ReleaseError):
        Release.from_manifest(_manifest(**changes))


def test_htaccess_forces_https_to_this_host_and_sets_the_headers(out: Path) -> None:
    release = build(out, origin=ORIGIN, commit=COMMIT)
    text = htaccess(release)
    assert f"RewriteRule ^ {ORIGIN}%{{REQUEST_URI}} [R=301,L]" in text
    assert "Options -Indexes -MultiViews" in text
    assert r"RewriteRule (^|/)\. - [F]" in text
    assert f'Header always set Content-Security-Policy "{release.csp}"' in text
    assert 'Header always set Strict-Transport-Security "max-age=31536000"' in text
    assert 'Header always set X-Frame-Options "DENY"' in text
    assert 'Header always set Referrer-Policy "no-referrer"' in text
    assert "HTTP_HOST" not in text  # the redirect never trusts the request's Host


def test_the_command_writes_both_htaccess_files_and_the_manifest(out: Path, tmp_path: Path) -> None:
    manifest = tmp_path / "relay-manifest.json"
    code = main([str(out), "--origin", ORIGIN, "--commit", COMMIT, "--manifest", str(manifest)])
    assert code == 0
    release = Release.from_manifest(json.loads(manifest.read_text()))
    assert (out / ".htaccess").read_text() == htaccess(release)
    assert (out / "_next" / "static" / ".htaccess").read_text() == STATIC_HTACCESS
    assert b"\r\n" not in (out / ".htaccess").read_bytes()


def test_the_command_fails_cleanly(tmp_path: Path) -> None:
    code = main(
        [str(tmp_path), "--origin", ORIGIN, "--commit", COMMIT, "--manifest", str(tmp_path / "m")]
    )
    assert code == 1
