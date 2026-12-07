"""Initial schema with pgvector extension and core Cairn tables.

Revision ID: 0001
Revises:
Create Date: 2026-11-28 00:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create pgvector extension, tables, constraints, and indexes."""
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "users",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            nullable=False,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("google_sub", sa.Text(), nullable=False, unique=True),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )

    op.create_table(
        "api_keys",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            nullable=False,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("max_trust", sa.Text(), nullable=False),
        sa.Column("key_prefix", sa.Text(), nullable=False),
        sa.Column("key_hash", sa.Text(), nullable=False, unique=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("kind IN ('assistant', 'app')", name="ck_api_keys_kind"),
        sa.CheckConstraint(
            "max_trust IN ('low', 'medium', 'high')",
            name="ck_api_keys_max_trust",
        ),
    )

    op.create_table(
        "raw_inputs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            nullable=False,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("container_tag", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("declared_source", sa.Text(), nullable=False),
        sa.Column(
            "key_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("api_keys.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "container_tag ~ '^[A-Za-z0-9._:-]{1,64}$'",
            name="ck_raw_inputs_container_tag",
        ),
        sa.CheckConstraint(
            "declared_source IN ("
            "'user_message', 'user_document', 'assistant_inference', 'tool_output', 'web_page'"
            ")",
            name="ck_raw_inputs_declared_source",
        ),
    )

    op.create_table(
        "memories",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            nullable=False,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("container_tag", sa.Text(), nullable=False),
        sa.Column("fact", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(768), nullable=False),
        sa.Column(
            "tsv",
            postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('english', fact)", persisted=True),
            nullable=False,
        ),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("declared_trust", sa.Text(), nullable=False),
        sa.Column("effective_trust", sa.Text(), nullable=False),
        sa.Column(
            "is_instruction",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column(
            "superseded_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("memories.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "corroboration_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "raw_input_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("raw_inputs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_by_key_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("api_keys.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "approved_by_user",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.CheckConstraint(
            "container_tag ~ '^[A-Za-z0-9._:-]{1,64}$'",
            name="ck_memories_container_tag",
        ),
        sa.CheckConstraint(
            "char_length(fact) >= 1 AND char_length(fact) <= 300",
            name="ck_memories_fact_length",
        ),
        sa.CheckConstraint("kind IN ('stable', 'recent')", name="ck_memories_kind"),
        sa.CheckConstraint(
            "source IN ("
            "'user_message', 'user_document', 'assistant_inference', 'tool_output', 'web_page'"
            ")",
            name="ck_memories_source",
        ),
        sa.CheckConstraint(
            "declared_trust IN ('low', 'medium', 'high')",
            name="ck_memories_declared_trust",
        ),
        sa.CheckConstraint(
            "effective_trust IN ('low', 'medium', 'high')",
            name="ck_memories_effective_trust",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'quarantined', 'superseded', 'rejected')",
            name="ck_memories_status",
        ),
    )
    op.create_index(
        "ix_memories_user_container_status",
        "memories",
        ["user_id", "container_tag", "status"],
    )
    op.create_index(
        "ix_memories_embedding_hnsw",
        "memories",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.create_index(
        "ix_memories_tsv_gin",
        "memories",
        ["tsv"],
        postgresql_using="gin",
    )

    op.create_table(
        "memory_events",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "memory_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("memories.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("event", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column(
            "detail",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "event IN ("
            "'created', 'quarantined', 'corroborated', "
            "'superseded', 'approved', 'rejected', 'forgotten'"
            ")",
            name="ck_memory_events_event",
        ),
    )
    op.create_index(
        "ix_memory_events_user_memory",
        "memory_events",
        ["user_id", "memory_id"],
    )


def downgrade() -> None:
    """Drop indexes, tables, and pgvector extension in reverse order."""
    op.drop_index("ix_memory_events_user_memory", table_name="memory_events")
    op.drop_table("memory_events")

    op.drop_index("ix_memories_tsv_gin", table_name="memories")
    op.drop_index("ix_memories_embedding_hnsw", table_name="memories")
    op.drop_index("ix_memories_user_container_status", table_name="memories")
    op.drop_table("memories")

    op.drop_table("raw_inputs")
    op.drop_table("api_keys")
    op.drop_table("users")

    op.execute("DROP EXTENSION IF EXISTS vector")
