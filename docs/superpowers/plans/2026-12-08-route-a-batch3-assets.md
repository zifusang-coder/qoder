# 批次 3（素材库 DAM）实施计划：上传、标签检索、品牌套件与内容引用

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为租户提供素材沉淀与复用：上传（图片/视频/音频/PDF）、标签检索、缩略图与签名预览、品牌套件、正文 `nm-asset:` 引用追踪，并让公众号草稿把素材图片替换成微信图床 URL。

**Architecture:** 新增租户级 `assets` / `asset_tags` / `brand_kits` / `content_asset_refs` 四表；存储层增加 `assets/` 命名空间（与项目文件物理分离）。正文引用协议为 `![alt](nm-asset:{asset_id})`：应用内用短时效 HMAC 签名 URL 预览，公开审稿页复用批次 2 的签名文件端点，公众号草稿由 `replace_body_images` 解析为素材字节后上传微信图床。删除为软删除，物理文件保留。

**Tech Stack:** FastAPI + async SQLAlchemy 2.0 + Pydantic v2 + Alembic；Pillow（已有依赖）；React 19 + react-router 7 + TanStack Query + vitest。

**Spec:** `docs/superpowers/specs/2026-12-02-route-a-vertical-design.md` §5.3（另见 §6、§7、§8、§9、§10、§11、§12）

## Global Constraints

- 所有新表按 spec 继承 `TenantScoped`；例外：`asset_tags` 按 spec 使用 `(asset_id, tag)` 联合主键，租户隔离通过 `assets` 关联校验。所有读写按 `tenant_id` 过滤，跨租户一律 404（`asset_not_found` / `brand_kit_not_found`）。
- 角色：列表 / 详情 / 预览 / 下载 / 用量 = viewer+；上传、编辑、软删除 = editor+；品牌套件读取 = viewer+，写入 = admin+。
- 上传限制：单文件 20MB（413 `asset_too_large`）；允许 `image/jpeg|png|webp|gif`、`video/mp4`、`audio/mpeg`、`application/pdf`（415 `asset_type_unsupported`）；拒绝 SVG。图片必须用 Pillow 校验真实格式并读取宽高，生成 320px JPEG 缩略图（`.thumb.jpg`）。
- 引用协议：正文中使用 `![alt](nm-asset:{uuid})`；只解析合法 UUID。版本创建（含初始版本）时写入 `content_asset_refs`，不存在的素材 ID 忽略。
- 签名 URL：`HMAC-SHA256(sha256(master_key + ":asset-file"), f"{tenant_id}\n{asset_id}\n{exp}")`，TTL 900 秒，`hmac.compare_digest` 校验；公开路径 `GET /api/assets/files/signed?asset=&exp=&sig=`，按素材行所属租户校验签名，不暴露租户信息。
- 删除语义：`DELETE /assets/{id}` 只写 `deleted_at` 并保留物理文件与 `content_asset_refs`；软删除后该素材在列表、详情、usage、file、download 接口均不可见（404），物理文件保留在存储中；被引用时前端先查 `usage` 并提示「已有 N 篇内容引用，删除后不再可插入，已发布文章图片不受影响」。
- 审计：`asset.upload` / `asset.update` / `asset.delete` / `brand_kit.update`；detail 只存 kind、size、title 等元数据，不存文件内容。
- 标签规范化：去首尾空白、转小写、连续空白压成一个空格、≤32 字、去重保序、每素材 ≤20 个。
- 品牌套件色板 ≤8 色且 `#RRGGBB`；字体角色仅 `title` / `body`。
- 命令：后端 `cd backend && uv run pytest ...`、`cd backend && uv run ruff check .`；前端 `cd web && npm test -- --run`、`cd web && npm run build`。
- 安全与运维（持续有效）：不要把任何原始凭据写入响应/日志/审计 detail/通知；不要修改 `.env`；不要删除 Docker 卷；不要 force-push/amend；不要在未获指示时 push/merge。

### 计划期裁决（spec 与实现冲突时以本节为准）

1. **`delete_asset` 不实现**：spec §5.3 的存储方法列表包含 `delete_asset`，但同节「删除语义」明确软删除并保留物理文件；为避免死代码，本批次只新增 `save_asset` / `read_asset`，物理清理留到确有需要时。若未来需要物理清理，再补 `delete_asset` 与清理脚本。
2. **存储方法按文件名命名**：`save_asset(tenant_id, name, data) -> storage_key`（`name` 形如 `{asset_id}{ext}` 或 `{asset_id}.thumb.jpg`），而非 spec 的 `(asset_id, ext)` 形式；这样才能用同一方法保存缩略图，键格式仍为 `assets/{tenant_id}/{name}`。
3. **员工预览也走签名 URL**：`<img src>` 无法携带 `Authorization`，因此新增 `POST /api/assets/preview-urls` 返回短时效签名 URL；公开审稿页继续走批次 2 的 `/api/public/review/{token}/files`，其 `ref` 支持 `nm-asset:{id}`。
4. **`asset_tags` 不继承 `TenantScoped`**：与 spec §5.3 的联合主键一致，租户隔离由 `assets` 行保证。
5. **品牌套件每租户一条**：`brand_kits.tenant_id` 唯一；`GET /brand-kit` 无记录时返回空套件而非 404。

---

## 文件结构

**后端新增**

- `backend/app/models/asset.py` — 四个 ORM 模型
- `backend/migrations/versions/b3a4c5d6e7f8_add_asset_tables.py` — 迁移
- `backend/app/services/assets.py` — 纯函数（MIME/标签/签名/校验/引用解析）+ 图片检查
- `backend/app/services/asset_refs.py` — 正文引用落库 `sync_content_asset_refs`
- `backend/app/api/assets.py` — 素材、预览 API
- `backend/app/api/brand_kit.py` — 品牌套件 API
- `backend/tests/test_asset_models.py`
- `backend/tests/test_assets_service.py`（含签名/校验/标签/图片检查）
- `backend/tests/test_assets_api.py`（含上传、签名文件、预览 URL、用量）
- `backend/tests/test_asset_refs.py`
- `backend/tests/test_brand_kit.py`
- `backend/tests/test_review_assets.py`

**后端修改**

- `backend/app/storage.py` — `save_asset` / `read_asset`
- `backend/app/api/projects.py` — 版本/内容创建写引用
- `backend/app/api/review.py` — 公开审稿文件支持 `nm-asset:`
- `backend/app/services/review.py` — `image_refs` 不再跳过 `nm-asset:`
- `backend/app/services/wechat_media.py` — `replace_body_images` 支持 `asset_bytes`
- `backend/app/api/publish.py` — 草稿前预加载素材字节
- `backend/app/main.py` — 注册 `assets.router` 与 `brand_kit.router`
- `backend/tests/test_wechat_media.py` — 预加载字节与缺失素材用例
- `backend/tests/test_wechat_draft.py` — 素材库图片换微信图床集成用例
- `backend/app/services/notifications.py`? 不需要改动。

**前端新增**

- `web/src/assets.ts` — 类型与纯函数
- `web/src/pages/Assets.tsx` — 素材库页面
- `web/src/components/AssetPicker.tsx` — 选择素材弹窗（插入正文用）
- `web/src/components/BrandKitPanel.tsx` — 设置页品牌套件表单
- `web/src/__tests__/assets.test.ts`

**前端修改**

- `web/src/auth.ts` — NavIconKey/NAV_ITEMS 增加素材库
- `web/src/components/NavIcon.tsx` — 素材库图标
- `web/src/App.tsx` — `/assets` 路由
- `web/src/pages/ProjectDetail.tsx` — 正文插入素材
- `web/src/pages/Publish.tsx` — 预览解析 `nm-asset:`
- `web/src/publishPreview.ts` — `resolvePreviewBody` 解析素材引用
- `web/src/pages/Settings.tsx` — 挂载品牌套件
- `web/src/types.ts` 不强制改动（素材类型放 `assets.ts`）。

**文档**

- `docs/assets-library.md`
- `docs/review-collaboration.md` 追加素材引用说明（批次 2 遗留的「批次 3 起追加」）
- `README.md` 文档索引加一行

---

### Task 1: 数据模型与 Alembic 迁移

**Files:**
- Create: `backend/app/models/asset.py`
- Create: `backend/migrations/versions/b3a4c5d6e7f8_add_asset_tables.py`
- Test: `backend/tests/test_asset_models.py`

**Interfaces:**
- Produces:
  - `Asset`（表 `assets`）：`id, tenant_id, kind, title, filename, mime, size, checksum, storage_key, thumb_key, width, height, duration_ms, source, created_by, deleted_at, created_at, updated_at`
  - `AssetTag`（表 `asset_tags`，复合主键 `asset_id + tag`）
  - `BrandKit`（表 `brand_kits`，`tenant_id` 唯一）：`logo_asset_id, qr_asset_id, colors, fonts, updated_by`
  - `ContentAssetRef`（表 `content_asset_refs`，唯一 `content_id + asset_id + version`）

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_asset_models.py
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models.asset import Asset, AssetTag, BrandKit, ContentAssetRef
from app.models.project import Content, Project


async def test_asset_defaults_and_tags(db_session):
    asset = Asset(
        tenant_id="t1",
        kind="image",
        title="封面",
        filename="cover.png",
        mime="image/png",
        size=1234,
        checksum="a" * 64,
        storage_key="assets/t1/x.png",
    )
    db_session.add(asset)
    await db_session.flush()
    db_session.add(AssetTag(asset_id=asset.id, tag="封面"))
    await db_session.commit()
    assert asset.id is not None
    assert asset.source == "upload"
    assert asset.deleted_at is None
    tag = (
        await db_session.execute(
            select(AssetTag).where(AssetTag.asset_id == asset.id)
        )
    ).scalar_one()
    assert tag.tag == "封面"


async def test_brand_kit_unique_tenant_and_set_null_fk(db_session):
    asset = Asset(
        tenant_id="t1",
        kind="image",
        title="logo",
        filename="logo.png",
        mime="image/png",
        size=1,
        checksum="b" * 64,
        storage_key="assets/t1/x.png",
    )
    db_session.add(asset)
    await db_session.flush()
    kit = BrandKit(
        tenant_id="t1",
        logo_asset_id=asset.id,
        colors=[{"name": "主色", "hex": "#2563eb"}],
        fonts=[{"role": "title", "family": "Source Han Sans"}],
    )
    db_session.add(kit)
    await db_session.commit()
    assert kit.colors[0]["hex"] == "#2563eb"

    db_session.add(BrandKit(tenant_id="t1", colors=[], fonts=[]))
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()

    for column in (
        BrandKit.__table__.c.logo_asset_id,
        BrandKit.__table__.c.qr_asset_id,
    ):
        assert next(iter(column.foreign_keys)).ondelete == "SET NULL"


async def test_content_asset_ref_cascades_with_content(db_session):
    project = Project(tenant_id="t1", title="p")
    db_session.add(project)
    await db_session.flush()
    content = Content(tenant_id="t1", project_id=project.id, platform="wechat")
    db_session.add(content)
    await db_session.flush()
    asset = Asset(
        tenant_id="t1",
        kind="image",
        title="a",
        filename="a.png",
        mime="image/png",
        size=1,
        checksum="c" * 64,
        storage_key="assets/t1/x.png",
    )
    db_session.add(asset)
    await db_session.flush()
    db_session.add(
        ContentAssetRef(
            tenant_id="t1", content_id=content.id, asset_id=asset.id, version=1
        )
    )
    await db_session.commit()
    await db_session.delete(content)
    await db_session.commit()
    left = (
        await db_session.execute(
            ContentAssetRef.__table__.select().where(
                ContentAssetRef.content_id == content.id
            )
        )
    ).all()
    assert left == []
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_asset_models.py -q`
Expected: FAIL（`ModuleNotFoundError: app.models.asset`）

- [ ] **Step 3: 实现模型**

```python
# backend/app/models/asset.py
import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, Integer, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, JSONType, TenantScoped, UtcDateTime


class Asset(TenantScoped):
    __tablename__ = "assets"

    kind: Mapped[str] = mapped_column(String(16), index=True)
    title: Mapped[str] = mapped_column(String(200), default="")
    filename: Mapped[str] = mapped_column(String(200), default="")
    mime: Mapped[str] = mapped_column(String(100))
    size: Mapped[int] = mapped_column(Integer, default=0)
    checksum: Mapped[str] = mapped_column(String(64), default="")
    storage_key: Mapped[str] = mapped_column(String(300))
    thumb_key: Mapped[str | None] = mapped_column(String(300), nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source: Mapped[str] = mapped_column(String(16), default="upload")
    created_by: Mapped[str] = mapped_column(String(36), default="")
    deleted_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)


class AssetTag(Base):
    __tablename__ = "asset_tags"

    asset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("assets.id", ondelete="CASCADE"),
        primary_key=True,
    )
    tag: Mapped[str] = mapped_column(String(32), primary_key=True, index=True)


class BrandKit(TenantScoped):
    __tablename__ = "brand_kits"
    __table_args__ = (UniqueConstraint("tenant_id", name="uq_brand_kits_tenant"),)

    logo_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("assets.id", ondelete="SET NULL"),
        nullable=True,
    )
    qr_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("assets.id", ondelete="SET NULL"),
        nullable=True,
    )
    colors: Mapped[list] = mapped_column(JSONType, default=list)
    fonts: Mapped[list] = mapped_column(JSONType, default=list)
    updated_by: Mapped[str] = mapped_column(String(36), default="")


class ContentAssetRef(TenantScoped):
    __tablename__ = "content_asset_refs"
    __table_args__ = (
        UniqueConstraint(
            "content_id", "asset_id", "version", name="uq_content_asset_ref_version"
        ),
    )

    content_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("contents.id", ondelete="CASCADE"),
        index=True,
    )
    asset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("assets.id", ondelete="CASCADE"),
        index=True,
    )
    version: Mapped[int] = mapped_column(Integer)
```

- [ ] **Step 4: 写迁移**

```python
# backend/migrations/versions/b3a4c5d6e7f8_add_asset_tables.py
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
```

- [ ] **Step 5: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/test_asset_models.py -q`
Expected: 3 passed

- [ ] **Step 6: 迁移一致性检查**

Run: `cd backend && uv run alembic upgrade head`
Expected: 无错误（本机数据库已配置时）；若本机无数据库，改跑 `cd backend && uv run pytest tests/test_db.py -q`

- [ ] **Step 7: Commit**

```bash
git add backend/app/models/asset.py backend/migrations/versions/b3a4c5d6e7f8_add_asset_tables.py backend/tests/test_asset_models.py
git commit -m "feat(assets): add asset, tag, brand kit and reference tables"
```

---

### Task 2: 存储层 `assets/` 命名空间

**Files:**
- Modify: `backend/app/storage.py`
- Test: `backend/tests/test_storage.py`

**Interfaces:**
- Produces:
  - `StorageBackend.save_asset(tenant_id: str, name: str, data: bytes) -> str`（返回 `assets/{tenant_id}/{name}`）
  - `StorageBackend.read_asset(tenant_id: str, storage_key: str) -> bytes`
- Consumes: 现有 `LocalStorage` / `S3Storage` 的 save/read 原语。

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_storage.py` 追加：

```python
def test_local_storage_saves_and_reads_assets(tmp_path):
    storage = LocalStorage(tmp_path)
    key = storage.save_asset("t1", "a1.png", b"png-bytes")
    assert key == "assets/t1/a1.png"
    assert (tmp_path / "assets" / "t1" / "a1.png").read_bytes() == b"png-bytes"
    assert storage.read_asset("t1", key) == b"png-bytes"


def test_local_storage_rejects_other_tenant_asset_key(tmp_path):
    storage = LocalStorage(tmp_path)
    key = storage.save_asset("t1", "a1.png", b"x")
    with pytest.raises(StorageError):
        storage.read_asset("t2", key)
    with pytest.raises(StorageError):
        storage.save_asset("t1", "../evil.png", b"x")


def test_s3_storage_saves_assets_under_assets_prefix():
    client = FakeS3()
    storage = S3Storage(bucket="media", prefix="app", client=client)
    key = storage.save_asset("t1", "a1.png", b"x")
    assert key == "assets/t1/a1.png"
    assert "app/assets/t1/a1.png" in client.objects
    assert storage.read_asset("t1", key) == b"x"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_storage.py -q`
Expected: FAIL（`AttributeError: 'LocalStorage' object has no attribute 'save_asset'`）

- [ ] **Step 3: 实现存储方法**

在 `backend/app/storage.py` 顶部追加：

```python
_ASSET_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")


def _safe_asset_name(name: str) -> str:
    if not name or ".." in name or not _ASSET_NAME.fullmatch(name):
        raise StorageError("非法素材文件名")
    return name
```

给 `StorageBackend` 增加两个抽象方法：

```python
    @abstractmethod
    def save_asset(self, tenant_id: str, name: str, data: bytes) -> str: ...

    @abstractmethod
    def read_asset(self, tenant_id: str, storage_key: str) -> bytes: ...
```

`LocalStorage` 增加：

```python
    def save_asset(self, tenant_id: str, name: str, data: bytes) -> str:
        _safe_project_id(tenant_id)
        _safe_asset_name(name)
        self.save_bytes("assets", f"{tenant_id}/{name}", data)
        return f"assets/{tenant_id}/{name}"

    def read_asset(self, tenant_id: str, storage_key: str) -> bytes:
        _safe_project_id(tenant_id)
        prefix = f"assets/{tenant_id}/"
        if not storage_key.startswith(prefix):
            raise StorageError("非法素材路径")
        name = storage_key[len(prefix) :]
        _safe_asset_name(name)
        return self.read_bytes("assets", f"{tenant_id}/{name}")
