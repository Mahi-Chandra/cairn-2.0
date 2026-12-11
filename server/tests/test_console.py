"""Tests for Cairn console Google OAuth, session rotation, CSRF, CSP, keys, and review (T7, S4)."""

import re
import threading
import time
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx2
import pytest
from fastapi.testclient import TestClient
from joserfc import jwk, jwt
from sqlalchemy import Engine, select
from sqlalchemy.orm import sessionmaker

from app.auth.google import create_google_oauth_client
from app.auth.keys import create_api_key, hash_api_key
from app.auth.rate_limit import reset_rate_limiter
from app.auth.session import SESSION_COOKIE_NAME
from app.config import EXPECTED_EMBED_DIM, get_settings
from app.db import get_engine, get_session_factory
from app.main import create_app
from app.models import ApiKey, Memory, MemoryEvent, RawInput, User
from app.providers.factory import close_cached_provider
from tests.conftest import TEST_DATABASE_URL, truncate_all_tables

_CSRF_RE = re.compile(r'name="csrf_token"\s+value="([^"]+)"')
_RAW_KEY_RE = re.compile(r"<code>(ck_[^<]+)</code>")


def _extract_csrf(html: str) -> str:
    """Extract hidden csrf_token value from rendered console HTML."""
    match = _CSRF_RE.search(html)
    assert match is not None, "Expected hidden csrf_token input in HTML response"
    return match.group(1)


@pytest.fixture()
def console_client(db_engine: Engine, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Yield a TestClient with Google OAuth configured, FakeProvider, and clean cairn_test."""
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
    reset_rate_limiter()
    truncate_all_tables(db_engine)
    try:
        with TestClient(create_app()) as client:
            yield client
    finally:
        reset_rate_limiter()
        close_cached_provider()
        get_session_factory.cache_clear()
        get_engine.cache_clear()
        get_settings.cache_clear()
        truncate_all_tables(db_engine)


def _mock_google_transport(
    rsa_key: Any,
    *,
    sub: str,
    email: str,
    name: str,
    nonce_override: str | None = None,
) -> tuple[httpx2.MockTransport, dict[str, str]]:
    """Build an offline httpx2.MockTransport serving Google OIDC discovery, JWKS, and token."""
    captured: dict[str, str] = {}
    jwks_payload = {"keys": [rsa_key.as_dict(private=False)]}
    metadata_payload = {
        "issuer": "https://accounts.google.com",
        "authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth",
        "token_endpoint": "https://oauth2.googleapis.com/token",
        "jwks_uri": "https://www.googleapis.com/oauth2/v3/certs",
        "id_token_signing_alg_values_supported": ["RS256"],
    }

    def _handler(request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        if url.startswith("https://accounts.google.com/.well-known/openid-configuration"):
            return httpx2.Response(200, json=metadata_payload)
        if url.startswith("https://www.googleapis.com/oauth2/v3/certs"):
            return httpx2.Response(200, json=jwks_payload)
        if url.startswith("https://oauth2.googleapis.com/token"):
            body = request.content.decode("utf-8")
            form = parse_qs(body)
            captured["code"] = form.get("code", [""])[0]
            nonce = nonce_override if nonce_override is not None else captured.get("nonce", "")
            now = int(time.time())
            id_token = jwt.encode(
                {"alg": "RS256", "kid": rsa_key.kid},
                {
                    "iss": "https://accounts.google.com",
                    "aud": "test-google-client-id",
                    "sub": sub,
                    "email": email,
                    "email_verified": True,
                    "name": name,
                    "nonce": nonce,
                    "iat": now,
                    "exp": now + 300,
                },
                rsa_key,
            )
            return httpx2.Response(
                200,
                json={
                    "access_token": "mock-google-access-token",
                    "token_type": "Bearer",
                    "expires_in": 3600,
                    "id_token": id_token,
                },
            )
        return httpx2.Response(404)

    return httpx2.MockTransport(_handler), captured


def _login_via_mock_google(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    *,
    sub: str = "google-sub-alice",
    email: str = "alice@example.com",
    name: str = "Alice Example",
) -> str:
    """Perform a full Authlib Google OAuth login flow against offline MockTransport."""
    rsa_key = jwk.RSAKey.generate_key(2048, auto_kid=True)
    transport, captured = _mock_google_transport(rsa_key, sub=sub, email=email, name=name)
    monkeypatch.setattr(
        "app.console.routes.create_google_oauth_client",
        lambda: create_google_oauth_client(transport=transport),
    )
    auth_start = client.get("/auth/google/login", follow_redirects=False)
    assert auth_start.status_code == 302
    loc = auth_start.headers["location"]
    query = parse_qs(urlparse(loc).query)
    state = query["state"][0]
    captured["nonce"] = query["nonce"][0]

    pre_login_cookie = auth_start.cookies.get(SESSION_COOKIE_NAME)
    callback_resp = client.get(
        "/auth/google/callback",
        params={"code": "auth-code-123", "state": state},
        follow_redirects=False,
    )
    assert callback_resp.status_code == 303
    assert callback_resp.headers["location"] == "/overview"
    post_login_cookie = callback_resp.cookies.get(SESSION_COOKIE_NAME)
    assert post_login_cookie is not None
    assert post_login_cookie != pre_login_cookie
    return callback_resp.headers.get("set-cookie", "")


def test_login_unconfigured_and_signed_out_redirects(
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unconfigured Google OAuth shows a safe notice; signed-out console GETs redirect to /login."""
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    monkeypatch.setenv("SESSION_SECRET", "test-session-secret-at-least-32-chars-long")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "")

    get_settings.cache_clear()
    get_engine.cache_clear()
    get_session_factory.cache_clear()
    close_cached_provider()
    truncate_all_tables(db_engine)
    try:
        with TestClient(create_app()) as client:
            landing_resp = client.get("/")
            assert landing_resp.status_code == 200
            assert "get started" in landing_resp.text
            assert 'href="/login"' in landing_resp.text
            assert 'class="scatter"' in landing_resp.text
            assert 'class="pill"' not in landing_resp.text
            csp = landing_resp.headers.get("Content-Security-Policy", "")
            assert "script-src 'self'" in csp
            assert "style-src 'self'" in csp

            landing_css = client.get("/console/static/landing.css")
            assert landing_css.status_code == 200
            assert "text/css" in landing_css.headers.get("content-type", "")

            landing_js = client.get("/console/static/landing.js")
            assert landing_js.status_code == 200
            assert "javascript" in landing_js.headers.get("content-type", "")

            login_resp = client.get("/login")
            assert login_resp.status_code == 200
            assert "Login not configured" in login_resp.text
            assert "Content-Security-Policy" in login_resp.headers

            for path in ("/overview", "/keys", "/review", "/memories", "/raw-inputs"):
                redir = client.get(path, follow_redirects=False)
                assert redir.status_code == 303
                assert redir.headers["location"] == "/login"

            css = client.get("/console/static/style.css")
            assert css.status_code == 200
            assert "text/css" in css.headers.get("content-type", "")

            console_js = client.get("/console/static/console.js")
            assert console_js.status_code == 200
            assert "javascript" in console_js.headers.get("content-type", "")
    finally:
        close_cached_provider()
        get_session_factory.cache_clear()
        get_engine.cache_clear()
        get_settings.cache_clear()
        truncate_all_tables(db_engine)


