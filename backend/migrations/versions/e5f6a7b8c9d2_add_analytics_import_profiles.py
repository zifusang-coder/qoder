"""add analytics import profiles

Revision ID: e5f6a7b8c9d2
Revises: d4e5f6a7b8c1
Create Date: 2026-11-29
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "e5f6a7b8c9d2"
down_revision = "d4e5f6a7b8c1"
branch_labels = None
depends_on = None

JSON = sa.JSON().with_variant(
    postgresql.JSONB(astext_type=sa.Text()), "postgresql"
)


def upgrade() -> None:
    op.create_table(
        "analytics_import_profiles",
        sa.Column("name", sa.String(length=50), nullable=False),
        sa.Column("platform", sa.String(length=32), nullable=False),
        sa.Column("mappings", JSON, nullable=False),
        sa.Column(
            "is_default", sa.Boolean(), nullable=False, server_default=sa.false()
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
            "name",
            name="uq_analytics_import_profiles_tenant_platform_name",
        ),
    )
    op.create_index(
        "ix_analytics_import_profiles_tenant_id",
        "analytics_import_profiles",
        ["tenant_id"],
    )
    op.create_index(
        "uq_analytics_import_profiles_tenant_platform_default",
        "analytics_import_profiles",
        ["tenant_id", "platform"],
        unique=True,
        postgresql_where=sa.text("is_default"),
        sqlite_where=sa.text("is_default"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_analytics_import_profiles_tenant_platform_default",
        table_name="analytics_import_profiles",
    )
    op.drop_index(
        "ix_analytics_import_profiles_tenant_id",
        table_name="analytics_import_profiles",
    )
    op.drop_table("analytics_import_profiles")