```

`S3Storage` 增加：

```python
    def save_asset(self, tenant_id: str, name: str, data: bytes) -> str:
        _safe_project_id(tenant_id)
        _safe_asset_name(name)
        self.save_bytes("assets", f"{tenant_id}/{name}", data)
        return f"assets/{tenant_id}/{name}"

    def read_asset(self, tenant_id: str, storage_key: str) -> bytes:
        _safe_project_id(tenant_id)
        prefix = f"assets/{tenant_id}/"
        if not storage_key.startswith(prefix):
            raise StorageError("非法素材路径")
        name = storage_key[len(prefix) :]
        _safe_asset_name(name)
        return self.read_bytes("assets", f"{tenant_id}/{name}")
```

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/test_storage.py -q`
Expected: 全部通过

- [ ] **Step 5: Commit**

```bash
git add backend/app/storage.py backend/tests/test_storage.py
git commit -m "feat(assets): add tenant-scoped asset namespace to storage"
```

---

### Task 3: 素材纯函数（MIME、标签、签名、品牌套件校验、引用解析）

**Files:**
- Create: `backend/app/services/assets.py`
- Test: `backend/tests/test_assets_service.py`

**Interfaces:**
- Produces:
  - 常量 `ASSET_KINDS`, `MAX_ASSET_BYTES`, `SIGNED_URL_TTL`, `THUMB_SIZE`, `ALLOWED_MIME`
  - `mime_for_name(name) -> str | None`、`kind_for_mime(mime) -> str | None`
  - `safe_filename(name) -> str`、`normalize_tags(tags) -> list[str]`
  - `asset_ref(asset_id) -> str`、`parse_asset_refs(body) -> list[str]`
  - `sign_asset_ref(tenant_id, asset_id, exp) -> str`、`verify_asset_ref(...) -> bool`、`build_asset_url(tenant_id, asset_id, ttl=900) -> str`
  - `validate_brand_kit(colors, fonts) -> tuple[list[dict], list[dict]]`
  - `inspect_image(data) -> tuple[int, int, str, bytes]`（Task 4 实现，本任务先定义空壳会违反 TDD，故本任务只做非图片函数，`inspect_image` 放 Task 4）

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_assets_service.py
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.errors import AppError
from app.services.assets import (
    asset_ref,
    build_asset_url,
    kind_for_mime,
    mime_for_name,
    normalize_tags,
    parse_asset_refs,
    safe_filename,
    sign_asset_ref,
    validate_brand_kit,
    verify_asset_ref,
)


def test_mime_and_kind_lookup():
    assert mime_for_name("a.PNG") == "image/png"
    assert mime_for_name("a.png ") == "image/png"
    assert mime_for_name("a.svg") is None
    assert kind_for_mime("image/webp") == "image"
    assert kind_for_mime("video/mp4") == "video"
    assert kind_for_mime("audio/mpeg") == "audio"
    assert kind_for_mime("application/pdf") == "doc"
    assert kind_for_mime("text/html") is None
    assert kind_for_mime(None) is None


def test_safe_filename_strips_paths_and_controls():
    assert safe_filename("../目录/封面\x00.png") == "封面.png"
    assert safe_filename("") == "file"


def test_normalize_tags_lowercases_dedupes_and_limits():
    assert normalize_tags([" 产品  图 ", "产品 图", "LOGO", ""]) == ["产品 图", "logo"]
    many = [f"tag{i}" for i in range(30)]
    assert len(normalize_tags(many)) == 20
    assert normalize_tags(["x" * 40]) == ["x" * 32]


def test_asset_ref_roundtrip_and_parse():
    value = str(uuid.uuid4())
    body = (
        f"前言\n![图]({asset_ref(value)})\n"
        f"![重复]({asset_ref(value)})\n![坏](nm-asset:not-a-uuid)"
    )
    assert parse_asset_refs(body) == [value]


def test_asset_signature_verifies_and_expires():
    tenant, asset = "t1", str(uuid.uuid4())
    exp = int(datetime.now(UTC).timestamp()) + 60
    sig = sign_asset_ref(tenant, asset, exp)
    assert verify_asset_ref(tenant, asset, exp, sig)
    assert not verify_asset_ref("t2", asset, exp, sig)
    assert not verify_asset_ref(tenant, asset, exp + 60, sig)
    tampered = sig[:-1] + ("0" if sig[-1] != "0" else "1")
    assert not verify_asset_ref(tenant, asset, exp, tampered)
    assert not verify_asset_ref(tenant, asset, exp, sig, now=datetime.now(UTC) + timedelta(seconds=61))
    url = build_asset_url(tenant, asset, now=datetime(2026, 1, 1, tzinfo=UTC))
    assert url.startswith(f"/api/assets/files/signed?asset={asset}&exp=")


def test_validate_brand_kit_rejects_bad_colors_and_fonts():
    colors, fonts = validate_brand_kit(
        [{"name": "主色", "hex": "#2563EB"}],
        [{"role": "title", "family": "Source Han Sans", "fallback": "sans-serif"}],
    )
    assert colors[0]["hex"] == "#2563EB"
    assert fonts[0]["role"] == "title"
    with pytest.raises(AppError) as bad_color:
        validate_brand_kit([{"name": "x", "hex": "blue"}], [])
    assert bad_color.value.code == "invalid_brand_kit"
    with pytest.raises(AppError):
        validate_brand_kit([], [{"role": "logo", "family": "x"}])
    with pytest.raises(AppError):
        validate_brand_kit([{"name": str(i), "hex": "#000000"} for i in range(9)], [])
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_assets_service.py -q`
Expected: FAIL（`ModuleNotFoundError`）

- [ ] **Step 3: 实现纯函数**

```python
# backend/app/services/assets.py
"""素材库纯函数：类型判定、标签规范化、引用解析、签名、图片校验与品牌套件校验。"""

import hashlib
import hmac
import re
import uuid
from datetime import UTC, datetime
from typing import Iterable

from app.config import get_settings
from app.errors import AppError

ASSET_KINDS = ("image", "video", "audio", "doc")
MAX_ASSET_BYTES = 20 * 1024 * 1024
SIGNED_URL_TTL = 900
THUMB_SIZE = 320
MAX_TAGS = 20
MAX_TAG_LEN = 32

_EXT_MIME = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".mp4": "video/mp4",
    ".mp3": "audio/mpeg",
    ".pdf": "application/pdf",
}
ALLOWED_MIME = frozenset(_EXT_MIME.values())
_ASSET_REF_RE = re.compile(r"nm-asset:([0-9a-fA-F-]{36})")
_BAD_NAME_CHARS = re.compile(r"[\x00-\x1f\x7f/\\]")
_HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
_FONT_ROLES = {"title", "body"}


def mime_for_name(name: str) -> str | None:
    lowered = (name or "").strip().lower()
    for ext, mime in _EXT_MIME.items():
        if lowered.endswith(ext):
            return mime
    return None


def kind_for_mime(mime: str | None) -> str | None:
    if not mime:
        return None
    if mime.startswith("image/"):
        return "image"
    if mime == "video/mp4":
        return "video"
    if mime == "audio/mpeg":
        return "audio"
    if mime == "application/pdf":
        return "doc"
    return None


def safe_filename(name: str) -> str:
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    base = _BAD_NAME_CHARS.sub("", base).strip().strip(".")
    return (base or "file")[:200]


def normalize_tags(tags: Iterable[str]) -> list[str]:
    result: list[str] = []
    for raw in tags:
        tag = re.sub(r"\s+", " ", (raw or "").strip().lower())[:MAX_TAG_LEN]
        if tag and tag not in result:
            result.append(tag)
        if len(result) >= MAX_TAGS:
            break
    return result


def asset_ref(asset_id) -> str:
    return f"nm-asset:{asset_id}"


def parse_asset_refs(body: str) -> list[str]:
    values: list[str] = []
    for raw in _ASSET_REF_RE.findall(body or ""):
        try:
            value = str(uuid.UUID(raw))
        except ValueError:
            continue
        if value not in values:
            values.append(value)
    return values


def _asset_key() -> bytes:
    return hashlib.sha256(f"{get_settings().master_key}:asset-file".encode()).digest()


def sign_asset_ref(tenant_id: str, asset_id: str, exp: int) -> str:
    message = f"{tenant_id}\n{asset_id}\n{exp}".encode()
    return hmac.new(_asset_key(), message, hashlib.sha256).hexdigest()


def verify_asset_ref(
    tenant_id: str,
    asset_id: str,
    exp: int,
    sig: str,
    *,
    now: datetime | None = None,
) -> bool:
    current = now or datetime.now(UTC)
    if exp <= int(current.timestamp()):
        return False
    return hmac.compare_digest(
        sign_asset_ref(tenant_id, asset_id, exp).encode(), (sig or "").encode()
    )


def build_asset_url(
    tenant_id: str,
    asset_id: str,
    ttl: int = SIGNED_URL_TTL,
    *,
    now: datetime | None = None,
) -> str:
    current = now or datetime.now(UTC)
    exp = int(current.timestamp()) + ttl
    sig = sign_asset_ref(tenant_id, asset_id, exp)
    return f"/api/assets/files/signed?asset={asset_id}&exp={exp}&sig={sig}"


def validate_brand_kit(colors, fonts) -> tuple[list[dict], list[dict]]:
    if not isinstance(colors, list) or len(colors) > 8:
        raise AppError("invalid_brand_kit", "色板最多 8 个颜色", 400)
    clean_colors = []
    for item in colors:
        if not isinstance(item, dict):
            raise AppError("invalid_brand_kit", "色板格式不正确", 400)
        name = str(item.get("name", "")).strip()[:20]
        hex_value = str(item.get("hex", "")).strip()
        if not name or not _HEX_COLOR.fullmatch(hex_value):
            raise AppError("invalid_brand_kit", "色板需要名称与 #RRGGBB 颜色", 400)
        clean_colors.append({"name": name, "hex": hex_value})

    if not isinstance(fonts, list) or len(fonts) > 2:
        raise AppError("invalid_brand_kit", "字体最多两项（标题/正文）", 400)
    clean_fonts = []
    for item in fonts:
        if not isinstance(item, dict):
            raise AppError("invalid_brand_kit", "字体格式不正确", 400)
        role = str(item.get("role", "")).strip()
        family = str(item.get("family", "")).strip()
        fallback = str(item.get("fallback", "")).strip()
        if role not in _FONT_ROLES or not family or len(family) > 100:
            raise AppError("invalid_brand_kit", "字体角色或名称不合法", 400)
        clean_fonts.append(
            {"role": role, "family": family[:100], "fallback": fallback[:100]}
        )
    return clean_colors, clean_fonts
```

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/test_assets_service.py -q`
Expected: 6 passed

- [ ] **Step 5: Ruff**

Run: `cd backend && uv run ruff check app/services/assets.py tests/test_assets_service.py`
Expected: All checks passed

- [ ] **Step 6: Commit**

```bash
git add backend/app/services/assets.py backend/tests/test_assets_service.py
git commit -m "feat(assets): add mime, tag, reference and signing helpers"
```

### Task 4: 图片真实格式校验与缩略图

**Files:**
- Modify: `backend/app/services/assets.py`
- Modify: `backend/tests/test_assets_service.py`

**Interfaces:**
- Produces: `inspect_image(data: bytes) -> tuple[int, int, str, bytes]`（返回 `width, height, mime, thumb_jpeg`）
- Consumes: Pillow（已在依赖中，`pillow>=10.4`）、Task 3 的 `THUMB_SIZE` 与 `AppError`。

- [ ] **Step 1: 追加失败测试**

在 `backend/tests/test_assets_service.py` 顶部补导入，并追加两个用例：

```python
from io import BytesIO

import pytest
from PIL import Image

from app.services.assets import THUMB_SIZE, inspect_image


def _png(size=(40, 20)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, (10, 20, 30)).save(buf, format="PNG")
    return buf.getvalue()


def _bmp() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (10, 10), (1, 2, 3)).save(buf, format="BMP")
    return buf.getvalue()


def test_inspect_image_returns_dims_mime_and_jpeg_thumb():
    width, height, mime, thumb = inspect_image(_png((1024, 512)))
    assert (width, height, mime) == (1024, 512, "image/png")
    with Image.open(BytesIO(thumb)) as image:
        assert image.format == "JPEG"
        assert image.size == (THUMB_SIZE, THUMB_SIZE // 2)


def test_inspect_image_rejects_non_image_bytes():
    with pytest.raises(AppError) as err:
        inspect_image(b"not an image")
    assert err.value.code == "asset_type_unsupported"


def test_inspect_image_rejects_unsupported_real_format():
    with pytest.raises(AppError) as err:
        inspect_image(_bmp())
    assert err.value.code == "asset_type_unsupported"
    assert err.value.status == 415
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_assets_service.py -q`
Expected: FAIL（`ImportError: cannot import name 'inspect_image'`）

- [ ] **Step 3: 实现 `inspect_image`**

在 `backend/app/services/assets.py` 顶部追加导入：

```python
from io import BytesIO

from PIL import Image, UnidentifiedImageError
```

在文件末尾追加：

```python
_IMAGE_FORMATS = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
    "GIF": "image/gif",
}


def inspect_image(data: bytes) -> tuple[int, int, str, bytes]:
    try:
        with Image.open(BytesIO(data)) as probe:
            mime = _IMAGE_FORMATS.get((probe.format or "").upper())
            if mime is None:
                raise AppError(
                    "asset_type_unsupported", "仅支持 JPEG/PNG/WebP/GIF 图片", 415
                )
            probe.verify()
        with Image.open(BytesIO(data)) as image:
            width, height = image.size
            canvas = image.convert("RGB")
            canvas.thumbnail((THUMB_SIZE, THUMB_SIZE))
            thumb = BytesIO()
            canvas.save(thumb, format="JPEG", quality=85)
    except AppError:
        raise
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        OSError,
        SyntaxError,
        ValueError,
    ):
        raise AppError("asset_type_unsupported", "图片内容无法识别", 415) from None
    return width, height, mime, thumb.getvalue()
```

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/test_assets_service.py -q`
Expected: 8 passed

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/assets.py backend/tests/test_assets_service.py
git commit -m "feat(assets): validate image bytes and build jpeg thumbnails"
```

---

### Task 5: 素材 API 核心（上传/列表/用量/改名/软删除/引用）

**Files:**
- Create: `backend/app/api/assets.py`
- Modify: `backend/app/main.py`
- Test: `backend/tests/test_assets_api.py`

**Interfaces:**
- Consumes: Task 1 模型、Task 2 存储、Task 3 纯函数、Task 4 `inspect_image`；`get_storage` 以 `Depends` 注入（测试可覆盖）。
- Produces（后续任务依赖的路径与签名）:
  - `POST /api/assets`（multipart `file` + Form `title`/`tags`）→ `AssetOut`
  - `GET /api/assets?kind=&tag=&q=&sort=&page=&page_size=` → `{items, total, page, page_size}`
  - `GET /api/assets/usage` → `{total_size, count, by_kind}`
  - `PATCH /api/assets/{id}`（`title?`/`tags?`）→ `AssetOut`
  - `DELETE /api/assets/{id}` → 204（`deleted_at` 软删除）
  - `GET /api/assets/{id}/usage` → `{contents: [{id,title,version}], brand_kit: {logo,qr}}`
  - `AssetOut`：`id, kind, title, filename, mime, size, width, height, duration_ms, source, tags, preview_url, thumb_url, created_at, updated_at`
  - 错误码：`asset_too_large`(413)、`asset_type_unsupported`(415)、`asset_not_found`(404)、`asset_storage_failed`(500)

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_assets_api.py
from io import BytesIO

import pytest_asyncio
from PIL import Image

from app.main import app
from app.models.asset import Asset
from app.services.assets import MAX_ASSET_BYTES
from app.storage import LocalStorage, get_storage


def png(size=(4, 3)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, (200, 30, 90)).save(buf, format="PNG")
    return buf.getvalue()


@pytest_asyncio.fixture(autouse=True)
def asset_storage(tmp_path):
    storage = LocalStorage(tmp_path / "storage")
    app.dependency_overrides[get_storage] = lambda: storage
    yield storage
    app.dependency_overrides.pop(get_storage, None)


async def upload(client, *, filename="cover.png", data=None, **fields):
    return await client.post(
        "/api/assets",
        files={"file": (filename, data if data is not None else png(), "image/png")},
        data=fields,
    )


async def test_upload_image_returns_tags_and_signed_preview(client):
    resp = await upload(client, title="封面", tags="封面, 首图")
    assert resp.status_code == 201
    body = resp.json()
    assert body["kind"] == "image"
    assert (body["width"], body["height"]) == (4, 3)
    assert body["tags"] == ["封面", "首图"]
    assert body["preview_url"].startswith("/api/assets/files/signed?asset=")
    assert body["thumb_url"].endswith("thumb=1")


async def test_upload_rejects_oversize_and_unsupported(client):
    too_big = await upload(
        client, filename="big.png", data=b"0" * (MAX_ASSET_BYTES + 1)
    )
    assert too_big.status_code == 413
    assert too_big.json()["code"] == "asset_too_large"

    svg = await upload(client, filename="cover.svg", data=b"<svg/>")
    assert svg.status_code == 415
    assert svg.json()["code"] == "asset_type_unsupported"

    fake = await upload(client, filename="fake.png", data=b"not-an-image")
    assert fake.status_code == 415


async def test_list_filters_by_tag_query_and_kind(client):
    await upload(client, title="产品图", tags="产品")
    await upload(client, title="活动图", tags="活动")

    by_tag = (await client.get("/api/assets?tag=产品")).json()
    assert by_tag["total"] == 1
    assert by_tag["items"][0]["title"] == "产品图"

    by_q = (await client.get("/api/assets?q=活动")).json()
    assert by_q["total"] == 1

    no_video = (await client.get("/api/assets?kind=video")).json()
    assert no_video["total"] == 0

    everything = (await client.get("/api/assets")).json()
    assert everything["total"] == 2
    assert everything["page_size"] == 24


