"""add workflow run archive

Revision ID: c3d4e5f6a7b9
Revises: b2c3d4e5f6a7
Create Date: 2026-11-29
"""

import sqlalchemy as sa
from alembic import op

revision = "c3d4e5f6a7b9"
down_revision = "b2c3d4e5f6a7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "workflow_runs",
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_workflow_runs_tenant_archived",
        "workflow_runs",
        ["tenant_id", "archived_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_workflow_runs_tenant_archived", table_name="workflow_runs")
    op.drop_column("workflow_runs", "archived_at")
