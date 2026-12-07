"""Google OpenID Connect client registration and user upsert helpers using Authlib."""

from typing import cast

from authlib.integrations.starlette_client import (  # type: ignore[import-untyped]
    OAuth,
    StarletteOAuth2App,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models import User

GOOGLE_METADATA_URL = "https://accounts.google.com/.well-known/openid-configuration"
GOOGLE_SCOPES = "openid email profile"


def is_google_oauth_configured(settings: Settings | None = None) -> bool:
    """Return True when both GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET are configured."""
    cfg = settings if settings is not None else get_settings()
    return bool(
        cfg.GOOGLE_CLIENT_ID
        and cfg.GOOGLE_CLIENT_ID.strip()
        and cfg.GOOGLE_CLIENT_SECRET
        and cfg.GOOGLE_CLIENT_SECRET.strip()
    )


def create_google_oauth_client(
    settings: Settings | None = None,
    *,
    transport: object | None = None,
) -> StarletteOAuth2App | None:
    """Build and register the Authlib Google OIDC client, or return None if unconfigured."""
    cfg = settings if settings is not None else get_settings()
    if not is_google_oauth_configured(cfg):
        return None
    client_kwargs: dict[str, object] = {"scope": GOOGLE_SCOPES}
    if transport is not None:
        client_kwargs["transport"] = transport
    oauth = OAuth()
    client = oauth.register(
        name="google",
        client_id=cfg.GOOGLE_CLIENT_ID,
        client_secret=cfg.GOOGLE_CLIENT_SECRET,
        server_metadata_url=GOOGLE_METADATA_URL,
        client_kwargs=client_kwargs,
    )
    return cast(StarletteOAuth2App, client)


def get_google_redirect_uri(settings: Settings | None = None) -> str:
    """Return the exact configured OAuth callback URI from BASE_URL."""
    cfg = settings if settings is not None else get_settings()
    return f"{cfg.BASE_URL.rstrip('/')}/auth/google/callback"


def upsert_google_user(
    db: Session,
    *,
    google_sub: str,
    email: str,
    name: str | None,
) -> User:
    """Find user by google_sub (creating if missing), update email/name, and commit."""
    user = db.execute(select(User).where(User.google_sub == google_sub)).scalar_one_or_none()
    if user is None:
        user = User(
            google_sub=google_sub,
            email=email,
            name=name,
        )
        db.add(user)
    else:
        user.email = email
        user.name = name
    db.commit()
    db.refresh(user)
    return user
