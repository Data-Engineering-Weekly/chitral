"""Repair installations that applied the early generation-spec migration.

Revision ID: 0003_repair_generation_compiled_plan
Revises: 0002_generation_specs
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_repair_generation_compiled_plan"
down_revision: str | None = "0002_generation_specs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the immutable plan column when an early 0002 omitted it."""

    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("generation_spec_versions")}
    if "compiled_plan" not in columns:
        # Historical versions cannot be safely recompiled against potentially
        # drifted canvas metadata. They remain readable as specs, while plan-
        # dependent APIs reject them explicitly. New versions always set this.
        op.add_column(
            "generation_spec_versions",
            sa.Column("compiled_plan", sa.JSON(), nullable=True),
        )


def downgrade() -> None:
    """Keep the column because canonical revision 0002 also owns it."""

    return
