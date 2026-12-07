"""Dev-only CLI helper to find/create a user and mint a single API key."""

import argparse
import sys
import uuid
from collections.abc import Sequence
from typing import cast

from sqlalchemy import select

from app.auth.keys import create_api_key
from app.db import get_session_factory
from app.memory.policy import TRUST_ORDER, KeyKind, TrustLevel
from app.models import KEY_KINDS, User


def _build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for dev-only API key creation."""
    parser = argparse.ArgumentParser(
        description="DEV-ONLY: Find or create a user by email and generate one Cairn API key."
    )
    parser.add_argument("--email", required=True, help="User email address.")
    parser.add_argument(
        "--name", default=None, help="Optional display name for a newly created user."
    )
    parser.add_argument("--key-name", default="dev-key", help="Label for the created API key.")
    parser.add_argument(
        "--kind",
        choices=KEY_KINDS,
        default="assistant",
        help="API key kind (assistant or app).",
    )
    parser.add_argument(
        "--max-trust",
        choices=tuple(TRUST_ORDER.keys()),
        default=None,
        help=(
            "Trust ceiling for the API key (default: low for assistant keys, medium for app keys; "
            "medium on assistant keys is trusted mode where external text can activate without review)."
        ),
    )
    return parser


def seed_dev_api_key(
    *,
    email: str,
    name: str | None = None,
    key_name: str = "dev-key",
    kind: KeyKind = "assistant",
    max_trust: TrustLevel | None = None,
) -> tuple[uuid.UUID, str, str]:
    """Find or create a dev user by email, mint one API key, commit, and return (user_id, prefix, raw_key)."""
    resolved_max_trust: TrustLevel = (
        max_trust
        if max_trust is not None
        else ("medium" if kind in ("app", "self_chat") else "low")
    )
    db = get_session_factory()()
    try:
        user = (
            db.execute(select(User).where(User.email == email).order_by(User.created_at.asc()))
            .scalars()
            .first()
        )
        if user is None:
            user = User(
                google_sub=f"dev-{uuid.uuid4().hex}",
                email=email,
                name=name,
            )
            db.add(user)
            db.flush()

        row, raw_key = create_api_key(
            db,
            user_id=user.id,
            name=key_name,
            kind=kind,
            max_trust=resolved_max_trust,
        )
        db.commit()
        return user.id, row.key_prefix, raw_key
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def main(argv: Sequence[str] | None = None) -> int:
    """Parse CLI args, create a dev API key, and print the raw key once to stdout."""
    args = _build_parser().parse_args(argv)
    email = str(args.email).strip()
    if not email:
        raise SystemExit("--email must not be empty.")
    key_name = str(args.key_name).strip()
    if not key_name:
        raise SystemExit("--key-name must not be empty.")

    user_id, key_prefix, raw_key = seed_dev_api_key(
        email=email,
        name=args.name,
        key_name=key_name,
        kind=cast(KeyKind, args.kind),
        max_trust=cast(TrustLevel, args.max_trust) if args.max_trust is not None else None,
    )
    print(f"DEV-ONLY key created for user_id={user_id} prefix={key_prefix} (printed once):")
    print(raw_key)
    return 0


if __name__ == "__main__":
    sys.exit(main())
