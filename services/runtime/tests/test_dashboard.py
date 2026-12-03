"""Serving the built dashboard from the runtime (SECURITY §12)."""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from syrion_runtime.api.app import create_app
from syrion_runtime.settings import Settings

SCRIPT = "self.__next_f.push([1])"
PAGE = f'<html><script src="/_next/a.js"></script><script>{SCRIPT}</script></html>'


@pytest.fixture
def dashboard(tmp_path: Path) -> Path:
    root = tmp_path / "out"
    (root / "audit").mkdir(parents=True)
    (root / "_next").mkdir()
    (root / "index.html").write_text(PAGE, encoding="utf-8")
    (root / "audit" / "index.html").write_text("<html>audit</html>", encoding="utf-8")
    (root / "404.html").write_text("<html>missing</html>", encoding="utf-8")
    (root / "_next" / "a.js").write_text("console.log(1)", encoding="utf-8")
    return root


@pytest.fixture
def site(tmp_path: Path, dashboard: Path) -> Iterator[TestClient]:
    settings = Settings(
        data_dir=tmp_path / "data", port=8765, dashboard_dir=dashboard, website_timer=False
    )
    with TestClient(create_app(settings), base_url="http://localhost:8765") as client:
        yield client


def test_pages_are_served_with_a_hash_based_csp(site: TestClient) -> None:
    response = site.get("/")
    assert response.status_code == 200
    assert SCRIPT in response.text
    digest = base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()
    csp = response.headers["content-security-policy"]
    assert f"script-src 'self' 'sha256-{digest}';" in csp
    assert "unsafe-inline" not in csp
    assert "unsafe-eval" not in csp
    for directive in ("default-src 'none'", "frame-ancestors 'none'", "connect-src 'self'"):
        assert directive in csp
    assert response.headers["x-frame-options"] == "DENY"


def test_a_revalidated_page_keeps_its_csp(site: TestClient) -> None:
    # The browser applies a 304's headers to the cached page: the deny-all API CSP there would
    # block every script and stylesheet on reload.
    first = site.get("/")
    again = site.get("/", headers={"if-none-match": first.headers["etag"]})
    assert again.status_code == 304
    assert again.headers["content-security-policy"] == first.headers["content-security-policy"]
    assert again.headers["cache-control"] == "no-cache"


def test_the_404_page_gets_its_own_csp(site: TestClient) -> None:
    response = site.get("/nowhere/")
    assert response.status_code == 404
    assert "script-src 'self'" in response.headers["content-security-policy"]


def test_trailing_slash_routes_resolve(site: TestClient) -> None:
    assert site.get("/audit/").text == "<html>audit</html>"


def test_assets_are_served(site: TestClient) -> None:
    response = site.get("/_next/a.js")
    assert response.status_code == 200
    assert response.headers["x-content-type-options"] == "nosniff"


def test_unknown_pages_get_the_404_page(site: TestClient) -> None:
    response = site.get("/nope/")
    assert response.status_code == 404
    assert "missing" in response.text


def test_unknown_api_paths_stay_json(site: TestClient) -> None:
    response = site.get("/api/nope")
    assert response.status_code == 404
    assert response.json() == {"error": "not_found"}
    assert site.get("/api/health").json()["status"] == "ok"


def test_pages_on_127_0_0_1_redirect_to_localhost(tmp_path: Path, dashboard: Path) -> None:
    settings = Settings(
        data_dir=tmp_path / "data", port=8765, dashboard_dir=dashboard, website_timer=False
    )
    with TestClient(create_app(settings), base_url="http://127.0.0.1:8765") as client:
        response = client.get("/audit/?x=1", follow_redirects=False)
        assert response.status_code == 307
        assert response.headers["location"] == "http://localhost:8765/audit/?x=1"
        assert client.get("/api/health").status_code == 200  # the API is never redirected


def test_no_dashboard_means_no_pages(tmp_path: Path) -> None:
    settings = Settings(
        data_dir=tmp_path / "data", port=8765, dashboard_dir=tmp_path / "none", website_timer=False
    )
    assert settings.dashboard_path is None
    with TestClient(create_app(settings), base_url="http://localhost:8765") as client:
        assert client.get("/").status_code == 404
