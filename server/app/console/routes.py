"""Server-rendered Jinja2 console routes behind Google OAuth session and CSRF."""

import logging
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import anyio
import jinja2
from authlib.integrations.starlette_client import OAuthError  # type: ignore[import-untyped]
from fastapi import APIRouter, Depends, Form, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from joserfc.errors import JoseError
from sqlalchemy.orm import Session

from app.auth.google import (
    create_google_oauth_client,
    get_google_redirect_uri,
    is_google_oauth_configured,
    upsert_google_user,
)
from app.auth.session import (
    clear_session,
    get_or_create_csrf_token,
    get_session_user_id,
    get_session_version,
    rotate_login_session,
    verify_csrf_token,
)
from app.config import get_settings
from app.console import queries
from app.db import get_db, get_session_factory
from app.deps import get_llm_provider
from app.errors import InvalidRequestError
from app.memory import service
from app.models import MEMORY_STATUSES, User
from app.providers.base import LLMProvider

logger = logging.getLogger(__name__)

CONSOLE_DIR = Path(__file__).resolve().parent
CONSOLE_STATIC_DIR = CONSOLE_DIR / "static"
CONSOLE_TEMPLATES_DIR = CONSOLE_DIR / "templates"

_JINJA_ENV = jinja2.Environment(
    loader=jinja2.FileSystemLoader(str(CONSOLE_TEMPLATES_DIR)),
    autoescape=jinja2.select_autoescape(
        enabled_extensions=("html", "xml"), default_for_string=True
    ),
)
templates = Jinja2Templates(env=_JINJA_ENV)

