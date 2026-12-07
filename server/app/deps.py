"""FastAPI dependency providers for database sessions, auth principals, and LLM providers."""

from fastapi import Depends, Header, Request
from sqlalchemy.orm import Session

from app.auth.keys import Principal, authenticate_api_key
from app.auth.rate_limit import check_key_rate_limit
from app.db import get_db
from app.providers.base import LLMProvider
from app.providers.factory import get_cached_provider

__all__ = ["get_db", "get_llm_provider", "get_principal"]


def get_principal(
    request: Request,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),  # noqa: B008
) -> Principal:
    """Authenticate Bearer key, close auth transaction before slow work, and enforce rate limit."""
    principal = authenticate_api_key(db, authorization)
    # Release any read-only auth transaction/connection before rate-limit/LLM calls run.
    if db.in_transaction():
        db.rollback()
    request.state.cairn_key_id = str(principal.key_id)
    check_key_rate_limit(principal.key_id, db=db)
    if db.in_transaction():
        db.rollback()
    return principal


def get_llm_provider() -> LLMProvider:
    """Return the cached application LLMProvider instance."""
    return get_cached_provider()
