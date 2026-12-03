"""add topic source run

Revision ID: d4e5f6a7b8c1
Revises: c3d4e5f6a7b9
Create Date: 2026-11-29
"""

import sqlalchemy as sa
from alembic import op

revision = "d4e5f6a7b8c1"
down_revision = "c3d4e5f6a7b9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "topic_ideas",
        sa.Column("source_run_id", sa.Uuid(as_uuid=True), nullable=True),
    )
    op.create_index(
        "ix_topic_ideas_source_run_id", "topic_ideas", ["source_run_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_topic_ideas_source_run_id", table_name="topic_ideas")
    op.drop_column("topic_ideas", "source_run_id")
