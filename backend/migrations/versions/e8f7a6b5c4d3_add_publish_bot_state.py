"""publish_jobs bot 状态列（本迁移后续由 Task 6 追加分发两表）

Revision ID: e8f7a6b5c4d3
Revises: 9254f02b291f
Create Date: 2026-12-01
"""

import sqlalchemy as sa
from alembic import op

revision = "e8f7a6b5c4d3"
down_revision = "9254f02b291f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "publish_jobs",
        sa.Column(
            "bot_state",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("''"),
        ),
    )
    op.add_column(
        "publish_jobs",
        sa.Column(
            "bot_screenshot",
            sa.String(length=1000),
            nullable=False,
            server_default=sa.text("''"),
        ),
    )


def downgrade() -> None:
    op.drop_column("publish_jobs", "bot_screenshot")
    op.drop_column("publish_jobs", "bot_state")
