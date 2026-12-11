"""Security, CSP header, template hygiene, and static-asset tests for the Stitch console."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from app.config import get_settings
from app.db import get_engine, get_session_factory
from app.main import create_app
from app.providers.factory import close_cached_provider
from tests.conftest import TEST_DATABASE_URL, truncate_all_tables

_EXPECTED_CONSOLE_CSP = (
    "default-src 'none'; style-src 'self'; script-src 'self'; font-src 'self'; "
    "media-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
)
_EXPECTED_LANDING_CSP = (
    "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; "
    "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
)


@pytest.fixture()
def ui_client(db_engine: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Yield TestClient with isolated test DB for console security and header checks."""
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    monkeypatch.setenv("SESSION_SECRET", "test-session-secret-at-least-32-chars-long")
    monkeypatch.setenv("BASE_URL", "http://localhost:8787")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-google-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-google-client-secret")

    get_settings.cache_clear()
    get_engine.cache_clear()
    get_session_factory.cache_clear()
    close_cached_provider()
    truncate_all_tables(db_engine)
    try:
        with TestClient(create_app()) as client:
            yield client
    finally:
        close_cached_provider()
        get_session_factory.cache_clear()
        get_engine.cache_clear()
        get_settings.cache_clear()
        truncate_all_tables(db_engine)


def test_console_and_landing_csp_headers_step1(ui_client: TestClient) -> None:
    """Console CSP adds only font-src 'self'; landing page CSP remains unchanged."""
    landing = ui_client.get("/")
    assert landing.status_code == 200
    assert landing.headers["content-security-policy"] == _EXPECTED_LANDING_CSP
    assert landing.headers["x-content-type-options"] == "nosniff"
    assert landing.headers["x-frame-options"] == "DENY"
    assert landing.headers["referrer-policy"] == "no-referrer"
    assert landing.headers["cache-control"] == "no-store"

    login = ui_client.get("/login")
    assert login.status_code == 200
    assert login.headers["content-security-policy"] == _EXPECTED_CONSOLE_CSP
    assert login.headers["x-content-type-options"] == "nosniff"
    assert login.headers["x-frame-options"] == "DENY"
    assert login.headers["referrer-policy"] == "no-referrer"
    assert login.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "asset_path",
    [
        "/static/css/app.css",
        "/static/fonts/inter-latin-400-normal.woff2",
        "/static/fonts/inter-latin-500-normal.woff2",
        "/static/fonts/inter-latin-600-normal.woff2",
        "/static/fonts/jetbrains-mono-latin-400-normal.woff2",
        "/static/fonts/jetbrains-mono-latin-500-normal.woff2",
        "/static/fonts/newsreader-latin-400-normal.woff2",
        "/static/fonts/newsreader-latin-500-normal.woff2",
        "/console/static/landing.css",
        "/console/static/landing.js",
    ],
)
def test_self_hosted_static_assets_served(ui_client: TestClient, asset_path: str) -> None:
    """Self-hosted Tailwind CSS, fonts, and legacy landing assets all serve 200 OK."""
    resp = ui_client.get(asset_path)
    assert resp.status_code == 200
    assert len(resp.content) > 0
