"""Reform schema: 512-dim embeddings, async ingest queue, self_chat, attributes, rate limits.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-29 00:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Apply schema updates for Voyage 512-dim embeddings, async ingest, and trust rules."""
    # users.session_version for stateless cookie revocation
    op.add_column(
        "users",
        sa.Column(
            "session_version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
    )

    # api_keys.kind includes self_chat
    op.drop_constraint("ck_api_keys_kind", "api_keys", type_="check")
    op.create_check_constraint(
        "ck_api_keys_kind",
        "api_keys",
        "kind IN ('assistant', 'app', 'self_chat')",
    )

    # raw_inputs queue, idempotency, and client metadata columns
    op.drop_constraint("ck_raw_inputs_declared_source", "raw_inputs", type_="check")
    op.create_check_constraint(
        "ck_raw_inputs_declared_source",
        "raw_inputs",
        "declared_source IN ("
        "'user_message', 'self_chat', 'user_document', "
        "'assistant_inference', 'tool_output', 'web_page'"
        ")",
    )
    op.add_column(
        "raw_inputs",
        sa.Column(
            "origin",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'typed_by_user'"),
        ),
    )
    op.add_column(
        "raw_inputs",
        sa.Column(
            "client_source",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'other'"),
        ),
    )
    op.add_column("raw_inputs", sa.Column("conversation_id", sa.Text(), nullable=True))
    op.add_column("raw_inputs", sa.Column("message_id", sa.Text(), nullable=True))
    op.add_column("raw_inputs", sa.Column("source_key", sa.Text(), nullable=True))
    op.add_column(
        "raw_inputs",
        sa.Column(
            "explicit_intent",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "raw_inputs",
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'completed'"),
        ),
    )
    op.add_column(
        "raw_inputs",
        sa.Column(
            "attempts",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "raw_inputs",
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column("raw_inputs", sa.Column("last_error", sa.Text(), nullable=True))
    op.add_column(
        "raw_inputs",
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "raw_inputs",
        sa.Column("extraction_counts", postgresql.JSONB(), nullable=True),
    )
    op.create_check_constraint(
        "ck_raw_inputs_origin",
        "raw_inputs",
        "origin IN ('typed_by_user', 'pasted', 'tool_output')",
    )
    op.create_check_constraint(
        "ck_raw_inputs_client_source",
        "raw_inputs",
        "client_source IN ('claude_desktop', 'claude_code', 'export', 'other')",
    )
    op.create_check_constraint(
        "ck_raw_inputs_status",
        "raw_inputs",
        "status IN ('pending', 'pending_extraction', 'processing', 'completed', 'failed')",
    )
    op.create_index(
        "uq_raw_inputs_key_source_key",
        "raw_inputs",
        ["key_id", "source_key"],
        unique=True,
        postgresql_where=sa.text("key_id IS NOT NULL AND source_key IS NOT NULL"),
    )
    op.create_index(
        "ix_raw_inputs_queue",
        "raw_inputs",
        ["status", "next_attempt_at"],
    )
    op.create_index(
        "ix_raw_inputs_key_created",
        "raw_inputs",
        ["key_id", "created_at"],
    )

    # memories structured fields, source types, and 512-dim embedding vector
    op.drop_constraint("ck_memories_kind", "memories", type_="check")
    op.create_check_constraint(
        "ck_memories_kind",
        "memories",
        "kind IN ('stable', 'recent', 'fact', 'preference', 'decision', 'project', 'goal')",
    )
    op.drop_constraint("ck_memories_source", "memories", type_="check")
    op.create_check_constraint(
        "ck_memories_source",
        "memories",
        "source IN ("
        "'user_message', 'self_chat', 'user_document', "
        "'assistant_inference', 'tool_output', 'web_page'"
        ")",
    )
    op.add_column(
        "memories",
        sa.Column(
            "attribute",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'other'"),
        ),
    )
    op.add_column(
        "memories",
        sa.Column(
            "subject",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'user'"),
        ),
    )
    op.add_column(
        "memories",
        sa.Column(
            "confidence",
            sa.Float(),
            nullable=False,
            server_default=sa.text("1.0"),
        ),
    )
    op.add_column(
        "memories",
        sa.Column(
            "sensitive",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "memories",
        sa.Column(
            "client_source",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'other'"),
        ),
    )
    op.add_column("memories", sa.Column("conversation_id", sa.Text(), nullable=True))
    op.add_column("memories", sa.Column("message_id", sa.Text(), nullable=True))
    op.create_check_constraint(
        "ck_memories_attribute",
        "memories",
        "attribute IN ('location', 'employer', 'school', 'project', 'preference', 'goal', 'other')",
    )
    op.create_check_constraint(
        "ck_memories_client_source",
        "memories",
        "client_source IN ('claude_desktop', 'claude_code', 'export', 'other')",
    )
    op.create_index(
        "ix_memories_user_container_attr",
        "memories",
        ["user_id", "container_tag", "status", "subject", "attribute"],
    )

    # Migrate embedding vector(768) -> vector(512) and rebuild HNSW index.
    # Any existing 768-dim rows are replaced with a valid 512-dim unit placeholder
    # so scripts/reembed_memories.py can recompute Voyage embeddings cleanly.
    op.drop_index("ix_memories_embedding_hnsw", table_name="memories")
    op.execute(
        "ALTER TABLE memories ALTER COLUMN embedding TYPE vector(512) "
        "USING ('[1' || repeat(',0', 511) || ']')::vector(512)"
    )
    op.create_index(
        "ix_memories_embedding_hnsw",
        "memories",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )

    # Multi-worker persistent rate limit buckets
    op.create_table(
        "rate_limit_buckets",
        sa.Column(
            "key_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("api_keys.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("window_minute", sa.BigInteger(), primary_key=True, nullable=False),
        sa.Column(
            "count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
    )


def downgrade() -> None:
    """Revert reform schema changes back to 0001."""
    op.drop_table("rate_limit_buckets")

    op.drop_index("ix_memories_embedding_hnsw", table_name="memories")
    op.execute(
        "ALTER TABLE memories ALTER COLUMN embedding TYPE vector(768) "
        "USING ('[1' || repeat(',0', 767) || ']')::vector(768)"
    )
    op.create_index(
        "ix_memories_embedding_hnsw",
        "memories",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )

    op.drop_index("ix_memories_user_container_attr", table_name="memories")
    op.drop_constraint("ck_memories_client_source", "memories", type_="check")
    op.drop_constraint("ck_memories_attribute", "memories", type_="check")
    op.drop_column("memories", "message_id")
    op.drop_column("memories", "conversation_id")
    op.drop_column("memories", "client_source")
    op.drop_column("memories", "sensitive")
    op.drop_column("memories", "confidence")
    op.drop_column("memories", "subject")
    op.drop_column("memories", "attribute")

    op.drop_constraint("ck_memories_source", "memories", type_="check")
    op.create_check_constraint(
        "ck_memories_source",
        "memories",
        "source IN ("
        "'user_message', 'user_document', 'assistant_inference', 'tool_output', 'web_page'"
        ")",
    )
    op.drop_constraint("ck_memories_kind", "memories", type_="check")
    op.create_check_constraint(
        "ck_memories_kind",
        "memories",
        "kind IN ('stable', 'recent')",
    )

    op.drop_index("ix_raw_inputs_key_created", table_name="raw_inputs")
    op.drop_index("ix_raw_inputs_queue", table_name="raw_inputs")
    op.drop_index("uq_raw_inputs_key_source_key", table_name="raw_inputs")
    op.drop_constraint("ck_raw_inputs_status", "raw_inputs", type_="check")
    op.drop_constraint("ck_raw_inputs_client_source", "raw_inputs", type_="check")
    op.drop_constraint("ck_raw_inputs_origin", "raw_inputs", type_="check")
    op.drop_column("raw_inputs", "extraction_counts")
    op.drop_column("raw_inputs", "processed_at")
    op.drop_column("raw_inputs", "last_error")
    op.drop_column("raw_inputs", "next_attempt_at")
    op.drop_column("raw_inputs", "attempts")
    op.drop_column("raw_inputs", "status")
    op.drop_column("raw_inputs", "explicit_intent")
    op.drop_column("raw_inputs", "source_key")
    op.drop_column("raw_inputs", "message_id")
    op.drop_column("raw_inputs", "conversation_id")
    op.drop_column("raw_inputs", "client_source")
    op.drop_column("raw_inputs", "origin")
    op.drop_constraint("ck_raw_inputs_declared_source", "raw_inputs", type_="check")
    op.create_check_constraint(
        "ck_raw_inputs_declared_source",
        "raw_inputs",
        "declared_source IN ("
        "'user_message', 'user_document', 'assistant_inference', 'tool_output', 'web_page'"
        ")",
    )

    op.drop_constraint("ck_api_keys_kind", "api_keys", type_="check")
    op.create_check_constraint(
        "ck_api_keys_kind",
        "api_keys",
        "kind IN ('assistant', 'app')",
    )

    op.drop_column("users", "session_version")
