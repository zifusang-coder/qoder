"""add trend source health

Revision ID: 9254f02b291f
Revises: f6a7b8c9d3e4
Create Date: 2026-11-30
"""

import sqlalchemy as sa
from alembic import op

revision = "9254f02b291f"
down_revision = "f6a7b8c9d3e4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "trend_source_health",
        sa.Column("platform", sa.String(length=32), nullable=False),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "consecutive_failures",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("'0'"),
        ),
        sa.Column(
            "last_status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'ok'"),
        ),
        sa.Column(
            "last_error_code",
            sa.String(length=64),
            nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column("recovered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("platform", name="uq_trend_source_health_platform"),
    )


def downgrade() -> None:
    op.drop_table("trend_source_health")
