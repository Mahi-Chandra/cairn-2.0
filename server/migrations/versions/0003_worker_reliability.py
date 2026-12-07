"""Worker reliability: raw_inputs lock lease columns/index and job lifecycle event types.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-07 00:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add raw_inputs lease columns/index and extend memory_events event constraint."""
    op.add_column(
        "raw_inputs",
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "raw_inputs",
        sa.Column("locked_by", sa.Text(), nullable=True),
    )
    op.create_index(
        "ix_raw_inputs_status_locked_at",
        "raw_inputs",
        ["status", "locked_at"],
    )

    op.drop_constraint("ck_memory_events_event", "memory_events", type_="check")
    op.create_check_constraint(
        "ck_memory_events_event",
        "memory_events",
        "event IN ("
        "'created', 'quarantined', 'corroborated', 'superseded', "
        "'approved', 'rejected', 'forgotten', 'requeued', 'job_failed'"
        ")",
    )


def downgrade() -> None:
    """Revert raw_inputs lease columns/index and memory_events event constraint."""
    op.execute("DELETE FROM memory_events WHERE event IN ('requeued', 'job_failed')")
    op.drop_constraint("ck_memory_events_event", "memory_events", type_="check")
    op.create_check_constraint(
        "ck_memory_events_event",
        "memory_events",
        "event IN ("
        "'created', 'quarantined', 'corroborated', 'superseded', "
        "'approved', 'rejected', 'forgotten'"
        ")",
    )

    op.drop_index("ix_raw_inputs_status_locked_at", table_name="raw_inputs")
    op.drop_column("raw_inputs", "locked_by")
    op.drop_column("raw_inputs", "locked_at")
