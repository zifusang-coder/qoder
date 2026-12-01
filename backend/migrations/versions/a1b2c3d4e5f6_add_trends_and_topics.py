"""add trends and topic ideas

Revision ID: a1b2c3d4e5f6
Revises: d1e2f3a4b5c6
Create Date: 2026-11-29
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a1b2c3d4e5f6"
down_revision = "d1e2f3a4b5c6"
branch_labels = None
depends_on = None

JSON = sa.JSON().with_variant(
    postgresql.JSONB(astext_type=sa.Text()), "postgresql"
)


def upgrade() -> None:
    op.create_table(
        "trend_items",
        sa.Column("platform", sa.String(length=32), nullable=False),
        sa.Column("external_id", sa.String(length=128), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("url", sa.String(length=500), nullable=False),
        sa.Column("heat", sa.Float(), nullable=True),
        sa.Column("rank", sa.Integer(), nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("extra", JSON, nullable=False),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trend_items")),
        sa.UniqueConstraint(
            "platform", "external_id", name="uq_trend_items_platform_external"
        ),
    )
    op.create_index(
        op.f("ix_trend_items_platform"), "trend_items", ["platform"], unique=False
    )
    op.create_index(
        op.f("ix_trend_items_fetched_at"),
        "trend_items",
        ["fetched_at"],
        unique=False,
    )

    op.create_table(
        "trend_watches",
        sa.Column("keyword", sa.String(length=64), nullable=False),
        sa.Column("platform", sa.String(length=32), nullable=False),
        sa.Column("min_heat", sa.Float(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trend_watches")),
        sa.UniqueConstraint(
            "tenant_id", "keyword", "platform", name="uq_trend_watches_keyword"
        ),
    )
    op.create_index(
        op.f("ix_trend_watches_tenant_id"),
        "trend_watches",
        ["tenant_id"],
        unique=False,
    )

    op.create_table(
        "topic_ideas",
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("angle", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("source_trend_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("watch_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("profile_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("project_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("meta", JSON, nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_topic_ideas")),
        sa.ForeignKeyConstraint(
            ["source_trend_id"], ["trend_items.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["watch_id"], ["trend_watches.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["profile_id"], ["profiles.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.id"], ondelete="SET NULL"
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "source_trend_id",
            "watch_id",
            name="uq_topic_ideas_source",
        ),
    )
    op.create_index(
        op.f("ix_topic_ideas_tenant_id"),
        "topic_ideas",
        ["tenant_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_topic_ideas_tenant_id"), table_name="topic_ideas")
    op.drop_table("topic_ideas")
    op.drop_index(op.f("ix_trend_watches_tenant_id"), table_name="trend_watches")
    op.drop_table("trend_watches")
    op.drop_index(op.f("ix_trend_items_fetched_at"), table_name="trend_items")
    op.drop_index(op.f("ix_trend_items_platform"), table_name="trend_items")
    op.drop_table("trend_items")