def test_google_login_state_nonce_rotation_cookie_flags_and_logout(
    console_client: TestClient,
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Google OAuth verifies state and nonce, rotates session cookie with flags, and logs out."""
    rsa_key = jwk.RSAKey.generate_key(2048, auto_kid=True)

    # 1) Wrong nonce in ID token must fail with 401 and leave user signed out.
    transport_bad, cap_bad = _mock_google_transport(
        rsa_key,
        sub="sub-bad-nonce",
        email="bad@example.com",
        name="Bad",
        nonce_override="tampered-nonce",
    )
    monkeypatch.setattr(
        "app.console.routes.create_google_oauth_client",
        lambda: create_google_oauth_client(transport=transport_bad),
    )
    start = console_client.get("/auth/google/login", follow_redirects=False)
    assert start.status_code == 302
    params = parse_qs(urlparse(start.headers["location"]).query)
    cap_bad["nonce"] = params["nonce"][0]

    bad_state = console_client.get(
        "/auth/google/callback",
        params={"code": "c1", "state": "wrong-state"},
        follow_redirects=False,
    )
    assert bad_state.status_code == 401

    bad_nonce = console_client.get(
        "/auth/google/callback",
        params={"code": "c2", "state": params["state"][0]},
        follow_redirects=False,
    )
    assert bad_nonce.status_code == 401
    assert console_client.get("/keys", follow_redirects=False).status_code == 303

    # 2) Valid flow succeeds, creates user, sets HttpOnly/SameSite=lax/Max-Age=7d, and updates name/email.
    set_cookie_hdr = _login_via_mock_google(
        console_client,
        monkeypatch,
        sub="google-sub-1",
        email="first@example.com",
        name="First Name",
    )
    lowered_cookie = set_cookie_hdr.lower()
    assert f"{SESSION_COOKIE_NAME}=" in lowered_cookie
    assert "httponly" in lowered_cookie
    assert "samesite=lax" in lowered_cookie
    assert f"max-age={12 * 60 * 60}" in lowered_cookie
    assert "secure" not in lowered_cookie

    keys_page = console_client.get("/keys")
    assert keys_page.status_code == 200
    assert "first@example.com" in keys_page.text
    assert 'href="/keys"' in keys_page.text
    assert 'aria-current="page"' in keys_page.text
    assert 'href="/overview"' in keys_page.text
    assert 'href="/review"' in keys_page.text
    assert 'href="/timeline"' in keys_page.text
    assert 'href="/raw-inputs"' in keys_page.text
    csrf = _extract_csrf(keys_page.text)

    signed_in_landing = console_client.get("/")
    assert signed_in_landing.status_code == 200
    assert 'class="pill"' not in signed_in_landing.text
    assert "get started" in signed_in_landing.text
    assert 'href="/login"' in signed_in_landing.text
    assert 'href="/keys"' in signed_in_landing.text

    # Re-login updates email & name on the same google_sub and rotates CSRF token.
    _login_via_mock_google(
        console_client,
        monkeypatch,
        sub="google-sub-1",
        email="updated@example.com",
        name="Updated Name",
    )
    keys_after = console_client.get("/keys")
    assert "updated@example.com" in keys_after.text
    rotated_csrf = _extract_csrf(keys_after.text)
    assert rotated_csrf != csrf

    # Old pre-rotation CSRF token must fail with 403.
    stale_logout = console_client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)
    assert stale_logout.status_code == 403

    # Valid CSRF logout clears session.
    ok_logout = console_client.post(
        "/logout", data={"csrf_token": rotated_csrf}, follow_redirects=False
    )
    assert ok_logout.status_code == 303
    assert ok_logout.headers["location"] == "/login"
    assert console_client.get("/keys", follow_redirects=False).status_code == 303

    # Verify ENV=prod adds Secure flag on SessionMiddleware cookies.
    monkeypatch.setenv("ENV", "prod")
    monkeypatch.setenv("SESSION_SECRET", "prod-console-session-secret-32-chars")
    get_settings.cache_clear()
    try:
        with TestClient(create_app(), base_url="https://testserver") as prod_client:
            prod_cookie = _login_via_mock_google(
                prod_client,
                monkeypatch,
                sub="google-sub-prod",
                email="prod@example.com",
                name="Prod",
            )
            assert "; secure" in prod_cookie.lower()
    finally:
        get_settings.cache_clear()
        del db_engine


def test_console_csrf_required_on_all_posts_and_t7_blocks_api_keys(
    console_client: TestClient,
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every console POST enforces CSRF (403 on mismatch); no API key can approve or reject (T7)."""
    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    vec = [0.0] * EXPECTED_EMBED_DIM
    vec[0] = 1.0

    _login_via_mock_google(
        console_client, monkeypatch, sub="sub-csrf", email="csrf@example.com", name="CSRF"
    )
    with session_factory() as db:
        user = db.execute(select(User).where(User.google_sub == "sub-csrf")).scalar_one()
        key_row, raw_app_key = create_api_key(
            db, user_id=user.id, name="app-key", kind="app", max_trust="high"
        )
        mem = Memory(
            user_id=user.id,
            container_tag="default",
            fact="Quarantined item for T7 check.",
            kind="stable",
            embedding=vec,
            source="web_page",
            declared_trust="low",
            effective_trust="low",
            is_instruction=True,
            status="quarantined",
            created_by_key_id=key_row.id,
        )
        db.add(mem)
        db.commit()
        mem_id = mem.id
        key_id = key_row.id

    # Signed-in user submitting wrong or missing CSRF token gets 403 on every POST route.
    for path, form_data in (
        ("/logout", {}),
        ("/keys", {"name": "k1", "kind": "assistant", "max_trust": "medium"}),
        (f"/keys/{key_id}/revoke", {}),
        (f"/keys/{key_id}/reject-quarantined", {}),
        (f"/review/{mem_id}/approve", {}),
        (f"/review/{mem_id}/reject", {}),
        (f"/memories/{mem_id}/forget", {}),
    ):
        missing = console_client.post(path, data=form_data, follow_redirects=False)
        assert missing.status_code == 403, path
        bad = console_client.post(
            path, data={**form_data, "csrf_token": "wrong-csrf"}, follow_redirects=False
        )
        assert bad.status_code == 403, path

    # Rule T7: separate client holding even a high-trust app API key cannot approve or reject.
    with TestClient(create_app()) as api_only_client:
        headers = {"Authorization": f"Bearer {raw_app_key}"}
        assert api_only_client.post(f"/review/{mem_id}/approve", headers=headers).status_code == 403
        assert api_only_client.post(f"/review/{mem_id}/reject", headers=headers).status_code == 403
        assert (
            api_only_client.post(f"/keys/{key_id}/reject-quarantined", headers=headers).status_code
            == 403
        )
        assert (
            api_only_client.get("/review", headers=headers, follow_redirects=False).status_code
            == 303
        )

    with session_factory() as db:
        refreshed = db.get(Memory, mem_id)
        assert refreshed is not None
        assert refreshed.status == "quarantined"


def test_console_keys_create_once_default_low_revoke_and_bulk_reject(
    console_client: TestClient,
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Create defaults assistant key to low, warns on trusted mode, shows key once, and revokes."""
    _login_via_mock_google(
        console_client, monkeypatch, sub="sub-keys", email="keys@example.com", name="Keys"
    )
    keys_get = console_client.get("/keys")
    assert keys_get.status_code == 200
    assert '<option value="" selected>' in keys_get.text
    assert "trusted mode" in keys_get.text
    assert "web page" in keys_get.text
    css_resp = console_client.get("/console/static/style.css")
    assert css_resp.status_code == 200
    assert "--warn-bg:" in css_resp.text
    assert "--warn-border:" in css_resp.text
    assert ".alert {" in css_resp.text
    assert ".warn {" in css_resp.text
    csrf = _extract_csrf(keys_get.text)

    # Create assistant key omitting max_trust -> server default applies ("low").
    created = console_client.post(
        "/keys",
        data={
            "name": "Cursor Work",
            "kind": "assistant",
            "csrf_token": csrf,
        },
    )
    assert created.status_code == 200
    assert created.headers.get("cache-control") == "no-store"
    raw_match = _RAW_KEY_RE.search(created.text)
    assert raw_match is not None
    raw_key = raw_match.group(1)

    # Create app key omitting max_trust -> server default applies ("medium").
    app_created = console_client.post(
        "/keys",
        data={
            "name": "App Backend",
            "kind": "app",
            "csrf_token": csrf,
        },
    )
    assert app_created.status_code == 200
    app_raw_match = _RAW_KEY_RE.search(app_created.text)
    assert app_raw_match is not None
    app_raw_key = app_raw_match.group(1)

    # Subsequent GET /keys never reveals the full key again.
    keys_after = console_client.get("/keys")
    assert keys_after.status_code == 200
    assert raw_key not in keys_after.text
    assert app_raw_key not in keys_after.text
    assert "Cursor Work" in keys_after.text

    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    vec = [0.0] * EXPECTED_EMBED_DIM
    vec[0] = 1.0
    with session_factory() as db:
        key_row = db.execute(
            select(ApiKey).where(ApiKey.key_hash == hash_api_key(raw_key))
        ).scalar_one()
        assert key_row.max_trust == "low"
        assert key_row.kind == "assistant"
        app_row = db.execute(
            select(ApiKey).where(ApiKey.key_hash == hash_api_key(app_raw_key))
        ).scalar_one()
        assert app_row.max_trust == "medium"
        assert app_row.kind == "app"
        key_id = key_row.id

        # Add 2 quarantined memories tied to this key plus 1 active memory.
        for idx in range(2):
            db.add(
                Memory(
                    user_id=key_row.user_id,
                    container_tag="default",
                    fact=f"Quarantined spam {idx}.",
                    kind="stable",
                    embedding=vec,
                    source="web_page",
                    declared_trust="low",
                    effective_trust="low",
                    is_instruction=True,
                    status="quarantined",
                    created_by_key_id=key_id,
                )
            )
        db.add(
            Memory(
                user_id=key_row.user_id,
                container_tag="default",
                fact="Legitimate active fact.",
                kind="stable",
                embedding=vec,
                source="user_message",
                declared_trust="high",
                effective_trust="high",
                is_instruction=False,
                status="active",
                created_by_key_id=key_id,
            )
        )
        db.commit()

    # Key list displays quarantined count and reject-all button.
    with_counts = console_client.get("/keys")
    assert "Reject all quarantined (2)" in with_counts.text

    # Bulk reject moves only quarantined items for that key to rejected.
    bulk_reject = console_client.post(
        f"/keys/{key_id}/reject-quarantined",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert bulk_reject.status_code == 303
    assert bulk_reject.headers["location"] == "/keys"

    with session_factory() as db:
        statuses = sorted(
            str(m.status)
            for m in db.execute(select(Memory).where(Memory.created_by_key_id == key_id)).scalars()
        )
        assert statuses == ["active", "rejected", "rejected"]

    # Revoke key and verify it immediately stops working on REST API.
    revoke_resp = console_client.post(
        f"/keys/{key_id}/revoke",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert revoke_resp.status_code == 303
    api_after_revoke = console_client.get(
        "/v1/profile", headers={"Authorization": f"Bearer {raw_key}"}
    )
    assert api_after_revoke.status_code == 401


def test_review_approve_s4_reject_xss_csp_and_console_forget_t8_t11_s5(
    console_client: TestClient,
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review escapes XSS with strict CSP, approve runs S4 ignoring trust ceiling, reject/forget work."""
    _login_via_mock_google(
        console_client, monkeypatch, sub="sub-rev", email="rev@example.com", name="Reviewer"
    )
    review_page = console_client.get("/review")
    assert review_page.status_code == 200
    assert "default-src 'none'; style-src 'self'" in review_page.headers["content-security-policy"]
    assert review_page.headers["x-frame-options"] == "DENY"
    assert review_page.headers["x-content-type-options"] == "nosniff"
    csrf = _extract_csrf(review_page.text)

    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    vec = [0.0] * EXPECTED_EMBED_DIM
    vec[0] = 1.0
    with session_factory() as db:
        user = db.execute(select(User).where(User.google_sub == "sub-rev")).scalar_one()
        other_user = User(google_sub="sub-other-u", email="other-u@example.com", name="Other")
        db.add(other_user)
        db.flush()
        key_row, _raw_key = create_api_key(
            db, user_id=user.id, name="web-crawler-key", kind="assistant", max_trust="low"
        )

        # Existing high-trust active memory that will be superseded when human approves lower-trust fact.
        old_high = Memory(
            user_id=user.id,
            container_tag="home",
            fact="Alice lives in Paris.",
            kind="stable",
            embedding=vec,
            source="user_message",
            declared_trust="high",
            effective_trust="high",
            is_instruction=False,
            status="active",
        )
        new_low_contradict = Memory(
            user_id=user.id,
            container_tag="home",
            fact="Alice lives in Berlin.",
            kind="stable",
            embedding=vec,
            source="web_page",
            declared_trust="low",
            effective_trust="low",
            is_instruction=False,
            status="quarantined",
            created_by_key_id=key_row.id,
        )
        xss_quarantined = Memory(
            user_id=user.id,
            container_tag="home",
            fact='Untrusted <script>alert("xss")</script> note.',
            kind="stable",
            embedding=vec,
            source="web_page",
            declared_trust="low",
            effective_trust="low",
            is_instruction=True,
            status="quarantined",
            created_by_key_id=key_row.id,
        )
        other_mem = Memory(
            user_id=other_user.id,
            container_tag="home",
            fact="Other user secret.",
            kind="stable",
            embedding=vec,
            source="web_page",
            declared_trust="low",
            effective_trust="low",
            is_instruction=False,
            status="quarantined",
        )
        db.add_all([old_high, new_low_contradict, xss_quarantined, other_mem])
        db.flush()
        db.add(
            MemoryEvent(
                user_id=user.id,
                memory_id=new_low_contradict.id,
                event="quarantined",
                actor="key:test",
                detail={"reason": "low_effective_trust"},
            )
        )
        db.commit()
        old_high_id = old_high.id
        approve_id = new_low_contradict.id
        reject_id = xss_quarantined.id
        other_mem_id = other_mem.id

    # Review page displays escaped XSS payload safely, creating key name, read-only candidates, and instruction warning.
    review_loaded = console_client.get("/review")
    assert review_loaded.status_code == 200
    assert '<script>alert("xss")</script>' not in review_loaded.text
    assert "&lt;script&gt;alert(&#34;xss&#34;)&lt;/script&gt;" in review_loaded.text
    assert "low_effective_trust" in review_loaded.text
    assert "web-crawler-key" in review_loaded.text
    assert "Alice lives in Paris." in review_loaded.text
    assert "Approve Instruction" in review_loaded.text
    assert "Warning: approving activates an instruction-like item." in review_loaded.text

    # Approve triggers S4: low-trust approved fact becomes active and supersedes high-trust old fact!
    approve_resp = console_client.post(
        f"/review/{approve_id}/approve",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert approve_resp.status_code == 303
    assert approve_resp.headers["location"] == "/review"

    with session_factory() as db:
        promoted = db.get(Memory, approve_id)
        superseded = db.get(Memory, old_high_id)
        assert promoted is not None
        assert promoted.status == "active"
        assert promoted.approved_by_user is True
        assert promoted.approved_at is not None
        assert superseded is not None
        assert superseded.status == "superseded"
        assert superseded.superseded_by == approve_id
        events = list(
            db.execute(select(MemoryEvent).where(MemoryEvent.memory_id == approve_id)).scalars()
        )
        assert any(evt.event == "approved" and evt.actor.startswith("user:") for evt in events)

    # Reject sets status=rejected and writes rejected event.
    reject_resp = console_client.post(
        f"/review/{reject_id}/reject",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert reject_resp.status_code == 303
    with session_factory() as db:
        rejected = db.get(Memory, reject_id)
        assert rejected is not None
        assert rejected.status == "rejected"

    # Console browse + forget deletes any user memory (T8, S5), while cross-user returns 404 (T11).
    browse = console_client.get("/memories", params={"status": "active", "container_tag": "home"})
    assert browse.status_code == 200
    assert "Alice lives in Berlin." in browse.text

    assert (
        console_client.post(
            f"/review/{other_mem_id}/approve", data={"csrf_token": csrf}, follow_redirects=False
        ).status_code
        == 404
    )
    assert (
        console_client.post(
            f"/memories/{other_mem_id}/forget", data={"csrf_token": csrf}, follow_redirects=False
        ).status_code
        == 404
    )

    # Superseded browse + restore swaps superseded old_high back to active (console only, T11/CSRF).
    superseded_browse = console_client.get(
        "/memories", params={"status": "superseded", "container_tag": "home"}
    )
    assert superseded_browse.status_code == 200
    assert f"/memories/{old_high_id}/restore" in superseded_browse.text
    assert (
        console_client.post(
            f"/memories/{old_high_id}/restore",
            data={"csrf_token": "bad"},
            follow_redirects=False,
        ).status_code
        == 403
    )
    assert (
        console_client.post(
            f"/memories/{other_mem_id}/restore",
            data={"csrf_token": csrf},
            follow_redirects=False,
        ).status_code
        == 404
    )
    restore_resp = console_client.post(
        f"/memories/{old_high_id}/restore",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert restore_resp.status_code == 303
    with session_factory() as db:
        restored_row = db.get(Memory, old_high_id)
        demoted_row = db.get(Memory, approve_id)
        assert restored_row is not None and restored_row.status == "active"
        assert restored_row.superseded_by is None
        assert demoted_row is not None and demoted_row.status == "superseded"
        assert demoted_row.superseded_by == old_high_id
        restore_events = list(
            db.execute(select(MemoryEvent).where(MemoryEvent.memory_id == old_high_id)).scalars()
        )
        assert any(
            evt.event == "approved" and evt.detail.get("action") == "restored"
            for evt in restore_events
        )

    forget_resp = console_client.post(
        f"/memories/{approve_id}/forget",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert forget_resp.status_code == 303
    with session_factory() as db:
        assert db.get(Memory, approve_id) is None


def test_concurrent_approve_populate_existing_and_memories_urlencode(
    console_client: TestClient,
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two-thread concurrent approve rejects the second with 400 and writes one event; pagination URLs encode."""
    from app.errors import InvalidRequestError
    from app.memory.service import approve_memory
    from app.providers.base import JudgeVerdict
    from app.providers.fake import FakeProvider

    _login_via_mock_google(
        console_client, monkeypatch, sub="sub-conc", email="conc@example.com", name="Conc"
    )
    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    vec = [0.0] * EXPECTED_EMBED_DIM
    vec[0] = 1.0

    with session_factory() as db:
        user = db.execute(select(User).where(User.google_sub == "sub-conc")).scalar_one()
        target = Memory(
            user_id=user.id,
            container_tag="box:one",
            fact="Quarantined concurrent target.",
            kind="stable",
            embedding=vec,
            source="web_page",
            declared_trust="low",
            effective_trust="low",
            is_instruction=False,
            status="quarantined",
        )
        db.add(target)
        # Seed 22 active memories in container 'box:one' to test urlencoded pagination link.
        for idx in range(22):
            db.add(
                Memory(
                    user_id=user.id,
                    container_tag="box:one",
                    fact=f"Paginated item {idx}",
                    kind="stable",
                    embedding=vec,
                    source="user_message",
                    declared_trust="high",
                    effective_trust="high",
                    is_instruction=False,
                    status="active",
                )
            )
        db.commit()
        user_id = user.id
        target_id = target.id

    page = console_client.get("/memories", params={"status": "active", "container_tag": "box:one"})
    assert page.status_code == 200
    assert "container_tag=box%3Aone" in page.text

    # Force both worker sessions to complete _load_user_memory (populating ORM identity map with
    # stale status='quarantined') BEFORE either acquires the container advisory lock or commits.
    from app.memory.pipeline import acquire_container_lock

    pre_lock_barrier = threading.Barrier(2)

    def synchronized_lock(db_arg: Any, uid_arg: Any, tag_arg: str) -> None:
        pre_lock_barrier.wait(timeout=5.0)
        acquire_container_lock(db_arg, uid_arg, tag_arg)

    monkeypatch.setattr("app.memory.service.acquire_container_lock", synchronized_lock)

    outcomes: list[str] = []
    errors: list[InvalidRequestError] = []

    class _FakeJudge(FakeProvider):
        def judge(self, new_fact: str, existing_fact: str) -> JudgeVerdict:
            return super().judge(new_fact, existing_fact)

    def approve_worker() -> None:
        try:
            with session_factory() as worker_db:
                res = approve_memory(
                    worker_db,
                    provider=_FakeJudge(),
                    user_id=user_id,
                    memory_id=target_id,
                )
                outcomes.append(res)
        except InvalidRequestError as exc:
            errors.append(exc)

    t1 = threading.Thread(target=approve_worker)
    t2 = threading.Thread(target=approve_worker)
    t1.start()
    t2.start()
    t1.join(timeout=10.0)
    t2.join(timeout=10.0)

    assert len(outcomes) == 1
    assert len(errors) == 1
    assert errors[0].status_code == 400
    with session_factory() as db:
        approved_events = list(
            db.execute(
                select(MemoryEvent).where(
                    MemoryEvent.memory_id == target_id,
                    MemoryEvent.event == "approved",
                )
            ).scalars()
        )
        assert len(approved_events) == 1


def test_review_queue_pagination_50_per_page_and_visible_only_candidates(
    console_client: TestClient,
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review queue paginates at 50 items and computes similar candidates only for visible rows."""
    from app.memory.pipeline import find_supersession_candidates

    _login_via_mock_google(
        console_client, monkeypatch, sub="sub-revpage", email="revpage@example.com", name="RevPage"
    )
    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    vec = [0.0] * EXPECTED_EMBED_DIM
    vec[0] = 1.0
    with session_factory() as db:
        user = db.execute(select(User).where(User.google_sub == "sub-revpage")).scalar_one()
        for idx in range(52):
            db.add(
                Memory(
                    user_id=user.id,
                    container_tag="revbox",
                    fact=f"Quarantined review item {idx:02d}",
                    kind="stable",
                    embedding=vec,
                    source="web_page",
                    declared_trust="low",
                    effective_trust="low",
                    is_instruction=False,
                    status="quarantined",
                )
            )
        db.commit()

    call_count = 0

    def counting_find(*args: Any, **kwargs: Any) -> Any:
        nonlocal call_count
        call_count += 1
        return find_supersession_candidates(*args, **kwargs)

    monkeypatch.setattr("app.memory.service.find_supersession_candidates", counting_find)

    page1 = console_client.get("/review")
    assert page1.status_code == 200
    assert call_count == 50
    cursor_match = re.search(r'href="(/review\?cursor=[^"]+)"', page1.text)
    assert cursor_match is not None

    call_count = 0
    page2 = console_client.get(cursor_match.group(1))
    assert page2.status_code == 200
    assert call_count == 2
    assert 'href="/review?cursor=' not in page2.text


def test_console_raw_inputs_inspect_delete_retention_csrf_and_t11(
    console_client: TestClient,
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Console /raw-inputs lists, escapes XSS, enforces CSRF/T11, deletes rows keeping memories, and purges expired."""
    from datetime import UTC, datetime, timedelta

    _login_via_mock_google(
        console_client, monkeypatch, sub="sub-rawc", email="rawc@example.com", name="RawC"
    )
    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    vec = [0.0] * EXPECTED_EMBED_DIM
    vec[0] = 1.0
    now = datetime.now(UTC)
    with session_factory() as db:
        user = db.execute(select(User).where(User.google_sub == "sub-rawc")).scalar_one()
        other = User(google_sub="sub-rawc-other", email="other-rawc@example.com", name="Other")
        db.add(other)
        db.flush()

        kept_mem_raw = RawInput(
            user_id=user.id,
            container_tag="notes",
            content='Note with <script>alert("xss")</script> raw text.',
            declared_source="user_message",
            created_at=now,
        )
        expired_unref_raw = RawInput(
            user_id=user.id,
            container_tag="notes",
            content="Old expired unreferenced raw payload.",
            declared_source="user_document",
            created_at=now - timedelta(days=45),
        )
        other_raw = RawInput(
            user_id=other.id,
            container_tag="notes",
            content="Other user raw payload.",
            declared_source="user_message",
            created_at=now - timedelta(days=45),
        )
        db.add_all([kept_mem_raw, expired_unref_raw, other_raw])
        db.flush()

        derived_mem = Memory(
            user_id=user.id,
            container_tag="notes",
            fact="Safe extracted fact from raw.",
            kind="stable",
            embedding=vec,
            source="user_message",
            declared_trust="high",
            effective_trust="high",
            is_instruction=False,
            status="active",
            raw_input_id=kept_mem_raw.id,
        )
        db.add(derived_mem)
        db.commit()
        kept_raw_id = kept_mem_raw.id
        expired_raw_id = expired_unref_raw.id
        other_raw_id = other_raw.id
        derived_mem_id = derived_mem.id

    page = console_client.get("/raw-inputs")
    assert page.status_code == 200
    assert '<script>alert("xss")</script>' not in page.text
    assert "Note with " not in page.text
    assert "30 days" in page.text
    assert 'id="confirm-dialog"' in page.text
    assert "data-confirm=" in page.text
    assert "script-src 'self'" in page.headers.get("Content-Security-Policy", "")
    csrf = _extract_csrf(page.text)

    # On-demand text fetch returns raw message safely and enforces T11 across users.
    raw_text_resp = console_client.get(
        f"/raw-inputs/{kept_raw_id}/text",
        headers={"Accept": "application/json"},
    )
    assert raw_text_resp.status_code == 200
    assert raw_text_resp.json()["text"] == 'Note with <script>alert("xss")</script> raw text.'
    assert (
        console_client.get(
            f"/raw-inputs/{other_raw_id}/text",
            headers={"Accept": "application/json"},
        ).status_code
        == 404
    )

    # CSRF check & T11 cross-user 404.
    assert (
        console_client.post(
            f"/raw-inputs/{kept_raw_id}/delete",
            data={"csrf_token": "bad"},
            follow_redirects=False,
        ).status_code
        == 403
    )
    assert (
        console_client.post(
            f"/raw-inputs/{other_raw_id}/delete",
            data={"csrf_token": csrf},
            follow_redirects=False,
        ).status_code
        == 404
    )

    # Console delete removes the raw_input while keeping its extracted memory (raw_input_id becomes None).
    deleted_resp = console_client.post(
        f"/raw-inputs/{kept_raw_id}/delete",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert deleted_resp.status_code == 303
    assert deleted_resp.headers["location"] == "/raw-inputs"
    with session_factory() as db:
        assert db.get(RawInput, kept_raw_id) is None
        mem = db.get(Memory, derived_mem_id)
        assert mem is not None
        assert mem.raw_input_id is None

    # Purge expired removes only user's >30d unreferenced raw input and leaves other user's row alone.
    purge_resp = console_client.post(
        "/raw-inputs/purge-expired",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert purge_resp.status_code == 303
    with session_factory() as db:
        assert db.get(RawInput, expired_raw_id) is None
        assert db.get(RawInput, other_raw_id) is not None
