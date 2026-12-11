"""Security, CSP header, template hygiene, and static-asset tests for the Stitch console."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import sessionmaker

from app.config import EXPECTED_EMBED_DIM, get_settings
from app.db import get_engine, get_session_factory
from app.main import create_app
from app.models import Memory, RawInput, User
from app.providers.factory import close_cached_provider
from tests.conftest import TEST_DATABASE_URL, truncate_all_tables
from tests.test_console import _login_via_mock_google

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


def test_overview_page_renders_live_user_data_and_escapes_xss(
    ui_client: TestClient,
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """/overview shows session greeting, live counts, recent items, and escapes HTML in facts."""
    from datetime import UTC, datetime, timedelta

    redir = ui_client.get("/overview", follow_redirects=False)
    assert redir.status_code == 303
    assert redir.headers["location"] == "/login"

    _login_via_mock_google(
        ui_client,
        monkeypatch,
        sub="sub-overview",
        email="mahi@example.com",
        name="Mahi Chandra",
    )

    empty_resp = ui_client.get("/overview")
    assert empty_resp.status_code == 200
    assert "Hello, Mahi" in empty_resp.text
    assert "Hello, User!" not in empty_resp.text
    assert "mahi@example.com" in empty_resp.text
    assert "No captured memories yet." in empty_resp.text

    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    vec = [0.0] * EXPECTED_EMBED_DIM
    vec[0] = 1.0
    now = datetime.now(UTC)
    with session_factory() as db:
        user = db.execute(select(User).where(User.google_sub == "sub-overview")).scalar_one()
        raw = RawInput(
            user_id=user.id,
            container_tag="notes",
            content="Recent raw message",
            declared_source="user_message",
            created_at=now - timedelta(hours=2),
        )
        db.add(raw)
        db.flush()
        db.add_all(
            [
                Memory(
                    user_id=user.id,
                    container_tag="notes",
                    fact="Prefers <img src=x onerror=alert(1)>",
                    kind="preference",
                    embedding=vec,
                    source="user_message",
                    client_source="claude_desktop",
                    declared_trust="high",
                    effective_trust="high",
                    is_instruction=False,
                    status="active",
                    raw_input_id=raw.id,
                ),
                Memory(
                    user_id=user.id,
                    container_tag="notes",
                    fact="Waiting review fact",
                    kind="fact",
                    embedding=vec,
                    source="assistant_inference",
                    client_source="claude_code",
                    declared_trust="low",
                    effective_trust="low",
                    is_instruction=False,
                    status="quarantined",
                ),
                Memory(
                    user_id=user.id,
                    container_tag="notes",
                    fact="Replaced fact",
                    kind="fact",
                    embedding=vec,
                    source="user_message",
                    client_source="export",
                    declared_trust="high",
                    effective_trust="high",
                    is_instruction=False,
                    status="superseded",
                ),
            ]
        )
        db.commit()

    resp = ui_client.get("/overview")
    assert resp.status_code == 200
    assert "2 hours ago" in resp.text
    assert "Waiting review fact" in resp.text
    assert "Prefers &lt;img src=x onerror=alert(1)&gt;" in resp.text
    assert "<img src=x onerror=alert(1)>" not in resp.text