async def test_patch_updates_title_and_tags(client):
    asset = (await upload(client, title="旧标题", tags="a")).json()
    resp = await client.patch(
        f"/api/assets/{asset['id']}", json={"title": "新标题", "tags": ["A", "a", "B"]}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["title"] == "新标题"
    assert body["tags"] == ["a", "b"]


async def test_soft_delete_hides_asset(client):
    asset = (await upload(client, title="待删")).json()
    assert (await client.delete(f"/api/assets/{asset['id']}")).status_code == 204
    assert (await client.get("/api/assets")).json()["total"] == 0
    assert (
        await client.patch(f"/api/assets/{asset['id']}", json={"title": "x"})
    ).status_code == 404


async def test_usage_reports_size_and_kinds(client):
    await upload(client)
    await upload(client)
    usage = (await client.get("/api/assets/usage")).json()
    assert usage["count"] == 2
    assert usage["by_kind"] == {"image": 2}
    assert usage["total_size"] > 0


async def test_cross_tenant_asset_is_404(client, db_session):
    other = Asset(
        tenant_id="other",
        kind="image",
        title="别人的图",
        filename="x.png",
        mime="image/png",
        size=1,
        checksum="a" * 64,
        storage_key="assets/other/x.png",
    )
    db_session.add(other)
    await db_session.commit()
    resp = await client.patch(f"/api/assets/{other.id}", json={"title": "hack"})
    assert resp.status_code == 404
    assert resp.json()["code"] == "asset_not_found"


async def test_tag_filter_normalizes_case_and_space(client):
    await upload(client, title="品牌图", tags="Brand")
    by_tag = (await client.get("/api/assets?tag=BRAND")).json()
    assert by_tag["total"] == 1
    assert by_tag["items"][0]["title"] == "品牌图"


async def test_ref_usage_returns_contents_and_brand_kit_shape(client):
    asset = (await upload(client, title="引用图")).json()
    resp = await client.get(f"/api/assets/{asset['id']}/usage")
    assert resp.status_code == 200
    assert resp.json() == {
        "contents": [],
        "brand_kit": {"logo": False, "qr": False},
    }
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_assets_api.py -q`
Expected: FAIL（404，路由不存在）

- [ ] **Step 3: 实现 API**

```python
# backend/app/api/assets.py
import hashlib
import uuid
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.errors import AppError
from app.models.asset import Asset, AssetTag, BrandKit, ContentAssetRef
from app.models.project import Content
from app.models.user import User
from app.permissions import editor_access, viewer_access
from app.services.assets import (
    ALLOWED_MIME,
    ASSET_KINDS,
    MAX_ASSET_BYTES,
    build_asset_url,
    inspect_image,
    kind_for_mime,
    mime_for_name,
    normalize_tags,
    safe_filename,
)
from app.services.audit import record
from app.storage import (
    StorageBackend,
    StorageError,
    StorageNotFound,
    get_storage,
)

router = APIRouter(prefix="/assets", tags=["assets"])

_MIME_EXT = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "video/mp4": ".mp4",
    "audio/mpeg": ".mp3",
    "application/pdf": ".pdf",
}
_LIST_SORTS = {"created_desc", "created_asc"}


class AssetOut(BaseModel):
    id: str
    kind: str
    title: str
    filename: str
    mime: str
    size: int
    width: int | None
    height: int | None
    duration_ms: int | None
    source: str
    tags: list[str]
    preview_url: str | None
    thumb_url: str | None
    created_at: datetime
    updated_at: datetime


class AssetListOut(BaseModel):
    items: list[AssetOut]
    total: int
    page: int
    page_size: int


class AssetUsageOut(BaseModel):
    total_size: int
    count: int
    by_kind: dict[str, int]


class AssetUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=200)
    tags: list[str] | None = None


class ContentUsageOut(BaseModel):
    id: str
    title: str
    version: int


