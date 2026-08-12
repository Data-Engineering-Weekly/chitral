"""Add durable generation execution snapshots and transition events.

Revision ID: 0004_generation_execution_state
Revises: 0003_repair_generation_compiled_plan
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_generation_execution_state"
down_revision: str | None = "0003_repair_generation_compiled_plan"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "generation_executions",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("worker_id", sa.String(length=100), nullable=True),
        sa.Column("progress_message", sa.Text(), nullable=False),
        sa.Column("progress_step", sa.String(length=50), nullable=True),
        sa.Column("stage_attempt", sa.Integer(), nullable=False),
        sa.Column("quality_score", sa.Float(), nullable=True),
        sa.Column("diagnostic_warnings", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("engine", sa.String(length=50), nullable=True),
        sa.Column("engine_version", sa.String(length=50), nullable=True),
        sa.Column("seed", sa.Integer(), nullable=True),
        sa.Column("artifact_dir", sa.Text(), nullable=True),
        sa.Column("manifest_pointer", sa.Text(), nullable=True),
        sa.Column("sink_name", sa.String(length=200), nullable=True),
        sa.Column("cancellation_requested", sa.Boolean(), nullable=False),
        sa.Column("spec_id", sa.String(), nullable=True),
        sa.Column("spec_version", sa.Integer(), nullable=True),
        sa.Column("publication_status", sa.String(length=30), nullable=False),
        sa.Column("quality_results", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_generation_executions_status", "generation_executions", ["status"])
    op.create_index("ix_generation_executions_spec_id", "generation_executions", ["spec_id"])
    op.create_table(
        "generation_execution_events",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("execution_id", sa.String(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=30), nullable=False),
        sa.Column("from_status", sa.String(length=20), nullable=True),
        sa.Column("to_status", sa.String(length=20), nullable=False),
        sa.Column("stage", sa.String(length=50), nullable=True),
        sa.Column("stage_attempt", sa.Integer(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["execution_id"], ["generation_executions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "execution_id", "sequence", name="uq_generation_execution_event_sequence"
        ),
    )
    op.create_index(
        "ix_generation_execution_events_execution_id",
        "generation_execution_events",
        ["execution_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generation_execution_events_execution_id",
        table_name="generation_execution_events",
    )
    op.drop_table("generation_execution_events")
    op.drop_index("ix_generation_executions_spec_id", table_name="generation_executions")
    op.drop_index("ix_generation_executions_status", table_name="generation_executions")
    op.drop_table("generation_executions")
