# 借鉴开源工具的系统升级实施计划（热点选题 / 小红书卡片 / 公众号排版 / 模板与画像）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 按「热点雷达+选题池 → 小红书卡片技能 → 公众号排版预览 → 官方模板+画像栏目」的顺序，把 TrendRadar、self-media-content-workflow、baoyu-skills、doocs/md 的可借鉴能力落到现有系统。

**Architecture:** 不新建服务、不重写现有链路。热点用 arq 定时抓取公开热榜 → 租户关键词规则 → 选题池；卡片复用技能注册表 + PIL 沙箱后处理；公众号排版在前端用 marked + 白名单清洗生成内联样式 HTML；模板与画像字段复用工作流引擎与画像上下文注入。

**Tech Stack:** FastAPI / SQLAlchemy 2.0 async / Alembic / arq / httpx / Pillow；React 19 / Vite / TanStack Query / marked / DOMPurify。

**Spec:** 无独立 spec，需求来自 2026-11-29 对话中的五款开源工具借鉴清单。本计划「实施决定」一节即为约束来源。

## 实施决定

- 热榜只接 3 个公开源（微博、知乎、头条）：抓取失败单源降级，不阻断其他源，不引入登录态。
- 热榜是全租户共享的公共只读数据；关键词规则、选题池按租户隔离。
- 小红书卡片使用 Pillow 渲染（复用 `skills/cover-card` 的字体与产物目录约定），不引入 Chromium，避免后端镜像再增大数百 MB。
- 公众号排版用「marked 解析 + 标签/属性白名单清洗 + 内联样式」在前端完成，不新增接口、不把正文塞进发布任务列表响应。
- 画像已有 positioning/audience/tone，本次只补 `content_pillars`（栏目），不重复造字段。
- 本期不做：飞书/钉钉/企微推送（留作后续）、浏览器自动化发布、小红书开放平台自动发布。
- 不自动执行 `git commit`；用户明确要求时才提交。
- 生产镜像需重建（`fonts-noto-cjk`），部署仍按 `docs/ops.md` 的 app profile 流程。

## Global Constraints

- 多租户：业务表必须继承 `TenantScoped`；跨租户读写一律禁止；隔离测试必须覆盖第二个租户。
- 权限：读取 `viewer_access`，写入 `editor_access`；话题/规则删除使用 `editor_access`，与现有日历等模块口径一致。
- 审计：所有写操作调用 `record` 或 `record_best_effort`，动作名形如 `topic.create`、`trend.watch.delete`。
- 迁移链：A 模块迁移 `down_revision = "d1e2f3a4b5c6"`（当前 head）；D 模块迁移接在 A 模块之后。
- 后端命令统一在 `backend/` 下用 `uv run ...`；测试不触网，外部请求用 `respx` 模拟。
- 前端不引入新依赖（`marked`、`dompurify` 已在 `web/package.json`）；测试环境是 node，DOM 相关逻辑放组件层，纯函数放 `web/src/*.ts`。
- 不在日志、响应体、审计 detail 中出现任何凭据或完整正文；热榜数据本身不含凭据。
- 每个任务结束跑本任务的测试；全量验证只在 E1 跑。

## File Structure

```
backend/app/models/topic.py                 # 新增：TrendItem / TrendWatch / TopicIdea
backend/app/models/profile.py               # 修改：content_pillars 字段
backend/app/services/trends.py              # 新增：热榜抓取、幂等落库、关键词匹配
backend/app/services/notifications.py       # 修改：选题建议通知
backend/app/services/profiles.py            # 修改：画像上下文注入栏目
backend/app/api/topics.py                   # 新增：/trends 与 /topics 路由
backend/app/agent/tools/topics.py           # 新增：trend.list / topic.* 工具
backend/app/agent/registry.py               # 修改：注册 topics 工具
backend/app/agent/roles.py                  # 修改：角色工具白名单
backend/app/worker.py                       # 修改：趋势抓取 cron
backend/app/workflow/templates.py           # 修改：新增「热点选题→成稿」模板
backend/migrations/versions/<rev>_add_trends_and_topics.py
backend/migrations/versions/<rev>_add_profile_content_pillars.py
backend/tests/test_trends.py                # 新增
backend/tests/test_topics.py                # 新增
backend/tests/test_topics_tools.py          # 新增
backend/tests/test_notifications.py         # 修改
skills/xhs-cards/manifest.yaml              # 新增
skills/xhs-cards/prompt.md                  # 新增
skills/xhs-cards/scripts/render_cards.py    # 新增
backend/tests/test_xhs_cards.py             # 新增
web/src/wechat.ts                           # 新增
web/src/__tests__/wechat.test.ts            # 新增
web/src/components/PlatformPreview.tsx      # 修改
web/src/pages/Publish.tsx                   # 修改
web/src/topics.ts                           # 新增
web/src/__tests__/topics.test.ts            # 新增
web/src/pages/Topics.tsx                    # 新增
web/src/auth.ts / nav.ts / NavIcon.tsx      # 修改：导航
web/src/App.tsx                             # 修改：路由
web/src/notifications.ts                    # 修改：topic 标签
web/src/profiles.ts / pages/Profiles.tsx    # 修改：栏目字段
web/src/__tests__/profiles.test.ts          # 修改或新增
web/src/preview.ts                          # 修改：小红书样式
docs/ops.md、README.md、skills/README.md    # 修改
```

---

## 模块 A：热点雷达与选题池

### Task A1: 数据模型与迁移

**Files:**
- Create: `backend/app/models/topic.py`
- Modify: `backend/app/models/__init__.py`
- Create: `backend/migrations/versions/a1b2c3d4e5f6_add_trends_and_topics.py`
- Test: `backend/tests/test_topics.py`

**Interfaces:**
- Produces: `TrendItem`（全局，字段 `platform/external_id/title/url/heat/rank/fetched_at/extra`）、`TrendWatch`（租户，字段 `keyword/platform/min_heat/enabled`）、`TopicIdea`（租户，字段 `title/angle/status/source_trend_id/watch_id/profile_id/project_id/notes/meta`）。

- [ ] **Step 1: 写失败测试**

`backend/tests/test_topics.py`：

```python
import uuid

import pytest
from sqlalchemy.exc import IntegrityError

from app.models.topic import TopicIdea, TrendItem, TrendWatch


async def test_trend_item_unique_platform_external_id(db_session):
    first = TrendItem(
        platform="weibo",
        external_id="hot-1",
        title="热榜第一条",
        fetched_at=__import__("datetime").datetime.now(__import__("datetime").UTC),
    )
    db_session.add(first)
    await db_session.commit()

    db_session.add(
        TrendItem(
            platform="weibo",
            external_id="hot-1",
            title="重复",
            fetched_at=__import__("datetime").datetime.now(__import__("datetime").UTC),
        )
    )
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()


async def test_topic_idea_status_default(db_session, tenant_factory):
    tenant = await tenant_factory()
    idea = TopicIdea(tenant_id=tenant.id, title="AI 选题")
    db_session.add(idea)
    await db_session.commit()
    await db_session.refresh(idea)
    assert idea.status == "suggested"
    assert idea.angle == ""
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_topics.py -q`
Expected: FAIL，`ModuleNotFoundError: app.models.topic`

- [ ] **Step 3: 实现模型**

`backend/app/models/topic.py`：

```python
import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import (
    JSONType,
    TenantScoped,
    TimestampMixin,
    UUIDMixin,
    UtcDateTime,
)


class TrendItem(UUIDMixin, TimestampMixin, __import__("sqlalchemy.orm").orm.DeclarativeBase):
    """公共热榜条目：全租户共享只读，不挂 tenant_id。"""

    __tablename__ = "trend_items"
    __table_args__ = (
        UniqueConstraint(
            "platform", "external_id", name="uq_trend_items_platform_external"
        ),
    )

    platform: Mapped[str] = mapped_column(String(32), index=True)
    external_id: Mapped[str] = mapped_column(String(128))
    title: Mapped[str] = mapped_column(String(300))
    url: Mapped[str] = mapped_column(String(500), default="")
    heat: Mapped[float | None] = mapped_column(Float, nullable=True)
    rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(UtcDateTime, index=True)
    extra: Mapped[dict] = mapped_column(JSONType, default=dict)


class TrendWatch(TenantScoped):
    __tablename__ = "trend_watches"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "keyword", "platform", name="uq_trend_watches_keyword"
        ),
    )

    keyword: Mapped[str] = mapped_column(String(64))
    platform: Mapped[str] = mapped_column(String(32), default="")
    min_heat: Mapped[float] = mapped_column(Float, default=0.0)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class TopicIdea(TenantScoped):
    __tablename__ = "topic_ideas"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "source_trend_id",
            "watch_id",
            name="uq_topic_ideas_source",
        ),
    )

    title: Mapped[str] = mapped_column(String(300))
    angle: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="suggested")
    source_trend_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("trend_items.id", ondelete="SET NULL"),
        nullable=True,
    )
    watch_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("trend_watches.id", ondelete="SET NULL"),
        nullable=True,
    )
    profile_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("profiles.id", ondelete="SET NULL"),
        nullable=True,
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("projects.id", ondelete="SET NULL"),
        nullable=True,
    )
    notes: Mapped[str] = mapped_column(Text, default="")
    meta: Mapped[dict] = mapped_column(JSONType, default=dict)
```

注意：`TrendItem` 必须继承项目的 `Base`，把上面 `__import__("sqlalchemy.orm").orm.DeclarativeBase` 改为：

```python
from app.models.base import Base

class TrendItem(Base, UUIDMixin, TimestampMixin):
    ...
```