_CONSOLE_SECURITY_HEADERS: dict[str, str] = {
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'self'; script-src 'self'; font-src 'self'; "
        "connect-src 'self'; media-src 'self'; form-action 'self'; "
        "frame-ancestors 'none'; base-uri 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}

_LANDING_SECURITY_HEADERS: dict[str, str] = {
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; "
        "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}

router = APIRouter(tags=["console"])


def _wants_json(request: Request) -> bool:
    """Return True when the caller explicitly requests JSON (inline console fetch)."""
    return "application/json" in request.headers.get("accept", "").lower()


def _render_console(
    request: Request,
    template_name: str,
    *,
    title: str,
    current_user: User | None,
    db: Session | None = None,
    status_code: int = 200,
    context: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> Response:
    """Render an autoescaped Jinja2 console page with strict CSP and cache headers."""
    greeting_name, avatar_initial = queries.extract_user_greeting(current_user)
    pending_count = (
        queries.get_sidebar_pending_count(db, user_id=current_user.id)
        if db is not None and current_user is not None
        else 0
    )
    ctx: dict[str, Any] = {
        "title": title,
        "current_user": current_user,
        "active_path": request.url.path,
        "product_name": get_settings().PRODUCT_NAME,
        "csrf_token": get_or_create_csrf_token(request) if current_user is not None else "",
        "user_greeting_name": greeting_name,
        "user_avatar_initial": avatar_initial,
        "pending_review_count": pending_count,
        "search_query": request.query_params.get("q", ""),
    }
    if context:
        ctx.update(context)
    return templates.TemplateResponse(
        request=request,
        name=template_name,
        context=ctx,
        status_code=status_code,
        headers=headers or _CONSOLE_SECURITY_HEADERS,
    )


def _load_session_user(db: Session, request: Request) -> User | None:
    """Return the signed-in User row or clear invalid, stale, or revoked sessions."""
    user_id = get_session_user_id(request)
    if user_id is None:
        return None
    user = db.get(User, user_id)
    session_version = get_session_version(request)
    if user is None or session_version is None or session_version != user.session_version:
        clear_session(request)
        return None
    return user


def _upsert_google_user_sync(
    google_sub: str, email: str, name: str | None
) -> tuple[uuid.UUID, int]:
    """Run synchronous Google user upsert and return (user.id, user.session_version)."""
    db = get_session_factory()()
    try:
        user = upsert_google_user(db, google_sub=google_sub, email=email, name=name)
        return user.id, user.session_version
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@router.head("/", response_model=None)
def landing_head() -> Response:
    """Respond 200 OK with empty body for HEAD / health probes."""
    return Response(status_code=200, headers=_LANDING_SECURITY_HEADERS)


@router.get("/", response_model=None)
def landing_page(
    request: Request,
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Render the Cairn landing page with session-aware navigation targets."""
    user = _load_session_user(db, request)
    settings = get_settings()
    return _render_console(
        request,
        "landing.html",
        title=settings.PRODUCT_NAME,
        current_user=user,
        context={"product_name": settings.PRODUCT_NAME},
        headers=_LANDING_SECURITY_HEADERS,
    )


@router.get("/login", response_model=None)
def login_page(
    request: Request,
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Render Google login page or login-not-configured notice."""
    user = _load_session_user(db, request)
    if user is not None:
        return RedirectResponse(url="/overview", status_code=303)
    return _render_console(
        request,
        "login.html",
        title="Sign In",
        current_user=None,
        context={
            "configured": is_google_oauth_configured(),
            "error_message": None,
        },
    )


@router.get("/auth/google/login", response_model=None)
async def google_oauth_login(request: Request) -> Response:
    """Redirect browser to Google's OpenID Connect authorization endpoint."""
    client = create_google_oauth_client()
    if client is None:
        return RedirectResponse(url="/login", status_code=303)
    redirect_uri = get_google_redirect_uri()
    return await client.authorize_redirect(request, redirect_uri)  # type: ignore[no-any-return]


@router.get("/auth/google/callback", response_model=None)
async def google_oauth_callback(request: Request) -> Response:
    """Verify state/nonce via Authlib, upsert user, rotate session, and redirect to /keys."""
    client = create_google_oauth_client()
    if client is None:
        return _render_console(
            request,
            "login.html",
            title="Sign In",
            current_user=None,
            status_code=400,
            context={
                "configured": False,
                "error_message": "Google login is not configured.",
            },
        )
    try:
        token: dict[str, Any] = await client.authorize_access_token(request)
    except (OAuthError, JoseError) as exc:
        logger.warning("Google OAuth callback rejected (%s)", type(exc).__name__)
        return _render_console(
            request,
            "login.html",
            title="Sign In Failed",
            current_user=None,
            status_code=401,
            context={
                "configured": True,
                "error_message": "Google authentication failed. Please try again.",
            },
        )

    userinfo = token.get("userinfo")
    if not isinstance(userinfo, dict):
        return _render_console(
            request,
            "login.html",
            title="Sign In Failed",
            current_user=None,
            status_code=401,
            context={
                "configured": True,
                "error_message": "Missing verified Google identity claims.",
            },
        )

    sub = userinfo.get("sub")
    email = userinfo.get("email")
    name = userinfo.get("name")
    email_verified = userinfo.get("email_verified")
    if (
        not isinstance(sub, str)
        or not sub
        or not isinstance(email, str)
        or not email
        or email_verified is False
    ):
        return _render_console(
            request,
            "login.html",
            title="Sign In Failed",
            current_user=None,
            status_code=401,
            context={
                "configured": True,
                "error_message": "Google account identity could not be verified.",
            },
        )

    display_name = name if isinstance(name, str) and name.strip() else None
    user_id, session_version = await anyio.to_thread.run_sync(
        _upsert_google_user_sync, sub, email, display_name
    )
    rotate_login_session(request, user_id, session_version=session_version)
    return RedirectResponse(url="/overview", status_code=303)


@router.post("/logout", response_model=None)
def logout_route(
    request: Request,
    csrf_token: str = Form(default=""),
) -> Response:
    """Verify CSRF, clear the session cookie, and redirect to /login."""
    verify_csrf_token(request, csrf_token)
    clear_session(request)
    return RedirectResponse(url="/login", status_code=303)


@router.post("/sessions/revoke-all", response_model=None)
def revoke_all_sessions_route(
    request: Request,
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Bump User.session_version to revoke all active sessions and log out (Section 10.8)."""
    verify_csrf_token(request, csrf_token)
    user = _load_session_user(db, request)
    if user is None:
        return RedirectResponse(url="/login", status_code=303)
    service.revoke_all_user_sessions(db, user_id=user.id)
    clear_session(request)
    return RedirectResponse(url="/login", status_code=303)


@router.get("/overview", response_model=None)
def overview_page(
    request: Request,
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Render the console home Overview dashboard scoped to the signed-in user."""
    user = _load_session_user(db, request)
    if user is None:
        return RedirectResponse(url="/login", status_code=303)
    overview = queries.get_overview_data(db, user_id=user.id)
    return _render_console(
        request,
        "overview.html",
        title="Overview",
        current_user=user,
        db=db,
        context={
            "overview": overview,
        },
    )


@router.get("/themes", response_model=None)
def themes_page(
    request: Request,
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Render the Theme mode and accent selector page (per-device localStorage)."""
    user = _load_session_user(db, request)
    if user is None:
        return RedirectResponse(url="/login", status_code=303)
    return _render_console(
        request,
        "themes.html",
        title="Theme",
        current_user=user,
        db=db,
    )


@router.get("/about", response_model=None)
def about_page(
    request: Request,
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Render 'What Cairn knows about you' grouped by attribute with activity summary."""
    user = _load_session_user(db, request)
    if user is None:
        return RedirectResponse(url="/login", status_code=303)
    data = service.get_console_about_summary(db, user_id=user.id)
    return _render_console(
        request,
        "about.html",
        title="What Cairn Knows",
        current_user=user,
        db=db,
        context={
            "grouped_memories": data.grouped_memories,
            "history_by_memory_id": data.history_by_memory_id,
            "summary": data.summary,
        },
    )


@router.get("/keys", response_model=None)
def keys_page(
    request: Request,
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """List the signed-in user's API keys and quarantined counts."""
    user = _load_session_user(db, request)
    if user is None:
        return RedirectResponse(url="/login", status_code=303)
    keys = queries.list_enriched_keys(db, user_id=user.id)
    return _render_console(
        request,
        "keys.html",
        title="API Keys",
        current_user=user,
        db=db,
        context={
            "keys": keys,
            "new_raw_key": None,
            "error_message": None,
        },
    )


@router.post("/keys", response_model=None)
def create_key_route(
    request: Request,
    name: str = Form(default=""),
    kind: str = Form(default="assistant"),
    max_trust: str = Form(default=""),
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Create a user API key after CSRF verification and display the raw key once."""
    verify_csrf_token(request, csrf_token)
    user = _load_session_user(db, request)
    if user is None:
        return RedirectResponse(url="/login", status_code=303)

    resolved_max_trust = (
        max_trust.strip()
        if max_trust.strip()
        else ("medium" if kind in ("app", "self_chat") else "low")
    )
    error_message: str | None = None
    raw_key: str | None = None
    status_code = 200
    try:
        _row, raw_key = service.create_console_key(
            db,
            user_id=user.id,
            name=name,
            kind=kind,
            max_trust=resolved_max_trust,
        )
    except InvalidRequestError as exc:
        error_message = exc.message
        status_code = 400

    keys = queries.list_enriched_keys(db, user_id=user.id)
    return _render_console(
        request,
        "keys.html",
        title="API Keys",
        current_user=user,
        db=db,
        status_code=status_code,
        context={
            "keys": keys,
            "new_raw_key": raw_key,
            "error_message": error_message,
        },
    )


@router.post("/keys/{key_id}/revoke", response_model=None)
def revoke_key_route(
    key_id: uuid.UUID,
    request: Request,
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Revoke one user-owned API key after CSRF verification."""
    verify_csrf_token(request, csrf_token)
    user = _load_session_user(db, request)
    if user is None:
        if _wants_json(request):
            return JSONResponse({"error": "Authentication required."}, status_code=401)
        return RedirectResponse(url="/login", status_code=303)
    service.revoke_console_key(db, user_id=user.id, key_id=key_id)
    if _wants_json(request):
        return JSONResponse({"status": "ok", "key_id": str(key_id), "is_active": False})
    return RedirectResponse(url="/keys", status_code=303)


@router.post("/keys/{key_id}/reject-quarantined", response_model=None)
def reject_quarantined_by_key_route(
    key_id: uuid.UUID,
    request: Request,
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Reject all quarantined memories created by one user-owned API key."""
    verify_csrf_token(request, csrf_token)
    user = _load_session_user(db, request)
    if user is None:
        return RedirectResponse(url="/login", status_code=303)
    service.reject_all_quarantined_for_key(db, user_id=user.id, key_id=key_id)
    return RedirectResponse(url="/keys", status_code=303)


@router.get("/review", response_model=None)
def review_queue_page(
    request: Request,
    tab: str = Query(default="all"),
    cursor: str | None = Query(default=None),
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Render paginated quarantined memories grouped by source and filtered by tab."""
    user = _load_session_user(db, request)
    if user is None:
        return RedirectResponse(url="/login", status_code=303)
    review_data = queries.list_console_review_filtered(
        db,
        user_id=user.id,
        tab=tab,
        cursor=cursor,
    )
    return _render_console(
        request,
        "review.html",
        title="Waiting for review",
        current_user=user,
        db=db,
        context={
            "review": review_data,
            "tabs": queries.REVIEW_TABS,
            "pending_review_count": review_data.total_pending,
        },
    )


@router.post("/review/approve-batch", response_model=None)
def approve_review_batch_route(
    request: Request,
    client_source: str = Form(default="other"),
    conversation_id: str = Form(default=""),
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),  # noqa: B008
    provider: LLMProvider = Depends(get_llm_provider),  # noqa: B008
) -> Response:
    """Approve all quarantined memories for a source/conversation batch behind session + CSRF."""
    verify_csrf_token(request, csrf_token)
    user = _load_session_user(db, request)
    if user is None:
        return RedirectResponse(url="/login", status_code=303)
    service.approve_review_batch(
        db,
        provider=provider,
        user_id=user.id,
        client_source=client_source,
        conversation_id=conversation_id or None,
    )
    return RedirectResponse(url="/review", status_code=303)


@router.post("/review/{memory_id}/approve", response_model=None)
def approve_memory_route(
    memory_id: uuid.UUID,
    request: Request,
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),  # noqa: B008
    provider: LLMProvider = Depends(get_llm_provider),  # noqa: B008
) -> Response:
    """Approve a quarantined memory behind session + CSRF auth (Rules T7, S4)."""
    verify_csrf_token(request, csrf_token)
    user = _load_session_user(db, request)
    if user is None:
        if _wants_json(request):
            return JSONResponse({"error": "Authentication required."}, status_code=401)
        return RedirectResponse(url="/login", status_code=303)
    service.approve_memory(db, provider=provider, user_id=user.id, memory_id=memory_id)
    if _wants_json(request):
        return JSONResponse(
            {
                "status": "ok",
                "memory_id": str(memory_id),
                "pending_count": queries.get_sidebar_pending_count(db, user_id=user.id),
            }
        )
    return RedirectResponse(url="/review", status_code=303)


@router.post("/review/{memory_id}/reject", response_model=None)
def reject_memory_route(
    memory_id: uuid.UUID,
    request: Request,
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Reject a quarantined memory behind session + CSRF auth (Rule T7)."""
    verify_csrf_token(request, csrf_token)
    user = _load_session_user(db, request)
    if user is None:
        if _wants_json(request):
            return JSONResponse({"error": "Authentication required."}, status_code=401)
        return RedirectResponse(url="/login", status_code=303)
    service.reject_memory(db, user_id=user.id, memory_id=memory_id)
    if _wants_json(request):
        return JSONResponse(
            {
                "status": "ok",
                "memory_id": str(memory_id),
                "pending_count": queries.get_sidebar_pending_count(db, user_id=user.id),
            }
        )
    return RedirectResponse(url="/review", status_code=303)


@router.get("/timeline", response_model=None)
def timeline_page(
    request: Request,
    from_date: str = Query(default="", alias="from"),
    to_date: str = Query(default="", alias="to"),
    preset: str = Query(default=""),
    week: str = Query(default=""),
    month: str = Query(default=""),
    year: str = Query(default=""),
    kind: list[str] = Query(default=[]),  # noqa: B008
    status: str = Query(default=""),
    source: str = Query(default=""),
    q: str = Query(default=""),
    conversation_id: str = Query(default=""),
    container_tag: str = Query(default=""),
    selected: str = Query(default=""),
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Render the chronological Timeline screen with date tree, filters, and detail drawer."""
    user = _load_session_user(db, request)
    if user is None:
        return RedirectResponse(url="/login", status_code=303)
    timeline = queries.get_timeline_data(
        db,
        user_id=user.id,
        from_str=from_date,
        to_str=to_date,
        preset=preset,
        week=week,
        month=month,
        year=year,
        kinds=kind,
        status=status,
        source=source,
        q=q,
        conversation_id=conversation_id,
        container_tag=container_tag,
        selected=selected,
    )
    return _render_console(
        request,
        "timeline.html",
        title="Timeline",
        current_user=user,
        db=db,
        context={
            "timeline": timeline,
            "timeline_kinds": queries.TIMELINE_KINDS,
            "timeline_statuses": queries.TIMELINE_STATUSES,
            "timeline_sources": queries.TIMELINE_SOURCES,
            "timeline_presets": queries.TIMELINE_PRESETS,
        },
    )


@router.get("/memories", response_model=None)
def browse_memories_page(
    request: Request,
    status: str = Query(default="active"),
    container_tag: str = Query(default=""),
    cursor: str | None = Query(default=None),
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Browse user memories filtered by status and optional container_tag."""
    user = _load_session_user(db, request)
    if user is None:
        return RedirectResponse(url="/login", status_code=303)
    cleaned_container = container_tag.strip()
    result = service.list_memories(
        db,
        user_id=user.id,
        container_tag=cleaned_container if cleaned_container else None,
        status=status,
        cursor=cursor,
    )
    history = service.get_supersession_history_for_memories(
        db,
        user_id=user.id,
        memory_ids=[mem.id for mem in result.memories],
    )
    next_page_url: str | None = None
    if result.next_cursor is not None:
        query_params: dict[str, str] = {
            "status": status,
            "cursor": result.next_cursor,
        }
        if cleaned_container:
            query_params["container_tag"] = cleaned_container
        next_page_url = f"/memories?{urlencode(query_params)}"
    return _render_console(
        request,
        "memories.html",
        title="Memories",
        current_user=user,
        db=db,
        context={
            "memories": result.memories,
            "history_by_memory_id": history,
            "next_cursor": result.next_cursor,
            "next_page_url": next_page_url,
            "selected_status": status,
            "selected_container": cleaned_container,
            "statuses": MEMORY_STATUSES,
        },
    )


@router.post("/memories/{memory_id}/edit", response_model=None)
def edit_memory_console_route(
    memory_id: uuid.UUID,
    request: Request,
    fact: str = Form(default=""),
    next_path: str = Form(default="/about"),
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),  # noqa: B008
    provider: LLMProvider = Depends(get_llm_provider),  # noqa: B008
) -> Response:
    """Edit a user-owned memory in the console behind session + CSRF auth."""
    verify_csrf_token(request, csrf_token)
    user = _load_session_user(db, request)
    if user is None:
        return RedirectResponse(url="/login", status_code=303)
    service.edit_console_memory(
        db,
        provider=provider,
        user_id=user.id,
        memory_id=memory_id,
        fact_text=fact,
    )
    target = next_path if next_path in ("/about", "/memories") else "/about"
    return RedirectResponse(url=target, status_code=303)


@router.post("/memories/{memory_id}/restore", response_model=None)
def restore_memory_console_route(
    memory_id: uuid.UUID,
    request: Request,
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Restore a user-owned superseded memory behind session + CSRF auth (console only)."""
    verify_csrf_token(request, csrf_token)
    user = _load_session_user(db, request)
    if user is None:
        return RedirectResponse(url="/login", status_code=303)
    service.restore_superseded_memory(db, user_id=user.id, memory_id=memory_id)
    return RedirectResponse(url="/memories?status=active", status_code=303)


@router.post("/memories/{memory_id}/forget", response_model=None)
def forget_memory_console_route(
    memory_id: uuid.UUID,
    request: Request,
    next_path: str = Form(default="/memories"),
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Hard-delete a user-owned memory from the console (Rules T8, T11, S5)."""
    verify_csrf_token(request, csrf_token)
    user = _load_session_user(db, request)
    if user is None:
        if _wants_json(request):
            return JSONResponse({"error": "Authentication required."}, status_code=401)
        return RedirectResponse(url="/login", status_code=303)
    service.forget_as_console(db, user_id=user.id, memory_id=memory_id)
    if _wants_json(request):
        return JSONResponse({"status": "ok", "memory_id": str(memory_id)})
    target = next_path if next_path in ("/about", "/memories", "/timeline") else "/memories"
    return RedirectResponse(url=target, status_code=303)


@router.get("/raw-inputs", response_model=None)
def raw_inputs_page(
    request: Request,
    q: str = Query(default=""),
    status: str = Query(default=""),
    cursor: str | None = Query(default=None),
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """List raw_inputs metadata without message bodies (Rule 6)."""
    user = _load_session_user(db, request)
    if user is None:
        return RedirectResponse(url="/login", status_code=303)
    page = queries.list_console_raw_inputs_filtered(
        db,
        user_id=user.id,
        q=q,
        status=status,
        limit=service.REVIEW_QUEUE_PAGE_SIZE,
        cursor=cursor,
    )
    next_page_url: str | None = None
    if page.next_cursor is not None:
        next_params: dict[str, str] = {"cursor": page.next_cursor}
        if page.q:
            next_params["q"] = page.q
        if page.selected_status:
            next_params["status"] = page.selected_status
        next_page_url = f"/raw-inputs?{urlencode(next_params)}"
    return _render_console(
        request,
        "raw_inputs.html",
        title="Raw Inputs",
        current_user=user,
        db=db,
        context={
            "page": page,
            "items": page.items,
            "retention_days": page.retention_days,
            "next_page_url": next_page_url,
        },
    )


@router.get("/raw-inputs/{raw_input_id}/text", response_model=None)
def get_raw_input_text_route(
    raw_input_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Fetch stored raw message text on demand behind session + user_id scope (Rule 6, T11)."""
    user = _load_session_user(db, request)
    if user is None:
        if _wants_json(request):
            return JSONResponse({"error": "Authentication required."}, status_code=401)
        return RedirectResponse(url="/login", status_code=303)
    content = queries.get_raw_input_text(db, user_id=user.id, raw_input_id=raw_input_id)
    return JSONResponse(
        {"id": str(raw_input_id), "text": content},
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/raw-inputs/purge-expired", response_model=None)
def purge_expired_raw_inputs_route(
    request: Request,
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Delete unreferenced expired raw_inputs for the signed-in console user."""
    verify_csrf_token(request, csrf_token)
    user = _load_session_user(db, request)
    if user is None:
        return RedirectResponse(url="/login", status_code=303)
    service.purge_expired_raw_inputs(db, user_id=user.id)
    return RedirectResponse(url="/raw-inputs", status_code=303)


@router.post("/raw-inputs/{raw_input_id}/requeue", response_model=None)
def requeue_raw_input_console_route(
    raw_input_id: uuid.UUID,
    request: Request,
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Requeue one user-owned raw_inputs row from the console (CSRF + Rule T7 + Rule T11)."""
    verify_csrf_token(request, csrf_token)
    user = _load_session_user(db, request)
    if user is None:
        return RedirectResponse(url="/login", status_code=303)
    service.requeue_console_raw_input(db, user_id=user.id, raw_input_id=raw_input_id)
    return RedirectResponse(url="/raw-inputs", status_code=303)


@router.post("/raw-inputs/{raw_input_id}/delete", response_model=None)
def delete_raw_input_console_route(
    raw_input_id: uuid.UUID,
    request: Request,
    csrf_token: str = Form(default=""),
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Delete one user-owned raw_inputs row from the console (CSRF + Rule T11)."""
    verify_csrf_token(request, csrf_token)
    user = _load_session_user(db, request)
    if user is None:
        return RedirectResponse(url="/login", status_code=303)
    service.delete_console_raw_input(db, user_id=user.id, raw_input_id=raw_input_id)
    return RedirectResponse(url="/raw-inputs", status_code=303)
