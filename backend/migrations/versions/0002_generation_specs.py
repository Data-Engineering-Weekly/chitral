"""Add draft and immutable generation specification persistence.

Revision ID: 0002_generation_specs
Revises: 0001_current_schema
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_generation_specs"
down_revision: str | None = "0001_current_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "generation_specs",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("state", sa.String(length=20), nullable=False),
        sa.Column("draft_revision", sa.Integer(), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("normalized_payload", sa.JSON(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("engine_version", sa.String(length=50), nullable=False),
        sa.Column("last_published_version", sa.Integer(), nullable=True),
        sa.Column("last_published_revision", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("draft_revision >= 1", name="ck_generation_specs_draft_revision"),
        sa.CheckConstraint("state = 'draft'", name="ck_generation_specs_state_draft"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_generation_specs_name", "generation_specs", ["name"])

    op.create_table(
        "generation_spec_versions",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("spec_id", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=20), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("normalized_payload", sa.JSON(), nullable=False),
        sa.Column("compiled_plan", sa.JSON(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("engine_version", sa.String(length=50), nullable=False),
        sa.Column("audit_event_id", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("state = 'published'", name="ck_generation_spec_versions_published"),
        sa.CheckConstraint("version >= 1", name="ck_generation_spec_versions_version"),
        sa.ForeignKeyConstraint(["spec_id"], ["generation_specs.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("spec_id", "content_hash", name="uq_generation_spec_content_hash"),
        sa.UniqueConstraint("spec_id", "version", name="uq_generation_spec_version"),
    )
    op.create_index(
        "ix_generation_spec_versions_spec_id",
        "generation_spec_versions",
        ["spec_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_generation_spec_versions_spec_id", table_name="generation_spec_versions")
    op.drop_table("generation_spec_versions")
    op.drop_index("ix_generation_specs_name", table_name="generation_specs")
    op.drop_table("generation_specs")
