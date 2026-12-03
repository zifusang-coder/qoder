"""publish_jobs bot 状态列 + 分发两表与系统设置表（批次4 Task 5/6 合并迁移）

Revision ID: e8f7a6b5c4d3
Revises: 9254f02b291f
Create Date: 2026-12-01
"""

import uuid

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "e8f7a6b5c4d3"
down_revision = "9254f02b291f"
branch_labels = None
depends_on = None

# 迁移不能 import 应用代码，默认租户 ID 与 app.config 保持字面一致
_DEFAULT_TENANT_ID = "00000000-0000-0000-0000-000000000001"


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
    op.create_table(
        "system_settings",
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("value", sa.String(length=200), nullable=False, server_default=""),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_system_settings")),
        sa.UniqueConstraint("tenant_id", "key", name="uq_system_settings_tenant_key"),
    )
    op.create_index(
        op.f("ix_system_settings_tenant_id"), "system_settings", ["tenant_id"]
    )
    op.create_table(
        "distribution_tasks",
        sa.Column("content_id", sa.Uuid(), nullable=False),
        sa.Column("content_version", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="draft"),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column(
            "summary",
            sa.JSON().with_variant(
                postgresql.JSONB(astext_type=sa.Text()), "postgresql"
            ),
            nullable=False,
        ),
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
        sa.ForeignKeyConstraint(
            ["content_id"],
            ["contents.id"],
            name=op.f("fk_distribution_tasks_content_id_contents"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_distribution_tasks")),
    )
    op.create_index(
        op.f("ix_distribution_tasks_content_id"),
        "distribution_tasks",
        ["content_id"],
    )
    op.create_index(
        op.f("ix_distribution_tasks_tenant_id"),
        "distribution_tasks",
        ["tenant_id"],
    )
    op.create_index(
        "ix_distribution_tasks_tenant_created",
        "distribution_tasks",
        ["tenant_id", "created_at"],
    )
    op.create_table(
        "distribution_targets",
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column("platform", sa.String(length=32), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="draft"),
        sa.Column("error_code", sa.String(length=64), nullable=False, server_default=""),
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
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["platform_accounts.id"],
            name=op.f("fk_distribution_targets_account_id_platform_accounts"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["publish_jobs.id"],
            name=op.f("fk_distribution_targets_job_id_publish_jobs"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["distribution_tasks.id"],
            name=op.f("fk_distribution_targets_task_id_distribution_tasks"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_distribution_targets")),
        sa.UniqueConstraint(
            "task_id",
            "platform",
            "account_id",
            name="uq_distribution_targets_task_platform_account",
        ),
    )
    op.create_index(
        op.f("ix_distribution_targets_tenant_id"),
        "distribution_targets",
        ["tenant_id"],
    )
    op.create_index(
        op.f("ix_distribution_targets_task_id"),
        "distribution_targets",
        ["task_id"],
    )
    # 默认租户的每日发布上限种子；其他租户由代码缺省 5 兜底
    settings_table = sa.table(
        "system_settings",
        sa.column("id", sa.Uuid()),
        sa.column("tenant_id", sa.String(length=36)),
        sa.column("key", sa.String(length=64)),
        sa.column("value", sa.String(length=200)),
    )
    op.bulk_insert(
        settings_table,
        [
            {
                "id": uuid.uuid4(),
                "tenant_id": _DEFAULT_TENANT_ID,
                "key": "publish_daily_limit",
                "value": "5",
            }
        ],
    )


def downgrade() -> None:
    op.drop_table("distribution_targets")
    op.drop_table("distribution_tasks")
    op.drop_table("system_settings")
    op.drop_column("publish_jobs", "bot_screenshot")
    op.drop_column("publish_jobs", "bot_state")