顺手在 `backend/app/models/__init__.py` 增加 `from app.models.topic import TopicIdea, TrendItem, TrendWatch  # noqa: F401`，确保 `Base.metadata` 注册到建表与租户清空逻辑。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/test_topics.py -q`
Expected: 2 passed

- [ ] **Step 5: 写迁移**

`backend/migrations/versions/a1b2c3d4e5f6_add_trends_and_topics.py`（`down_revision = "d1e2f3a4b5c6"`）：

```python
"""add trends and topic ideas

Revision ID: a1b2c3d4e5f6
Revises: d1e2f3a4b5c6
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a1b2c3d4e5f6"
down_revision = "d1e2f3a4b5c6"
branch_labels = None
depends_on = None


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
        sa.Column("extra", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trend_items")),
        sa.UniqueConstraint("platform", "external_id", name="uq_trend_items_platform_external"),
    )
    op.create_index(op.f("ix_trend_items_platform"), "trend_items", ["platform"], unique=False)
    op.create_index(op.f("ix_trend_items_fetched_at"), "trend_items", ["fetched_at"], unique=False)

    op.create_table(
        "trend_watches",
        sa.Column("keyword", sa.String(length=64), nullable=False),
        sa.Column("platform", sa.String(length=32), nullable=False),
        sa.Column("min_heat", sa.Float(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trend_watches")),
        sa.UniqueConstraint("tenant_id", "keyword", "platform", name="uq_trend_watches_keyword"),
    )
    op.create_index(op.f("ix_trend_watches_tenant_id"), "trend_watches", ["tenant_id"], unique=False)

    op.create_table(
        "topic_ideas",
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("angle", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("source_trend_id", sa.Uuid(), nullable=True),
        sa.Column("watch_id", sa.Uuid(), nullable=True),
        sa.Column("profile_id", sa.Uuid(), nullable=True),
        sa.Column("project_id", sa.Uuid(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("meta", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_topic_ideas")),
        sa.ForeignKeyConstraint(["source_trend_id"], ["trend_items.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["watch_id"], ["trend_watches.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["profile_id"], ["profiles.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="SET NULL"),
        sa.UniqueConstraint("tenant_id", "source_trend_id", "watch_id", name="uq_topic_ideas_source"),
    )
    op.create_index(op.f("ix_topic_ideas_tenant_id"), "topic_ideas", ["tenant_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_topic_ideas_tenant_id"), table_name="topic_ideas")
    op.drop_table("topic_ideas")
    op.drop_index(op.f("ix_trend_watches_tenant_id"), table_name="trend_watches")
    op.drop_table("trend_watches")
    op.drop_index(op.f("ix_trend_items_fetched_at"), table_name="trend_items")
    op.drop_index(op.f("ix_trend_items_platform"), table_name="trend_items")
    op.drop_table("trend_items")
```

- [ ] **Step 6: 校验迁移链**

Run: `cd backend && uv run alembic heads && uv run alembic upgrade head --sql | tail -5`
Expected: head 为 `a1b2c3d4e5f6`；SQL 末尾包含 `CREATE TABLE topic_ideas`

---

### Task A2: 热榜抓取服务

**Files:**
- Create: `backend/app/services/trends.py`
- Test: `backend/tests/test_trends.py`

**Interfaces:**
- Produces: `TrendRecord(platform, external_id, title, url="", heat=None, rank=None)`；`fetch_trends(client=None) -> list[TrendRecord]`；`upsert_trends(session, records, now) -> int`；`match_watches(session, *, now, window=timedelta(hours=48), per_watch=3) -> int`；`sync_trends(session, *, now=None) -> dict[str, int]`。

- [ ] **Step 1: 写失败测试**

`backend/tests/test_trends.py`：

```python
from datetime import UTC, datetime, timedelta

import httpx
import respx

from app.models.topic import TopicIdea, TrendWatch
from app.services.trends import (
    TrendRecord,
    fetch_trends,
    match_watches,
    upsert_trends,
)

WEIBO = "https://weibo.com/ajax/side/hotSearch"
ZHIHU = "https://www.zhihu.com/api/v3/feed/topstory/hot-lists/total?limit=50"
TOUTIAO = "https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc"


@respx.mock
async def test_fetch_trends_parses_three_sources():
    respx.get(WEIBO).mock(
        return_value=httpx.Response(
            200, json={"data": {"realtime": [{"word": "AI 写作", "num": 12345}]}}
        )
    )
    respx.get(ZHIHU).mock(
        return_value=httpx.Response(
            200,
            json={
                "data": [
                    {
                        "target": {"id": 42, "title": "如何评价 AI 写作？"},
                        "detail_text": "100 万热度",
                    }
                ]
            },
        )
    )
    respx.get(TOUTIAO).mock(
        return_value=httpx.Response(
            200,
            json={"data": [{"Title": "头条热榜", "Url": "https://toutiao.com/a/1", "HotValue": "9000"}]},
        )
    )

    records = await fetch_trends()

    assert {r.platform for r in records} == {"weibo", "zhihu", "toutiao"}
    assert all(r.title for r in records)
    weibo = next(r for r in records if r.platform == "weibo")
    assert weibo.external_id == "weibo:AI 写作"
    zhihu = next(r for r in records if r.platform == "zhihu")
    assert zhihu.url == "https://www.zhihu.com/question/42"


@respx.mock
async def test_fetch_trends_survives_one_broken_source():
    respx.get(WEIBO).mock(return_value=httpx.Response(200, json={"data": {"realtime": []}}))
    respx.get(ZHIHU).mock(return_value=httpx.Response(500))
    respx.get(TOUTIAO).mock(return_value=httpx.Response(200, json={"data": []}))

    assert await fetch_trends() == []


async def test_upsert_is_idempotent(db_session):
    now = datetime.now(UTC)
    records = [TrendRecord("weibo", "weibo:1", "标题", "https://x", 100.0, 1)]
    assert await upsert_trends(db_session, records, now) == 1
    assert await upsert_trends(db_session, records, now) == 0
    count = (
        await db_session.execute(
            __import__("sqlalchemy").select(__import__("app.models.topic", fromlist=["TrendItem"]).TrendItem)
        )
    ).scalars().all()
    assert len(count) == 1


async def test_match_watches_creates_idea_once(db_session, tenant_factory):
    tenant = await tenant_factory()
    now = datetime.now(UTC)
    await upsert_trends(
        db_session,
        [TrendRecord("weibo", "weibo:ai", "AI 写作新工具", "", 500.0, 1)],
        now,
    )
    watch = TrendWatch(tenant_id=tenant.id, keyword="AI", platform="", min_heat=0)
    db_session.add(watch)
    await db_session.commit()

    assert await match_watches(db_session, now=now) == 1
    assert await match_watches(db_session, now=now) == 0
    ideas = (
        await db_session.execute(
            __import__("sqlalchemy").select(TopicIdea).where(TopicIdea.tenant_id == tenant.id)
        )
    ).scalars().all()
    assert [idea.title for idea in ideas] == ["AI 写作新工具"]
    assert ideas[0].status == "suggested"


async def test_match_watches_skips_stale_items(db_session, tenant_factory):
    tenant = await tenant_factory()
    now = datetime.now(UTC)
    await upsert_trends(
        db_session,
        [TrendRecord("weibo", "weibo:old", "AI 旧闻", "", 1.0, 1)],
        now - timedelta(hours=72),
    )
    db_session.add(TrendWatch(tenant_id=tenant.id, keyword="AI", platform="", min_heat=0))
    await db_session.commit()
    assert await match_watches(db_session, now=now) == 0
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_trends.py -q`
Expected: FAIL，`ModuleNotFoundError: app.services.trends`

- [ ] **Step 3: 实现服务**

`backend/app/services/trends.py`：

```python
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.tenant import Tenant
from app.models.topic import TopicIdea, TrendItem, TrendWatch

logger = logging.getLogger(__name__)

USER_AGENT = "Mozilla/5.0 (compatible; newmedia-trend/0.1)"
TIMEOUT = httpx.Timeout(10.0)
SOURCES = {
    "weibo": "https://weibo.com/ajax/side/hotSearch",
    "zhihu": "https://www.zhihu.com/api/v3/feed/topstory/hot-lists/total?limit=50",
    "toutiao": "https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc",
}


@dataclass(frozen=True)
class TrendRecord:
    platform: str
    external_id: str
    title: str
    url: str = ""
    heat: float | None = None
    rank: int | None = None


def _heat(value: object) -> float | None:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def parse_weibo(payload: dict) -> list[TrendRecord]:
    records: list[TrendRecord] = []
    for index, item in enumerate((payload.get("data") or {}).get("realtime") or [], 1):
        word = str(item.get("word") or item.get("note") or "").strip()
        if not word:
            continue
        records.append(
            TrendRecord(
                platform="weibo",
                external_id=f"weibo:{word}",
                title=word[:300],
                url=f"https://s.weibo.com/weibo?q=%23{quote(word)}%23",
                heat=_heat(item.get("num")),
                rank=index,
            )
        )
        if len(records) >= 100:
            break
    return records


def parse_zhihu(payload: dict) -> list[TrendRecord]:
    records: list[TrendRecord] = []
    for index, item in enumerate(payload.get("data") or [], 1):
        target = item.get("target") or {}
        title = str(target.get("title") or "").strip()
        if not title:
            continue
        question_id = target.get("id")
        heat_text = str(item.get("detail_text") or "").split(" ")[0]
        records.append(
            TrendRecord(
                platform="zhihu",
                external_id=f"zhihu:{question_id or title}",
                title=title[:300],
                url=(
                    f"https://www.zhihu.com/question/{question_id}"
                    if question_id
                    else ""
                ),
                heat=_heat(heat_text),
                rank=index,
            )
        )
        if len(records) >= 100:
            break
    return records


def parse_toutiao(payload: dict) -> list[TrendRecord]:
    records: list[TrendRecord] = []
    for index, item in enumerate(payload.get("data") or [], 1):
        title = str(item.get("Title") or "").strip()
        if not title:
            continue
        records.append(
            TrendRecord(
                platform="toutiao",
                external_id=f"toutiao:{title}",
                title=title[:300],
                url=str(item.get("Url") or "")[:500],
                heat=_heat(item.get("HotValue")),
                rank=index,
            )
        )
        if len(records) >= 100:
            break
    return records


PARSERS = {"weibo": parse_weibo, "zhihu": parse_zhihu, "toutiao": parse_toutiao}


async def fetch_trends(client: httpx.AsyncClient | None = None) -> list[TrendRecord]:
    owns = client is None
    client = client or httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT
    )
    records: list[TrendRecord] = []
    try:
        for platform, url in SOURCES.items():
            try:
                response = await client.get(url)
                response.raise_for_status()
                records.extend(PARSERS[platform](response.json()))
            except Exception:  # noqa: BLE001 - 单源失败不阻断其他源
                logger.warning("趋势源抓取失败 platform=%s", platform, exc_info=True)
    finally:
        if owns:
            await client.aclose()
    return records


async def upsert_trends(
    session: AsyncSession, records: list[TrendRecord], now: datetime
) -> int:
    inserted = 0
    for record in records:
        existing = (
            await session.execute(
                select(TrendItem).where(
                    TrendItem.platform == record.platform,
                    TrendItem.external_id == record.external_id,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            existing.title = record.title
            existing.url = record.url
            existing.heat = record.heat
            existing.rank = record.rank
            existing.fetched_at = now
            continue
        try:
            async with session.begin_nested():
                session.add(
                    TrendItem(
                        platform=record.platform,
                        external_id=record.external_id,
                        title=record.title,
                        url=record.url,
                        heat=record.heat,
                        rank=record.rank,
                        fetched_at=now,
                    )
                )
                await session.flush()
            inserted += 1
        except IntegrityError:
            # 并发刷新时另一执行者已插入同一热榜条目
            continue
    await session.commit()
    return inserted


async def match_watches(
    session: AsyncSession,
    *,
    now: datetime,
    window: timedelta = timedelta(hours=48),
    per_watch: int = 3,
) -> int:
    watches = (
        await session.execute(
            select(TrendWatch)
            .join(Tenant, Tenant.id == TrendWatch.tenant_id)
            .where(TrendWatch.enabled.is_(True), Tenant.status == "active")
        )
    ).scalars().all()
    created = 0
    for watch in watches:
        statement = select(TrendItem).where(
            TrendItem.fetched_at >= now - window,
            TrendItem.title.ilike(f"%{watch.keyword}%"),
        )
        if watch.platform:
            statement = statement.where(TrendItem.platform == watch.platform)
        if watch.min_heat:
            statement = statement.where(TrendItem.heat >= watch.min_heat)
        items = (
            await session.execute(
                statement.order_by(TrendItem.fetched_at.desc()).limit(100)
            )
        ).scalars().all()
        matched = 0
        for item in items:
            if matched >= per_watch:
                break
            exists = (
                await session.execute(
                    select(TopicIdea.id)
                    .where(
                        TopicIdea.tenant_id == watch.tenant_id,
                        TopicIdea.source_trend_id == item.id,
                        TopicIdea.watch_id == watch.id,
                    )
                    .limit(1)
                )
            ).first()
            if exists is not None:
                continue
            session.add(
                TopicIdea(
                    tenant_id=watch.tenant_id,
                    title=item.title,
                    status="suggested",
                    source_trend_id=item.id,
                    watch_id=watch.id,
                )
            )
            created += 1
            matched += 1
    await session.commit()
    return created


async def sync_trends(
    session: AsyncSession, *, now: datetime | None = None
) -> dict[str, int]:
    current = now or datetime.now(UTC)
    records = await fetch_trends()
    inserted = await upsert_trends(session, records, current)
    matched = await match_watches(session, now=current)
    return {"fetched": len(records), "inserted": inserted, "matched": matched}
```

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/test_trends.py -q`
Expected: 5 passed

---

### Task A3: 定时任务接入

**Files:**
- Modify: `backend/app/worker.py:1260-1283`
- Test: `backend/tests/test_trends.py`

**Interfaces:**
- Produces: `refresh_trends_job(_ctx=None, *, session_factory=SessionLocal, now=None)`；cron `job_id="trend-refresh"`，每 20 分钟一次。

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_trends.py` 追加：

```python
from app import worker


def test_trend_cron_registered():
    job_ids = {job.name if hasattr(job, "name") else getattr(job, "job_id", "") for job in worker.WorkerSettings.cron_jobs}
    assert "trend-refresh" in job_ids or any(
        getattr(job, "job_id", "") == "trend-refresh" for job in worker.WorkerSettings.cron_jobs
    )


async def test_refresh_trends_job_swallows_errors(monkeypatch, db_session):
    async def boom(*_args, **_kwargs):
        raise RuntimeError("network down")

    monkeypatch.setattr(worker, "sync_trends", boom)
    ctx = __import__("contextlib").nullcontext(db_session)
    assert await worker.refresh_trends_job(session_factory=lambda: ctx) is None
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_trends.py -q`
Expected: FAIL，`AttributeError: module 'app.worker' has no attribute 'refresh_trends_job'`

- [ ] **Step 3: 实现 job 与 cron**

在 `backend/app/worker.py` 增加：

```python
from app.services.trends import sync_trends


async def refresh_trends_job(
    _ctx: dict | None = None,
    *,
    session_factory: Callable[
        [], AbstractAsyncContextManager[AsyncSession]
    ] = SessionLocal,
    now: datetime | None = None,
) -> dict[str, int] | None:
    """抓取公开热榜并匹配租户关键词；任何失败只记录，不影响下一次 cron。"""
    async with session_factory() as session:
        try:
            result = await sync_trends(session, now=now)
        except Exception:
            logger.exception("趋势抓取失败")
            await session.rollback()
            return None
    if result["inserted"] or result["matched"]:
        logger.info(
            "趋势刷新：抓取 %s、新增 %s、匹配选题 %s",
            result["fetched"],
            result["inserted"],
            result["matched"],
        )
    return result
```

在 `WorkerSettings.cron_jobs` 增加：

```python
        cron(refresh_trends_job, minute={0, 20, 40}, job_id="trend-refresh"),
```

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/test_trends.py -q`
Expected: 7 passed

---

### Task A4: 趋势与选题 API

**Files:**
- Create: `backend/app/api/topics.py`
- Modify: `backend/app/main.py`（include routers）
- Test: `backend/tests/test_topics.py`

**Interfaces:**
- Produces:
  - `GET /api/trends?platform=&hours=24` → `{items: [{id, platform, title, url, heat, rank, fetched_at, matched}]}`
  - `GET/POST/DELETE /api/trends/watches`
  - `GET/POST/PATCH/DELETE /api/topics`
  - `POST /api/topics/{id}/promote` → `{topic_id, project_id}`
- Consumes: Task A1 模型、Task A2 `match_watches` 的口径。

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_topics.py` 追加：

```python
from datetime import UTC, datetime

from app.models.topic import TopicIdea, TrendItem

OTHER_TENANT = "00000000-0000-0000-0000-000000000002"


async def test_watch_crud_and_isolation(auth_client, db_session):
    created = await auth_client.post(
        "/api/trends/watches", json={"keyword": "AI", "platform": "", "min_heat": 0}
    )
    assert created.status_code == 201, created.text
    watch_id = created.json()["id"]

    db_session.add(
        TrendWatch(tenant_id=OTHER_TENANT, keyword="别人的关键词", platform="", min_heat=0)
    )
    await db_session.commit()

    listed = await auth_client.get("/api/trends/watches")
    assert listed.status_code == 200
    assert [row["keyword"] for row in listed.json()["items"]] == ["AI"]

    deleted = await auth_client.delete(f"/api/trends/watches/{watch_id}")
    assert deleted.status_code == 204


async def test_topics_crud_and_promote(auth_client, db_session):
    db_session.add(
        TopicIdea(tenant_id="00000000-0000-0000-0000-000000000001", title="隔离选题")
    )
    db_session.add(TopicIdea(tenant_id=OTHER_TENANT, title="他人选题"))
    await db_session.commit()

    listed = await auth_client.get("/api/topics")
    assert [row["title"] for row in listed.json()["items"]] == ["隔离选题"]

    created = await auth_client.post(
        "/api/topics", json={"title": "AI 写作工具盘点", "angle": "对比三条路线"}
    )
    assert created.status_code == 201, created.text
    topic_id = created.json()["id"]

    promoted = await auth_client.post(f"/api/topics/{topic_id}/promote")
    assert promoted.status_code == 200, promoted.text
    payload = promoted.json()
    project = await auth_client.get(f"/api/projects/{payload['project_id']}")
    assert project.status_code == 200
    assert project.json()["title"] == "AI 写作工具盘点"

    patched = await auth_client.patch(
        f"/api/topics/{topic_id}", json={"status": "archived"}
    )
    assert patched.json()["status"] == "archived"

    removed = await auth_client.delete(f"/api/topics/{topic_id}")
    assert removed.status_code == 204


async def test_trends_viewer_reads_recent_items(auth_client, db_session):
    db_session.add(
        TrendItem(
            platform="weibo",
            external_id="weibo:viewer",
            title="AI 热点",
            fetched_at=datetime.now(UTC),
        )
    )
    await db_session.commit()
    response = await auth_client.get("/api/trends?hours=24")
    assert response.status_code == 200
    assert [item["title"] for item in response.json()["items"]] == ["AI 热点"]
    assert response.json()["items"][0]["matched"] is False
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_topics.py -q`
Expected: FAIL（404 或 405）

- [ ] **Step 3: 实现路由**

`backend/app/api/topics.py`（完整实现）：

```python
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.errors import AppError
from app.models.project import Project
from app.models.topic import TopicIdea, TrendItem, TrendWatch
from app.models.user import User
from app.permissions import editor_access, viewer_access
from app.services.audit import record

trends_router = APIRouter(prefix="/trends", tags=["trends"])
router = APIRouter(prefix="/topics", tags=["topics"])

TOPIC_STATUSES = {"suggested", "selected", "archived"}


class WatchIn(BaseModel):
    keyword: str = Field(min_length=1, max_length=64)
    platform: str = Field(default="", max_length=32)
    min_heat: float = Field(default=0, ge=0)


class WatchOut(BaseModel):
    id: str
    keyword: str
    platform: str
    min_heat: float
    enabled: bool


class WatchList(BaseModel):
    items: list[WatchOut]


class TrendOut(BaseModel):
    id: str
    platform: str
    title: str
    url: str
    heat: float | None
    rank: int | None
    fetched_at: datetime
    matched: bool


class TrendList(BaseModel):
    items: list[TrendOut]


class TopicIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    angle: str = ""
    profile_id: uuid.UUID | None = None
    source_trend_id: uuid.UUID | None = None


class TopicPatch(BaseModel):
    status: str | None = None
    angle: str | None = None


class TopicOut(BaseModel):
    id: str
    title: str
    angle: str
    status: str
    project_id: str | None
    source_trend_id: str | None
    created_at: datetime


class TopicList(BaseModel):
    items: list[TopicOut]


class PromoteOut(BaseModel):
    topic_id: str
    project_id: str


def _topic_out(idea: TopicIdea) -> TopicOut:
    return TopicOut(
        id=str(idea.id),
        title=idea.title,
        angle=idea.angle,
        status=idea.status,
        project_id=str(idea.project_id) if idea.project_id else None,
        source_trend_id=str(idea.source_trend_id) if idea.source_trend_id else None,
        created_at=idea.created_at,
    )


@trends_router.get("", response_model=TrendList)
async def list_trends(
    platform: str = "",
    hours: int = 24,
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> TrendList:
    hours = max(1, min(168, hours))
    statement = select(TrendItem).where(
        TrendItem.fetched_at >= datetime.now(UTC) - timedelta(hours=hours)
    )
    if platform:
        statement = statement.where(TrendItem.platform == platform)
    rows = (
        await session.execute(
            statement.order_by(TrendItem.fetched_at.desc(), TrendItem.rank).limit(100)
        )
    ).scalars().all()
    watches = (
        await session.execute(
            select(TrendWatch).where(
                TrendWatch.tenant_id == user.tenant_id,
                TrendWatch.enabled.is_(True),
            )
        )
    ).scalars().all()
    items = []
    for row in rows:
        matched = any(
            watch.keyword.lower() in row.title.lower()
            and (not watch.platform or watch.platform == row.platform)
            for watch in watches
        )
        items.append(
            TrendOut(
                id=str(row.id),
                platform=row.platform,
                title=row.title,
                url=row.url,
                heat=row.heat,
                rank=row.rank,
                fetched_at=row.fetched_at,
                matched=matched,
            )
        )
    return TrendList(items=items)


@trends_router.get("/watches", response_model=WatchList)
async def list_watches(
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> WatchList:
    rows = (
        await session.execute(
            select(TrendWatch)
            .where(TrendWatch.tenant_id == user.tenant_id)
            .order_by(TrendWatch.created_at.desc())
        )
    ).scalars().all()
    return WatchList(
        items=[
            WatchOut(
                id=str(row.id),
                keyword=row.keyword,
                platform=row.platform,
                min_heat=row.min_heat,
                enabled=row.enabled,
            )
            for row in rows
        ]
    )


@trends_router.post("/watches", response_model=WatchOut, status_code=201)
async def create_watch(
    payload: WatchIn,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> WatchOut:
    watch = TrendWatch(
        tenant_id=user.tenant_id,
        keyword=payload.keyword.strip(),
        platform=payload.platform,
        min_heat=payload.min_heat,
    )
    if not watch.keyword:
        raise AppError("invalid_arguments", "关键词不能为空", 422)
    session.add(watch)
    try:
        await session.commit()
    except Exception:
        await session.rollback()
        raise AppError("already_exists", "该关键词已存在", 409) from None
    await session.refresh(watch)
    await record(
        session,
        tenant_id=user.tenant_id,
        action="trend.watch.create",
        actor=user,
        resource_type="trend_watch",
        resource_id=str(watch.id),
        detail={"keyword": watch.keyword, "platform": watch.platform},
    )
    return WatchOut(
        id=str(watch.id),
        keyword=watch.keyword,
        platform=watch.platform,
        min_heat=watch.min_heat,
        enabled=watch.enabled,
    )


@trends_router.delete("/watches/{watch_id}", status_code=204)
async def delete_watch(
    watch_id: str,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> None:
    watch = await session.get(TrendWatch, uuid.UUID(watch_id))
    if watch is None or watch.tenant_id != user.tenant_id:
        raise AppError("not_found", "关键词规则不存在", 404)
    await session.delete(watch)
    await session.commit()
    await record(
        session,
        tenant_id=user.tenant_id,
        action="trend.watch.delete",
        actor=user,
        resource_type="trend_watch",
        resource_id=watch_id,
        detail={"keyword": watch.keyword},
    )


@router.get("", response_model=TopicList)
async def list_topics(
    status: str = "",
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> TopicList:
    statement = select(TopicIdea).where(TopicIdea.tenant_id == user.tenant_id)
    if status:
        statement = statement.where(TopicIdea.status == status)
    rows = (
        await session.execute(
            statement.order_by(TopicIdea.created_at.desc()).limit(200)
        )
    ).scalars().all()
    return TopicList(items=[_topic_out(row) for row in rows])


@router.post("", response_model=TopicOut, status_code=201)
async def create_topic(
    payload: TopicIn,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> TopicOut:
    idea = TopicIdea(
        tenant_id=user.tenant_id,
        title=payload.title.strip(),
        angle=payload.angle.strip(),
        profile_id=payload.profile_id,
        source_trend_id=payload.source_trend_id,
        status="selected",
    )
    session.add(idea)
    await session.commit()
    await session.refresh(idea)
    await record(
        session,
        tenant_id=user.tenant_id,
        action="topic.create",
        actor=user,
        resource_type="topic_idea",
        resource_id=str(idea.id),
        detail={"title": idea.title[:80]},
    )
    return _topic_out(idea)


@router.patch("/{topic_id}", response_model=TopicOut)
async def update_topic(
    topic_id: str,
    payload: TopicPatch,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> TopicOut:
    idea = await session.get(TopicIdea, uuid.UUID(topic_id))
    if idea is None or idea.tenant_id != user.tenant_id:
        raise AppError("not_found", "选题不存在", 404)
    if payload.status is not None:
        if payload.status not in TOPIC_STATUSES:
            raise AppError("invalid_arguments", "状态不合法", 422)
        idea.status = payload.status
    if payload.angle is not None:
        idea.angle = payload.angle.strip()
    await session.commit()
    await session.refresh(idea)
    await record(
        session,
        tenant_id=user.tenant_id,
        action="topic.update",
        actor=user,
        resource_type="topic_idea",
        resource_id=str(idea.id),
        detail={"status": idea.status},
    )
    return _topic_out(idea)


@router.delete("/{topic_id}", status_code=204)
async def delete_topic(
    topic_id: str,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> None:
    idea = await session.get(TopicIdea, uuid.UUID(topic_id))
    if idea is None or idea.tenant_id != user.tenant_id:
        raise AppError("not_found", "选题不存在", 404)
    await session.delete(idea)
    await session.commit()
    await record(
        session,
        tenant_id=user.tenant_id,
        action="topic.delete",
        actor=user,
        resource_type="topic_idea",
        resource_id=topic_id,
        detail={"title": idea.title[:80]},
    )


@router.post("/{topic_id}/promote", response_model=PromoteOut)
async def promote_topic(
    topic_id: str,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> PromoteOut:
    idea = await session.get(TopicIdea, uuid.UUID(topic_id))
    if idea is None or idea.tenant_id != user.tenant_id:
        raise AppError("not_found", "选题不存在", 404)
    if idea.project_id is not None:
        return PromoteOut(topic_id=str(idea.id), project_id=str(idea.project_id))
    project = Project(
        tenant_id=user.tenant_id,
        title=idea.title,
        topic=idea.angle or idea.title,
        profile_id=idea.profile_id,
        status="draft",
    )
    session.add(project)
    await session.flush()
    idea.project_id = project.id
    idea.status = "selected"
    await session.commit()
    await record(
        session,
        tenant_id=user.tenant_id,
        action="topic.promote",
        actor=user,
        resource_type="topic_idea",
        resource_id=str(idea.id),
        detail={"project_id": str(project.id)},
    )
    return PromoteOut(topic_id=str(idea.id), project_id=str(project.id))
```

在 `backend/app/main.py` 增加：

```python
from app.api.topics import router as topics_router
from app.api.topics import trends_router

app.include_router(trends_router, prefix="/api")
app.include_router(topics_router, prefix="/api")
```

若已有统一 include 循环，按同样方式补齐两个 router。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/test_topics.py -q`
Expected: 5 passed

---

### Task A5: Agent 工具接入

**Files:**
- Create: `backend/app/agent/tools/topics.py`
- Modify: `backend/app/agent/registry.py`
- Modify: `backend/app/agent/roles.py`
- Test: `backend/tests/test_topics_tools.py`

**Interfaces:**
- Produces: `trend.list`（read）、`topic.list`（read）、`topic.create`（low）、`topic.promote`（low），均带 `SPECS` 列表 `SPECS`。

- [ ] **Step 1: 写失败测试**

`backend/tests/test_topics_tools.py`：

```python
import uuid

from app.agent.contracts import ToolContext
from app.agent.registry import get_tool_registry
from app.agent.tools import topics as topics_tools
from app.models.topic import TopicIdea


def test_registry_contains_topic_tools():
    names = set(get_tool_registry().names())
    assert {"trend.list", "topic.list", "topic.create", "topic.promote"} <= names


async def test_topic_create_tool(db_session, tenant_factory):
    tenant = await tenant_factory()
    ctx = ToolContext(
        session=db_session,
        tenant_id=tenant.id,
        user_id=uuid.uuid4(),
        run_id="run-1",
        step_index=1,
        gateway=None,  # type: ignore[arg-type]
        storage=None,  # type: ignore[arg-type]
        registry=None,  # type: ignore[arg-type]
        queue=None,
        settings=None,  # type: ignore[arg-type]
    )
    result = await topics_tools.create_topic(
        ctx, {"title": "AI 选题", "angle": "三条路线"}
    )
    assert "AI 选题" in result.summary
    idea = (
        await db_session.execute(
            __import__("sqlalchemy").select(TopicIdea).where(TopicIdea.tenant_id == tenant.id)
        )
    ).scalar_one()
    assert idea.angle == "三条路线"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_topics_tools.py -q`
Expected: FAIL，`ImportError`

- [ ] **Step 3: 实现工具与注册**

`backend/app/agent/tools/topics.py`：

```python
import uuid

from sqlalchemy import select

from app.agent.contracts import ToolContext, ToolResult, ToolSpec
from app.agent.tools._common import int_arg, schema
from app.errors import AppError
from app.models.project import Project
from app.models.topic import TopicIdea, TrendItem


async def list_trends(ctx: ToolContext, args: dict) -> ToolResult:
    limit = int_arg(args, "limit", default=20, minimum=1, maximum=50)
    rows = (
        await ctx.session.execute(
            select(TrendItem)
            .order_by(TrendItem.fetched_at.desc(), TrendItem.rank)
            .limit(limit)
        )
    ).scalars().all()
    items = [
        {
            "platform": row.platform,
            "title": row.title,
            "url": row.url,
            "heat": row.heat,
        }
        for row in rows
    ]
    return ToolResult(summary=f"最近 {len(items)} 条热榜", data={"items": items})


async def list_topics(ctx: ToolContext, args: dict) -> ToolResult:
    limit = int_arg(args, "limit", default=20, minimum=1, maximum=50)
    rows = (
        await ctx.session.execute(
            select(TopicIdea)
            .where(TopicIdea.tenant_id == ctx.tenant_id)
            .order_by(TopicIdea.created_at.desc())
            .limit(limit)
        )
    ).scalars().all()
    items = [
        {"id": str(row.id), "title": row.title, "status": row.status}
        for row in rows
    ]
    return ToolResult(summary=f"选题池有 {len(items)} 条", data={"items": items})


async def create_topic(ctx: ToolContext, args: dict) -> ToolResult:
    title = str(args.get("title") or "").strip()
    if not title:
        raise AppError("invalid_arguments", "title 不能为空", 422)
    idea = TopicIdea(
        tenant_id=ctx.tenant_id,
        title=title[:300],
        angle=str(args.get("angle") or "").strip(),
        status="selected",
    )
    ctx.session.add(idea)
    await ctx.session.commit()
    await ctx.session.refresh(idea)
    return ToolResult(
        summary=f"已加入选题池：{idea.title}",
        data={"id": str(idea.id)},
    )


async def promote_topic(ctx: ToolContext, args: dict) -> ToolResult:
    try:
        topic_id = uuid.UUID(str(args.get("topic_id")))
    except (TypeError, ValueError):
        raise AppError("invalid_arguments", "topic_id 不合法", 422) from None
    idea = await ctx.session.get(TopicIdea, topic_id)
    if idea is None or idea.tenant_id != ctx.tenant_id:
        raise AppError("not_found", "选题不存在", 404)
    if idea.project_id is None:
        project = Project(
            tenant_id=ctx.tenant_id,
            title=idea.title,
            topic=idea.angle or idea.title,
            profile_id=idea.profile_id,
            status="draft",
        )
        ctx.session.add(project)
        await ctx.session.flush()
        idea.project_id = project.id
    idea.status = "selected"
    await ctx.session.commit()
    return ToolResult(
        summary=f"已建立项目：{idea.title}",
        data={"topic_id": str(idea.id), "project_id": str(idea.project_id)},
    )


SPECS = [
    ToolSpec(
        name="trend.list",
        description="列出最近抓取的公开平台热榜（微博/知乎/头条）。",
        input_schema=schema({"limit": {"type": "integer", "minimum": 1, "maximum": 50}}),
        risk="read",
        handler=list_trends,
    ),
    ToolSpec(
        name="topic.list",
        description="列出当前租户选题池。",
        input_schema=schema({"limit": {"type": "integer", "minimum": 1, "maximum": 50}}),
        risk="read",
        handler=list_topics,
    ),
    ToolSpec(
        name="topic.create",
        description="把一个选题写入选题池（状态为 selected）。",
        input_schema=schema(
            {
                "title": {"type": "string", "minLength": 1, "maxLength": 300},
                "angle": {"type": "string"},
            },
            required=["title"],
        ),
        risk="low",
        handler=create_topic,
    ),
    ToolSpec(
        name="topic.promote",
        description="把选题池中的选题转为项目草稿。",
        input_schema=schema(
            {"topic_id": {"type": "string"}}, required=["topic_id"]
        ),
        risk="low",
        handler=promote_topic,
    ),
]
```

`backend/app/agent/registry.py` 的 `build_registry()`：在 import 元组与注册循环里加入 `topics`。

`backend/app/agent/roles.py`：`PLANNER_TOOLS` 增加 `"trend.list"`、`"topic.list"`；`creator` 的 tools 增加 `"topic.create"`、`"topic.promote"`。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/test_topics_tools.py -q`
Expected: 2 passed

---

### Task A6: 选题建议进入通知中心

**Files:**
- Modify: `backend/app/services/notifications.py`
- Modify: `backend/tests/test_notifications.py`
- Modify: `web/src/notifications.ts`

**Interfaces:**
- Produces: 通知 `kind="topic"`、`source="topic"`、`href="/topics"`，计数键 `topic`。

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_notifications.py` 追加：

```python
from app.models.topic import TopicIdea


async def test_suggested_topics_appear(auth_client, db_session):
    db_session.add(
        TopicIdea(
            tenant_id="00000000-0000-0000-0000-000000000001",
            title="AI 选题建议",
            status="suggested",
        )
    )
    await db_session.commit()
    response = await auth_client.get("/api/notifications")
    assert response.status_code == 200
    payload = response.json()
    assert payload["counts"]["topic"] == 1
    assert any(
        item["kind"] == "topic" and item["href"] == "/topics"
        for item in payload["items"]
    )
```

前端测试 `web/src/__tests__/notifications.test.ts` 追加断言：`kindLabel("topic") === "选题建议"`（若已有等价函数名，按实际导出的标签函数补充）。

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_notifications.py -q`
Expected: FAIL，`KeyError: 'topic'`

- [ ] **Step 3: 实现**

`backend/app/services/notifications.py`：

```python
from app.models.topic import TopicIdea

KINDS = ("approval", "review", "failure", "topic")
```

新增收集函数并在 `collect_notifications` 中合并：

```python
async def _topic_items(session: AsyncSession, tenant_id: str) -> list[dict]:
    rows = (
        await session.execute(
            select(TopicIdea)
            .where(
                TopicIdea.tenant_id == tenant_id,
                TopicIdea.status == "suggested",
                TopicIdea.created_at >= datetime.now(UTC) - FAILURE_WINDOW,
            )
            .order_by(TopicIdea.created_at.desc())
            .limit(ITEM_LIMIT)
        )
    ).scalars().all()
    return [
        _item(
            kind="topic",
            source="topic",
            severity="info",
            title="新的热点选题建议",
            detail=_excerpt(row.title),
            href="/topics",
            ref=row.id,
            at=row.created_at,
        )
        for row in rows
    ]
```

在 `collect_notifications` 汇总 items 的位置追加 `items.extend(await _topic_items(session, tenant_id))`，再按 `created_at` 倒序截断。前端 `web/src/notifications.ts` 的 kind 标签映射加入 `topic: "选题建议"`。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/test_notifications.py -q && cd .. && npm --prefix web run test -- notifications`
Expected: backend passed；web notifications 用例通过

---

### Task A7: 前端「选题」页面

**Files:**
- Create: `web/src/topics.ts`、`web/src/pages/Topics.tsx`
- Modify: `web/src/auth.ts`、`web/src/components/NavIcon.tsx`、`web/src/App.tsx`
- Test: `web/src/__tests__/topics.test.ts`

**Interfaces:**
- Consumes: Task A4 的 `/api/trends`、`/api/trends/watches`、`/api/topics`。
- Produces: 路由 `/topics`；导航项 `{to:"/topics", label:"选题", minRole:"viewer", group:"content", icon:"topics"}`；纯函数 `matchesWatch(title, watch)`、`topicStatusLabel(status)`。

- [ ] **Step 1: 写失败测试**

`web/src/__tests__/topics.test.ts`：

```ts
import { describe, expect, it } from "vitest";
import { matchesWatch, topicStatusLabel, trendPlatformLabel } from "../topics";

describe("topics helpers", () => {
  it("matches keyword case-insensitively and respects platform", () => {
    expect(matchesWatch("AI 写作工具", { keyword: "ai", platform: "" })).toBe(true);
    expect(matchesWatch("AI 写作工具", { keyword: "ai", platform: "zhihu" })).toBe(true);
    expect(matchesWatch("AI 写作工具", { keyword: "AI", platform: "zhihu" }, "weibo")).toBe(false);
    expect(matchesWatch("影视热点", { keyword: "AI", platform: "" })).toBe(false);
  });

  it("labels topic status and platforms", () => {
    expect(topicStatusLabel("suggested")).toBe("待确认");
    expect(topicStatusLabel("selected")).toBe("已采用");
    expect(topicStatusLabel("archived")).toBe("已归档");
    expect(trendPlatformLabel("weibo")).toBe("微博");
    expect(trendPlatformLabel("unknown")).toBe("unknown");
  });
});
```

- [ ] **Step 2: 运行测试确认失败**

Run: `npm --prefix web run test -- topics`
Expected: FAIL，无法解析 `../topics`

- [ ] **Step 3: 实现纯函数与页面**

`web/src/topics.ts`：

```ts
export interface TrendWatch {
  id: string;
  keyword: string;
  platform: string;
  min_heat: number;
  enabled: boolean;
}

export interface TrendItem {
  id: string;
  platform: string;
  title: string;
  url: string;
  heat: number | null;
  rank: number | null;
  fetched_at: string;
  matched: boolean;
}

export interface TopicIdea {
  id: string;
  title: string;
  angle: string;
  status: string;
  project_id: string | null;
  source_trend_id: string | null;
  created_at: string;
}

const PLATFORM_LABELS: Record<string, string> = {
  weibo: "微博",
  zhihu: "知乎",
  toutiao: "头条",
};

const STATUS_LABELS: Record<string, string> = {
  suggested: "待确认",
  selected: "已采用",
  archived: "已归档",
};

export function trendPlatformLabel(platform: string): string {
  return PLATFORM_LABELS[platform] ?? platform;
}

export function topicStatusLabel(status: string): string {
  return STATUS_LABELS[status] ?? status;
}

export function matchesWatch(
  title: string,
  watch: Pick<TrendWatch, "keyword" | "platform">,
  platform?: string,
): boolean {
  if (watch.platform && platform && watch.platform !== platform) return false;
  return title.toLowerCase().includes(watch.keyword.toLowerCase());
}
```

`web/src/pages/Topics.tsx` 用三块布局实现（热榜 / 关键词 / 选题池），关键交互代码：

```tsx
const trends = useQuery({
  queryKey: ["trends"],
  queryFn: () => api<TrendList>("/trends?hours=48"),
});
const watches = useQuery({
  queryKey: ["trend-watches"],
  queryFn: () => api<WatchList>("/trends/watches"),
});
const topics = useQuery({
  queryKey: ["topics"],
  queryFn: () => api<TopicList>("/topics"),
});

async function addWatch(event: FormEvent) {
  event.preventDefault();
  if (!keyword.trim()) return;
  await api("/trends/watches", {
    method: "POST",
    body: JSON.stringify({ keyword: keyword.trim(), platform, min_heat: 0 }),
  });
  setKeyword("");
  qc.invalidateQueries({ queryKey: ["trend-watches"] });
}

async function promote(id: string) {
  const result = await api<{ project_id: string }>(`/topics/${id}/promote`, {
    method: "POST",
  });
  qc.invalidateQueries({ queryKey: ["topics"] });
  toast(`已建立项目草稿`);
  navigate(`/projects/${result.project_id}`);
}
```

热榜行显示平台徽标、标题外链、热度与「命中关键词」标记；选题池行显示状态、角度、`promote` 按钮（editor 可见）。空态复用 `EmptyState`。

导航与路由：`web/src/auth.ts` 的 `NavIconKey` 增加 `"topics"`，`NAV_ITEMS` 在「账号画像」后插入选题项；`NavIcon.tsx` 增加一个 `topics` 图标（`<path d="M5 5h14v14H5z" />` + `<path d="M8 9h8M8 13h5" />`）；`App.tsx` 增加 `<Route path="/topics" element={<Topics />} />`。

- [ ] **Step 4: 运行测试确认通过**

Run: `npm --prefix web run test -- topics && npm --prefix web run test -- nav`
Expected: passed

---

### Task A8: 模块 A 文档与局部验证

**Files:**
- Modify: `README.md`、`docs/ops.md`

- [ ] **Step 1: 文档**

`README.md` 功能列表增加一行「选题雷达：公开热榜抓取 + 关键词规则 + 选题池 → 一键建项目」。`docs/ops.md` §10 可观测性补充：worker 每 20 分钟执行 `trend-refresh`，抓取失败只记日志；热榜为外部公开数据，健康检查不依赖它。

- [ ] **Step 2: 局部验证**

Run: `cd backend && uv run pytest tests/test_trends.py tests/test_topics.py tests/test_topics_tools.py tests/test_notifications.py -q && uv run ruff check app tests`
Expected: 全部通过，ruff 无告警

---

## 模块 B：小红书卡片技能

### Task B1: 技能 manifest、提示词与渲染脚本

**Files:**
- Create: `skills/xhs-cards/manifest.yaml`、`skills/xhs-cards/prompt.md`、`skills/xhs-cards/scripts/render_cards.py`
- Test: `backend/tests/test_xhs_cards.py`

**Interfaces:**
- Produces: 技能 `xhs-cards`，输入 `{title, body, output_dir, theme="warm", max_cards=6}`；LLM 输出 `{cards:[{heading, lines[]}]}`；脚本输出 `{path, count, cards:[{index, path}]}`。

- [ ] **Step 1: 写失败测试**

`backend/tests/test_xhs_cards.py`：

```python
import json
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

from PIL import Image


def test_render_cards_produces_png(tmp_path):
    root = Path(__file__).resolve().parents[2]
    out = root / "outputs" / "_test_cards" / uuid.uuid4().hex
    payload = {
        "inputs": {
            "output_dir": str(out),
            "theme": "warm",
            "max_cards": 3,
        },
        "output": {
            "cards": [
                {"heading": "AI 写作的三个误区", "lines": ["误区一：只追热点", "误区二：不做复盘"]},
                {"heading": "误区一", "lines": ["只追热点会让账号失去定位。"]},
            ]
        },
    }
    try:
        proc = subprocess.run(
            [sys.executable, str(root / "skills/xhs-cards/scripts/render_cards.py")],
            input=json.dumps(payload, ensure_ascii=False),
            text=True,
            capture_output=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        assert data["count"] == 2
        for card in data["cards"]:
            with Image.open(card["path"]) as image:
                assert image.size == (1080, 1440)
                assert image.format == "PNG"
    finally:
        shutil.rmtree(out, ignore_errors=True)


def test_missing_cards_fails(tmp_path):
    root = Path(__file__).resolve().parents[2]
    payload = {"inputs": {"output_dir": str(root / "outputs" / "_test_cards" / uuid.uuid4().hex)}, "output": {}}
    proc = subprocess.run(
        [sys.executable, str(root / "skills/xhs-cards/scripts/render_cards.py")],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
    )
    assert proc.returncode != 0
    assert "cards" in proc.stderr
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_xhs_cards.py -q`
Expected: FAIL，脚本不存在

- [ ] **Step 3: 写 manifest 与提示词**

`skills/xhs-cards/manifest.yaml`：

```yaml
id: xhs-cards
name: 小红书卡片组
version: "0.1.0"
layer: produce
description: 把一篇文章拆成 2–9 张小红书卡片图（封面 + 内容卡 + 结尾）
inputs:
  type: object
  required: [title, body, output_dir]
  properties:
    title:
      type: string
    body:
      type: string
    output_dir:
      type: string
      description: 项目产物目录，必须位于 outputs 下
    theme:
      type: string
      enum: [warm, fresh, dark]
      default: warm
    max_cards:
      type: integer
      minimum: 2
      maximum: 9
      default: 6
context:
  profile: true
  references: []
outputs:
  format: json
llm:
  tier: standard
  temperature: 0.5
tools: [llm, script]
postprocess: scripts/render_cards.py
cost_estimate_tokens: 3000
```

`skills/xhs-cards/prompt.md` 要求：只输出 JSON，不要解释；第一张是封面标题，中间每张一个要点，最后一张是总结与行动建议；`lines` 每条不超过 40 字，最多 4 条；总卡数不超过 `max_cards`。

- [ ] **Step 4: 写渲染脚本**

`skills/xhs-cards/scripts/render_cards.py`：

```python
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

THEMES = {
    "warm": ((255, 247, 237), (67, 20, 7), (249, 115, 22)),
    "fresh": ((236, 253, 245), (6, 78, 59), (16, 185, 129)),
    "dark": ((15, 23, 42), (226, 232, 240), (99, 102, 241)),
}
FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
]
W, H = 1080, 1440
MARGIN = 96
ROOT = Path(__file__).resolve().parents[3]
OUTPUTS_ROOT = (ROOT / "outputs").resolve()


def load_font(size: int):
    for candidate in FONT_CANDIDATES:
        if Path(candidate).exists():
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                continue
    print("警告：未找到中文字体，使用默认字体", file=sys.stderr)
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def wrap(text: str, font, width: int) -> list[str]:
    lines: list[str] = []
    current = ""
    for char in text:
        trial = current + char
        if font.getlength(trial) <= width:
            current = trial
        else:
            lines.append(current)
            current = char
    if current:
        lines.append(current)
    return lines or [""]


def resolve_output_dir(raw: str) -> Path:
    candidate = Path(raw)
    target = candidate.resolve() if candidate.is_absolute() else (ROOT / candidate).resolve()
    try:
        target.relative_to(OUTPUTS_ROOT)
    except ValueError:
        raise SystemExit("output_dir 必须位于 outputs 目录下") from None
    target.mkdir(parents=True, exist_ok=True)
    return target


def draw_card(path: Path, *, heading: str, lines: list[str], index: int, total: int, theme: str) -> None:
    bg, fg, accent = THEMES[theme]
    image = Image.new("RGB", (W, H), bg)
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 0, W, 18], fill=accent)
    heading_font = load_font(96 if index == 1 else 76)
    body_font = load_font(44)
    y = 220
    for line in wrap(heading, heading_font, W - MARGIN * 2)[:5]:
        draw.text((MARGIN, y), line, font=heading_font, fill=fg)
        y += int(heading_font.size * 1.3)
    y += 36
    draw.rectangle([MARGIN, y, MARGIN + 96, y + 8], fill=accent)
    y += 64
    for line in lines:
        for wrapped in wrap(line, body_font, W - MARGIN * 2):
            if y > H - 220:
                break
            draw.text((MARGIN, y), wrapped, font=body_font, fill=fg)
            y += int(body_font.size * 1.5)
        y += 24
    footer_font = load_font(30)
    draw.text((MARGIN, H - 120), "云AI新媒体运营系统", font=footer_font, fill=fg)
    page = f"{index}/{total}"
    draw.text(
        (W - MARGIN - draw.textlength(page, font=footer_font), H - 120),
        page,
        font=footer_font,
        fill=accent,
    )
    image.save(path, format="PNG")


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        raise SystemExit("stdin 不是合法 JSON") from None
    inputs = payload.get("inputs") or {}
    output = payload.get("output") or {}
    if not isinstance(output, dict):
        raise SystemExit("LLM 输出必须是 JSON 对象")
    raw_dir = str(inputs.get("output_dir") or "").strip()
    if not raw_dir:
        raise SystemExit("output_dir 不能为空")
    theme = str(inputs.get("theme") or "warm")
    if theme not in THEMES:
        raise SystemExit(f"非法 theme：{theme}")
    try:
        max_cards = int(inputs.get("max_cards") or 6)
    except (TypeError, ValueError):
        max_cards = 6
    max_cards = max(2, min(9, max_cards))
    cards = output.get("cards")
    if not isinstance(cards, list) or not cards:
        raise SystemExit("LLM 未返回 cards")
    cards = [card for card in cards if isinstance(card, dict)][:max_cards]
    if not cards:
        raise SystemExit("cards 为空")
    target = resolve_output_dir(raw_dir)
    written = []
    total = len(cards)
    for index, card in enumerate(cards, 1):
        heading = " ".join(str(card.get("heading") or "").split())[:60] or f"第 {index} 页"
        raw_lines = card.get("lines") or []
        lines = [
            " ".join(str(line).split())[:120]
            for line in raw_lines
            if str(line).strip()
        ][:8]
        path = target / f"card-{index:02d}.png"
        draw_card(path, heading=heading, lines=lines, index=index, total=total, theme=theme)
        written.append({"index": index, "path": str(path)})
    print(json.dumps({"path": written[0]["path"], "count": len(written), "cards": written}, ensure_ascii=False))


if __name__ == "__main__":
    main()
```

- [ ] **Step 5: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/test_xhs_cards.py -q`
Expected: 2 passed

---

### Task B2: 后端镜像中文字体

**Files:**
- Modify: `backend/Dockerfile`
- Modify: `docs/ops.md`

- [ ] **Step 1: 修改镜像**

`backend/Dockerfile` 的 apt 安装行改为：

```dockerfile
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*
```

- [ ] **Step 2: 文档**

`docs/ops.md` §9 的「后端镜像以非 root 用户运行，内置 ffmpeg 与 edge-tts」补充「以及 Noto CJK 字体（封面卡片与小红书卡片渲染）」。

- [ ] **Step 3: 构建验证（可延后到 E1）**

Run: `docker build -t newmedia-api:verify -f backend/Dockerfile .`
Expected: 构建成功；镜像内 `/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc` 存在

---

### Task B3: 小红书预览样式与产物路径

**Files:**
- Modify: `backend/app/services/outputs.py`
- Modify: `web/src/preview.ts`、`web/src/__tests__/preview.test.ts`
- Test: `backend/tests/test_topics.py`（或新建 `test_outputs.py`）

**Interfaces:**
- Consumes: Task B1 输出 `{path, count, cards:[{index, path}]}`。
- Produces: `public_output_data` 同时把 `cards[].path` 转为相对路径；前端 `previewStyle("xiaohongshu").layout === "note"`。

- [ ] **Step 1: 写失败测试**

后端（`backend/tests/test_outputs.py`）：

```python
from pathlib import Path

from app.services.outputs import public_output_data


def test_public_output_data_relativizes_nested_cards(tmp_path):
    root = tmp_path / "outputs"
    card = root / "adhoc" / "t1" / "abc" / "card-01.png"
    card.parent.mkdir(parents=True)
    card.write_bytes(b"png")
    data = {"path": str(card), "cards": [{"index": 1, "path": str(card)}]}
    payload = public_output_data(data, root)
    assert payload["path"] == "adhoc/t1/abc/card-01.png"
    assert payload["cards"][0]["path"] == "adhoc/t1/abc/card-01.png"
```

前端（`web/src/__tests__/preview.test.ts` 追加）：

```ts
it("renders xiaohongshu note layout", () => {
  expect(previewStyle("xiaohongshu").layout).toBe("note");
});
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_outputs.py -q && cd .. && npm --prefix web run test -- preview`
Expected: 后端嵌套路径未转换；前端 `note` 断言失败

- [ ] **Step 3: 实现**

`backend/app/services/outputs.py` 的 `public_output_data` 改为同时处理 `cards`：

```python
def _relative(value: str, outputs_root: Path) -> str:
    path = Path(str(value))
    try:
        return str(path.resolve().relative_to(outputs_root.resolve()))
    except ValueError:
        return str(value)


def public_output_data(data: dict | None, outputs_root: Path) -> dict | None:
    if not data:
        return data
    result = dict(data)
    if "path" in result:
        result["path"] = _relative(result["path"], outputs_root)
    cards = result.get("cards")
    if isinstance(cards, list):
        result["cards"] = [
            {**card, "path": _relative(card["path"], outputs_root)}
            if isinstance(card, dict) and "path" in card
            else card
            for card in cards
        ]
    return result
```

`web/src/preview.ts`：`PreviewLayout` 增加 `"note"`；`xiaohongshu` 样式使用 `layout: "note"`、暖色边框；`PREVIEW_PLATFORMS` 增加 `"xiaohongshu"`。

`web/src/components/PlatformPreview.tsx` 的 `article | video` 分支补一个 `note` 分支：竖版 3:4 卡片，标题在上、正文要点列表、底部标签行。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/test_outputs.py -q && cd .. && npm --prefix web run test -- preview`
Expected: 全部通过

---

### Task B4: 技能文档

**Files:**
- Modify: `skills/README.md`、`README.md`

- [ ] **Step 1: 文档**

`skills/README.md` 技能清单加入 `xhs-cards`（输入/输出/依赖字体）；`README.md` 功能列表加入「小红书卡片组：一篇文章拆成 2–9 张卡片图，可在工作流或助理中调用」。

---

## 模块 C：公众号排版预览

### Task C1: 公众号 HTML 生成与白名单清洗

**Files:**
- Create: `web/src/wechat.ts`
- Test: `web/src/__tests__/wechat.test.ts`

**Interfaces:**
- Produces: `markdownToWechat(markdown: string): string`（返回内联样式 `<section>`）；`sanitizeWechatHtml(html: string): string`。

- [ ] **Step 1: 写失败测试**

`web/src/__tests__/wechat.test.ts`：

```ts
import { describe, expect, it } from "vitest";
import { markdownToWechat, sanitizeWechatHtml } from "../wechat";

describe("wechat html", () => {
  it("adds inline styles to headings, paragraphs and links", () => {
    const html = markdownToWechat("# 标题\n\n段落 **加粗** [链接](https://example.com)");
    expect(html).toContain("<h1 style=\"");
    expect(html).toContain("<p style=\"");
    expect(html).toContain("color:#2563eb");
    expect(html).toContain("<strong>加粗</strong>");
  });

  it("styles lists, quotes and code", () => {
    const html = markdownToWechat("- 一\n- 二\n\n> 引用\n\n`code`");
    expect(html).toContain("<ul style=\"");
    expect(html).toContain("<li style=\"");
    expect(html).toContain("<blockquote style=\"");
    expect(html).toContain("<code style=\"");
  });

  it("strips scripts, event handlers and javascript urls", () => {
    const raw =
      '<p onclick="alert(1)">正文</p><script>alert(1)</script><a href="javascript:alert(1)">x</a>';
    const clean = sanitizeWechatHtml(raw);
    expect(clean).not.toContain("script");
    expect(clean).not.toContain("onclick");
    expect(clean).not.toContain("javascript:");
    expect(clean).toContain("正文");
  });

  it("keeps images but limits width", () => {
    const html = markdownToWechat("![图](https://example.com/a.png)");
    expect(html).toContain("<img");
    expect(html).toContain("max-width:100%");
  });
});
```

- [ ] **Step 2: 运行测试确认失败**

Run: `npm --prefix web run test -- wechat`
Expected: FAIL，模块不存在

- [ ] **Step 3: 实现**

`web/src/wechat.ts`：

```ts
import { marked } from "marked";

const ALLOWED_TAGS = new Set([
  "h1", "h2", "h3", "p", "ul", "ol", "li", "blockquote", "pre", "code",
  "strong", "em", "del", "a", "img", "hr", "br",
]);

const ALLOWED_ATTRS: Record<string, string[]> = {
  a: ["href", "title"],
  img: ["src", "alt", "title"],
};

const STYLES: Record<string, string> = {
  h1: "margin:32px 0 16px;font-size:24px;font-weight:700;line-height:1.4;color:#111827;",
  h2: "margin:28px 0 14px;font-size:21px;font-weight:700;line-height:1.4;color:#111827;",
  h3: "margin:24px 0 12px;font-size:18px;font-weight:600;line-height:1.5;color:#111827;",
  p: "margin:0 0 16px;font-size:15px;line-height:1.85;color:#374151;",
  ul: "margin:0 0 16px;padding-left:22px;",
  ol: "margin:0 0 16px;padding-left:22px;",
  li: "margin:0 0 8px;font-size:15px;line-height:1.8;color:#374151;",
  blockquote: "margin:0 0 16px;padding:12px 16px;border-left:3px solid #93c5fd;background:#f8fafc;color:#475569;",
  pre: "margin:0 0 16px;padding:14px 16px;background:#f3f4f6;border-radius:8px;overflow-x:auto;font-size:13px;line-height:1.6;",
  code: "font-family:Menlo,Consolas,monospace;font-size:13px;background:#f3f4f6;padding:2px 5px;border-radius:4px;color:#be185d;",
  a: "color:#2563eb;text-decoration:none;border-bottom:1px solid #bfdbfe;",
  img: "display:block;max-width:100%;height:auto;margin:16px auto;border-radius:8px;",
  hr: "border:none;border-top:1px solid #e5e7eb;margin:24px 0;",
};

export function sanitizeWechatHtml(html: string): string {
  return html.replace(/<[^>]*>/g, (tag) => {
    const match = /^<\s*(\/?)\s*([a-zA-Z0-9]+)([^>]*)>$/.exec(tag);
    if (!match) return "";
    const [, closing, rawName, rawAttrs] = match;
    const name = rawName.toLowerCase();
    if (!ALLOWED_TAGS.has(name)) return "";
    if (closing) return `</${name}>`;
    const allowed = new Set(ALLOWED_ATTRS[name] ?? []);
    if (allowed.size === 0) return `<${name}>`;
    const attrs = rawAttrs.replace(
      /([a-zA-Z-]+)="([^"]*)"/g,
      (_full, key: string, value: string) => {
        const attr = key.toLowerCase();
        if (!allowed.has(attr)) return "";
        if ((attr === "href" || attr === "src") && /^\s*javascript:/i.test(value)) return "";
        return ` ${attr}="${value}"`;
      },
    );
    return `<${name}${attrs}>`;
  });
}

export function styleWechatHtml(html: string): string {
  let output = html;
  for (const [tag, style] of Object.entries(STYLES)) {
    const pattern = new RegExp(`<${tag}(\\s[^>]*)?>`, "gi");
    output = output.replace(
      pattern,
      (_match, attrs: string | undefined) => `<${tag}${attrs ?? ""} style="${style}">`,
    );
  }
  return `<section style="font-size:15px;line-height:1.85;color:#374151;word-break:break-word;">${output}</section>`;
}

export function markdownToWechat(markdown: string): string {
  const raw = marked.parse(markdown ?? "", { gfm: true, breaks: false }) as string;
  return styleWechatHtml(sanitizeWechatHtml(raw));
}
```

- [ ] **Step 4: 运行测试确认通过**

Run: `npm --prefix web run test -- wechat`
Expected: 4 passed

---

### Task C2: 发布页公众号排版预览与一键复制

**Files:**
- Modify: `web/src/components/PlatformPreview.tsx`
- Modify: `web/src/pages/Publish.tsx`

**Interfaces:**
- Consumes: Task C1 `markdownToWechat`；`VersionList`（`web/src/types.ts`）。
- Produces: `PlatformPreview` 新可选属性 `body?: string`；公众号预览内出现「排版预览 / 复制到公众号」。

- [ ] **Step 1: 实现组件（交互无 DOM 单测，靠 E1 浏览器验收）**

`PlatformPreview.tsx` 增加：

```tsx
import { useMemo, useState } from "react";
import { markdownToWechat } from "../wechat";

interface Props {
  platform: string;
  contentKind: string;
  title: string;
  excerpt: string;
  cover: string | null;
  projectId: string;
  accountName: string | null;
  body?: string;
}

const [showWechat, setShowWechat] = useState(false);
const wechatHtml = useMemo(
  () => (platform === "wechat" && body ? markdownToWechat(body) : ""),
  [platform, body],
);

async function copyWechatHtml() {
  if (!wechatHtml) return;
  const plain = wechatHtml.replace(/<[^>]+>/g, "");
  if (navigator.clipboard && typeof ClipboardItem !== "undefined") {
    await navigator.clipboard.write([
      new ClipboardItem({
        "text/html": new Blob([wechatHtml], { type: "text/html" }),
        "text/plain": new Blob([plain], { type: "text/plain" }),
      }),
    ]);
    return;
  }
  const holder = document.createElement("div");
  holder.contentEditable = "true";
  holder.innerHTML = wechatHtml;
  document.body.appendChild(holder);
  const range = document.createRange();
  range.selectNodeContents(holder);
  const selection = window.getSelection();
  selection?.removeAllRanges();
  selection?.addRange(range);
  document.execCommand("copy");
  holder.remove();
}
```

在公众号 article 分支下方渲染：

```tsx
{wechatHtml && (
  <div className="space-y-2">
    <div className="flex items-center gap-2">
      <button type="button" className="btn-ghost text-xs" onClick={() => setShowWechat((v) => !v)}>
        {showWechat ? "收起排版" : "公众号排版预览"}
      </button>
      <button type="button" className="btn-ghost text-xs" onClick={copyWechatHtml}>
        复制到公众号
      </button>
    </div>
    {showWechat && (
      <div
        className="max-h-80 overflow-y-auto rounded-xl border border-line bg-white p-4"
        dangerouslySetInnerHTML={{ __html: wechatHtml }}
      />
    )}
  </div>
)}
```

- [ ] **Step 2: 发布页按需取正文**

`Publish.tsx`：新增 state 与打开预览的处理函数：

```tsx
const [previewBodies, setPreviewBodies] = useState<Record<string, string>>({});

async function togglePreview(job: Job) {
  const opening = previewOpen !== job.id;
  setPreviewOpen(opening ? job.id : null);
  if (!opening || job.platform !== "wechat" || previewBodies[job.id] !== undefined) return;
  const versions = await api<VersionList>(`/contents/${job.content_id}/versions`);
  const latest = [...versions.items].sort((a, b) => b.version - a.version)[0];
  setPreviewBodies((prev) => ({ ...prev, [job.id]: latest?.body ?? "" }));
}
```

把现有「预览」按钮的 onClick 改为 `() => void togglePreview(job)`，并把

```tsx
body={previewBodies[job.id] ?? ""}
```

传给 `PlatformPreview`。

- [ ] **Step 3: 类型检查**

Run: `npm --prefix web run build`
Expected: 构建通过

---

### Task C3: 排版文档

**Files:**
- Modify: `README.md`

- [ ] **Step 1: 文档**

`README.md` 功能列表加入「公众号排版预览：Markdown 一键生成内联样式 HTML，直接粘贴进公众号编辑器」。

---

## 模块 D：官方模板与画像栏目

### Task D1: 画像 `content_pillars`（栏目）

**Files:**
- Modify: `backend/app/models/profile.py`
- Create: `backend/migrations/versions/b2c3d4e5f6a7_add_profile_content_pillars.py`
- Modify: `backend/app/api/profiles.py`、`backend/app/services/profiles.py`
- Modify: `web/src/types.ts`、`web/src/profiles.ts`、`web/src/pages/Profiles.tsx`
- Test: `backend/tests/test_profiles.py`（追加）、`web/src/__tests__/profiles.test.ts`

**Interfaces:**
- Produces: `Profile.content_pillars: list[str]`；API 读写字段 `content_pillars`；画像上下文新增一行「栏目」。

- [ ] **Step 1: 写失败测试**

后端（`backend/tests/test_profiles.py` 追加）：

```python
async def test_profile_content_pillars_roundtrip(auth_client):
    created = await auth_client.post(
        "/api/profiles",
        json={"name": "栏目画像", "content_pillars": ["工具评测", "行业观察"]},
    )
    assert created.status_code == 201, created.text
    assert created.json()["content_pillars"] == ["工具评测", "行业观察"]

    listed = await auth_client.get("/api/profiles")
    assert listed.json()["items"][0]["content_pillars"] == ["工具评测", "行业观察"]


def test_profile_block_contains_pillars():
    from app.models.profile import Profile
    from app.services.profiles import build_profile_block

    profile = Profile(name="P", account_name="账号", positioning="定位", content_pillars=["工具评测"])
    block = build_profile_block(profile, [], rank=False)
    assert "栏目：工具评测" in block
```

前端（`web/src/__tests__/profiles.test.ts` 追加）：

```ts
import { parsePillars } from "../profiles";

it("parses pillars from comma separated text", () => {
  expect(parsePillars("工具评测, 行业观察 ， 案例复盘")).toEqual([
    "工具评测",
    "行业观察",
    "案例复盘",
  ]);
});
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_profiles.py -q && cd .. && npm --prefix web run test -- profiles`
Expected: 后端 422/缺字段；前端 `parsePillars` 不存在

- [ ] **Step 3: 实现**

模型：`backend/app/models/profile.py` 的 `Profile` 增加

```python
    content_pillars: Mapped[list] = mapped_column(JSONType, default=list)
```

迁移 `b2c3d4e5f6a7_add_profile_content_pillars.py`（`down_revision = "a1b2c3d4e5f6"`）：

```python
"""add profile content pillars"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "b2c3d4e5f6a7"
down_revision = "a1b2c3d4e5f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "profiles",
        sa.Column(
            "content_pillars",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("profiles", "content_pillars")
```

API：`backend/app/api/profiles.py` 的 `ProfileIn`、`ProfileUpdate`、`ProfileOut` 增加 `content_pillars: list[str] = []`（更新用 `list[str] | None = None`），写库与输出同步。

上下文：`build_profile_block` 在「重点平台」后增加：

```python
        f"栏目：{'、'.join(_escape(p) for p in (profile.content_pillars or []))}",
```

前端：`web/src/types.ts` 的 `Profile` 增加 `content_pillars: string[]`；`web/src/profiles.ts` 增加

```ts
export function parsePillars(text: string): string[] {
  return text
    .split(/[,，]/)
    .map((item) => item.trim())
    .filter(Boolean);
}
```

`Profiles.tsx` 表单增加「栏目（逗号分隔）」输入，提交时 `content_pillars: parsePillars(pillarsText)`，编辑时用 `profile.content_pillars.join("，")` 回填。

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/test_profiles.py -q && cd .. && npm --prefix web run test -- profiles`
Expected: 全部通过

---

### Task D2: 「热点选题 → 成稿」工作流模板

**Files:**
- Modify: `backend/app/workflow/templates.py`
- Test: `backend/tests/test_workflows.py`（追加模板校验）

**Interfaces:**
- Produces: 模板 key `hot_topic_launch`，参数 `keyword`；节点：输入 → 选题 Agent（trend/topic 工具）→ 人工确认 → 成稿 Agent → 审稿 → `project.create` → 输出。

- [ ] **Step 1: 写失败测试**

`backend/tests/test_workflows.py` 追加：

```python
from app.workflow.templates import TEMPLATES, get_template
from app.workflow.validate import validate_publish


def test_hot_topic_template_is_valid():
    template = get_template("hot_topic_launch")
    assert template is not None
    assert [param["key"] for param in template.parameters] == ["keyword"]
    validate_publish(template.graph)
    assert any(
        node["type"] == "review" for node in template.graph["nodes"]
    )
    agent_tools = [
        node["data"].get("tools", []) for node in template.graph["nodes"] if node["type"] == "agent"
    ]
    assert any("trend.list" in tools for tools in agent_tools)


def test_template_keys_unique():
    keys = [template.key for template in TEMPLATES]
    assert len(keys) == len(set(keys))
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_workflows.py -q`
Expected: FAIL，`get_template("hot_topic_launch") is None`

- [ ] **Step 3: 实现模板**

在 `backend/app/workflow/templates.py` 增加图并注册：

```python
HOT_TOPIC_LAUNCH = {
    "nodes": [
        {
            "id": "in",
            "type": "input",
            "position": {"x": 0, "y": 160},
            "data": {
                "name": "热点关键词",
                "fields": [
                    {"key": "keyword", "type": "string", "required": True, "maxLength": 100}
                ],
            },
        },
        {
            "id": "pick",
            "type": "agent",
            "position": {"x": 280, "y": 160},
            "data": {
                "name": "热点选题",
                "goal": (
                    "围绕关键词「{{inputs.keyword}}」查看最近热榜，挑 3 个适合本账号定位的"
                    "选题角度，并用 topic.create 把最推荐的一个写入选题池。"
                ),
                "tools": ["trend.list", "topic.list", "topic.create", "profile.*"],
                "budget": {"max_steps": 10, "max_tool_calls": 5},
                "retry": 1,
            },
        },
        {
            "id": "confirm",
            "type": "review",
            "position": {"x": 560, "y": 160},
            "data": {"name": "确认选题", "title": "确认选题角度"},
        },
        {
            "id": "write",
            "type": "agent",
            "position": {"x": 840, "y": 160},
            "data": {
                "name": "成稿",
                "goal": (
                    "基于已确认的选题写一篇可直接发布的完整稿件，包含标题与正文；"
                    "只做内容，不创建发布任务。"
                ),
                "tools": ["profile.*", "content.list"],
                "budget": {"max_steps": 12, "max_tool_calls": 4},
                "retry": 1,
            },
        },
        {
            "id": "review",
            "type": "review",
            "position": {"x": 1120, "y": 160},
            "data": {"name": "审稿", "title": "审核稿件"},
        },
        {
            "id": "draft",
            "type": "tool",
            "position": {"x": 1400, "y": 160},
            "data": {
                "name": "建立项目草稿",
                "tool": "project.create",
                "args": {"title": "{{inputs.keyword}}"},
                "retry": 0,
            },
        },
        {
            "id": "out",
            "type": "output",
            "position": {"x": 1680, "y": 160},
            "data": {},
        },
    ],
    "edges": [
        {"source": "in", "target": "pick"},
        {"source": "pick", "target": "confirm"},
        {"source": "confirm", "target": "write"},
        {"source": "write", "target": "review"},
        {"source": "review", "target": "draft"},
        {"source": "draft", "target": "out"},
    ],
}
```

在 `TEMPLATES` 元组增加：

```python
    Template(
        key="hot_topic_launch",
        name="热点选题成稿",
        description="从热点关键词出发，人工确认选题后成稿、审稿并建立项目草稿。",
        parameters=[
            {"key": "keyword", "label": "热点关键词", "type": "string", "required": True}
        ],
        graph=HOT_TOPIC_LAUNCH,
    ),
```

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/test_workflows.py -q`
Expected: 通过

---

### Task D3: 模块 D 文档

**Files:**
- Modify: `README.md`、`docs/ops.md`

- [ ] **Step 1: 文档**

`README.md` 模板列表加入「热点选题成稿」；画像说明加入「栏目（content_pillars）会随画像上下文注入技能与 Agent」。

---

## Task E1: 全量验证、浏览器验收与交付

**Files:**
- Modify: 上述文档（若验证发现偏差）

- [ ] **Step 1: 后端全量**

Run: `cd backend && uv run ruff check . && uv run pytest -q`
Expected: ruff 无告警；pytest 全绿（跳过项保持既有数量）

- [ ] **Step 2: 前端全量**

Run: `npm --prefix web run test && npm --prefix web run build`
Expected: vitest 全绿；`tsc -b && vite build` 成功

- [ ] **Step 3: 浏览器验收（本机真实环境）**

启动 `docker compose up -d db redis` 与 `cd backend && uv run uvicorn app.main:app --reload --port 8000`、`npm --prefix web run dev`，用浏览器：

1. `/topics`：添加关键词「AI」，等待或手动触发 `uv run arq` 后确认热榜出现、命中标记正确、选题池可确认/归档/删除/建项目。
2. 助理或工作流选择「热点选题成稿」模板运行一次，确认人工确认节点可批准，最终生成项目草稿。
3. 发布页打开公众号预览，确认排版预览与「复制到公众号」可用（粘贴到编辑器验证内联样式）。
4. 项目详情选择 `xhs-cards` 技能运行，确认输出 2–9 张 1080×1440 PNG 且路径可预览。
5. 画像页填写栏目后，运行任一创作技能，确认提示词上下文包含「栏目：…」。

- [ ] **Step 4: 生产镜像重建提示**

本地或服务器执行：`docker compose --profile app build api worker && docker compose --profile app up -d --wait`。字体与新增技能随后端镜像进入容器；迁移在 `migrate` 服务启动时自动执行。

- [ ] **Step 5: 交付说明**

汇报：新增表与迁移、cron 时间、新技能、模板 key、浏览器验收结果、已知限制（热榜接口可能变动、小红书仍为导出平台）。未获用户指示不提交 git。