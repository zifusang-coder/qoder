"""add wechat themes and unmatched articles

Revision ID: f6a7b8c9d3e4
Revises: e5f6a7b8c9d2
Create Date: 2026-11-30
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "f6a7b8c9d3e4"
down_revision = "e5f6a7b8c9d2"
branch_labels = None
depends_on = None

JSON = sa.JSON().with_variant(
    postgresql.JSONB(astext_type=sa.Text()), "postgresql"
)


def upgrade() -> None:
    op.create_table(
        "wechat_themes",
        sa.Column("name", sa.String(length=50), nullable=False),
        sa.Column("tokens", JSON, nullable=False),
        sa.Column(
            "is_active", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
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
        sa.UniqueConstraint(
            "tenant_id",
            "name",
            name="uq_wechat_themes_tenant_name",
        ),
    )
    op.create_index(
        "ix_wechat_themes_tenant_id",
        "wechat_themes",
        ["tenant_id"],
    )
    op.create_table(
        "analytics_unmatched_articles",
        sa.Column("platform", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("published_at", sa.Date(), nullable=False),
        sa.Column("metrics", JSON, nullable=False),
        sa.Column("account_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("resolved_content_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column(
            "resolved_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "resolved_by",
            sa.String(length=255),
            nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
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
        sa.UniqueConstraint(
            "tenant_id",
            "platform",
            "title",
            "published_at",
            name="uq_analytics_unmatched_article",
        ),
    )
    op.create_index(
        "ix_analytics_unmatched_tenant",
        "analytics_unmatched_articles",
        ["tenant_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_analytics_unmatched_tenant",
        table_name="analytics_unmatched_articles",
    )
    op.drop_table("analytics_unmatched_articles")
    op.drop_index(
        "ix_wechat_themes_tenant_id",
        table_name="wechat_themes",
    )
    op.drop_table("wechat_themes")