class AssetRefUsageOut(BaseModel):
    contents: list[ContentUsageOut]
    brand_kit: dict[str, bool]


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _asset_out(row: Asset, tags: list[str]) -> AssetOut:
    preview = (
        build_asset_url(row.tenant_id, str(row.id)) if row.kind == "image" else None
    )
    thumb = f"{preview}&thumb=1" if preview and row.thumb_key else None
    return AssetOut(
        id=str(row.id),
        kind=row.kind,
        title=row.title,
        filename=row.filename,
        mime=row.mime,
        size=row.size,
        width=row.width,
        height=row.height,
        duration_ms=row.duration_ms,
        source=row.source,
        tags=tags,
        preview_url=preview,
        thumb_url=thumb,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _tags_for(
    session: AsyncSession, asset_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[str]]:
    if not asset_ids:
        return {}
    rows = (
        await session.execute(
            select(AssetTag.asset_id, AssetTag.tag)
            .where(AssetTag.asset_id.in_(asset_ids))
            .order_by(AssetTag.tag)
        )
    ).all()
    result: dict[uuid.UUID, list[str]] = {}
    for asset_id, tag in rows:
        result.setdefault(asset_id, []).append(tag)
    return result


async def _owned_asset(session: AsyncSession, asset_id: str, user: User) -> Asset:
    try:
        parsed = uuid.UUID(asset_id)
    except (ValueError, TypeError):
        raise AppError("asset_not_found", "素材不存在", 404) from None
    query = select(Asset).where(
        Asset.id == parsed,
        Asset.tenant_id == user.tenant_id,
        Asset.deleted_at.is_(None),
    )
    row = (await session.execute(query)).scalar_one_or_none()
    if row is None:
        raise AppError("asset_not_found", "素材不存在", 404)
    return row


def _verify_payload(
    data: bytes, declared: str
) -> tuple[str, int | None, int | None, bytes | None]:
    if declared.startswith("image/"):
        width, height, mime, thumb = inspect_image(data)
        if mime != declared:
            raise AppError("asset_type_unsupported", "图片格式与扩展名不一致", 415)
        return mime, width, height, thumb
    if declared == "application/pdf" and not data.startswith(b"%PDF-"):
        raise AppError("asset_type_unsupported", "文件内容与类型不符", 415)
    if declared == "video/mp4" and data[4:8] != b"ftyp":
        raise AppError("asset_type_unsupported", "文件内容与类型不符", 415)
    if declared == "audio/mpeg" and not (
        data[:3] == b"ID3" or (len(data) >= 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0)
    ):
        raise AppError("asset_type_unsupported", "文件内容与类型不符", 415)
    return declared, None, None, None


@router.post("", response_model=AssetOut, status_code=201)
async def upload_asset(
    request: Request,
    file: UploadFile = File(...),  # noqa: B008
    title: str = Form(default=""),  # noqa: B008
    tags: str = Form(default=""),  # noqa: B008
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
    storage: Annotated[StorageBackend, Depends(get_storage)],
) -> AssetOut:
    data = await file.read(MAX_ASSET_BYTES + 1)
    if len(data) > MAX_ASSET_BYTES:
        raise AppError("asset_too_large", "素材不能超过 20MB", 413)
    filename = safe_filename(file.filename or "file")
    declared = mime_for_name(filename)
    if declared is None or declared not in ALLOWED_MIME or not data:
        raise AppError("asset_type_unsupported", "不支持的素材类型", 415)
    mime, width, height, thumb = _verify_payload(data, declared)
    kind = kind_for_mime(mime)
    if kind is None:
        raise AppError("asset_type_unsupported", "不支持的素材类型", 415)

    asset_id = uuid.uuid4()
    try:
        storage_key = storage.save_asset(
            user.tenant_id, f"{asset_id.hex}{_MIME_EXT[mime]}", data
        )
        thumb_key = (
            storage.save_asset(
                user.tenant_id, f"{asset_id.hex}.thumb.jpg", thumb
            )
            if thumb
            else None
        )
    except (StorageError, OSError):
        raise AppError("asset_storage_failed", "素材保存失败", 500) from None

    clean_title = (title or "").strip()[:200] or PurePosixPath(filename).stem[:200] or "素材"
    clean_tags = normalize_tags(tags.split(",")) if tags else []
    asset = Asset(
        id=asset_id,
        tenant_id=user.tenant_id,
        kind=kind,
        title=clean_title,
        filename=filename,
        mime=mime,
        size=len(data),
        checksum=hashlib.sha256(data).hexdigest(),
        storage_key=storage_key,
        thumb_key=thumb_key,
        width=width,
        height=height,
        source="upload",
        created_by=str(user.id),
    )
    session.add(asset)
    await session.flush()
    session.add_all([AssetTag(asset_id=asset.id, tag=tag) for tag in clean_tags])
    await record(
        session,
        tenant_id=user.tenant_id,
        action="asset.upload",
        actor=user,
        resource_type="asset",
        resource_id=str(asset.id),
        detail={"kind": kind, "mime": mime, "size": len(data), "title": clean_title},
        request=request,
    )
    await session.commit()
    await session.refresh(asset)
    return _asset_out(asset, clean_tags)


@router.get("", response_model=AssetListOut)
async def list_assets(
    kind: str | None = Query(default=None),
    tag: str | None = Query(default=None),
    q: str | None = Query(default=None),
    sort: str = Query(default="created_desc"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=24, ge=1, le=60),
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> AssetListOut:
    if kind and kind not in ASSET_KINDS:
        raise AppError("invalid_kind", "素材类型不支持", 400)
    if sort not in _LIST_SORTS:
        raise AppError("invalid_sort", "排序参数不合法", 400)

    conditions = [Asset.tenant_id == user.tenant_id, Asset.deleted_at.is_(None)]
    if kind:
        conditions.append(Asset.kind == kind)
    if tag and tag.strip():
        wanted = normalize_tags([tag])
        if wanted:
            conditions.append(
                Asset.id.in_(select(AssetTag.asset_id).where(AssetTag.tag == wanted[0]))
            )
    if q and q.strip():
        pattern = f"%{_escape_like(q.strip())}%"
        conditions.append(
            or_(
                Asset.title.ilike(pattern, escape="\\"),
                Asset.filename.ilike(pattern, escape="\\"),
            )
        )

    total = (
        await session.execute(select(func.count(Asset.id)).where(*conditions))
    ).scalar_one()
    order = Asset.created_at.desc() if sort == "created_desc" else Asset.created_at.asc()
    rows = (
        (
            await session.execute(
                select(Asset)
                .where(*conditions)
                .order_by(order, Asset.id)
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        )
        .scalars()
        .all()
    )
    tags = await _tags_for(session, [row.id for row in rows])
    return AssetListOut(
        items=[_asset_out(row, tags.get(row.id, [])) for row in rows],
        total=int(total),
        page=page,
        page_size=page_size,
    )


@router.get("/usage", response_model=AssetUsageOut)
async def asset_usage(
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> AssetUsageOut:
    rows = (
        await session.execute(
            select(
                Asset.kind,
                func.count(Asset.id),
                func.coalesce(func.sum(Asset.size), 0),
            )
            .where(Asset.tenant_id == user.tenant_id, Asset.deleted_at.is_(None))
            .group_by(Asset.kind)
        )
    ).all()
    return AssetUsageOut(
        total_size=sum(int(size) for _, _, size in rows),
        count=sum(int(count) for _, count, _ in rows),
        by_kind={kind: int(count) for kind, count, _ in rows},
    )


@router.patch("/{asset_id}", response_model=AssetOut)
async def update_asset(
    asset_id: str,
    payload: AssetUpdate,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> AssetOut:
    asset = await _owned_asset(session, asset_id, user)
    if payload.title is not None and payload.title.strip():
        asset.title = payload.title.strip()[:200]
    if payload.tags is not None:
        tags = normalize_tags(payload.tags)
        await session.execute(delete(AssetTag).where(AssetTag.asset_id == asset.id))
        session.add_all([AssetTag(asset_id=asset.id, tag=tag) for tag in tags])
    else:
        tags = (await _tags_for(session, [asset.id])).get(asset.id, [])
    await record(
        session,
        tenant_id=user.tenant_id,
        action="asset.update",
        actor=user,
        resource_type="asset",
        resource_id=str(asset.id),
        detail={"title": asset.title, "tags": tags},
        request=request,
    )
    await session.commit()
    await session.refresh(asset)
    return _asset_out(asset, tags)


@router.delete("/{asset_id}", status_code=204)
async def delete_asset(
    asset_id: str,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> Response:
    asset = await _owned_asset(session, asset_id, user)
    asset.deleted_at = datetime.now(UTC)
    await record(
        session,
        tenant_id=user.tenant_id,
        action="asset.delete",
        actor=user,
        resource_type="asset",
        resource_id=str(asset.id),
        detail={"kind": asset.kind, "title": asset.title},
        request=request,
    )
    await session.commit()
    return Response(status_code=204)


@router.get("/{asset_id}/usage", response_model=AssetRefUsageOut)
async def asset_ref_usage(
    asset_id: str,
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> AssetRefUsageOut:
    asset = await _owned_asset(session, asset_id, user)
    rows = (
        await session.execute(
            select(
                ContentAssetRef.content_id, func.max(ContentAssetRef.version)
            )
            .where(
                ContentAssetRef.asset_id == asset.id,
                ContentAssetRef.tenant_id == user.tenant_id,
            )
            .group_by(ContentAssetRef.content_id)
        )
    ).all()
    titles: dict[uuid.UUID, str] = {}
    if rows:
        titles = dict(
            (
                await session.execute(
                    select(Content.id, Content.title).where(
                        Content.id.in_([content_id for content_id, _ in rows])
                    )
                )
            ).all()
        )
    kit = (
        await session.execute(
            select(BrandKit).where(BrandKit.tenant_id == user.tenant_id)
        )
    ).scalar_one_or_none()
    return AssetRefUsageOut(
        contents=[
            ContentUsageOut(
                id=str(content_id),
                title=titles.get(content_id, ""),
                version=int(version),
            )
            for content_id, version in rows
        ],
        brand_kit={
            "logo": bool(kit and kit.logo_asset_id == asset.id),
            "qr": bool(kit and kit.qr_asset_id == asset.id),
        },
    )
```

- [ ] **Step 4: 注册路由**

在 `backend/app/main.py` 的 `from app.api import ...` 中加入 `assets`，并在 `app.include_router(analytics.router, prefix="/api")` 前插入：

```python
app.include_router(assets.router, prefix="/api")
```

- [ ] **Step 5: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/test_assets_api.py -q`
Expected: 9 passed

- [ ] **Step 6: Ruff**

Run: `cd backend && uv run ruff check app/api/assets.py tests/test_assets_api.py app/services/assets.py`
Expected: All checks passed

- [ ] **Step 7: Commit**

```bash
git add backend/app/api/assets.py backend/app/main.py backend/tests/test_assets_api.py
git commit -m "feat(assets): add upload, listing, usage and soft-delete endpoints"
```

### Task 6: 签名文件、登录预览与批量预览 URL

**Files:**
- Modify: `backend/app/api/assets.py`
- Modify: `backend/tests/test_assets_api.py`

**Interfaces:**
- Produces:
  - `GET /api/assets/files/signed?asset=&exp=&sig=&thumb=0|1`（公开，HMAC 校验，按素材所属租户校验）
  - `GET /api/assets/{id}/file?thumb=0|1`（viewer+）
  - `GET /api/assets/{id}/download`（viewer+，`Content-Disposition: attachment`）
  - `POST /api/assets/preview-urls`（viewer+，`{refs: [≤50]}` → `{urls: {ref: signed_url}}`）
- Consumes: Task 3 `verify_asset_ref` / `build_asset_url`；Task 2 `read_asset`。

- [ ] **Step 1: 追加失败测试**

在 `backend/tests/test_assets_api.py` 顶部补导入：

```python
import uuid
from urllib.parse import unquote

from httpx import ASGITransport, AsyncClient

from app.deps import get_current_user
```

追加用例：

```python
async def test_signed_preview_url_serves_file_without_login(client):
    data = png()
    asset = (await upload(client, data=data)).json()
    app.dependency_overrides.pop(get_current_user, None)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as anon:
        resp = await anon.get(asset["preview_url"])
    assert resp.status_code == 200
    assert resp.content == data
    assert resp.headers["content-type"] == "image/png"
    assert resp.headers["x-content-type-options"] == "nosniff"


async def test_signed_url_rejects_bad_signature_and_expiry(client):
    asset = (await upload(client)).json()
    sigless, sig = asset["preview_url"].rsplit("sig=", 1)
    tampered = f"{sigless}sig={'0' * len(sig)}"
    assert (await client.get(tampered)).status_code == 403

    expired = f"/api/assets/files/signed?asset={asset['id']}&exp=1&sig=00"
    assert (await client.get(expired)).status_code == 403


async def test_signed_thumb_returns_jpeg(client):
    asset = (await upload(client)).json()
    resp = await client.get(asset["thumb_url"])
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/jpeg"
    assert resp.content.startswith(b"\xff\xd8")


async def test_authenticated_file_and_download(client):
    asset = (await upload(client)).json()
    served = await client.get(f"/api/assets/{asset['id']}/file")
    assert served.status_code == 200
    assert served.headers["content-type"] == "image/png"

    download = await client.get(f"/api/assets/{asset['id']}/download")
    assert download.status_code == 200
    disposition = unquote(download.headers["content-disposition"])
    assert disposition.startswith("attachment;")
    assert "cover.png" in disposition


async def test_preview_urls_batch_maps_refs(client):
    asset = (await upload(client)).json()
    good = f"nm-asset:{asset['id']}"
    missing = f"nm-asset:{uuid.uuid4()}"
    resp = await client.post("/api/assets/preview-urls", json={"refs": [good, missing]})
    assert resp.status_code == 200
    urls = resp.json()["urls"]
    assert set(urls) == {good}
    assert urls[good].startswith("/api/assets/files/signed?asset=")


async def test_preview_urls_scope_to_tenant_and_skip_deleted(client, db_session):
    live = (await upload(client, title="本租户")).json()
    foreign = Asset(
        tenant_id="other",
        kind="image",
        title="别人的图",
        filename="x.png",
        mime="image/png",
        size=1,
        checksum="a" * 64,
        storage_key="assets/other/x.png",
    )
    db_session.add(foreign)
    await db_session.commit()
    deleted = (await upload(client, title="待删")).json()
    await client.delete(f"/api/assets/{deleted['id']}")

    refs = [
        f"nm-asset:{live['id']}",
        f"nm-asset:{foreign.id}",
        f"nm-asset:{deleted['id']}",
    ]
    resp = await client.post("/api/assets/preview-urls", json={"refs": refs})
    assert resp.status_code == 200
    assert set(resp.json()["urls"]) == {f"nm-asset:{live['id']}"}


async def test_file_endpoints_require_login(client):
    asset = (await upload(client)).json()
    app.dependency_overrides.pop(get_current_user, None)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as anon:
        assert (await anon.get(f"/api/assets/{asset['id']}/file")).status_code == 401
        assert (
            await anon.get(f"/api/assets/{asset['id']}/download")
        ).status_code == 401
        assert (
            await anon.post(
                "/api/assets/preview-urls", json={"refs": ["nm-asset:x"]}
            )
        ).status_code == 401
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_assets_api.py -q`
Expected: 新增用例 FAIL（404）

- [ ] **Step 3: 实现文件与预览端点**

在 `backend/app/api/assets.py` 顶部补导入：

```python
from urllib.parse import quote
```

并在 `app.services.assets` 导入列表中加入 `verify_asset_ref`。

在文件末尾追加：

```python
class PreviewRefsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refs: list[str] = Field(min_length=1, max_length=50)


class PreviewUrlsOut(BaseModel):
    urls: dict[str, str]


async def _public_asset(session: AsyncSession, asset_id: str) -> Asset:
    try:
        parsed = uuid.UUID(asset_id)
    except (ValueError, TypeError):
        raise AppError("asset_not_found", "素材不存在", 404) from None
    row = (
        await session.execute(
            select(Asset).where(Asset.id == parsed, Asset.deleted_at.is_(None))
        )
    ).scalar_one_or_none()
    if row is None:
        raise AppError("asset_not_found", "素材不存在", 404)
    return row


def _file_response(
    storage: StorageBackend,
    tenant_id: str,
    storage_key: str,
    mime: str,
    *,
    cache: str,
) -> Response:
    try:
        data = storage.read_asset(tenant_id, storage_key)
    except StorageNotFound:
        raise AppError("asset_not_found", "素材文件不存在", 404) from None
    except StorageError:
        raise AppError("asset_storage_failed", "素材读取失败", 500) from None
    return Response(
        content=data,
        media_type=mime,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": cache,
        },
    )


@router.get("/files/signed")
async def signed_asset_file(
    asset: str,
    exp: int,
    sig: str,
    storage: Annotated[StorageBackend, Depends(get_storage)],
    thumb: int = Query(default=0, ge=0, le=1),
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> Response:
    row = await _public_asset(session, asset)
    if not verify_asset_ref(row.tenant_id, str(row.id), exp, sig):
        raise AppError("asset_signature_invalid", "素材链接无效或已过期", 403)
    use_thumb = bool(thumb and row.thumb_key)
    return _file_response(
        storage,
        row.tenant_id,
        row.thumb_key if use_thumb else row.storage_key,
        "image/jpeg" if use_thumb else row.mime,
        cache="private, max-age=900",
    )


@router.get("/{asset_id}/file")
async def asset_file(
    asset_id: str,
    storage: Annotated[StorageBackend, Depends(get_storage)],
    thumb: int = Query(default=0, ge=0, le=1),
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> Response:
    row = await _owned_asset(session, asset_id, user)
    use_thumb = bool(thumb and row.thumb_key)
    return _file_response(
        storage,
        row.tenant_id,
        row.thumb_key if use_thumb else row.storage_key,
        "image/jpeg" if use_thumb else row.mime,
        cache="private, max-age=300",
    )


@router.get("/{asset_id}/download")
async def download_asset(
    asset_id: str,
    storage: Annotated[StorageBackend, Depends(get_storage)],
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> Response:
    row = await _owned_asset(session, asset_id, user)
    try:
        data = storage.read_asset(row.tenant_id, row.storage_key)
    except StorageNotFound:
        raise AppError("asset_not_found", "素材文件不存在", 404) from None
    except (StorageError, OSError):
        raise AppError("asset_storage_failed", "素材读取失败", 500) from None
    ext = _MIME_EXT.get(row.mime, "")
    header = (
        f'attachment; filename="asset{ext}"; '
        f"filename*=UTF-8''{quote(row.filename, safe='')}"
    )
    return Response(
        content=data,
        media_type=row.mime,
        headers={
            "Content-Disposition": header,
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/preview-urls", response_model=PreviewUrlsOut)
async def preview_urls(
    payload: PreviewRefsIn,
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> PreviewUrlsOut:
    wanted: dict[uuid.UUID, str] = {}
    for ref in payload.refs:
        raw = ref[len("nm-asset:") :] if ref.startswith("nm-asset:") else ref
        try:
            parsed = uuid.UUID(raw)
        except (ValueError, TypeError):
            continue
        wanted[parsed] = ref
    if not wanted:
        return PreviewUrlsOut(urls={})
    rows = (
        (
            await session.execute(
                select(Asset).where(
                    Asset.id.in_(list(wanted)),
                    Asset.tenant_id == user.tenant_id,
                    Asset.deleted_at.is_(None),
                    Asset.kind == "image",
                )
            )
        )
        .scalars()
        .all()
    )
    return PreviewUrlsOut(
        urls={
            wanted[row.id]: build_asset_url(row.tenant_id, str(row.id)) for row in rows
        }
    )
```

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/test_assets_api.py -q`
Expected: 16 passed

- [ ] **Step 5: 回归已有审稿文件测试（同用 `get_storage`）**

Run: `cd backend && uv run pytest tests/test_review_public.py -q`
Expected: 全部通过

- [ ] **Step 6: Commit**

```bash
git add backend/app/api/assets.py backend/tests/test_assets_api.py
git commit -m "feat(assets): serve signed, thumbnail and download files"
```

---

### Task 7: 品牌套件 API

**Files:**
- Create: `backend/app/api/brand_kit.py`
- Modify: `backend/app/main.py`
- Test: `backend/tests/test_brand_kit.py`

**Interfaces:**
- Produces:
  - `GET /api/brand-kit`（viewer+）→ `{logo_asset_id, qr_asset_id, colors, fonts, updated_by}`，无记录时返回空套件
  - `PUT /api/brand-kit`（admin+）→ 同上；校验 `validate_brand_kit`，Logo/二维码必须是本租户未删除图片素材
- Consumes: Task 1 `BrandKit`、Task 3 `validate_brand_kit`、审计 `brand_kit.update`。

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_brand_kit.py
import uuid
from datetime import UTC, datetime
from io import BytesIO

import pytest_asyncio
from PIL import Image

from app.deps import get_current_user
from app.main import app
from app.models.asset import Asset
from app.models.base import DEFAULT_TENANT_ID
from app.models.user import User
from app.storage import LocalStorage, get_storage


def png() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (2, 2), (1, 2, 3)).save(buf, format="PNG")
    return buf.getvalue()


@pytest_asyncio.fixture(autouse=True)
def asset_storage(tmp_path):
    storage = LocalStorage(tmp_path / "storage")
    app.dependency_overrides[get_storage] = lambda: storage
    yield storage
    app.dependency_overrides.pop(get_storage, None)


async def _image_asset(client) -> dict:
    resp = await client.post(
        "/api/assets", files={"file": ("logo.png", png(), "image/png")}
    )
    return resp.json()


async def test_brand_kit_defaults_to_empty(client):
    resp = await client.get("/api/brand-kit")
    assert resp.status_code == 200
    assert resp.json() == {
        "logo_asset_id": None,
        "qr_asset_id": None,
        "colors": [],
        "fonts": [],
        "updated_by": "",
    }


async def test_put_then_get_brand_kit(client):
    asset = await _image_asset(client)
    payload = {
        "logo_asset_id": asset["id"],
        "qr_asset_id": None,
        "colors": [{"name": "主色", "hex": "#2563EB"}],
        "fonts": [{"role": "title", "family": "Source Han Sans"}],
    }
    resp = await client.put("/api/brand-kit", json=payload)
    assert resp.status_code == 200
    body = resp.json()
    assert body["logo_asset_id"] == asset["id"]
    assert body["colors"][0]["hex"] == "#2563EB"
    again = (await client.get("/api/brand-kit")).json()
    assert again["fonts"][0]["role"] == "title"
    assert again["updated_by"]


async def test_put_rejects_bad_color_and_foreign_asset(client):
    bad = await client.put(
        "/api/brand-kit", json={"colors": [{"name": "x", "hex": "blue"}]}
    )
    assert bad.status_code == 400
    assert bad.json()["code"] == "invalid_brand_kit"

    foreign = await client.put(
        "/api/brand-kit", json={"logo_asset_id": str(uuid.uuid4())}
    )
    assert foreign.status_code == 404
    assert foreign.json()["code"] == "asset_not_found"


async def test_viewer_cannot_update_brand_kit(client):
    original = app.dependency_overrides[get_current_user]
    viewer = User(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        email="viewer@local",
        password_hash="x",
        display_name="Viewer",
        role="viewer",
        is_active=True,
        must_change_password=False,
        is_platform_admin=False,
        token_version=0,
    )
    app.dependency_overrides[get_current_user] = lambda: viewer
    try:
        resp = await client.put("/api/brand-kit", json={"colors": []})
        assert resp.status_code == 403
        assert (await client.get("/api/brand-kit")).status_code == 200
    finally:
        app.dependency_overrides[get_current_user] = original


async def test_logo_must_be_live_tenant_image(client, db_session):
    base = {"title": "素材", "filename": "x.png", "size": 1, "source": "upload"}
    foreign = Asset(
        tenant_id="other",
        kind="image",
        mime="image/png",
        checksum="a" * 64,
        storage_key="assets/other/x.png",
        **base,
    )
    document = Asset(
        tenant_id=DEFAULT_TENANT_ID,
        kind="pdf",
        mime="application/pdf",
        checksum="b" * 64,
        storage_key="assets/default/d.pdf",
        **base,
    )
    deleted = Asset(
        tenant_id=DEFAULT_TENANT_ID,
        kind="image",
        mime="image/png",
        checksum="c" * 64,
        storage_key="assets/default/old.png",
        deleted_at=datetime.now(UTC),
        **base,
    )
    db_session.add_all([foreign, document, deleted])
    await db_session.commit()
    for asset_id in (foreign.id, document.id, deleted.id):
        resp = await client.put("/api/brand-kit", json={"logo_asset_id": str(asset_id)})
        assert resp.status_code == 404
        assert resp.json()["code"] == "asset_not_found"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_brand_kit.py -q`
Expected: FAIL（404）

- [ ] **Step 3: 实现品牌套件 API**

```python
# backend/app/api/brand_kit.py
import uuid

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.errors import AppError
from app.models.asset import Asset, BrandKit
from app.models.user import User
from app.permissions import admin_access, viewer_access
from app.services.assets import validate_brand_kit
from app.services.audit import record

router = APIRouter(prefix="/brand-kit", tags=["assets"])


class BrandKitOut(BaseModel):
    logo_asset_id: str | None
    qr_asset_id: str | None
    colors: list[dict]
    fonts: list[dict]
    updated_by: str


class BrandKitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    logo_asset_id: str | None = None
    qr_asset_id: str | None = None
    colors: list[dict] = Field(default_factory=list)
    fonts: list[dict] = Field(default_factory=list)


def _kit_out(row: BrandKit | None) -> BrandKitOut:
    if row is None:
        return BrandKitOut(
            logo_asset_id=None, qr_asset_id=None, colors=[], fonts=[], updated_by=""
        )
    return BrandKitOut(
        logo_asset_id=str(row.logo_asset_id) if row.logo_asset_id else None,
        qr_asset_id=str(row.qr_asset_id) if row.qr_asset_id else None,
        colors=row.colors or [],
        fonts=row.fonts or [],
        updated_by=row.updated_by,
    )


async def _image_asset(
    session: AsyncSession, asset_id: str | None, tenant_id: str
) -> uuid.UUID | None:
    if not asset_id:
        return None
    try:
        parsed = uuid.UUID(asset_id)
    except (ValueError, TypeError):
        raise AppError("asset_not_found", "素材不存在", 404) from None
    row = (
        await session.execute(
            select(Asset).where(
                Asset.id == parsed,
                Asset.tenant_id == tenant_id,
                Asset.kind == "image",
                Asset.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise AppError("asset_not_found", "素材不存在", 404)
    return row.id


@router.get("", response_model=BrandKitOut)
async def get_brand_kit(
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> BrandKitOut:
    row = (
        await session.execute(
            select(BrandKit).where(BrandKit.tenant_id == user.tenant_id)
        )
    ).scalar_one_or_none()
    return _kit_out(row)


@router.put("", response_model=BrandKitOut)
async def put_brand_kit(
    payload: BrandKitIn,
    request: Request,
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> BrandKitOut:
    colors, fonts = validate_brand_kit(payload.colors, payload.fonts)
    logo_id = await _image_asset(session, payload.logo_asset_id, user.tenant_id)
    qr_id = await _image_asset(session, payload.qr_asset_id, user.tenant_id)

    row = (
        await session.execute(
            select(BrandKit).where(BrandKit.tenant_id == user.tenant_id)
        )
    ).scalar_one_or_none()
    if row is None:
        row = BrandKit(tenant_id=user.tenant_id)
        session.add(row)
    row.logo_asset_id = logo_id
    row.qr_asset_id = qr_id
    row.colors = colors
    row.fonts = fonts
    row.updated_by = str(user.id)
    await session.flush()
    await record(
        session,
        tenant_id=user.tenant_id,
        action="brand_kit.update",
        actor=user,
        resource_type="brand_kit",
        resource_id=str(row.id),
        detail={
            "colors": len(colors),
            "fonts": len(fonts),
            "has_logo": bool(logo_id),
            "has_qr": bool(qr_id),
        },
        request=request,
    )
    await session.commit()
    await session.refresh(row)
    return _kit_out(row)
```

- [ ] **Step 4: 注册路由**

在 `backend/app/main.py` 的 `from app.api import ...` 中加入 `brand_kit`，并在 `app.include_router(billing.router, prefix="/api")` 后插入：

```python
app.include_router(brand_kit.router, prefix="/api")
```

- [ ] **Step 5: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/test_brand_kit.py -q`
Expected: 5 passed

- [ ] **Step 6: Commit**

```bash
git add backend/app/api/brand_kit.py backend/app/main.py backend/tests/test_brand_kit.py
git commit -m "feat(assets): add tenant brand kit endpoint"
```

### Task 8: 正文引用追踪

**Files:**
- Create: `backend/app/services/asset_refs.py`
- Modify: `backend/app/api/projects.py`
- Test: `backend/tests/test_asset_refs.py`

**Interfaces:**
- Produces: `sync_content_asset_refs(session, *, tenant_id, content_id, version, body) -> list[uuid.UUID]`
- Consumes: Task 3 `parse_asset_refs`、Task 1 `ContentAssetRef`；在 `create_content` 与 `create_version` 落库前调用。

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_asset_refs.py
import uuid
from datetime import UTC, datetime
from io import BytesIO

import pytest_asyncio
from PIL import Image
from sqlalchemy import func, select

from app.api import projects as projects_api
from app.main import app
from app.models.asset import Asset, ContentAssetRef
from app.models.base import DEFAULT_TENANT_ID
from app.storage import LocalStorage, get_storage


def png() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (2, 2), (1, 2, 3)).save(buf, format="PNG")
    return buf.getvalue()


@pytest_asyncio.fixture(autouse=True)
def asset_storage(tmp_path):
    storage = LocalStorage(tmp_path / "storage")
    app.dependency_overrides[get_storage] = lambda: storage
    yield storage
    app.dependency_overrides.pop(get_storage, None)


async def _upload(client) -> dict:
    resp = await client.post(
        "/api/assets", files={"file": ("cover.png", png(), "image/png")}
    )
    return resp.json()


async def _content(client, body: str) -> dict:
    project = (
        await client.post("/api/projects", json={"title": "素材引用"})
    ).json()
    resp = await client.post(
        f"/api/projects/{project['id']}/contents",
        json={"platform": "wechat", "title": "引用", "body": body},
    )
    return resp.json()


async def test_content_creation_records_asset_ref(client):
    asset = await _upload(client)
    content = await _content(client, f"你好\n![封面](nm-asset:{asset['id']})")
    usage = (await client.get(f"/api/assets/{asset['id']}/usage")).json()
    assert usage["contents"] == [
        {"id": content["id"], "title": "引用", "version": 1}
    ]
    assert usage["brand_kit"] == {"logo": False, "qr": False}


async def test_new_version_advances_ref_version(client):
    asset = await _upload(client)
    content = await _content(client, f"![封面](nm-asset:{asset['id']})")
    resp = await client.post(
        f"/api/contents/{content['id']}/versions",
        json={"title": "引用", "body": f"改稿\n![封面](nm-asset:{asset['id']})"},
    )
    assert resp.status_code == 201
    usage = (await client.get(f"/api/assets/{asset['id']}/usage")).json()
    assert usage["contents"][0]["version"] == 2


async def test_unknown_and_foreign_refs_are_ignored(client, db_session):
    other = Asset(
        tenant_id="other",
        kind="image",
        title="别人的图",
        filename="x.png",
        mime="image/png",
        size=1,
        checksum="a" * 64,
        storage_key="assets/other/x.png",
    )
    db_session.add(other)
    await db_session.commit()
    unknown = uuid.uuid4()
    await _content(
        client, f"![a](nm-asset:{unknown})\n![b](nm-asset:{other.id})"
    )
    count = (
        await db_session.execute(select(func.count()).select_from(ContentAssetRef))
    ).scalar_one()
    assert count == 0


async def test_deleted_asset_ref_is_ignored(client, db_session):
    deleted = Asset(
        tenant_id=DEFAULT_TENANT_ID,
        kind="image",
        title="已删",
        filename="old.png",
        mime="image/png",
        size=1,
        checksum="d" * 64,
        storage_key="assets/default/old.png",
        deleted_at=datetime.now(UTC),
    )
    db_session.add(deleted)
    await db_session.commit()
    await _content(client, f"![旧图](nm-asset:{deleted.id})")
    count = (
        await db_session.execute(select(func.count()).select_from(ContentAssetRef))
    ).scalar_one()
    assert count == 0


async def test_version_conflict_with_refs_returns_409(client, db_session, monkeypatch):
    asset = await _upload(client)
    content = await _content(client, "初稿")

    async def fake_next_version(session, content_id):
        return 1

    monkeypatch.setattr(projects_api, "_next_version", fake_next_version)
    conflict = await client.post(
        f"/api/contents/{content['id']}/versions",
        json={"title": "重复版本", "body": f"![封面](nm-asset:{asset['id']})"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "version_conflict"
    count = (
        await db_session.execute(select(func.count()).select_from(ContentAssetRef))
    ).scalar_one()
    assert count == 0


async def test_content_delete_cascades_refs(client, db_session):
    asset = await _upload(client)
    content = await _content(client, f"![封面](nm-asset:{asset['id']})")
    before = (
        await db_session.execute(select(func.count()).select_from(ContentAssetRef))
    ).scalar_one()
    assert before == 1
    assert (await client.delete(f"/api/contents/{content['id']}")).status_code == 204
    count = (
        await db_session.execute(select(func.count()).select_from(ContentAssetRef))
    ).scalar_one()
    assert count == 0
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_asset_refs.py -q`
Expected: FAIL（引用表为空，断言失败）

- [ ] **Step 3: 实现引用同步服务**

```python
# backend/app/services/asset_refs.py
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.asset import Asset, ContentAssetRef
from app.services.assets import parse_asset_refs


async def sync_content_asset_refs(
    session: AsyncSession,
    *,
    tenant_id: str,
    content_id: uuid.UUID,
    version: int,
    body: str,
) -> list[uuid.UUID]:
    ids = [uuid.UUID(value) for value in parse_asset_refs(body)]
    if not ids:
        return []
    existing = (
        (
            await session.execute(
                select(Asset.id).where(
                    Asset.id.in_(ids),
                    Asset.tenant_id == tenant_id,
                    Asset.deleted_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    for asset_id in existing:
        session.add(
            ContentAssetRef(
                tenant_id=tenant_id,
                content_id=content_id,
                asset_id=asset_id,
                version=version,
            )
        )
    return list(existing)
```

- [ ] **Step 4: 接入内容创建与版本创建**

在 `backend/app/api/projects.py` 顶部导入：

```python
from app.services.asset_refs import sync_content_asset_refs
```

`create_content` 中，在 `content.current_version = 1` 之后、`await session.commit()` 之前插入：

```python
        await sync_content_asset_refs(
            session,
            tenant_id=user.tenant_id,
            content_id=content.id,
            version=1,
            body=payload.body,
        )
```

`create_version` 中，在 `try:` 之内、`await session.commit()` 之前插入（不要放在 `try` 之外：服务内的查询会 flush 未提交的版本行，版本冲突会逃逸成 500 而不是 409）：

```python
    try:
        await sync_content_asset_refs(
            session,
            tenant_id=user.tenant_id,
            content_id=content.id,
            version=version_no,
            body=payload.body,
        )
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise AppError("version_conflict", "版本冲突，请重试", 409) from None
```

- [ ] **Step 5: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/test_asset_refs.py -q`
Expected: 6 passed

- [ ] **Step 6: 回归内容接口**

Run: `cd backend && uv run pytest tests/test_projects.py tests/test_review_public.py -q`
Expected: 全部通过

- [ ] **Step 7: Commit**

```bash
git add backend/app/services/asset_refs.py backend/app/api/projects.py backend/tests/test_asset_refs.py
git commit -m "feat(assets): track content references to library assets"
```

---

### Task 9: 免登录审稿支持 `nm-asset:` 图片

**Files:**
- Modify: `backend/app/services/review.py`
- Modify: `backend/app/api/review.py`
- Test: `backend/tests/test_review_assets.py`

**Interfaces:**
- Consumes: Task 1 `Asset`、Task 2 `read_asset`、Task 3 `parse_asset_refs` 约定；Task 6 的签名 URL 形态。
- Produces: `public_review` 的 `files` 包含 `nm-asset:<id>` 引用；`GET /api/public/review/{token}/files?ref=nm-asset:<id>` 返回素材字节与真实 MIME。

- [ ] **Step 1: 写失败测试**

```python
# backend/tests/test_review_assets.py
import uuid
from io import BytesIO

import pytest_asyncio
from PIL import Image

from app.deps import get_current_user
from app.main import app
from app.models.user import User
from app.storage import LocalStorage, get_storage


def png(size=(5, 4)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, (9, 9, 9)).save(buf, format="PNG")
    return buf.getvalue()


@pytest_asyncio.fixture(autouse=True)
def asset_storage(tmp_path):
    storage = LocalStorage(tmp_path / "storage")
    app.dependency_overrides[get_storage] = lambda: storage
    yield storage
    app.dependency_overrides.pop(get_storage, None)


async def _review_setup(client) -> tuple[dict, str, str]:
    data = png()
    asset = (
        await client.post(
            "/api/assets", files={"file": ("cover.png", data, "image/png")}
        )
    ).json()
    project = (await client.post("/api/projects", json={"title": "素材审稿"})).json()
    body = f"第一段。\n![封面](nm-asset:{asset['id']})\n第二段。"
    content = (
        await client.post(
            f"/api/projects/{project['id']}/contents",
            json={"platform": "wechat", "title": "待审", "body": body},
        )
    ).json()
    share = (
        await client.post(
            f"/api/contents/{content['id']}/review-shares",
            json={"scope": "view", "expires_in_days": 7},
        )
    ).json()
    return asset, share["token"], data


async def test_public_review_signs_and_serves_asset_refs(client):
    asset, token, data = await _review_setup(client)
    page = (await client.get(f"/api/public/review/{token}")).json()
    ref = f"nm-asset:{asset['id']}"
    assert page["files"][ref].startswith(f"/api/public/review/{token}/files?ref=")

    served = await client.get(page["files"][ref])
    assert served.status_code == 200
    assert served.headers["content-type"] == "image/png"
    assert served.headers["referrer-policy"] == "no-referrer"
    assert served.content == data


async def test_public_review_asset_gone_after_soft_delete(client):
    asset, token, _data = await _review_setup(client)
    page = (await client.get(f"/api/public/review/{token}")).json()
    url = page["files"][f"nm-asset:{asset['id']}"]
    assert (await client.delete(f"/api/assets/{asset['id']}")).status_code == 204
    assert (await client.get(url)).status_code == 404


async def test_public_review_rejects_foreign_asset(client, tenant_factory):
    tenant = await tenant_factory(name="外租户")
    foreign_user = User(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        email=f"owner-{tenant.slug}@local",
        password_hash="x",
        display_name="外租户",
        role="owner",
        is_active=True,
        must_change_password=False,
        is_platform_admin=False,
        token_version=0,
    )
    original = app.dependency_overrides[get_current_user]
    app.dependency_overrides[get_current_user] = lambda: foreign_user
    try:
        foreign = (
            await client.post(
                "/api/assets", files={"file": ("x.png", png(), "image/png")}
            )
        ).json()
    finally:
        app.dependency_overrides[get_current_user] = original
    project = (await client.post("/api/projects", json={"title": "外租户素材"})).json()
    content = (
        await client.post(
            f"/api/projects/{project['id']}/contents",
            json={
                "platform": "wechat",
                "title": "待审",
                "body": f"![封面](nm-asset:{foreign['id']})",
            },
        )
    ).json()
    share = (
        await client.post(
            f"/api/contents/{content['id']}/review-shares",
            json={"scope": "view", "expires_in_days": 7},
        )
    ).json()
    page = (await client.get(f"/api/public/review/{share['token']}")).json()
    url = page["files"][f"nm-asset:{foreign['id']}"]
    assert (await client.get(url)).status_code == 404


async def test_public_review_asset_ref_rejects_tampered_signature(client):
    asset, token, _data = await _review_setup(client)
    page = (await client.get(f"/api/public/review/{token}")).json()
    url = page["files"][f"nm-asset:{asset['id']}"]
    sigless, sig = url.rsplit("sig=", 1)
    tampered = f"{sigless}sig={'0' * len(sig)}"
    assert (await client.get(tampered)).status_code == 403
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_review_assets.py -q`
Expected: FAIL（`files` 中缺少 `nm-asset:` 引用）

- [ ] **Step 3: 不再跳过 `nm-asset:` 引用**

`backend/app/services/review.py` 中把

```python
_SKIP_PREFIXES = ("http://", "https://", "data:", "nm-asset:", "/api/")
```

改为：

```python
_SKIP_PREFIXES = ("http://", "https://", "data:", "/api/")
```

- [ ] **Step 4: 公开文件端点读取素材**

`backend/app/api/review.py` 顶部补导入：

```python
from app.models.asset import Asset
from app.storage import StorageBackend
```

将 `public_file` 的签名改为注入存储（替换原有的 `get_storage()` 直接调用）。注意：无默认值的 `Annotated[...]` 形参必须排在带默认值的 `session` 之前，否则是 `SyntaxError`。

```python
async def public_file(
    token: str,
    ref: str,
    exp: int,
    sig: str,
    storage: Annotated[StorageBackend, Depends(get_storage)],
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> Response:
    share, _payload = await load_share(session, token)
    if not verify_file_ref(share.token_jti, ref, exp, sig):
        raise AppError(
            "review_file_signature_invalid", "图片链接无效或已过期", 403
        )
    content = (
        await session.execute(
            select(Content).where(
                Content.id == share.content_id,
                Content.tenant_id == share.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if content is None:
        raise AppError("review_share_not_found", "审稿链接无效", 404)

    if ref.startswith("nm-asset:"):
        try:
            asset_id = uuid.UUID(ref[len("nm-asset:") :])
        except ValueError:
            raise AppError(
                "review_file_signature_invalid", "图片链接无效或已过期", 403
            ) from None
        asset = (
            await session.execute(
                select(Asset).where(
                    Asset.id == asset_id,
                    Asset.tenant_id == share.tenant_id,
                    Asset.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if asset is None:
            raise AppError("not_found", "图片不存在", 404)
        try:
            data = storage.read_asset(asset.tenant_id, asset.storage_key)
        except StorageNotFound:
            raise AppError("not_found", "图片不存在", 404) from None
        except (StorageError, OSError):
            raise AppError("asset_storage_failed", "图片读取失败", 500) from None
        return Response(
            content=data,
            media_type=asset.mime,
            headers={
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, max-age=900",
                "Referrer-Policy": "no-referrer",
            },
        )

    media_type = PUBLIC_IMAGE_TYPES.get(PurePosixPath(ref).suffix.lower())
    if media_type is None:
        raise AppError("unsupported_media_type", "不支持的文件类型", 415)
    try:
        data = storage.read_bytes(str(content.project_id), ref)
    except StorageNotFound:
        raise AppError("not_found", "图片不存在", 404) from None
    except StorageError:
        raise AppError("invalid_ref", "图片路径不合法", 400) from None
    return Response(
        content=data,
        media_type=media_type,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=900",
            "Referrer-Policy": "no-referrer",
        },
    )
```

- [ ] **Step 5: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/test_review_assets.py tests/test_review_public.py -q`
Expected: 13 passed（test_review_assets 4 + test_review_public 9）

- [ ] **Step 6: Commit**

```bash
git add backend/app/services/review.py backend/app/api/review.py backend/tests/test_review_assets.py
git commit -m "feat(assets): serve library images in public review links"
```

### Task 10: 公众号草稿把素材库图片换成微信图床

**Files:**
- Modify: `backend/app/services/wechat_media.py`
- Modify: `backend/app/api/publish.py`
- Test: `backend/tests/test_wechat_media.py`
- Test: `backend/tests/test_wechat_draft.py`

**Interfaces:**
- Consumes: Task 3 `parse_asset_refs(body) -> list[str]`（返回小写规范 UUID 字符串）；Task 2 `read_asset(tenant_id, storage_key)`；Task 1 `Asset` 模型。
- Produces: `replace_body_images(client, token, storage, project_id, html, *, asset_bytes: dict[str, bytes] | None = None)`；`create_wechat_draft` 在渲染后预加载 `nm-asset:` 素材字节并传入，草稿正文不再出现 `nm-asset:`。

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_wechat_media.py` 末尾追加（`TrackingStorage` 记录 `read_bytes` 调用，用于证明缺失素材不会回退项目存储）：

```python
class TrackingStorage(FakeStorage):
    def __init__(self, files):
        super().__init__(files)
        self.reads = []

    def read_bytes(self, project_id: str, relpath: str) -> bytes:
        self.reads.append(relpath)
        return super().read_bytes(project_id, relpath)


@respx.mock
async def test_replace_body_images_uses_preloaded_asset_bytes():
    route = respx.post(MATERIAL_URL).mock(
        return_value=Response(200, json={"media_id": "M1", "url": IMG_URL})
    )
    ref = "nm-asset:7f4d3c2b-1a09-4b8c-9d7e-6f5a4b3c2d1e"
    html = f'<p>x</p><img src="{ref}" />'
    async with httpx.AsyncClient() as client:
        swapped, failed = await replace_body_images(
            client,
            "T0",
            FakeStorage({}),  # 项目存储里没有该文件
            "proj",
            html,
            asset_bytes={ref: PNG},
        )
    assert failed == []
    assert swapped == f'<p>x</p><img src="{IMG_URL}" />'
    assert route.call_count == 1


@respx.mock
async def test_replace_body_images_missing_asset_keeps_original():
    ref = "nm-asset:00000000-0000-4000-8000-000000000000"
    html = f'<img src="{ref}" />'
    tracking = TrackingStorage({})
    async with httpx.AsyncClient() as client:
        swapped, failed = await replace_body_images(
            client,
            "T0",
            tracking,
            "proj",
            html,
            asset_bytes={},
        )
    assert swapped == html
    assert failed == [ref]
    # 预加载缺失的素材不得回退项目存储
    assert tracking.reads == []


@respx.mock
async def test_replace_body_images_nm_asset_ref_is_case_insensitive():
    respx.post(MATERIAL_URL).mock(
        return_value=Response(200, json={"media_id": "M1", "url": IMG_URL})
    )
    canonical = "nm-asset:7f4d3c2b-1a09-4b8c-9d7e-6f5a4b3c2d1e"
    upper_ref = f"nm-asset:{canonical[len('nm-asset:'):].upper()}"
    html = f'<img src="{upper_ref}" />'
    async with httpx.AsyncClient() as client:
        swapped, failed = await replace_body_images(
            client,
            "T0",
            FakeStorage({}),
            "proj",
            html,
            asset_bytes={canonical: PNG},
        )
    assert failed == []
    assert IMG_URL in swapped
```

在 `backend/tests/test_wechat_draft.py` 末尾追加（复用文件内 `_seed_account` / `_seed_job` / `_mock_wechat_ok` / `_draft_requests`；`TOKEN_URL` / `DRAFT_URL` / `MATERIAL_URL` / `Response` 文件顶部已导入）：

```python
@respx.mock
async def test_wechat_draft_swaps_library_asset_images(client, db_session, tmp_path):
    from app.main import app
    from app.models.asset import Asset
    from app.storage import LocalStorage, get_storage

    storage = LocalStorage(tmp_path)
    png = b"\x89PNGfake"
    asset = Asset(
        tenant_id=DEFAULT_TENANT_ID,
        kind="image",
        title="素材图",
        filename="asset1.png",
        mime="image/png",
        size=len(png),
        checksum="d" * 64,
        storage_key=storage.save_asset(DEFAULT_TENANT_ID, "asset1.png", png),
    )
    db_session.add(asset)
    await db_session.flush()
    body = f"# 标题\n\n![素材](nm-asset:{asset.id})\n\n正文"
    account = await _seed_account(db_session)
    job = await _seed_job(db_session, account_id=account.id, body=body)
    content = (
        await db_session.execute(select(Content).where(Content.id == job.content_id))
    ).scalar_one()
    storage.save_bytes(str(content.project_id), COVER_PATH, b"\x89PNGfake")

    app.dependency_overrides[get_storage] = lambda: storage
    try:
        respx.post(TOKEN_URL).mock(
            return_value=Response(200, json={"access_token": "T0"})
        )
        # 正文素材先上传，封面上传在后
        material_route = respx.post(MATERIAL_URL).mock(
            side_effect=[
                Response(200, json={"media_id": "M1", "url": "https://x/asset.png"}),
                Response(200, json={"media_id": "THUMB", "url": "https://x/cover.png"}),
            ]
        )
        respx.post(DRAFT_URL).mock(
            return_value=Response(200, json={"media_id": "DRAFT1"})
        )
        resp = await client.post(f"/api/publish/jobs/{job.id}/wechat-draft", json={})
        assert resp.status_code == 200, resp.text
        assert material_route.call_count == 2  # 正文素材 + 封面各一次
        article = json.loads(_draft_requests()[0].request.content)["articles"][0]
        assert "https://x/asset.png" in article["content"]
        assert "https://x/cover.png" not in article["content"]
        assert "nm-asset:" not in article["content"]
    finally:
        app.dependency_overrides.pop(get_storage, None)


@respx.mock
async def test_wechat_draft_skips_deleted_asset_images(client, db_session, tmp_path):
    from datetime import UTC, datetime

    from app.main import app
    from app.models.asset import Asset
    from app.storage import LocalStorage, get_storage

    storage = LocalStorage(tmp_path)
    png = b"\x89PNGfake"
    asset = Asset(
        tenant_id=DEFAULT_TENANT_ID,
        kind="image",
        title="已删素材",
        filename="gone.png",
        mime="image/png",
        size=len(png),
        checksum="e" * 64,
        storage_key=storage.save_asset(DEFAULT_TENANT_ID, "gone.png", png),
        deleted_at=datetime.now(UTC),
    )
    db_session.add(asset)
    await db_session.flush()
    body = f"# 标题\n\n![素材](nm-asset:{asset.id})\n\n正文"
    account = await _seed_account(db_session)
    job = await _seed_job(db_session, account_id=account.id, body=body)
    content = (
        await db_session.execute(select(Content).where(Content.id == job.content_id))
    ).scalar_one()
    storage.save_bytes(str(content.project_id), COVER_PATH, b"\x89PNGfake")

    app.dependency_overrides[get_storage] = lambda: storage
    try:
        material_route, _draft_route = _mock_wechat_ok()
        resp = await client.post(f"/api/publish/jobs/{job.id}/wechat-draft", json={})
        assert resp.status_code == 200, resp.text
        assert material_route.call_count == 1  # 仅封面，软删素材未上传
        article = json.loads(_draft_requests()[0].request.content)["articles"][0]
        assert "nm-asset:" in article["content"]
    finally:
        app.dependency_overrides.pop(get_storage, None)


@respx.mock
async def test_wechat_draft_ignores_foreign_tenant_asset(client, db_session, tmp_path):
    from app.main import app
    from app.models.asset import Asset
    from app.storage import LocalStorage, get_storage

    class _LooseStorage(LocalStorage):
        # 绕过 assets/<tenant>/ 前缀校验：没有租户过滤时这里会读出字节
        def read_asset(self, tenant_id: str, storage_key: str) -> bytes:
            return b"\x89PNGfake"

    storage = _LooseStorage(tmp_path)
    png = b"\x89PNGfake"
    foreign = Asset(
        tenant_id="tenant-b",
        kind="image",
        title="外租户素材",
        filename="foreign.png",
        mime="image/png",
        size=len(png),
        checksum="f" * 64,
        storage_key="assets/tenant-b/foreign.png",
    )
    db_session.add(foreign)
    await db_session.flush()
    body = f"# 标题\n\n![素材](nm-asset:{foreign.id})\n\n正文"
    account = await _seed_account(db_session)
    job = await _seed_job(db_session, account_id=account.id, body=body)
    content = (
        await db_session.execute(select(Content).where(Content.id == job.content_id))
    ).scalar_one()
    storage.save_bytes(str(content.project_id), COVER_PATH, b"\x89PNGfake")

    app.dependency_overrides[get_storage] = lambda: storage
    try:
        material_route, _draft_route = _mock_wechat_ok()
        resp = await client.post(f"/api/publish/jobs/{job.id}/wechat-draft", json={})
        assert resp.status_code == 200, resp.text
        assert material_route.call_count == 1  # 仅封面，外租户素材未上传
        article = json.loads(_draft_requests()[0].request.content)["articles"][0]
        assert "nm-asset:" in article["content"]
    finally:
        app.dependency_overrides.pop(get_storage, None)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_wechat_media.py tests/test_wechat_draft.py -q`
Expected: FAIL（`TypeError: replace_body_images() got an unexpected keyword argument 'asset_bytes'`；集成用例草稿正文含 `nm-asset:`）

- [ ] **Step 3: 扩展 `replace_body_images`**

把 `backend/app/services/wechat_media.py` 的 `replace_body_images` 签名与取数分支改为：

```python
async def replace_body_images(
    client: httpx.AsyncClient,
    token: str,
    storage,
    project_id: str,
    html: str,
    *,
    asset_bytes: dict[str, bytes] | None = None,
) -> tuple[str, list[str]]:
    """把正文 img src 换成公众号图床 URL；失败保留原图并列入未替换。"""
    prepared = asset_bytes or {}
    sources = [m.group("src") for m in _IMG_SRC_RE.finditer(html)]
    failed: list[str] = []
    cache: dict[str, str] = {}  # sha256 -> wechat url
    mapping: dict[str, str] = {}  # 原 src -> 新 url
    for src in dict.fromkeys(sources):  # 去重保序
        if src.startswith(("data:", "#")):
            continue
        try:
            if src in prepared:
                data = prepared[src]
            elif src.startswith(("http://", "https://")):
                if _remote_source_blocked(src):
                    failed.append(src)
                    continue
                data = await _download_remote_image(client, src)
            elif src.startswith("nm-asset:"):
                # 预加载键为小写规范 UUID，正文里的大小写可能不同
                data = prepared.get(f"nm-asset:{src[len('nm-asset:'):].lower()}")
                if data is None:
                    # 缺失（已删除/越权）时不回退项目存储
                    failed.append(src)
                    continue
            else:
                data = storage.read_bytes(project_id, src)
        except Exception:  # noqa: BLE001 - 单图失败不阻断整体
            failed.append(src)
            continue
```

循环之后的去重、上传与 `_swap_src` 逻辑保持不变。

- [ ] **Step 4: 草稿端点预加载素材字节**

`backend/app/api/publish.py` 顶部导入区追加：

```python
from app.models.asset import Asset
from app.services.assets import parse_asset_refs
from app.storage import StorageBackend, StorageError, get_storage
```

（若已单独导入 `StorageBackend, get_storage`，合并为上面一行即可。）

在 `create_wechat_draft` 中 `html = render_wechat_html(version.body, tokens)` 之后插入：

```python
    asset_bytes: dict[str, bytes] = {}
    for asset_id in parse_asset_refs(version.body):
        asset = (
            await session.execute(
                select(Asset).where(
                    Asset.id == uuid.UUID(asset_id),
                    Asset.tenant_id == user.tenant_id,
                    Asset.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if asset is None:
            continue
        try:
            asset_bytes[f"nm-asset:{asset_id}"] = storage.read_asset(
                user.tenant_id, asset.storage_key
            )
        except (StorageError, OSError):
            continue
```

把 `replace_body_images` 调用改为传参：

```python
            html, _failed = await replace_body_images(
                client,
                token,
                storage,
                str(content.project_id),
                html,
                asset_bytes=asset_bytes,
            )
```

- [ ] **Step 5: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/test_wechat_media.py tests/test_wechat_draft.py -q`
Expected: 26 passed（wechat_media 14 + draft 12）

- [ ] **Step 6: Ruff 与提交**

Run: `cd backend && uv run ruff check app/services/wechat_media.py app/api/publish.py tests/test_wechat_media.py tests/test_wechat_draft.py`
Expected: All checks passed

```bash
git add backend/app/services/wechat_media.py backend/app/api/publish.py backend/tests/test_wechat_media.py backend/tests/test_wechat_draft.py
git commit -m "feat(assets): publish library images into wechat drafts"
```

---

### Task 11: 前端素材库纯函数、页面与导航

**Files:**
- Create: `web/src/assets.ts`
- Create: `web/src/pages/Assets.tsx`
- Create: `web/src/__tests__/assets.test.ts`
- Modify: `web/src/auth.ts`（`NavIconKey` 与 `NAV_ITEMS`）
- Modify: `web/src/components/NavIcon.tsx`
- Modify: `web/src/App.tsx`

**Interfaces:**
- Consumes: Task 5 `GET /api/assets`、`POST /api/assets`、`PATCH /api/assets/{id}`、`DELETE /api/assets/{id}`、`GET /api/assets/usage`、`GET /api/assets/{id}/usage`；Task 6 `POST /api/assets/preview-urls`。
- Produces:
  - `web/src/assets.ts`：`Asset`、`AssetList`、`AssetUsage`、`AssetContent`、`AssetRefUsage`、`BrandColor`、`BrandFont`、`BrandKit`、`PreviewUrls` 类型；`assetRef(id)`、`insertAssetRef(body, asset)`、`parseAssetRefs(body)`、`assetsQuery(filters)`、`formatAssetSize(size)`。
  - `pages/Assets.tsx` 默认导出素材库页面；导航项 `{to:"/assets", label:"素材库", minRole:"viewer", group:"content", icon:"assets"}`。

- [ ] **Step 1: 写失败测试**

```ts
// web/src/__tests__/assets.test.ts
import { describe, expect, it } from "vitest";
import {
  assetRef,
  assetsQuery,
  formatAssetSize,
  insertAssetRef,
  parseAssetRefs,
} from "../assets";

const UUID = "3f7c2b1a-9d4e-4c5b-8a6f-0e1d2c3b4a59";

describe("assetRef", () => {
  it("wraps the id in the nm-asset protocol", () => {
    expect(assetRef("abc")).toBe("nm-asset:abc");
  });
});

describe("insertAssetRef", () => {
  it("appends a markdown image paragraph", () => {
    expect(insertAssetRef("正文", { id: "a1", title: "封面" })).toBe(
      "正文\n\n![封面](nm-asset:a1)\n",
    );
  });

  it("falls back to 素材 alt text and trims trailing blank lines", () => {
    expect(insertAssetRef("正文\n\n", { id: "a1", title: "" })).toBe(
      "正文\n\n![素材](nm-asset:a1)\n",
    );
  });

  it("inserts alone into an empty body", () => {
    expect(insertAssetRef("   ", { id: "a1", title: "图" })).toBe(
      "![图](nm-asset:a1)",
    );
  });
});

describe("parseAssetRefs", () => {
  it("extracts valid nm-asset refs and dedupes", () => {
    const body = `![a](nm-asset:${UUID}) ![b](nm-asset:${UUID}) ![c](https://x/y.png)`;
    expect(parseAssetRefs(body)).toEqual([`nm-asset:${UUID}`]);
  });

  it("ignores non-uuid ids", () => {
    expect(parseAssetRefs("![a](nm-asset:not-a-uuid)")).toEqual([]);
  });

  it("matches images with titles after the url", () => {
    expect(parseAssetRefs(`![a](nm-asset:${UUID} "标题")`)).toEqual([
      `nm-asset:${UUID}`,
    ]);
  });
});

describe("assetsQuery", () => {
  it("builds a query string with defaults", () => {
    expect(assetsQuery({})).toBe("/assets?sort=created_desc&page=1&page_size=24");
  });

  it("includes filters and omits blank values", () => {
    expect(
      assetsQuery({
        kind: "image",
        tag: "封面",
        q: "  图  ",
        sort: "created_asc",
        page: 2,
        pageSize: 12,
      }),
    ).toBe(
      "/assets?kind=image&tag=%E5%B0%81%E9%9D%A2&q=%E5%9B%BE&sort=created_asc&page=2&page_size=12",
    );
  });
});

describe("ASSET_KIND_LABELS", () => {
  it("uses the backend asset kind keys", () => {
    expect(Object.keys(ASSET_KIND_LABELS).sort()).toEqual([
      "audio",
      "doc",
      "image",
      "video",
    ]);
  });
});

describe("formatAssetSize", () => {
  it("formats bytes, kilobytes and megabytes", () => {
    expect(formatAssetSize(512)).toBe("512 B");
    expect(formatAssetSize(2048)).toBe("2.0 KB");
    expect(formatAssetSize(3 * 1024 * 1024)).toBe("3.0 MB");
  });
});
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd web && npx vitest run src/__tests__/assets.test.ts`
Expected: FAIL（`Failed to resolve import "../assets"`）

- [ ] **Step 3: 实现 `web/src/assets.ts`**

```ts
export interface Asset {
  id: string;
  kind: string;
  title: string;
  filename: string;
  mime: string;
  size: number;
  width: number | null;
  height: number | null;
  duration_ms: number | null;
  source: string;
  tags: string[];
  preview_url: string | null;
  thumb_url: string | null;
  created_at: string;
  updated_at: string;
}

export interface AssetList {
  items: Asset[];
  total: number;
  page: number;
  page_size: number;
}

export interface AssetUsage {
  total_size: number;
  count: number;
  by_kind: Record<string, number>;
}

export interface AssetContent {
  id: string;
  title: string;
  version: number;
}

export interface AssetRefUsage {
  contents: AssetContent[];
  brand_kit: Record<string, boolean>;
}

export interface BrandColor {
  name: string;
  hex: string;
}

export interface BrandFont {
  role: string;
  family: string;
  fallback?: string;
}

export interface BrandKit {
  logo_asset_id: string | null;
  qr_asset_id: string | null;
  colors: BrandColor[];
  fonts: BrandFont[];
  updated_by: string;
}

export interface PreviewUrls {
  urls: Record<string, string>;
}

export const ASSET_KIND_LABELS: Record<string, string> = {
  image: "图片",
  video: "视频",
  audio: "音频",
  doc: "文档",
};

export function assetRef(id: string): string {
  return `nm-asset:${id}`;
}

export function insertAssetRef(
  body: string,
  asset: Pick<Asset, "id" | "title">,
): string {
  const alt = asset.title.trim() || "素材";
  const ref = `![${alt}](${assetRef(asset.id)})`;
  if (!body.trim()) return ref;
  return `${body.replace(/\s+$/, "")}\n\n${ref}\n`;
}

const ASSET_REF_RE = /!\[[^\]]*\]\(\s*(nm-asset:[0-9a-fA-F-]{36})(?:\s+[^)]*)?\)/g;
const UUID_RE =
  /^nm-asset:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function parseAssetRefs(body: string): string[] {
  const refs: string[] = [];
  for (const match of body.matchAll(ASSET_REF_RE)) {
    const ref = match[1];
    if (UUID_RE.test(ref) && !refs.includes(ref)) refs.push(ref);
  }
  return refs;
}

export interface AssetFilters {
  kind?: string;
  tag?: string;
  q?: string;
  sort?: string;
  page?: number;
  pageSize?: number;
}

export function assetsQuery(filters: AssetFilters): string {
  const params = new URLSearchParams();
  if (filters.kind) params.set("kind", filters.kind);
  if (filters.tag?.trim()) params.set("tag", filters.tag.trim());
  if (filters.q?.trim()) params.set("q", filters.q.trim());
  params.set("sort", filters.sort || "created_desc");
  params.set("page", String(filters.page ?? 1));
  params.set("page_size", String(filters.pageSize ?? 24));
  return `/assets?${params.toString()}`;
}

export function formatAssetSize(size: number): string {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}
```

- [ ] **Step 4: 运行纯函数测试确认通过**

Run: `cd web && npx vitest run src/__tests__/assets.test.ts`
Expected: 11 passed

- [ ] **Step 5: 实现素材库页面 `web/src/pages/Assets.tsx`**

```tsx
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChangeEvent, useState } from "react";
import {
  ASSET_KIND_LABELS,
  assetRef,
  assetsQuery,
  formatAssetSize,
  type Asset,
  type AssetList,
  type AssetRefUsage,
  type AssetUsage,
} from "../assets";
import { useAuth } from "../auth-context";
import { ApiError, api, fetchBlob } from "../client";
import EmptyState, { InlineError } from "../components/EmptyState";

type Notice = { kind: "ok" | "error"; text: string };

function errorText(err: unknown): string {
  if (err instanceof ApiError && err.message) return err.message;
  if (err instanceof Error && err.message) return err.message;
  return "操作失败，请稍后重试";
}

export default function Assets() {
  const qc = useQueryClient();
  const { canWrite } = useAuth();
  const [kind, setKind] = useState("");
  const [tag, setTag] = useState("");
  const [q, setQ] = useState("");
  const [sort, setSort] = useState("created_desc");
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState("");
  const [uploading, setUploading] = useState(0);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [copied, setCopied] = useState("");
  const [confirmDelete, setConfirmDelete] = useState("");
  const [editTitle, setEditTitle] = useState("");
  const [editTags, setEditTags] = useState("");

  const list = useQuery({
    queryKey: ["assets", kind, tag, q, sort, page],
    queryFn: () => api<AssetList>(assetsQuery({ kind, tag, q, sort, page })),
  });
  const usage = useQuery({
    queryKey: ["asset-usage"],
    queryFn: () => api<AssetUsage>("/assets/usage"),
  });
  const refs = useQuery({
    queryKey: ["asset-refs", selected],
    queryFn: () => api<AssetRefUsage>(`/assets/${selected}/usage`),
    enabled: Boolean(selected),
  });

  const update = useMutation({
    mutationFn: (payload: { title: string; tags: string[] }) =>
      api<Asset>(`/assets/${selected}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      }),
    onSuccess: () => {
      setNotice({ kind: "ok", text: "素材信息已保存" });
      qc.invalidateQueries({ queryKey: ["assets"] });
      qc.invalidateQueries({ queryKey: ["asset-refs", selected] });
    },
    onError: (err) => setNotice({ kind: "error", text: errorText(err) }),
  });

  const remove = useMutation({
    mutationFn: () =>
      api<void>(`/assets/${selected}`, { method: "DELETE" }),
    onSuccess: () => {
      setNotice({ kind: "ok", text: "已删除（物理文件保留）" });
      setSelected("");
      setConfirmDelete("");
      qc.invalidateQueries({ queryKey: ["assets"] });
      qc.invalidateQueries({ queryKey: ["asset-usage"] });
    },
    onError: (err) => setNotice({ kind: "error", text: errorText(err) }),
  });

  const current = list.data?.items.find((item) => item.id === selected) ?? null;
  const usageCount = refs.data?.contents.length ?? 0;

  function openDetail(asset: Asset) {
    setSelected(asset.id);
    setEditTitle(asset.title);
    setEditTags(asset.tags.join(" "));
    setConfirmDelete("");
  }

  async function uploadFiles(event: ChangeEvent<HTMLInputElement>) {
    const files = Array.from(event.target.files ?? []);
    event.target.value = "";
    if (!files.length) return;
    setNotice(null);
    const failures: string[] = [];
    let done = 0;
    for (const file of files) {
      setUploading((n) => n + 1);
      try {
        const form = new FormData();
        form.append("file", file);
        await api<Asset>("/assets", { method: "POST", body: form });
        done += 1;
      } catch (err) {
        failures.push(`${file.name}：${errorText(err)}`);
      } finally {
        setUploading((n) => n - 1);
      }
    }
    qc.invalidateQueries({ queryKey: ["assets"] });
    qc.invalidateQueries({ queryKey: ["asset-usage"] });
    setNotice(
      failures.length
        ? { kind: "error", text: failures.join("；") }
        : { kind: "ok", text: `已上传 ${done} 个素材` },
    );
  }

  async function copyRef(asset: Asset) {
    const text = `![${asset.title.trim() || "素材"}](${assetRef(asset.id)})`;
    try {
      await navigator.clipboard.writeText(text);
      setCopied(asset.id);
      window.setTimeout(() => setCopied(""), 1500);
    } catch {
      setNotice({ kind: "error", text: "复制失败，请手动复制引用" });
    }
  }

  async function downloadAsset(asset: Asset) {
    try {
      const blob = await fetchBlob(`/assets/${asset.id}/download`);
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = asset.filename;
      link.click();
      URL.revokeObjectURL(url);
    } catch {
      setNotice({ kind: "error", text: "下载失败，请稍后重试" });
    }
  }

  const totalPages = Math.max(1, Math.ceil((list.data?.total ?? 0) / (list.data?.page_size || 24)));

  return (
    <section className="mx-auto max-w-5xl space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-xl font-semibold">素材库</h1>
        <div className="flex items-center gap-2">
          {canWrite && (
            <label className="btn-primary cursor-pointer">
              {uploading > 0 ? `上传中 ${uploading}…` : "上传素材"}
              <input
                className="hidden"
                type="file"
                multiple
                accept="image/jpeg,image/png,image/webp,image/gif,video/mp4,audio/mpeg,application/pdf"
                onChange={(event) => void uploadFiles(event)}
                disabled={uploading > 0}
              />
            </label>
          )}
        </div>
      </div>

      {usage.data && (
        <p className="text-sm text-ink-500">
          共 {usage.data.count} 个素材 · 占用 {formatAssetSize(usage.data.total_size)}
          {Object.entries(usage.data.by_kind).map(([key, count]) => (
            <span key={key} className="ml-2">
              {ASSET_KIND_LABELS[key] ?? key} {count}
            </span>
          ))}
        </p>
      )}

      <div className="flex flex-wrap gap-2">
        <select className="input w-32" value={kind} onChange={(e) => { setKind(e.target.value); setPage(1); }}>
          <option value="">全部类型</option>
          {Object.entries(ASSET_KIND_LABELS).map(([value, label]) => (
            <option key={value} value={value}>{label}</option>
          ))}
        </select>
        <input className="input w-36" value={tag} onChange={(e) => { setTag(e.target.value); setPage(1); }} placeholder="标签" />
        <input className="input flex-1" value={q} onChange={(e) => { setQ(e.target.value); setPage(1); }} placeholder="搜索标题或文件名" />
        <select className="input w-32" value={sort} onChange={(e) => setSort(e.target.value)}>
          <option value="created_desc">最新在前</option>
          <option value="created_asc">最早在前</option>
        </select>
      </div>

      {notice && (
        <p className={notice.kind === "ok" ? "text-sm text-brand-600" : "text-sm text-coral-600"}>
          {notice.text}
        </p>
      )}
      {list.isError && <InlineError>{errorText(list.error)}</InlineError>}
      {list.isLoading && <p className="text-sm text-ink-500">加载中…</p>}
      {list.data?.items.length === 0 && (
        <EmptyState title="还没有素材" hint="上传图片、视频、音频或 PDF 后可在内容中引用" />
      )}

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
        {list.data?.items.map((asset) => {
          const thumb = asset.thumb_url ?? asset.preview_url;
          return (
            <div key={asset.id} className="card overflow-hidden p-0">
              <button
                type="button"
                className="block h-32 w-full bg-surface"
                onClick={() => openDetail(asset)}
              >
                {thumb ? (
                  <img className="h-full w-full object-cover" src={thumb} alt={asset.title} />
                ) : (
                  <span className="flex h-full items-center justify-center text-xs text-ink-500">
                    {ASSET_KIND_LABELS[asset.kind] ?? asset.kind}
                  </span>
                )}
              </button>
              <div className="space-y-1 p-3 text-sm">
                <p className="truncate font-medium" title={asset.title}>{asset.title}</p>
                <p className="text-xs text-ink-500">
                  {ASSET_KIND_LABELS[asset.kind] ?? asset.kind} · {formatAssetSize(asset.size)}
                </p>
                <div className="flex flex-wrap gap-1">
                  {asset.tags.map((item) => (
                    <span key={item} className="rounded-full bg-brand-50 px-2 py-0.5 text-xs text-brand-700">{item}</span>
                  ))}
                </div>
                <button type="button" className="btn-secondary w-full text-xs" onClick={() => void copyRef(asset)}>
                  {copied === asset.id ? "已复制" : "复制引用"}
                </button>
              </div>
            </div>
          );
        })}
      </div>

      {(list.data?.total ?? 0) > (list.data?.page_size || 24) && (
        <div className="flex items-center justify-center gap-3 text-sm">
          <button type="button" className="btn-secondary text-xs" disabled={page <= 1} onClick={() => setPage((n) => n - 1)}>上一页</button>
          <span className="text-ink-500">{page} / {totalPages}</span>
          <button type="button" className="btn-secondary text-xs" disabled={page >= totalPages} onClick={() => setPage((n) => n + 1)}>下一页</button>
        </div>
      )}

      {current && (
        <div className="space-y-3 card p-4">
          <div className="flex items-center justify-between">
            <h2 className="font-medium">素材详情</h2>
            <button type="button" className="btn-secondary text-xs" onClick={() => setSelected("")}>关闭</button>
          </div>
          {current.preview_url && current.kind === "image" && (
            <img className="max-h-64 rounded-lg border border-line object-contain" src={current.preview_url} alt={current.title} />
          )}
          <p className="text-xs text-ink-500">
            {current.filename} · {current.mime} · {formatAssetSize(current.size)}
            {current.width && current.height ? ` · ${current.width}×${current.height}` : ""}
          </p>

          {canWrite && (
            <form
              className="space-y-2"
              onSubmit={(event) => {
                event.preventDefault();
                update.mutate({
                  title: editTitle.trim(),
                  tags: editTags.split(/[\s,，]+/).filter(Boolean).slice(0, 20),
                });
              }}
            >
              <input className="input" maxLength={200} required value={editTitle} onChange={(e) => setEditTitle(e.target.value)} placeholder="标题" />
              <input className="input" value={editTags} onChange={(e) => setEditTags(e.target.value)} placeholder="标签，空格或逗号分隔，最多 20 个" />
              <button className="btn-primary text-xs" disabled={update.isPending}>
                {update.isPending ? "保存中…" : "保存信息"}
              </button>
            </form>
          )}

          <div className="space-y-1 text-sm">
            <p className="font-medium">被引用位置</p>
            {refs.isLoading && <p className="text-sm text-ink-500">加载中…</p>}
            {refs.data && usageCount === 0 && <p className="text-sm text-ink-500">暂无内容引用</p>}
            {refs.data?.contents.map((item) => (
              <p key={`${item.id}-${item.version}`} className="text-ink-700">
                {item.title}（第 {item.version} 版）
              </p>
            ))}
            {refs.data && (refs.data.brand_kit.logo || refs.data.brand_kit.qr) && (
              <p className="text-sm text-ink-500">
                品牌套件：{refs.data.brand_kit.logo ? "Logo " : ""}
                {refs.data.brand_kit.qr ? "二维码" : ""}
              </p>
            )}
          </div>

          <div className="flex flex-wrap gap-2">
            <button type="button" className="btn-secondary text-xs" onClick={() => void copyRef(current)}>
              {copied === current.id ? "已复制" : "复制引用"}
            </button>
            <button type="button" className="btn-secondary text-xs" onClick={() => void downloadAsset(current)}>
              下载文件
            </button>
            {canWrite && confirmDelete !== current.id && (
              <button type="button" className="btn-secondary text-xs" onClick={() => setConfirmDelete(current.id)}>
                删除
              </button>
            )}
          </div>
          {canWrite && confirmDelete === current.id && (
            <div className="space-y-2">
              <p className="text-sm text-coral-600">
                已有 {usageCount} 篇内容引用，删除后不再可插入，已发布文章图片不受影响。
              </p>
              <div className="flex gap-2">
                <button type="button" className="btn-primary text-xs" disabled={remove.isPending} onClick={() => remove.mutate()}>
                  {remove.isPending ? "删除中…" : "确认删除"}
                </button>
                <button type="button" className="btn-secondary text-xs" onClick={() => setConfirmDelete("")}>取消</button>
              </div>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
```

- [ ] **Step 6: 导航、图标与路由**

`web/src/auth.ts`：在 `NavIconKey` 联合类型中加入 `| "assets"`（放在 `"projects"` 之后）；在 `NAV_ITEMS` 的 `/projects` 一行之后加入：

```ts
  { to: "/assets", label: "素材库", minRole: "viewer", group: "content", icon: "assets" },
```

`web/src/components/NavIcon.tsx`：在 `ICONS` 中加入：

```tsx
  assets: (
    <>
      <rect x="4" y="5" width="16" height="14" rx="2" />
      <circle cx="9" cy="10" r="1.6" />
      <path d="M4.5 17l4.5-4 3 2.5 3-3 4.5 4.5" />
    </>
  ),
```

`web/src/App.tsx`：导入 `import Assets from "./pages/Assets";`，在 `/projects/:id` 路由之后加入：

```tsx
          <Route path="/assets" element={<Assets />} />
```

- [ ] **Step 7: 全量前端测试与构建**

Run: `cd web && npm test -- --run && npm run build`
Expected: 全部测试通过、`tsc` 与 vite 构建成功

- [ ] **Step 8: Commit**

```bash
git add web/src/assets.ts web/src/pages/Assets.tsx web/src/__tests__/assets.test.ts web/src/auth.ts web/src/components/NavIcon.tsx web/src/App.tsx
git commit -m "feat(assets): add library page, nav entry and reference helpers"
```

**实施修正（已落地，见 ledger Task 11）：**
- `ASSET_KIND_LABELS` 的文档键必须是 `doc`（后端 `ASSET_KINDS`），否则类型筛选 400、文档素材显示原始键；已加回归测试。
- `web/src/__tests__/auth.test.ts` 的 viewer 导航精确列表需补 `"/assets"`（导航项的必然结果，第 7 个文件）。
- 页面细化：删除确认在 `refs` 未就绪时显示“引用数量尚未确认”并禁用确认（错误后允许）；详情面板保存所选素材快照以在筛选/翻页后保留编辑；删除当页最后一条时回退页码；下载链接挂载后再 click 且延迟 revoke；复用 `types.ts` 的 `errorText`；上传输入 `sr-only` + `focus-within` 品牌色描边；空态区分“无素材/无匹配”；空白标题前端拒绝；标签分隔符含 `、` `；`。

---

### Task 12: 内容插入、发布预览与品牌套件

**Files:**
- Create: `web/src/components/AssetPicker.tsx`
- Create: `web/src/components/BrandKitPanel.tsx`
- Modify: `web/src/pages/ProjectDetail.tsx`
- Modify: `web/src/pages/Publish.tsx`
- Modify: `web/src/publishPreview.ts`（新增 `resolvePreviewBody`）
- Modify: `web/src/pages/Settings.tsx`
- Test: `web/src/__tests__/publishPreview.test.ts`（追加）

**Interfaces:**
- Consumes: Task 11 `assetsQuery`、`insertAssetRef`、`parseAssetRefs`、`Asset`/`AssetList`/`PreviewUrls`/`BrandKit`；Task 6 `POST /api/assets/preview-urls`；Task 7 `GET/PUT /api/brand-kit`；既有 `applyImageFiles(body, files)`（`web/src/review.ts`）。
- Produces: 项目详情「插入素材」按钮；发布页公众号预览把 `nm-asset:` 引用替换为签名 URL；设置页「品牌套件」面板。

- [ ] **Step 1: 追加失败的预览解析测试**

在 `web/src/__tests__/publishPreview.test.ts` 中把首行导入改为：

```ts
import {
  needsBodyFetch,
  previewBodyText,
  resolvePreviewBody,
} from "../publishPreview";
```

在文件末尾追加：

```ts
describe("resolvePreviewBody", () => {
  it("keeps the body untouched when there are no asset refs", async () => {
    const body = "纯文字正文";
    const out = await resolvePreviewBody(body, async () => {
      throw new Error("must not request preview urls");
    });
    expect(out).toBe(body);
  });

  it("swaps nm-asset refs with signed urls", async () => {
    const id = "3f7c2b1a-9d4e-4c5b-8a6f-0e1d2c3b4a59";
    const body = `前文\n![图](nm-asset:${id})\n后文`;
    const out = await resolvePreviewBody(body, async (refs) => {
      expect(refs).toEqual([`nm-asset:${id}`]);
      return { [`nm-asset:${id}`]: "/api/assets/files/signed?asset=x" };
    });
    expect(out).toContain("![图](/api/assets/files/signed?asset=x)");
    expect(out).not.toContain("nm-asset:");
  });

  it("falls back to the raw body when url resolution fails", async () => {
    const id = "3f7c2b1a-9d4e-4c5b-8a6f-0e1d2c3b4a59";
    const body = `![图](nm-asset:${id})`;
    const out = await resolvePreviewBody(body, async () => {
      throw new Error("network down");
    });
    expect(out).toBe(body);
  });
});
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd web && npx vitest run src/__tests__/publishPreview.test.ts`
Expected: FAIL（`resolvePreviewBody is not a function`）

- [ ] **Step 3: 实现 `resolvePreviewBody`**

`web/src/publishPreview.ts` 改为（保留既有导出，新增函数）：

```ts
import { parseAssetRefs } from "./assets";
import { applyImageFiles } from "./review";

export interface PreviewBody {
  status: "loading" | "ok" | "error";
  body: string;
}

export function needsBodyFetch(
  entry: PreviewBody | undefined,
  platform: string,
): boolean {
  return platform === "wechat" && entry === undefined;
}

export function previewBodyText(entry: PreviewBody | undefined): string {
  return entry?.status === "ok" ? entry.body : "";
}

export async function resolvePreviewBody(
  body: string,
  fetchUrls: (refs: string[]) => Promise<Record<string, string>>,
): Promise<string> {
  const refs = parseAssetRefs(body);
  if (refs.length === 0) return body;
  try {
    const urls = await fetchUrls(refs);
    return applyImageFiles(body, urls);
  } catch {
    return body;
  }
}
```

- [ ] **Step 4: 运行测试确认通过**

Run: `cd web && npx vitest run src/__tests__/publishPreview.test.ts`
Expected: 全部通过

- [ ] **Step 5: 实现 `web/src/components/AssetPicker.tsx`**

```tsx
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import {
  ASSET_KIND_LABELS,
  assetsQuery,
  type Asset,
  type AssetList,
} from "../assets";
import { api } from "../client";

interface Props {
  title: string;
  onPick: (asset: Asset) => void;
  onClose: () => void;
}

export default function AssetPicker({ title, onPick, onClose }: Props) {
  const [q, setQ] = useState("");
  const images = useQuery({
    queryKey: ["asset-picker", q],
    queryFn: () =>
      api<AssetList>(assetsQuery({ kind: "image", q, pageSize: 60 })),
  });

  return (
    <div
      className="fixed inset-0 z-40 flex items-center justify-center bg-black/30 p-4"
      role="dialog"
      aria-modal="true"
      aria-label={title}
    >
      <div className="max-h-[80vh] w-full max-w-3xl overflow-y-auto rounded-xl bg-white p-4 shadow-xl">
        <div className="mb-3 flex items-center justify-between gap-2">
          <h2 className="font-medium">{title}</h2>
          <button type="button" className="btn-secondary text-xs" onClick={onClose}>
            关闭
          </button>
        </div>
        <input
          className="input mb-3"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="搜索素材标题或文件名"
        />
        {images.isLoading && <p className="text-sm text-ink-500">加载中…</p>}
        {images.isError && (
          <p className="text-sm text-coral-600">素材加载失败，请稍后重试</p>
        )}
        {images.data?.items.length === 0 && (
          <p className="text-sm text-ink-500">还没有图片素材，先去素材库上传</p>
        )}
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
          {images.data?.items.map((asset) => {
            const thumb = asset.thumb_url ?? asset.preview_url;
            return (
              <button
                key={asset.id}
                type="button"
                className="overflow-hidden rounded-lg border border-line text-left hover:border-brand-500"
                onClick={() => onPick(asset)}
              >
                {thumb ? (
                  <img
                    className="h-28 w-full object-cover"
                    src={thumb}
                    alt={asset.title}
                  />
                ) : (
                  <span className="flex h-28 items-center justify-center text-xs text-ink-500">
                    {ASSET_KIND_LABELS[asset.kind] ?? asset.kind}
                  </span>
                )}
                <span className="block truncate px-2 py-1 text-xs">{asset.title}</span>
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
}
```

- [ ] **Step 6: 项目详情接入「插入素材」**

`web/src/pages/ProjectDetail.tsx`：

顶部导入区追加：

```ts
import AssetPicker from "../components/AssetPicker";
import { insertAssetRef, type Asset } from "../assets";
```

组件内状态区（`const [body, setBody] = useState("");` 附近）追加：

```ts
  const [assetPickerOpen, setAssetPickerOpen] = useState(false);
```

新增处理函数（放在 `submit` 或其它提交函数附近）：

```ts
  function handlePickAsset(asset: Asset) {
    setBody((prev) => insertAssetRef(prev, asset));
    setAssetPickerOpen(false);
  }
```

创建内容表单的「正文」label 改为（在原 label 前加标题行按钮，`textarea` 保持不变）：

```tsx
            <div className="space-y-1">
              <div className="flex items-center justify-between">
                <span className="text-sm text-ink-500">正文</span>
                <button
                  type="button"
                  className="btn-secondary text-xs"
                  onClick={() => setAssetPickerOpen(true)}
                >
                  插入素材
                </button>
              </div>
              <textarea
                className="input text-ink-900"
                rows={10}
                value={body}
                onChange={(e) => setBody(e.target.value)}
                placeholder="粘贴或撰写正文"
              />
            </div>
```

创建表单结束标签 `</form>` 之后（`canWrite` 条件块之外）加入——审查发现放在 form 内会让搜索框回车触发创建表单提交：

```tsx
          {assetPickerOpen && (
            <AssetPicker
              title="插入素材"
              onPick={handlePickAsset}
              onClose={() => setAssetPickerOpen(false)}
            />
          )}
```

- [ ] **Step 7: 发布页预览解析素材引用**

`web/src/pages/Publish.tsx`：

导入区改为：

```ts
import {
  needsBodyFetch,
  previewBodyText,
  resolvePreviewBody,
  type PreviewBody,
} from "../publishPreview";
import type { PreviewUrls } from "../assets";
```

`loadPreviewBody` 改为：

```ts
  async function loadPreviewBody(job: Job) {
    setPreviewBodies((prev) => ({
      ...prev,
      [job.id]: { status: "loading", body: "" },
    }));
    try {
      const versions = await api<VersionList>(
        `/contents/${job.content_id}/versions`,
      );
      const latest = [...versions.items].sort((a, b) => b.version - a.version)[0];
      const raw = latest?.body ?? "";
      // 后端 /assets/preview-urls 单次最多 50 个引用，按 50 分批合并。
      const body = await resolvePreviewBody(raw, async (refs) => {
        const merged: Record<string, string> = {};
        for (let i = 0; i < refs.length; i += 50) {
          const resp = await api<PreviewUrls>("/assets/preview-urls", {
            method: "POST",
            body: JSON.stringify({ refs: refs.slice(i, i + 50) }),
          });
          Object.assign(merged, resp.urls);
        }
        return merged;
      });
      setPreviewBodies((prev) => ({
        ...prev,
        [job.id]: { status: "ok", body },
      }));
    } catch {
      // 失败不缓存空正文：保留错误态，展开重试时重新拉取。
      setPreviewBodies((prev) => ({
        ...prev,
        [job.id]: { status: "error", body: "" },
      }));
    }
  }
```

- [ ] **Step 8: 设置页品牌套件面板 `web/src/components/BrandKitPanel.tsx`**

```tsx
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { Asset, BrandColor, BrandFont, BrandKit } from "../assets";
import { useAuth } from "../auth-context";
import { ApiError, api } from "../client";
import AssetPicker from "./AssetPicker";

const MAX_COLORS = 8;
const FONT_ROLES: [string, string][] = [
  ["title", "标题字体"],
  ["body", "正文字体"],
];

function errorText(err: unknown): string {
  if (err instanceof ApiError && err.message) return err.message;
  if (err instanceof Error && err.message) return err.message;
  return "保存失败";
}

export default function BrandKitPanel() {
  const qc = useQueryClient();
  const { isAdmin } = useAuth();
  const kit = useQuery({
    queryKey: ["brand-kit"],
    queryFn: () => api<BrandKit>("/brand-kit"),
  });
  const [draft, setDraft] = useState<BrandKit | null>(null);
  const [picking, setPicking] = useState<"" | "logo" | "qr">("");
  const [message, setMessage] = useState<{
    kind: "ok" | "error";
    text: string;
  } | null>(null);

  const current: BrandKit | null = draft ?? kit.data ?? null;

  function patch(next: Partial<BrandKit>) {
    if (!current) return;
    setDraft({ ...current, ...next });
  }

  function setColor(index: number, next: Partial<BrandColor>) {
    if (!current) return;
    patch({
      colors: current.colors.map((color, i) =>
        i === index ? { ...color, ...next } : color,
      ),
    });
  }

  function setFont(role: string, field: "family" | "fallback", value: string) {
    if (!current) return;
    const next: BrandFont[] = FONT_ROLES.map(([key]) => {
      const existing =
        current.fonts.find((font) => font.role === key) ??
        ({ role: key, family: "", fallback: "" } as BrandFont);
      return key === role ? { ...existing, [field]: value } : existing;
    });
    patch({ fonts: next });
  }

  const save = useMutation({
    mutationFn: () => {
      if (!current) throw new Error("品牌套件未加载");
      const colors = current.colors
        .map((color) => ({ name: color.name.trim(), hex: color.hex.trim() }))
        .filter((color) => color.name !== "" && color.hex !== "");
      const fonts = current.fonts
        .map((font) => ({
          role: font.role,
          family: font.family.trim(),
          fallback: (font.fallback ?? "").trim(),
        }))
        .filter((font) => font.family !== "");
      return api<BrandKit>("/brand-kit", {
        method: "PUT",
        body: JSON.stringify({
          logo_asset_id: current.logo_asset_id,
          qr_asset_id: current.qr_asset_id,
          colors,
          fonts,
        }),
      });
    },
    onSuccess: (data) => {
      setDraft(null);
      setMessage({ kind: "ok", text: "品牌套件已保存" });
      qc.setQueryData(["brand-kit"], data);
    },
    onError: (err) => setMessage({ kind: "error", text: errorText(err) }),
  });

  function pickAsset(asset: Asset) {
    if (picking === "logo") patch({ logo_asset_id: asset.id });
    if (picking === "qr") patch({ qr_asset_id: asset.id });
    setPicking("");
  }

  const fontFor = (role: string) =>
    current?.fonts.find((font) => font.role === role) ?? {
      role,
      family: "",
      fallback: "",
    };

  return (
    <section className="space-y-3 card p-6">
      <div className="flex items-center justify-between">
        <h2 className="font-medium">品牌套件</h2>
        {!isAdmin && <span className="text-xs text-ink-500">仅管理员可修改</span>}
      </div>
      {kit.isLoading && <p className="text-sm text-ink-500">加载中…</p>}
      {kit.isError && <p className="text-sm text-coral-600">品牌套件加载失败</p>}
      {current && (
        <>
          <div className="grid gap-2 sm:grid-cols-2">
            <div className="space-y-1">
              <span className="block text-sm text-ink-500">Logo 素材 ID</span>
              <div className="flex gap-2">
                <input className="input font-mono text-xs" readOnly value={current.logo_asset_id ?? ""} placeholder="未设置" />
                {isAdmin && (
                  <button type="button" className="btn-secondary text-xs" onClick={() => setPicking("logo")}>
                    选择
                  </button>
                )}
              </div>
            </div>
            <div className="space-y-1">
              <span className="block text-sm text-ink-500">二维码素材 ID</span>
              <div className="flex gap-2">
                <input className="input font-mono text-xs" readOnly value={current.qr_asset_id ?? ""} placeholder="未设置" />
                {isAdmin && (
                  <button type="button" className="btn-secondary text-xs" onClick={() => setPicking("qr")}>
                    选择
                  </button>
                )}
              </div>
            </div>
          </div>

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-sm text-ink-500">色板（最多 {MAX_COLORS} 色）</span>
              {isAdmin && (
                <button
                  type="button"
                  className="btn-secondary text-xs"
                  disabled={current.colors.length >= MAX_COLORS}
                  onClick={() =>
                    patch({ colors: [...current.colors, { name: "", hex: "#2563EB" }] })
                  }
                >
                  添加颜色
                </button>
              )}
            </div>
            {current.colors.length === 0 && (
              <p className="text-sm text-ink-500">暂无色板</p>
            )}
            {current.colors.map((color, index) => (
              <div key={index} className="flex gap-2">
                <input className="input w-32" maxLength={20} readOnly={!isAdmin} value={color.name} onChange={(e) => setColor(index, { name: e.target.value })} placeholder="名称" />
                <input className="input w-32 font-mono" maxLength={7} readOnly={!isAdmin} value={color.hex} onChange={(e) => setColor(index, { hex: e.target.value })} placeholder="#RRGGBB" />
                {isAdmin && (
                  <button
                    type="button"
                    className="btn-secondary text-xs"
                    onClick={() => patch({ colors: current.colors.filter((_, i) => i !== index) })}
                  >
                    移除
                  </button>
                )}
              </div>
            ))}
          </div>

          <div className="space-y-2">
            {FONT_ROLES.map(([role, label]) => {
              const font = fontFor(role);
              return (
                <div key={role} className="grid gap-2 sm:grid-cols-2">
                  <label className="space-y-1 text-sm text-ink-500">
                    <span>{label}</span>
                    <input className="input" maxLength={100} readOnly={!isAdmin} value={font.family} onChange={(e) => setFont(role, "family", e.target.value)} placeholder="例如 Source Han Sans" />
                  </label>
                  <label className="space-y-1 text-sm text-ink-500">
                    <span>回退字体（可选）</span>
                    <input className="input" maxLength={100} readOnly={!isAdmin} value={font.fallback ?? ""} onChange={(e) => setFont(role, "fallback", e.target.value)} placeholder="例如 sans-serif" />
                  </label>
                </div>
              );
            })}
          </div>

          {message && (
            <p className={message.kind === "ok" ? "text-sm text-brand-600" : "text-sm text-coral-600"}>
              {message.text}
            </p>
          )}
          {isAdmin && (
            <button type="button" className="btn-primary text-xs" disabled={save.isPending} onClick={() => save.mutate()}>
              {save.isPending ? "保存中…" : "保存品牌套件"}
            </button>
          )}
        </>
      )}
      {picking && (
        <AssetPicker
          title={picking === "logo" ? "选择 Logo" : "选择二维码"}
          onPick={pickAsset}
          onClose={() => setPicking("")}
        />
      )}
    </section>
  );
}
```

实施修正（已落地，见 ledger Task 12）：`errorText` 改为复用 `web/src/types.ts` 的共享实现（可解析 FastAPI `detail[]`，无回退文案差异时显示“请求失败”）；Logo/二维码增加管理员可见的「清除」按钮（`patch({...: null})`）；`patch()` 会清空上一次的保存提示；`setFont` 去掉 `as BrandFont` 断言；素材选择器搜索框 300ms 防抖并以 `term` 作为查询键，超过 60 条时提示改用关键词搜索。

- [ ] **Step 9: 设置页挂载品牌套件**

`web/src/pages/Settings.tsx`：导入 `import BrandKitPanel from "../components/BrandKitPanel";`，在 `<ApiKeysPanel />` 之后插入：

```tsx
      <BrandKitPanel />
```

- [ ] **Step 10: 前端全量测试与构建**

Run: `cd web && npm test -- --run && npm run build`
Expected: 全部通过、构建成功

- [ ] **Step 11: Commit**

```bash
git add web/src/components/AssetPicker.tsx web/src/components/BrandKitPanel.tsx web/src/publishPreview.ts web/src/__tests__/publishPreview.test.ts web/src/pages/ProjectDetail.tsx web/src/pages/Publish.tsx web/src/pages/Settings.tsx
git commit -m "feat(assets): insert assets into content and preview, add brand kit panel"
```

---

### Task 13: 文档、全量验证与浏览器验收

**Files:**
- Create: `docs/assets-library.md`
- Modify: `docs/review-collaboration.md`
- Modify: `README.md`

**Interfaces:**
- Consumes: Task 1–12 全部产物。
- Produces: 素材库运维与接口文档；审稿文档补充 `nm-asset:` 说明；README 文档索引加入素材库。

- [ ] **Step 1: 编写 `docs/assets-library.md`**

```markdown
# 素材库（DAM）

租户级素材沉淀与复用：上传、标签检索、内容引用、品牌套件与公众号草稿图片替换。

## 存储

- 物理文件在 `assets/{tenant_id}/{name}` 命名空间，与项目文件（`{project_id}/...`）隔离。
- 存储键文件名使用 ASCII（`{uuid}{ext}` / `{uuid}.thumb.jpg`），原始中文文件名只存数据库 `filename`。
- 软删除：`assets.deleted_at` 置位，物理文件保留；已发布文章图片不受影响，新引用不可再用。

## 上传限制

| 项 | 规则 |
|---|---|
| 单文件大小 | ≤ 20 MB（413 `asset_too_large`） |
| 类型白名单 | jpeg / png / webp / gif / mp4 / mp3 / pdf（415 `asset_type_unsupported`） |
| 图片校验 | Pillow 真实格式校验，拒绝 SVG；生成 320px JPEG 缩略图 |
| 标签 | 每个素材最多 20 个，单个 ≤ 32 字 |

## API

| 方法 | 路径 | 角色 |
|---|---|---|
| POST | `/api/assets`（multipart `file`） | editor+ |
| GET | `/api/assets?kind=&tag=&q=&sort=&page=&page_size=` | viewer+ |
| GET | `/api/assets/usage` | viewer+ |
| PATCH | `/api/assets/{id}`（title/tags） | editor+ |
| DELETE | `/api/assets/{id}`（软删除） | editor+ |
| GET | `/api/assets/{id}/usage` | viewer+ |
| GET | `/api/assets/{id}/file` | viewer+ |
| GET | `/api/assets/{id}/download` | viewer+ |
| GET | `/api/assets/files/signed?asset=&exp=&sig=&thumb=` | 公开（签名） |
| POST | `/api/assets/preview-urls`（`{refs: [≤50]}` → `{urls}`） | viewer+ |
| GET / PUT | `/api/brand-kit` | GET viewer+ / PUT admin+ |

## 引用协议

正文用 `![说明](nm-asset:{asset_id})` 引用素材：

- 项目详情「插入素材」写入该协议；素材库「复制引用」可粘贴到任意正文。
- 内容/版本创建时同步 `content_asset_refs`，用于「被引用位置」与删除提示。
- 发布页公众号预览与免登录审稿页把该协议解析为短时效签名 URL。
- 一键公众号草稿会读取素材字节并上传微信图床（与项目文件图片共用去重缓存）；素材已删除或读取失败时保留原图并列入未替换。

## 签名 URL

- 签名 = HMAC-SHA256(master_key 派生密钥, `{tenant_id}\n{asset_id}\n{exp}`)，TTL 15 分钟。
- 响应带 `X-Content-Type-Options: nosniff`；下载接口附 `Content-Disposition`。
- 公开审稿页通过 `/api/public/review/{token}/files?ref=nm-asset:{id}` 转发，签名绑定审稿令牌。

## 品牌套件

- 每租户一条：`logo_asset_id`、`qr_asset_id`、色板（≤8 个 `{name, hex:#RRGGBB}`）、字体（标题/正文，最多 2 项）。
- Logo/二维码必须是本租户未删除的图片素材；软删除素材时由应用层清空 `logo_asset_id` / `qr_asset_id`（`ON DELETE SET NULL` 仅在物理删除素材行时生效）。
- 设置页「品牌套件」编辑；后续排版模板可引用（批次 4 软依赖）。

## 前端

- `/assets` 素材库：网格、类型筛选、标签、搜索、多选上传、详情（预览/元数据/标签编辑/引用位置/复制引用/删除）。
- 项目详情创建内容时「插入素材」；发布页公众号预览即时显示素材图片；设置页「品牌套件」。

## 验证

```bash
cd backend && uv run pytest -q && uv run ruff check .
cd web && npm test -- --run && npm run build
```
```

- [ ] **Step 2: 更新 `docs/review-collaboration.md`**

在「访客与安全」的图片一行（`- 图片通过 15 分钟 HMAC 签名 URL 提供…`）之后追加：

```markdown
- 图片引用支持项目文件与素材库两种：`public_review` 会把正文中的 `nm-asset:{id}` 列入 `files`，`GET /files?ref=nm-asset:{id}` 校验签名后按租户读取未删除素材；素材软删除或跨租户时返回 404，正文保留原图。
```

- [ ] **Step 3: 更新 `README.md` 文档索引**

在文档表格中加入一行（放在运维手册之后）：

```markdown
| [素材库](docs/assets-library.md) | 租户级素材、标签检索、引用协议、签名 URL 与品牌套件 |
```

- [ ] **Step 4: 后端全量验证**

Run: `cd backend && uv run pytest -q`
Expected: 全部通过

Run: `cd backend && uv run ruff check .`
Expected: All checks passed

- [ ] **Step 5: 前端全量验证**

Run: `cd web && npm test -- --run`
Expected: 全部通过

Run: `cd web && npm run build`
Expected: 构建成功

- [ ] **Step 6: 浏览器验收（必须项）**

1. `make dev` 启动后端与前端（或按 README 的本地命令），登录管理员。
2. `/assets`：上传一张 PNG 与一个 PDF；确认网格出现、缩略图可显示、PDF 显示类型占位；按类型筛选、标签过滤、搜索标题；查看租户用量统计。
3. 详情：修改标题与标签并保存；复制引用；打开「被引用位置」为空态。
4. 项目详情创建内容：点「插入素材」选图片，确认正文追加 `![..](nm-asset:..)`；创建后详情显示引用列表包含该内容。
5. 素材库删除该素材：确认提示「已有 1 篇内容引用」，确认删除后列表消失、该素材详情与下载接口返回 404（软删除，物理文件保留在存储中）。
6. 发布页：为该内容创建公众号任务并展开预览，确认预览图片正常显示（签名 URL 解析）；若无公众号账号，至少验证预览中 `nm-asset:` 已替换为 `/api/assets/files/signed`。
7. 审稿：创建审稿链接，在无痕窗口打开 `/review/{token}`，确认素材图片可见。
8. 设置页：选择 Logo/二维码素材、添加两个颜色、填写标题/正文字体并保存；刷新后回显。
9. 公众号草稿（有可用账号时）：执行一键草稿，打开公众号后台确认正文图片为微信图床地址；无可用账号则在交付报告中记录「未验证真实草稿」。

- [ ] **Step 7: Commit**

```bash
git add docs/assets-library.md docs/review-collaboration.md README.md
git commit -m "docs: document asset library and review asset references"
```

---

## 完成标准

- 后端 `pytest` 与 `ruff` 全绿；前端 `npm test -- --run` 与 `npm run build` 全绿。
- 素材上传/检索/标签/软删除/引用追踪/品牌套件/签名 URL/审稿图片/公众号草稿替换全部有自动化测试覆盖。
- 浏览器验收完成第 6 步 1–8；第 9 步有账号则验证，无账号则在报告中注明。

