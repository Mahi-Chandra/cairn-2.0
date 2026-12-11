"""Security, CSP header, template hygiene, and static-asset tests for the Stitch console."""

import re
import uuid
from collections.abc import Iterator
from pathlib import Path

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
    "connect-src 'self'; media-src 'self'; form-action 'self'; "
    "frame-ancestors 'none'; base-uri 'none'"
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


def test_raw_inputs_excludes_body_from_html_and_filters_step3(
    ui_client: TestClient,
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """/raw-inputs omits message bodies from HTML until Show fetches /raw-inputs/{id}/text."""
    from app.auth.keys import create_api_key

    assert ui_client.get("/raw-inputs", follow_redirects=False).status_code == 303

    _login_via_mock_google(
        ui_client,
        monkeypatch,
        sub="sub-step3-raw",
        email="step3@example.com",
        name="Step Three",
    )

    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    with session_factory() as db:
        user = db.execute(select(User).where(User.google_sub == "sub-step3-raw")).scalar_one()
        key_row, _ = create_api_key(
            db, user_id=user.id, name="Desktop", kind="assistant", max_trust="low"
        )
        failed_row = RawInput(
            user_id=user.id,
            container_tag="default",
            content="SECRET_RAW_PAYLOAD_XYZ <img src=x onerror=alert(1)>",
            declared_source="user_message",
            client_source="claude_desktop",
            status="failed",
            attempts=2,
            last_error="Extraction failed: timeout.\nTraceback details hidden",
            key_id=key_row.id,
        )
        done_row = RawInput(
            user_id=user.id,
            container_tag="default",
            content="ANOTHER_DONE_BODY_ABC",
            declared_source="user_document",
            client_source="export",
            status="completed",
            attempts=1,
            key_id=key_row.id,
        )
        db.add_all([failed_row, done_row])
        db.commit()
        failed_id = failed_row.id

    html_resp = ui_client.get("/raw-inputs")
    assert html_resp.status_code == 200
    assert "SECRET_RAW_PAYLOAD_XYZ" not in html_resp.text
    assert "ANOTHER_DONE_BODY_ABC" not in html_resp.text
    assert "Traceback" not in html_resp.text
    assert "Extraction failed: timeout." in html_resp.text
    assert "Pending 0" in html_resp.text
    assert "Failed 1" in html_resp.text
    assert "Done 1" in html_resp.text

    filtered = ui_client.get("/raw-inputs", params={"status": "failed", "q": "SECRET_RAW"})
    assert filtered.status_code == 200
    assert "Extraction failed: timeout." in filtered.text
    assert "SECRET_RAW_PAYLOAD_XYZ" not in filtered.text

    text_resp = ui_client.get(
        f"/raw-inputs/{failed_id}/text",
        headers={"Accept": "application/json"},
    )
    assert text_resp.status_code == 200
    assert text_resp.json()["text"] == "SECRET_RAW_PAYLOAD_XYZ <img src=x onerror=alert(1)>"


def test_review_tabs_json_actions_and_keys_step5_stubs(
    ui_client: TestClient,
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """/review supports server tabs and JSON approve/reject; /keys disables Step 5 types."""
    _login_via_mock_google(
        ui_client,
        monkeypatch,
        sub="sub-step3-rev",
        email="rev3@example.com",
        name="Rev Three",
    )

    keys_resp = ui_client.get("/keys")
    assert keys_resp.status_code == 200
    assert "Available after Step 5" in keys_resp.text

    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    vec = [0.0] * EXPECTED_EMBED_DIM
    vec[0] = 1.0
    with session_factory() as db:
        user = db.execute(select(User).where(User.google_sub == "sub-step3-rev")).scalar_one()
        sens = Memory(
            user_id=user.id,
            container_tag="default",
            fact="Allergic to tree nuts.",
            kind="fact",
            sensitive=True,
            confidence=0.95,
            embedding=vec,
            source="user_message",
            client_source="claude_desktop",
            declared_trust="high",
            effective_trust="medium",
            status="quarantined",
        )
        imp = Memory(
            user_id=user.id,
            container_tag="default",
            fact="Imported reading goal.",
            kind="goal",
            sensitive=False,
            confidence=0.60,
            embedding=vec,
            source="self_chat",
            client_source="export",
            conversation_id="conv-imp-1",
            declared_trust="medium",
            effective_trust="low",
            status="quarantined",
        )
        db.add_all([sens, imp])
        db.commit()
        imp_id = imp.id

    sens_tab = ui_client.get("/review", params={"tab": "sensitive"})
    assert sens_tab.status_code == 200
    assert "Allergic to tree nuts." in sens_tab.text
    assert "Imported reading goal." not in sens_tab.text

    imp_tab = ui_client.get("/review", params={"tab": "import"})
    assert imp_tab.status_code == 200
    assert "Imported reading goal." in imp_tab.text
    assert "Allergic to tree nuts." not in imp_tab.text

    # Inline JSON approve uses exact same CSRF check + session
    csrf_token = sens_tab.text.split('name="csrf_token" value="')[1].split('"')[0]
    ok_json = ui_client.post(
        f"/review/{imp_id}/approve",
        data={"csrf_token": csrf_token},
        headers={"Accept": "application/json"},
    )
    assert ok_json.status_code == 200
    assert ok_json.json()["status"] == "ok"
    assert ok_json.json()["pending_count"] == 1


def test_timeline_tree_filters_drawer_forget_and_xss_safety_step4(
    ui_client: TestClient,
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """/timeline computes date tree, filters by kind/status/source/week/q, scopes T11, forgets JSON."""
    from datetime import UTC, datetime

    assert ui_client.get("/timeline", follow_redirects=False).status_code == 303

    _login_via_mock_google(
        ui_client,
        monkeypatch,
        sub="sub-timeline",
        email="timeline@example.com",
        name="Time Line",
    )

    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    vec = [0.0] * EXPECTED_EMBED_DIM
    vec[0] = 1.0
    dt_dec7 = datetime(2026, 12, 7, 14, 20, tzinfo=UTC)  # 2026-W50 (Mon Dec 7 - Dec 13)
    dt_dec1 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)  # 2026-W49
    with session_factory() as db:
        user = db.execute(select(User).where(User.google_sub == "sub-timeline")).scalar_one()
        other = User(google_sub="sub-tl-other", email="tl-other@example.com", name="Other")
        db.add(other)
        db.flush()

        m_goal = Memory(
            user_id=user.id,
            container_tag="default",
            fact="Goal: ship Cairn v2",
            kind="goal",
            attribute="goal",
            embedding=vec,
            source="user_message",
            client_source="claude_code",
            conversation_id="conv-tl-1",
            declared_trust="high",
            effective_trust="high",
            status="active",
            created_at=dt_dec7,
        )
        m_xss = Memory(
            user_id=user.id,
            container_tag="default",
            fact="Testing <img src=x onerror=alert(1)> payload",
            kind="preference",
            attribute="other",
            embedding=vec,
            source="web_page",
            client_source="claude_desktop",
            declared_trust="low",
            effective_trust="low",
            status="quarantined",
            created_at=dt_dec1,
        )
        m_other = Memory(
            user_id=other.id,
            container_tag="default",
            fact="SECRET_OTHER_USER_TIMELINE",
            kind="goal",
            embedding=vec,
            source="user_message",
            client_source="claude_code",
            declared_trust="high",
            effective_trust="high",
            status="active",
            created_at=dt_dec7,
        )
        db.add_all([m_goal, m_xss, m_other])
        db.commit()
        goal_id = m_goal.id

    full = ui_client.get("/timeline")
    assert full.status_code == 200
    assert "2 memories" in full.text
    assert "Week 50: Dec 7 to 13" in full.text
    assert "Mon, Dec 7 · 1" in full.text
    assert "Goal" in full.text
    assert "SECRET_OTHER_USER_TIMELINE" not in full.text
    assert "<img src=x onerror=alert(1)>" not in full.text
    assert "onerror=alert(1)" in full.text  # escaped attribute/body text only

    filtered_week = ui_client.get(
        "/timeline",
        params=[("week", "2026-W50"), ("kind", "goal"), ("kind", "preference")],
    )
    assert filtered_week.status_code == 200
    assert "1 memory, Week 50 2026" in filtered_week.text
    assert "Goal: ship Cairn v2" in filtered_week.text
    assert "Testing &lt;img" not in filtered_week.text

    # Forget JSON flow via drawer endpoint
    csrf_token = full.text.split('name="csrf_token" value="')[1].split('"')[0]
    forget_json = ui_client.post(
        f"/memories/{goal_id}/forget",
        data={"csrf_token": csrf_token, "next_path": "/timeline"},
        headers={"Accept": "application/json"},
    )
    assert forget_json.status_code == 200
    assert forget_json.json()["status"] == "ok"
    with session_factory() as db:
        assert db.get(Memory, goal_id) is None


def test_themes_page_accents_and_mode_controls_step5(
    ui_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """/themes requires auth and renders Light/Dark/System plus all 6 Stitch accents."""
    assert ui_client.get("/themes", follow_redirects=False).status_code == 303

    _login_via_mock_google(
        ui_client,
        monkeypatch,
        sub="sub-themes",
        email="themes@example.com",
        name="Theme User",
    )

    resp = ui_client.get("/themes")
    assert resp.status_code == 200
    assert "Saved on this device." in resp.text
    for accent_name in (
        "Sage Mist",
        "Soft Lavender",
        "Dusty Rose",
        "Periwinkle Sky",
        "Warm Apricot",
        "Moss Meadow",
    ):
        assert accent_name in resp.text


def test_edit_dialog_and_bulk_approve_disabled_notes_step6(
    ui_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """/timeline and /review include the Edit dialog with Save disabled until Step 8."""
    _login_via_mock_google(
        ui_client,
        monkeypatch,
        sub="sub-step6",
        email="step6@example.com",
        name="Step Six",
    )

    tl_resp = ui_client.get("/timeline")
    assert tl_resp.status_code == 200
    assert 'id="edit-memory-modal"' in tl_resp.text
    assert 'id="edit-save-btn"' in tl_resp.text
    assert "Available after Step 8" in tl_resp.text

    rev_resp = ui_client.get("/review")
    assert rev_resp.status_code == 200
    assert 'id="edit-memory-modal"' in rev_resp.text
    assert "Available after Step 8" in rev_resp.text


def test_section7_template_and_static_hygiene_scan() -> None:
    """Section 7 Test 1 + Rule 4: Zero inline scripts/styles/handlers, external URLs, or DOM sinks."""
    console_dir = Path(__file__).resolve().parents[1] / "app" / "console"
    templates_dir = console_dir / "templates"
    js_dir = console_dir / "static" / "js"
    css_src = console_dir / "static" / "src" / "tailwind.css"

    inline_script_re = re.compile(r"<script\b(?![^>]*\bsrc=)[^>]*>", re.IGNORECASE)
    style_attr_re = re.compile(r"\sstyle\s*=", re.IGNORECASE)
    on_attr_re = re.compile(r"\son[a-z]+\s*=", re.IGNORECASE)
    external_url_re = re.compile(r"https?://", re.IGNORECASE)
    dom_sink_re = re.compile(
        r"\.innerHTML\b|\.outerHTML\b|\.insertAdjacentHTML\b|\beval\s*\(|\bnew\s+Function\b|\|\s*safe\b"
    )

    scanned_files = (
        sorted(templates_dir.glob("*.html"))
        + sorted(js_dir.glob("*.js"))
        + sorted((console_dir / "static").glob("*.js"))
        + ([css_src] if css_src.exists() else [])
    )
    assert len(scanned_files) >= 12

    for path in scanned_files:
        text = path.read_text(encoding="utf-8")
        assert not inline_script_re.search(text), f"Inline <script> in {path.name}"
        if path.suffix == ".html":
            assert not style_attr_re.search(text), f"style= attribute in {path.name}"
            assert not on_attr_re.search(text), f"on*= attribute in {path.name}"
        assert not external_url_re.search(text), f"External URL in {path.name}"
        assert not dom_sink_re.search(text), f"Unsafe DOM/template sink in {path.name}"


def test_section7_all_console_pages_auth_redirect_and_csp_headers(
    ui_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Section 7 Tests 3 & 4: All console GETs redirect unauthenticated users and enforce strict CSP."""
    console_paths = (
        "/overview",
        "/timeline",
        "/memories",
        "/review",
        "/raw-inputs",
        "/keys",
        "/themes",
        "/about",
    )
    for path in console_paths:
        redir = ui_client.get(path, follow_redirects=False)
        assert redir.status_code == 303, path
        assert redir.headers["location"] == "/login"

    raw_redir = ui_client.get(f"/raw-inputs/{uuid.uuid4()}/text", follow_redirects=False)
    assert raw_redir.status_code == 303
    assert raw_redir.headers["location"] == "/login"

    _login_via_mock_google(
        ui_client,
        monkeypatch,
        sub="sub-sec-headers",
        email="headers@example.com",
        name="Sec Headers",
    )

    landing = ui_client.get("/")
    assert landing.status_code == 200
    assert landing.headers["content-security-policy"] == _EXPECTED_LANDING_CSP

    for path in console_paths:
        resp = ui_client.get(path)
        assert resp.status_code == 200, path
        assert resp.headers["content-security-policy"] == _EXPECTED_CONSOLE_CSP, path
        assert resp.headers["x-content-type-options"] == "nosniff", path
        assert resp.headers["x-frame-options"] == "DENY", path
        assert resp.headers["referrer-policy"] == "no-referrer", path
        assert resp.headers["cache-control"] == "no-store", path


def test_section7_all_console_post_routes_require_csrf(ui_client: TestClient) -> None:
    """Section 7 Test 2: Every console POST route rejects requests without a valid CSRF token."""
    from fastapi.routing import APIRoute

    from app.console.routes import router as console_router

    uid = uuid.uuid4()
    console_post_paths = sorted(
        route.path
        for route in console_router.routes
        if isinstance(route, APIRoute) and route.methods is not None and "POST" in route.methods
    )
    expected_post_templates = {
        "/logout",
        "/sessions/revoke-all",
        "/keys",
        "/keys/{key_id}/revoke",
        "/keys/{key_id}/reject-quarantined",
        "/review/approve-batch",
        "/review/{memory_id}/approve",
        "/review/{memory_id}/reject",
        "/memories/{memory_id}/edit",
        "/memories/{memory_id}/restore",
        "/memories/{memory_id}/forget",
        "/raw-inputs/purge-expired",
        "/raw-inputs/{raw_input_id}/requeue",
        "/raw-inputs/{raw_input_id}/delete",
    }
    assert set(console_post_paths) == expected_post_templates

    concrete_paths = [
        p.replace("{key_id}", str(uid))
        .replace("{memory_id}", str(uid))
        .replace("{raw_input_id}", str(uid))
        for p in console_post_paths
    ]
    for path in concrete_paths:
        missing = ui_client.post(path, data={}, follow_redirects=False)
        assert missing.status_code == 403, path
        bad = ui_client.post(path, data={"csrf_token": "invalid-csrf"}, follow_redirects=False)
        assert bad.status_code == 403, path
