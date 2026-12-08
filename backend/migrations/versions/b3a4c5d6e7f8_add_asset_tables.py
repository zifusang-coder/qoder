"""素材库四表（批次 3 Task 1）

Revision ID: b3a4c5d6e7f8
Revises: f7a8b9c0d1e2
Create Date: 2026-12-08
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "b3a4c5d6e7f8"
down_revision = "f7a8b9c0d1e2"
branch_labels = None
depends_on = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def _common() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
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
    ]


def upgrade() -> None:
    op.create_table(
        "assets",
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("filename", sa.String(length=200), nullable=False),
        sa.Column("mime", sa.String(length=100), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("checksum", sa.String(length=64), nullable=False),
        sa.Column("storage_key", sa.String(length=300), nullable=False),
        sa.Column("thumb_key", sa.String(length=300), nullable=True),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("created_by", sa.String(length=36), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        *_common(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_assets")),
    )
    op.create_index(op.f("ix_assets_tenant_id"), "assets", ["tenant_id"], unique=False)
    op.create_index(op.f("ix_assets_kind"), "assets", ["kind"], unique=False)

    op.create_table(
        "asset_tags",
        sa.Column("asset_id", sa.Uuid(), nullable=False),
        sa.Column("tag", sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            ["assets.id"],
            name=op.f("fk_asset_tags_asset_id_assets"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("asset_id", "tag", name=op.f("pk_asset_tags")),
    )
    op.create_index(op.f("ix_asset_tags_tag"), "asset_tags", ["tag"], unique=False)

    op.create_table(
        "brand_kits",
        sa.Column("logo_asset_id", sa.Uuid(), nullable=True),
        sa.Column("qr_asset_id", sa.Uuid(), nullable=True),
        sa.Column("colors", _JSON, nullable=False),
        sa.Column("fonts", _JSON, nullable=False),
        sa.Column("updated_by", sa.String(length=36), nullable=False),
        *_common(),
        sa.ForeignKeyConstraint(
            ["logo_asset_id"],
            ["assets.id"],
            name=op.f("fk_brand_kits_logo_asset_id_assets"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["qr_asset_id"],
            ["assets.id"],
            name=op.f("fk_brand_kits_qr_asset_id_assets"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_brand_kits")),
        sa.UniqueConstraint("tenant_id", name="uq_brand_kits_tenant"),
    )
    op.create_index(
        op.f("ix_brand_kits_tenant_id"), "brand_kits", ["tenant_id"], unique=False
    )

    op.create_table(
        "content_asset_refs",
        sa.Column("content_id", sa.Uuid(), nullable=False),
        sa.Column("asset_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        *_common(),
        sa.ForeignKeyConstraint(
            ["content_id"],
            ["contents.id"],
            name=op.f("fk_content_asset_refs_content_id_contents"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            ["assets.id"],
            name=op.f("fk_content_asset_refs_asset_id_assets"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_content_asset_refs")),
        sa.UniqueConstraint(
            "content_id",
            "asset_id",
            "version",
            name="uq_content_asset_ref_version",
        ),
    )
    op.create_index(
        op.f("ix_content_asset_refs_tenant_id"),
        "content_asset_refs",
        ["tenant_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_content_asset_refs_content_id"),
        "content_asset_refs",
        ["content_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_content_asset_refs_asset_id"),
        "content_asset_refs",
        ["asset_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_content_asset_refs_asset_id"), table_name="content_asset_refs")
    op.drop_index(op.f("ix_content_asset_refs_content_id"), table_name="content_asset_refs")
    op.drop_index(op.f("ix_content_asset_refs_tenant_id"), table_name="content_asset_refs")
    op.drop_table("content_asset_refs")
    op.drop_index(op.f("ix_brand_kits_tenant_id"), table_name="brand_kits")
    op.drop_table("brand_kits")
    op.drop_index(op.f("ix_asset_tags_tag"), table_name="asset_tags")
    op.drop_table("asset_tags")
    op.drop_index(op.f("ix_assets_kind"), table_name="assets")
    op.drop_index(op.f("ix_assets_tenant_id"), table_name="assets")
    op.drop_table("assets")
