# Gap Closure Batch 2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 落地批次 2（spec §B2 公众号数据自动回收 + §C 公众号排版深度）：公众号数据接口定时回收、未匹配文章人工指派、排版主题库与租户自定义主题、图床上传与一键公众号草稿。

**Architecture:** 回收走 worker 定时任务按日循环调公众号 datacube 接口，按字段合并 upsert 进 `analytics_snapshots`；标题无法唯一命中 Content 的数据进 `analytics_unmatched_articles` 等人工指派。排版主题是纯 token（白名单校验），前端 6 套内置主题实时预览，后端用同一 token 规则重新生成 HTML 并经素材上传后一键建草稿。

**Tech Stack:** FastAPI + SQLAlchemy(async) + Alembic + arq cron + httpx(respx 打桩) + React/vitest。

**Spec:** `docs/superpowers/specs/2026-11-29-gap-closure-design.md` §B2、§C、§6、§7、§8、§9、§10（批次 2 行）。

## Global Constraints

- 外部 HTTP 一律 `respx` 打桩（token、datacube、素材、下载），绝不打真实网络。
- 凭据、access_token 绝不写入日志、审计 detail 或 HTTP 响应体（沿用现有脱敏约定）。
- 所有写操作 `record` 或 `record_best_effort` 审计；跨租户访问一律 404。
- 每个新表补两租户隔离测试；每个新接口补权限测试（viewer 只读、editor 写、admin 越权可见）。
- 迁移链续在 `e5f6a7b8c9d2` 之后，保持单头：新迁移 `f6a7b8c9d3e4`。
- 前端不新增依赖；纯函数走 vitest node 环境。
- 自定义主题与排版 HTML 走白名单校验 +（前端）DOMPurify 双层清洗，不放松现有规则。
- 后端命令一律 `cd backend && uv run ...`；每任务收尾跑该任务相关测试 + `uv run ruff check .`。
- `.env` 不改（本批无新环境变量）。
- 通知新增 kind 时后端 `notifications.KINDS` 与前端 `notifications.ts` 必须同步扩。

---

### Task 1: 数据模型与迁移（WechatTheme + AnalyticsUnmatchedArticle）

**Files:**
- Create: `backend/app/models/wechat.py`
- Modify: `backend/app/models/analytics.py`（文件末尾追加）
- Create: `backend/migrations/versions/f6a7b8c9d3e4_add_wechat_themes_and_unmatched.py`
- Test: `backend/tests/test_wechat_themes.py`、`backend/tests/test_analytics.py`（追加）

**Interfaces:**
- Produces: `WechatTheme`（`app/models/wechat.py`，字段 `name/tokens/is_active`）、`AnalyticsUnmatchedArticle`（`app/models/analytics.py`，字段见下）；迁移 `f6a7b8c9d3e4`，`down_revision="e5f6a7b8c9d2"`。

- [ ] **Step 1: 写失败测试**

`backend/tests/test_wechat_themes.py` 新建：

```python
import uuid

from sqlalchemy import select

from app.models.base import DEFAULT_TENANT_ID
from app.models.wechat import WechatTheme


async def test_wechat_theme_tenant_isolation(db_session):
    other = str(uuid.uuid4())
    db_session.add(WechatTheme(tenant_id=DEFAULT_TENANT_ID, name="默认", tokens={"fontSize": "15px"}, is_active=True))
    db_session.add(WechatTheme(tenant_id=other, name="默认", tokens={}, is_active=False))
    await db_session.commit()
    mine = (
        await db_session.execute(
            select(WechatTheme).where(WechatTheme.tenant_id == DEFAULT_TENANT_ID)
        )
    ).scalars().all()
    assert len(mine) == 1
    assert mine[0].tokens == {"fontSize": "15px"}
```

`backend/tests/test_analytics.py` 追加：

```python
async def test_unmatched_article_tenant_isolation(db_session):
    import uuid as uuid_mod

    from sqlalchemy import select

    from app.models.analytics import AnalyticsUnmatchedArticle
    from app.models.base import DEFAULT_TENANT_ID

    other = str(uuid_mod.uuid4())
    db_session.add(
        AnalyticsUnmatchedArticle(
            tenant_id=DEFAULT_TENANT_ID,
            platform="wechat",
            title="未匹配标题",
            published_at=date(2026, 11, 25),
            metrics={"views": 10},
        )
    )
    db_session.add(
        AnalyticsUnmatchedArticle(
            tenant_id=other,
            platform="wechat",
            title="未匹配标题",
            published_at=date(2026, 11, 25),
            metrics={},
        )
    )
    await db_session.commit()
    rows = (
        await db_session.execute(
            select(AnalyticsUnmatchedArticle).where(
                AnalyticsUnmatchedArticle.tenant_id == DEFAULT_TENANT_ID
            )
        )
    ).scalars().all()
    assert len(rows) == 1
    assert rows[0].metrics == {"views": 10}
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && uv run pytest tests/test_wechat_themes.py tests/test_analytics.py -q`
Expected: FAIL with `ModuleNotFoundError: app.models.wechat` / `ImportError: AnalyticsUnmatchedArticle`。

- [ ] **Step 3: 实现模型与迁移**

`backend/app/models/wechat.py`：

```python
import uuid  # noqa: F401 - 供 IDE/后续迁移引用占位不需要时删除

from sqlalchemy import Boolean, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import JSONType, TenantScoped


class WechatTheme(TenantScoped):
    __tablename__ = "wechat_themes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_wechat_themes_tenant_name"),
    )

    name: Mapped[str] = mapped_column(String(50))
    tokens: Mapped[dict] = mapped_column(JSONType, default=dict)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
```

（若 `uuid` 未被使用则不 import。）

`backend/app/models/analytics.py` 末尾追加：

```python
class AnalyticsUnmatchedArticle(TenantScoped):
    __tablename__ = "analytics_unmatched_articles"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "platform",
            "title",
            "published_at",
            name="uq_analytics_unmatched_article",
        ),
    )

    platform: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(300))
    published_at: Mapped[date] = mapped_column(Date)
    metrics: Mapped[dict] = mapped_column(JSONType, default=dict)
    account_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    resolved_content_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_by: Mapped[str] = mapped_column(String(255), default="")
```

（顶部按需补 `DateTime`、`datetime` import。）

迁移 `backend/migrations/versions/f6a7b8c9d3e4_add_wechat_themes_and_unmatched.py`：仿照 `e5f6a7b8c9d2` 的 JSON 变体写法，`revision="f6a7b8c9d3e4"`、`down_revision="e5f6a7b8c9d2"`；upgrade 建两张表：

- `wechat_themes`：`name String(50) NOT NULL`、`tokens JSON NOT NULL`、`is_active Boolean NOT NULL server_default sa.false()`、`id/tenant_id/created_at/updated_at`（同既有 TenantScoped 列），PK `id`，唯一约束 `uq_wechat_themes_tenant_name (tenant_id, name)`，索引 `ix_wechat_themes_tenant_id (tenant_id)`。
- `analytics_unmatched_articles`：`platform String(32) NOT NULL`、`title String(300) NOT NULL`、`published_at Date NOT NULL`、`metrics JSON NOT NULL`、`account_id Uuid NULL`、`resolved_content_id Uuid NULL`、`resolved_at DateTime(timezone=True) NULL`、`resolved_by String(255) NOT NULL server_default ''`、TenantScoped 公共列，PK `id`，唯一约束 `uq_analytics_unmatched_article (tenant_id, platform, title, published_at)`，索引 `ix_analytics_unmatched_tenant (tenant_id)`。

downgrade 反向 drop。

- [ ] **Step 4: 跑测试与迁移链**

Run: `cd backend && uv run pytest tests/test_wechat_themes.py tests/test_analytics.py -q && uv run alembic heads`
Expected: PASS；单头 `f6a7b8c9d3e4`。

- [ ] **Step 5: Commit**

```bash
git add backend/app/models/wechat.py backend/app/models/analytics.py backend/migrations/versions/f6a7b8c9d3e4_add_wechat_themes_and_unmatched.py backend/tests/test_wechat_themes.py backend/tests/test_analytics.py
git commit -m "feat(batch2): wechat themes and unmatched article models"
```

---

### Task 2: wechat_metrics 抓取与按字段合并 upsert

**Files:**
- Create: `backend/app/services/wechat_metrics.py`
- Test: `backend/tests/test_wechat_metrics.py`

**Interfaces:**
- Produces:
  - `WECHAT_METRIC_MAP: dict`（`int_page_read_user→views、like_user→likes、share_user→shares、add_to_fav_user→saves`）
  - `METRIC_DENIED_CODES = (48001, 61023)`
  - `class WechatMetricsError(RuntimeError)`（message 中文，绝不带 token/URL）
  - `async def stable_access_token(client: httpx.AsyncClient, creds: dict) -> str`
  - `async def fetch_article_summary(client, token, begin: str, end: str) -> list[dict]`
  - `async def fetch_article_total(client, token, begin: str, end: str) -> list[dict]`
  - `async def upsert_wechat_metrics(session, tenant_id: str, rows: list[dict]) -> int`，row 形如 `{"content_id": uuid, "captured_at": date, "views": int, "likes": int, "shares": int, "saves": int, "raw": dict}`

- [ ] **Step 1: 写失败测试**

`backend/tests/test_wechat_metrics.py` 新建：

```python
import uuid
from datetime import date

import httpx
import pytest
import respx
from httpx import Response

from app.models.analytics import AnalyticsSnapshot
from app.models.base import DEFAULT_TENANT_ID
from app.services.wechat_metrics import (
    WECHAT_METRIC_MAP,
    fetch_article_summary,
    fetch_article_total,
    stable_access_token,
    upsert_wechat_metrics,
)

TOKEN_URL = "https://api.weixin.qq.com/cgi-bin/stable_token"
SUMMARY_URL = "https://api.weixin.qq.com/datacube/getarticlesummary"
TOTAL_URL = "https://api.weixin.qq.com/datacube/getarticletotal"


def test_metric_map_locked():
    assert WECHAT_METRIC_MAP == {
        "int_page_read_user": "views",
        "like_user": "likes",
        "share_user": "shares",
        "add_to_fav_user": "saves",
    }


@respx.mock
async def test_stable_token_and_summary_fetch():
    respx.post(TOKEN_URL).mock(
        return_value=Response(200, json={"access_token": "T0"})
    )
    respx.get(SUMMARY_URL).mock(
        return_value=Response(
            200,
            json={
                "list": [
                    {
                        "ref_date": "2026-11-25",
                        "msgid": "10000",
                        "title": "储能行业十五五",
                        "int_page_read_user": 8,
                        "like_user": 2,
                        "share_user": 1,
                        "add_to_fav_user": 3,
                    }
                ]
            },
        )
    )
    async with httpx.AsyncClient() as client:
        token = await stable_access_token(client, {"app_id": "a", "app_secret": "s"})
        assert token == "T0"
        rows = await fetch_article_summary(client, token, "2026-11-25", "2026-11-25")
    assert rows[0]["title"] == "储能行业十五五"
    assert rows[0]["int_page_read_user"] == 8


@respx.mock
async def test_fetch_total_denied_code_raised():
    respx.get(TOTAL_URL).mock(
        return_value=Response(200, json={"errcode": 48001, "errmsg": "api unauthorized"})
    )
    async with httpx.AsyncClient() as client:
        with pytest.raises(Exception) as exc_info:
            await fetch_article_total(client, "T0", "2026-11-25", "2026-11-25")
    assert "48001" in str(exc_info.value)
    assert "T0" not in str(exc_info.value)


async def test_upsert_merges_fields_and_preserves_comments(db_session):
    content_id = uuid.uuid4()
    db_session.add(
        AnalyticsSnapshot(
            tenant_id=DEFAULT_TENANT_ID,
            content_id=content_id,
            platform="wechat",
            captured_at=date(2026, 11, 25),
            views=1,
            likes=1,
            comments=7,
            shares=1,
            saves=1,
            followers_delta=9,
        )
    )
    await db_session.commit()

    upserted = await upsert_wechat_metrics(
        db_session,
        DEFAULT_TENANT_ID,
        [
            {
                "content_id": content_id,
                "captured_at": date(2026, 11, 25),
                "views": 10,
                "likes": 4,
                "shares": 2,
                "saves": 5,
                "raw": {"source": "wechat_api", "msgid": "10000"},
            }
        ],
    )
    assert upserted == 1
    row = await db_session.get(AnalyticsSnapshot, 1) if False else (
        await db_session.execute(
            __import__("sqlalchemy").select(AnalyticsSnapshot)
        )
    ).scalars().first()
    assert (row.views, row.likes, row.shares, row.saves) == (10, 4, 2, 5)
    assert row.comments == 7  # 已存在行保留
    assert row.followers_delta == 9  # 已存在行保留
    assert row.raw == {"source": "wechat_api", "msgid": "10000"}


async def test_upsert_inserts_zero_for_missing_fields(db_session):
    content_id = uuid.uuid4()
    await upsert_wechat_metrics(
        db_session,
        DEFAULT_TENANT_ID,
        [
            {
                "content_id": content_id,
                "captured_at": date(2026, 11, 26),
                "views": 3,
                "likes": 0,
                "shares": 0,
                "saves": 0,
                "raw": {"source": "wechat_api"},
            }
        ],
    )
    row = (
        await db_session.execute(
            __import__("sqlalchemy").select(AnalyticsSnapshot)
        )
    ).scalars().first()
    assert row.comments == 0  # 新行写 0
    assert row.followers_delta == 0
    assert row.platform == "wechat"
```

（测试中的 `__import__("sqlalchemy").select` 请直接写成 `from sqlalchemy import select` 顶部 import；上面的写法只是避免占位，落地时按常规写。）

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && uv run pytest tests/test_wechat_metrics.py -q`
Expected: FAIL `ModuleNotFoundError`。

- [ ] **Step 3: 实现 `app/services/wechat_metrics.py`**

```python
"""公众号 datacube 数据回收：抓取、字段映射与按字段合并 upsert。"""

from datetime import date

import httpx
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

TOKEN_URL = "https://api.weixin.qq.com/cgi-bin/stable_token"
SUMMARY_URL = "https://api.weixin.qq.com/datacube/getarticlesummary"
TOTAL_URL = "https://api.weixin.qq.com/datacube/getarticletotal"
TIMEOUT = 15.0

WECHAT_METRIC_MAP = {
    "int_page_read_user": "views",
    "like_user": "likes",
    "share_user": "shares",
    "add_to_fav_user": "saves",
}
METRIC_DENIED_CODES = (48001, 61023)

_INSERT_BY_DIALECT = {
    "postgresql": postgresql_insert,
    "sqlite": sqlite_insert,
}


class WechatMetricsError(RuntimeError):
    """错误消息只含 errcode/errmsg 摘要，绝不回显 token 或 URL。"""


async def _request_json(client: httpx.AsyncClient, url: str, **kwargs) -> dict:
    try:
        response = await client.request("GET", url, timeout=TIMEOUT, **kwargs)
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPError as exc:
        raise WechatMetricsError(f"公众号数据接口请求失败（{type(exc).__name__}）") from None
    except ValueError:
        raise WechatMetricsError("公众号数据接口响应格式异常") from None
    if not isinstance(data, dict):
        raise WechatMetricsError("公众号数据接口响应格式异常")
    return data


async def stable_access_token(client: httpx.AsyncClient, creds: dict) -> str:
    try:
        response = await client.post(
            TOKEN_URL,
            timeout=TIMEOUT,
            json={
                "grant_type": "client_credential",
                "appid": creds["app_id"],
                "secret": creds["app_secret"],
                "force_refresh": False,
            },
        )
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPError as exc:
        raise WechatMetricsError(f"公众号 access_token 获取失败（{type(exc).__name__}）") from None
    token = data.get("access_token")
    if data.get("errcode") or not isinstance(token, str) or not token:
        raise WechatMetricsError(
            f"公众号 access_token 获取失败：{data.get('errcode')} {data.get('errmsg', '')}"
        )
    return token


def _rows(data: dict) -> list[dict]:
    errcode = data.get("errcode")
    if errcode:
        raise WechatMetricsError(
            f"公众号数据接口失败：{errcode} {str(data.get('errmsg', ''))[:100]}"
        )
    rows = data.get("list")
    return rows if isinstance(rows, list) else []


async def fetch_article_summary(
    client: httpx.AsyncClient, token: str, begin: str, end: str
) -> list[dict]:
    data = await _request_json(
        client, SUMMARY_URL, params={"access_token": token, "begin_date": begin, "end_date": end}
    )
    return _rows(data)


async def fetch_article_total(
    client: httpx.AsyncClient, token: str, begin: str, end: str
) -> list[dict]:
    data = await _request_json(
        client, TOTAL_URL, params={"access_token": token, "begin_date": begin, "end_date": end}
    )
    return _rows(data)


async def upsert_wechat_metrics(
    session: AsyncSession, tenant_id: str, rows: list[dict]
) -> int:
    """按字段合并：只覆盖 views/likes/shares/saves 与 raw。

    已存在行的 comments/followers_delta 保留原值；新插入行这两项写 0。
    不复用 CSV 导入的全字段 upsert（那里会清零这两个口径）。
    """
    if not rows:
        return 0
    insert = _INSERT_BY_DIALECT.get(session.get_bind().dialect.name)
    if insert is None:
        from app.errors import AppError

        raise AppError("unsupported_database", "当前数据库不支持数据回收", 500)
    values = [
        {
            "tenant_id": tenant_id,
            "content_id": row["content_id"],
            "platform": "wechat",
            "captured_at": row["captured_at"],
            "views": int(row["views"]),
            "likes": int(row["likes"]),
            "shares": int(row["shares"]),
            "saves": int(row["saves"]),
            "comments": 0,
            "followers_delta": 0,
            "raw": row.get("raw") or {},
        }
        for row in rows
    ]
    statement = insert(AnalyticsSnapshot).values(values)
    excluded = statement.excluded
    return len(values) if _ is None else len(values)
```

最后一行是占位说明——实际实现必须执行语句并返回影响语义：

```python
    statement = statement.on_conflict_do_update(
        index_elements=["tenant_id", "content_id", "platform", "captured_at"],
        set_={
            "views": excluded.views,
            "likes": excluded.likes,
            "shares": excluded.shares,
            "saves": excluded.saves,
            "raw": excluded.raw,
        },
    )
    await session.execute(statement)
    await session.commit()
    return len(values)
```

（`AnalyticsSnapshot` 从 `app.models.analytics` import；两个占位段落合成一个正确实现。）

- [ ] **Step 4: 跑测试**

Run: `cd backend && uv run pytest tests/test_wechat_metrics.py -q && uv run ruff check app/services/wechat_metrics.py`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/wechat_metrics.py backend/tests/test_wechat_metrics.py
git commit -m "feat(batch2): wechat datacube fetch and field-merge upsert"
```

---

### Task 3: 回收编排 refresh_account_metrics（标题匹配 + 未匹配落库 + 权限停用）

**Files:**
- Modify: `backend/app/services/wechat_metrics.py`（追加编排函数）
- Test: `backend/tests/test_wechat_metrics.py`（追加）

**Interfaces:**
- Consumes: Task 2 的 `fetch_article_summary/fetch_article_total/stable_access_token/upsert_wechat_metrics/METRIC_DENIED_CODES`。
- Produces: `async def refresh_account_metrics(session, account: PlatformAccount, *, now: datetime, days: int = 7) -> dict`，返回 `{"denied": bool, "fetched": int, "matched": int, "unmatched": int}`。按日循环调用 `fetch_article_summary`（begin=end=当日），getarticletotal 仅在权限探测/未匹配 metrics 里记录 `totals`（ruling：每日快照以 getarticlesummary 为准，getarticletotal 是累计口径，双写会重复计数，因此只并入未匹配行的 `metrics["totals"]`，不进快照）。

- [ ] **Step 1: 写失败测试（追加到 test_wechat_metrics.py）**

```python
import uuid as _uuid  # 顶部补充需要的 import（合并到文件头）


async def _seed_content(db_session, title: str, platform: str = "wechat"):
    from app.models.project import Content, Project

    project = Project(tenant_id=DEFAULT_TENANT_ID, title="P")
    db_session.add(project)
    await db_session.flush()
    content = Content(
        tenant_id=DEFAULT_TENANT_ID,
        project_id=project.id,
        platform=platform,
        title=title,
    )
    db_session.add(content)
    await db_session.commit()
    return content


def _account(db_session, *, meta=None):
    from app.publish.credentials import ...  # 不要这样写；直接构造：
    from app.models.publish import PlatformAccount
    from app.security import encrypt_secret
    import json as _json

    account = PlatformAccount(
        tenant_id=DEFAULT_TENANT_ID,
        platform="wechat",
        name="主号",
        credential_enc=encrypt_secret(
            _json.dumps({"app_id": "a", "app_secret": "s"})
        ),
        status="active",
        meta=meta if meta is not None else {},
    )
    db_session.add(account)
    return account


@respx.mock
async def test_refresh_matches_unique_title(db_session):
    from datetime import UTC, datetime

    from app.services.wechat_metrics import refresh_account_metrics

    content = await _seed_content(db_session, "储能行业十五五")
    account = _account(db_session)
    await db_session.commit()

    respx.post(TOKEN_URL).mock(return_value=Response(200, json={"access_token": "T0"}))
    respx.get(SUMMARY_URL).mock(
        return_value=Response(
            200,
            json={
                "list": [
                    {
                        "ref_date": "2026-11-25",
                        "msgid": "10000",
                        "title": " 储能行业十五五 ",
                        "int_page_read_user": 8,
                        "like_user": 2,
                        "share_user": 1,
                        "add_to_fav_user": 3,
                    }
                ]
            },
        )
    )
    respx.get(TOTAL_URL).mock(return_value=Response(200, json={"list": []}))
    now = datetime(2026, 11, 26, tzinfo=UTC)
    result = await refresh_account_metrics(db_session, account, now=now, days=1)
    assert result["matched"] == 1
    snapshot = (
        await db_session.execute(select(AnalyticsSnapshot))
    ).scalars().one()
    assert snapshot.content_id == content.id
    assert snapshot.captured_at == date(2026, 11, 25)
    assert snapshot.views == 8


@respx.mock
async def test_refresh_unmatched_and_dedup(db_session):
    from datetime import UTC, datetime

    from app.models.analytics import AnalyticsUnmatchedArticle
    from app.services.wechat_metrics import refresh_account_metrics

    account = _account(db_session)
    await db_session.commit()
    respx.post(TOKEN_URL).mock(return_value=Response(200, json={"access_token": "T0"}))
    respx.get(SUMMARY_URL).mock(
        return_value=Response(
            200,
            json={
                "list": [
                    {
                        "ref_date": "2026-11-25",
                        "title": "不存在的文章",
                        "int_page_read_user": 5,
                        "like_user": 0,
                        "share_user": 0,
                        "add_to_fav_user": 0,
                    }
                ]
            },
        )
    )
    respx.get(TOTAL_URL).mock(
        return_value=Response(
            200, json={"list": [{"title": "不存在的文章", "int_page_read_user": 99}]}
        )
    )
    now = datetime(2026, 11, 26, tzinfo=UTC)
    first = await refresh_account_metrics(db_session, account, now=now, days=1)
    assert first["unmatched"] == 1
    second = await refresh_account_metrics(db_session, account, now=now, days=1)
    assert second["unmatched"] == 1  # 唯一约束去重，不产生重复行
    rows = (
        await db_session.execute(select(AnalyticsUnmatchedArticle))
    ).scalars().all()
    assert len(rows) == 1
    assert rows[0].metrics["daily"]["2026-11-25"]["views"] == 5
    assert rows[0].metrics["totals"]["int_page_read_user"] == 99


@respx.mock
async def test_refresh_denied_marks_capability(db_session):
    from datetime import UTC, datetime

    from app.services.wechat_metrics import refresh_account_metrics

    account = _account(db_session)
    await db_session.commit()
    respx.post(TOKEN_URL).mock(return_value=Response(200, json={"access_token": "T0"}))
    respx.get(SUMMARY_URL).mock(
        return_value=Response(200, json={"errcode": 48001, "errmsg": "api unauthorized"})
    )
    respx.get(TOTAL_URL).mock(return_value=Response(200, json={"errcode": 48001, "errmsg": "x"}))
    now = datetime(2026, 11, 26, tzinfo=UTC)
    result = await refresh_account_metrics(db_session, account, now=now, days=1)
    assert result["denied"] is True
    assert account.meta["metrics_capability"] == "unavailable"


async def test_refresh_skips_disabled_account(db_session):
    from datetime import UTC, datetime

    from app.services.wechat_metrics import refresh_account_metrics

    account = _account(db_session, meta={"metrics_capability": "unavailable"})
    await db_session.commit()
    result = await refresh_account_metrics(
        db_session, account, now=datetime(2026, 11, 26, tzinfo=UTC), days=1
    )
    assert result == {"denied": False, "fetched": 0, "matched": 0, "unmatched": 0}
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && uv run pytest tests/test_wechat_metrics.py -q`
Expected: 新用例 FAIL `ImportError: refresh_account_metrics`。

- [ ] **Step 3: 实现 refresh_account_metrics（追加到 wechat_metrics.py）**

```python
async def refresh_account_metrics(
    session: AsyncSession,
    account,  # PlatformAccount
    *,
    now: datetime,
    days: int = 7,
) -> dict:
    from datetime import timedelta

    from sqlalchemy import func, select

    from app.models.analytics import AnalyticsUnmatchedArticle
    from app.models.project import Content
    from app.publish.credentials import load_credential

    result = {"denied": False, "fetched": 0, "matched": 0, "unmatched": 0}
    meta = account.meta if isinstance(account.meta, dict) else {}
    if meta.get("metrics_capability") == "unavailable":
        return result

    creds = load_credential(account, ("app_id", "app_secret"), label="公众号")
    snapshot_rows: list[dict] = []
    unmatched: dict[str, dict] = {}  # title -> row dict（聚合每日数据）
    async with httpx.AsyncClient() as client:
        token = await stable_access_token(client, creds)
        for offset in range(1, days + 1):
            day = (now - timedelta(days=offset)).date()
            iso = day.isoformat()
            try:
                rows = await fetch_article_summary(client, token, iso, iso)
            except WechatMetricsError as exc:
                if _denied(exc):
                    _mark_unavailable(session, account)
                    result["denied"] = True
                    return result
                raise
            for row in rows:
                result["fetched"] += 1
                title = str(row.get("title") or "").strip()
                if not title:
                    continue
                target = await _match_content(session, account.tenant_id, title)
                metrics = {
                    WECHAT_METRIC_MAP[key]: _to_int(row.get(key))
                    for key in WECHAT_METRIC_MAP
                }
                if target is not None:
                    snapshot_rows.append(
                        {
                            "content_id": target,
                            "captured_at": day,
                            **metrics,
                            "raw": {"source": "wechat_api", "msgid": row.get("msgid", "")},
                        }
                    )
                    result["matched"] += 1
                else:
                    bucket = unmatched.setdefault(
                        title,
                        {
                            "platform": "wechat",
                            "title": title,
                            "published_at": day,
                            "metrics": {"daily": {}, "totals": {}},
                            "account_id": account.id,
                        },
                    )
                    bucket["metrics"]["daily"][iso] = metrics
        try:
            totals = await fetch_article_total(client, token, iso_of(now), iso_of(now))
        except WechatMetricsError as exc:
            if _denied(exc):
                _mark_unavailable(session, account)
                result["denied"] = True
                return result
            totals = []
        for row in totals:
            title = str(row.get("title") or "").strip()
            if title in unmatched:
                unmatched[title]["metrics"]["totals"] = {
                    key: _to_int(row.get(key)) for key in WECHAT_METRIC_MAP
                }

    await upsert_wechat_metrics(session, account.tenant_id, snapshot_rows)
    for row in unmatched.values():
        existing = (
            await session.execute(
                select(AnalyticsUnmatchedArticle).where(
                    AnalyticsUnmatchedArticle.tenant_id == account.tenant_id,
                    AnalyticsUnmatchedArticle.platform == "wechat",
                    AnalyticsUnmatchedArticle.title == row["title"],
                    AnalyticsUnmatchedArticle.published_at == row["published_at"],
                )
            )
        ).scalar_one_or_none()
        if existing is None:
            session.add(AnalyticsUnmatchedArticle(tenant_id=account.tenant_id, **row))
            result["unmatched"] += 1
        else:
            existing.metrics = row["metrics"]
            existing.account_id = account.id
    await session.commit()
    return result
```

辅助（同文件）：

```python
def _denied(exc: WechatMetricsError) -> bool:
    return any(str(code) in str(exc) for code in METRIC_DENIED_CODES)


def _to_int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _mark_unavailable(session, account) -> None:
    meta = account.meta if isinstance(account.meta, dict) else {}
    meta["metrics_capability"] = "unavailable"
    account.meta = dict(meta)


async def _match_content(session, tenant_id: str, title: str):
    hits = (
        await session.execute(
            select(Content.id).where(
                Content.tenant_id == tenant_id,
                func.trim(Content.title) == title,
            )
        )
    ).scalars().all()
    return hits[0] if len(hits) == 1 else None
```

注意：`_denied` 以字符串匹配 errcode 是脆弱的，正式实现请改为 `WechatMetricsError` 携带 `errcode` 属性（构造时传入 int，`str(exc)` 仍只含摘要），`_denied` 判断 `exc.errcode in METRIC_DENIED_CODES`。`iso_of(now)` 占位改写为 `(now - timedelta(days=1)).date().isoformat()`（getarticletotal 只支持昨日）。`refresh` 顶部 `result["unmatched"]` 计数语义：已存在行不重复计数，但测试 `test_refresh_unmatched_and_dedup` 断言第二次仍为 1——以「本次出现的未匹配标题数」为准（重复出现仍计 1，行不重复）。

- [ ] **Step 4: 跑测试**

Run: `cd backend && uv run pytest tests/test_wechat_metrics.py -q && uv run ruff check .`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/wechat_metrics.py backend/tests/test_wechat_metrics.py
git commit -m "feat(batch2): wechat metrics refresh orchestration with title matching"
```

---

### Task 4: 未匹配文章 API 与指派回写快照

**Files:**
- Modify: `backend/app/api/analytics.py`（追加接口）
- Modify: `backend/app/services/wechat_metrics.py`（追加 `assign_unmatched`）
- Test: `backend/tests/test_wechat_metrics.py`（追加 API 用例）

**Interfaces:**
- Consumes: Task 3 的 `AnalyticsUnmatchedArticle.metrics["daily"]` 结构。
- Produces:
  - `GET /api/analytics/unmatched`（viewer）→ `list[UnmatchedOut]`
  - `POST /api/analytics/unmatched/{id}/assign`（editor，body `{"content_id": uuid}`）→ `UnmatchedOut`；指派把 `metrics["daily"]` 逐日写快照（复用 `upsert_wechat_metrics`），置 `resolved_*`，审计 `analytics.metrics.assign`（`record_best_effort`，detail 只含 content_id）。

- [ ] **Step 1: 写失败测试**

```python
async def test_unmatched_list_and_assign(client, db_session):
    from app.models.analytics import AnalyticsUnmatchedArticle

    row = AnalyticsUnmatchedArticle(
        tenant_id=DEFAULT_TENANT_ID,
        platform="wechat",
        title="未匹配文章A",
        published_at=date(2026, 11, 25),
        metrics={"daily": {"2026-11-25": {"views": 12, "likes": 1, "shares": 0, "saves": 0}}, "totals": {}},
    )
    db_session.add(row)
    await db_session.commit()

    listed = await client.get("/api/analytics/unmatched")
    assert listed.status_code == 200
    assert listed.json()[0]["title"] == "未匹配文章A"
    assert listed.json()[0]["resolved_at"] is None

    content = await _seed_content(db_session, "未匹配文章A")
    assigned = await client.post(
        f"/api/analytics/unmatched/{row.id}/assign",
        json={"content_id": str(content.id)},
    )
    assert assigned.status_code == 200
    body = assigned.json()
    assert body["resolved_at"] is not None
    snapshot = (
        await db_session.execute(select(AnalyticsSnapshot))
    ).scalars().one()
    assert snapshot.content_id == content.id
    assert snapshot.views == 12

    audit = (
        await db_session.execute(select(AuditLog))
    ).scalars().all()
    assert any(log.action == "analytics.metrics.assign" for log in audit)


async def test_unmatched_assign_cross_tenant_404(client, db_session):
    from app.models.analytics import AnalyticsUnmatchedArticle

    other = str(uuid.uuid4())
    row = AnalyticsUnmatchedArticle(
        tenant_id=other,
        platform="wechat",
        title="他人数据",
        published_at=date(2026, 11, 25),
        metrics={"daily": {}, "totals": {}},
    )
    db_session.add(row)
    await db_session.commit()
    resp = await client.post(
        f"/api/analytics/unmatched/{row.id}/assign",
        json={"content_id": str(uuid.uuid4())},
    )
    assert resp.status_code == 404
```

（`AuditLog` 从 `app.models.audit` import；`client` fixture 已存在。另补一条 viewer 只读权限用例：用 `auth` 相关模式或直接沿用现有 test_analytics.py 里已有的权限测试写法。）

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && uv run pytest tests/test_wechat_metrics.py -q`
Expected: FAIL 404（路由不存在）。

- [ ] **Step 3: 实现**

`app/services/wechat_metrics.py` 追加：

```python
async def assign_unmatched(
    session: AsyncSession,
    *,
    tenant_id: str,
    unmatched_id: uuid.UUID,
    content_id: uuid.UUID,
    resolved_by: str,
) -> "AnalyticsUnmatchedArticle":
    row = (
        await session.execute(
            select(AnalyticsUnmatchedArticle).where(
                AnalyticsUnmatchedArticle.id == unmatched_id,
                AnalyticsUnmatchedArticle.tenant_id == tenant_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        from app.errors import AppError

        raise AppError("not_found", "未匹配文章不存在", 404)
    from app.models.project import Content

    content = (
        await session.execute(
            select(Content).where(
                Content.id == content_id, Content.tenant_id == tenant_id
            )
        )
    ).scalar_one_or_none()
    if content is None:
        from app.errors import AppError

        raise AppError("not_found", "内容不存在", 404)
    rows = []
    for iso, metrics in (row.metrics or {}).get("daily", {}).items():
        rows.append(
            {
                "content_id": content.id,
                "captured_at": date.fromisoformat(iso),
                "views": int(metrics.get("views", 0)),
                "likes": int(metrics.get("likes", 0)),
                "shares": int(metrics.get("shares", 0)),
                "saves": int(metrics.get("saves", 0)),
                "raw": {"source": "wechat_api", "assigned": True},
            }
        )
    await upsert_wechat_metrics(session, tenant_id, rows)
    row.resolved_content_id = content.id
    row.resolved_at = datetime.now(UTC)
    row.resolved_by = resolved_by
    await session.commit()
    return row
```

（顶部补 `uuid`、`datetime/UTC` import。）

`app/api/analytics.py` 追加（复用文件内既有 import 风格）：

```python
class UnmatchedOut(BaseModel):
    id: str
    platform: str
    title: str
    published_at: date
    metrics: dict
    account_id: str | None = None
    resolved_at: datetime | None = None
    resolved_content_id: str | None = None
    created_at: datetime | None = None


class AssignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content_id: uuid.UUID


def _unmatched_out(row) -> UnmatchedOut:
    return UnmatchedOut(
        id=str(row.id),
        platform=row.platform,
        title=row.title,
        published_at=row.published_at,
        metrics=row.metrics or {},
        account_id=str(row.account_id) if row.account_id else None,
        resolved_at=row.resolved_at,
        resolved_content_id=str(row.resolved_content_id) if row.resolved_content_id else None,
        created_at=row.created_at,
    )


@router.get("/unmatched", response_model=list[UnmatchedOut])
async def list_unmatched(
    user: User = Depends(viewer_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[UnmatchedOut]:
    from app.models.analytics import AnalyticsUnmatchedArticle

    rows = (
        await session.execute(
            select(AnalyticsUnmatchedArticle)
            .where(
                AnalyticsUnmatchedArticle.tenant_id == user.tenant_id,
                AnalyticsUnmatchedArticle.resolved_at.is_(None),
            )
            .order_by(AnalyticsUnmatchedArticle.published_at.desc(), AnalyticsUnmatchedArticle.id)
            .limit(100)
        )
    ).scalars().all()
    return [_unmatched_out(row) for row in rows]


@router.post("/unmatched/{unmatched_id}/assign", response_model=UnmatchedOut)
async def assign_unmatched_article(
    unmatched_id: uuid.UUID,
    payload: AssignIn,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> UnmatchedOut:
    from app.services.wechat_metrics import assign_unmatched

    row = await assign_unmatched(
        session,
        tenant_id=user.tenant_id,
        unmatched_id=unmatched_id,
        content_id=payload.content_id,
        resolved_by=user.email,
    )
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="analytics.metrics.assign",
        actor=user,
        resource_type="analytics_unmatched_article",
        resource_id=str(row.id),
        detail={"content_id": str(payload.content_id)},
        request=request,
    )
    return _unmatched_out(row)
```

- [ ] **Step 4: 跑测试**

Run: `cd backend && uv run pytest tests/test_wechat_metrics.py -q && uv run ruff check .`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add backend/app/api/analytics.py backend/app/services/wechat_metrics.py backend/tests/test_wechat_metrics.py
git commit -m "feat(batch2): unmatched articles list and assign API"
```

---

### Task 5: 账号 metrics-test、registry meta 与通知项

**Files:**
- Modify: `backend/app/publish/registry.py`（wechat meta_fields）
- Modify: `backend/app/api/accounts.py`（`_clean_meta` 分支 + metrics-test 端点）
- Modify: `backend/app/services/notifications.py`（两个新项 + KINDS）
- Test: `backend/tests/test_wechat_metrics.py`（追加 metrics-test 用例）、`backend/tests/test_notifications.py`（追加）

**Interfaces:**
- Consumes: Task 2 `stable_access_token` + `fetch_article_summary`。
- Produces: `POST /api/accounts/{id}/metrics-test`（admin）→ `{"capability": "available"|"unavailable", "ok": bool}`；通知 kind `metrics_unmatched` + 停用提示项（source `metrics`）。

- [ ] **Step 1: 写失败测试**

test_wechat_metrics.py 追加：

```python
async def _wechat_account(db_session, *, meta=None):
    import json as _json

    from app.models.publish import PlatformAccount
    from app.security import encrypt_secret

    account = PlatformAccount(
        tenant_id=DEFAULT_TENANT_ID,
        platform="wechat",
        name="探测号",
        credential_enc=encrypt_secret(_json.dumps({"app_id": "a", "app_secret": "s"})),
        status="active",
        meta=meta if meta is not None else {},
    )
    db_session.add(account)
    await db_session.commit()
    return account


@respx.mock
async def test_metrics_test_marks_available(client, db_session):
    account = await _wechat_account(db_session, meta={"metrics_capability": "unavailable"})
    respx.post(TOKEN_URL).mock(return_value=Response(200, json={"access_token": "T0"}))
    respx.get(SUMMARY_URL).mock(return_value=Response(200, json={"list": []}))
    resp = await client.post(f"/api/accounts/{account.id}/metrics-test")
    assert resp.status_code == 200
    assert resp.json() == {"capability": "available", "ok": True}
    await db_session.refresh(account)
    assert account.meta["metrics_capability"] == "available"


@respx.mock
async def test_metrics_test_denied(client, db_session):
    account = await _wechat_account(db_session)
    respx.post(TOKEN_URL).mock(return_value=Response(200, json={"access_token": "T0"}))
    respx.get(SUMMARY_URL).mock(
        return_value=Response(200, json={"errcode": 61023, "errmsg": "x"})
    )
    resp = await client.post(f"/api/accounts/{account.id}/metrics-test")
    assert resp.json() == {"capability": "unavailable", "ok": False}
    await db_session.refresh(account)
    assert account.meta["metrics_capability"] == "unavailable"


async def test_metrics_test_only_wechat(client, db_session):
    import json as _json

    from app.models.publish import PlatformAccount
    from app.security import encrypt_secret

    account = PlatformAccount(
        tenant_id=DEFAULT_TENANT_ID,
        platform="zhihu",
        name="知乎号",
        credential_enc=encrypt_secret("{}"),
        status="active",
        meta={},
    )
    db_session.add(account)
    await db_session.commit()
    resp = await client.post(f"/api/accounts/{account.id}/metrics-test")
    assert resp.status_code == 409
```

test_notifications.py 追加：

```python
async def test_notifications_include_unmatched_and_disabled(db_session):
    from datetime import UTC, datetime

    from app.models.analytics import AnalyticsUnmatchedArticle
    from app.models.publish import PlatformAccount
    from app.services.notifications import collect_notifications

    db_session.add(
        AnalyticsUnmatchedArticle(
            tenant_id=DEFAULT_TENANT_ID,
            platform="wechat",
            title="未匹配通知文",
            published_at=date(2026, 11, 25),
            metrics={"daily": {}, "totals": {}},
        )
    )
    db_session.add(
        PlatformAccount(
            tenant_id=DEFAULT_TENANT_ID,
            platform="wechat",
            name="停用号",
            credential_enc="",
            status="active",
            meta={"metrics_capability": "unavailable"},
        )
    )
    await db_session.commit()
    feed = await collect_notifications(db_session, DEFAULT_TENANT_ID)
    kinds = {item["kind"] for item in feed["items"]}
    assert "metrics_unmatched" in kinds
    assert any(item["kind"] == "failure" and item["source"] == "metrics" for item in feed["items"])
    assert feed["counts"]["metrics_unmatched"] >= 1
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && uv run pytest tests/test_wechat_metrics.py tests/test_notifications.py -q`
Expected: FAIL（路由 404 / kind 不存在）。

- [ ] **Step 3: 实现**

1. `registry.py` wechat `meta_fields` 追加 `"metrics_capability"`。
2. `accounts.py` `_clean_meta` 增加分支：

```python
        elif key == "metrics_capability":
            if not isinstance(value, str) or value not in ("", "available", "unavailable"):
                raise ValueError("meta 字段 metrics_capability 只能为 available/unavailable/空")
            cleaned[key] = value
```

3. `accounts.py` 追加端点：

```python
class MetricsTestOut(BaseModel):
    capability: str
    ok: bool


@router.post("/{account_id}/metrics-test", response_model=MetricsTestOut)
async def metrics_test(
    account_id: str,
    request: Request,
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> MetricsTestOut:
    account = await _owned_account(session, account_id, user)
    if account.platform != "wechat":
        raise AppError("metrics_test_unsupported", "仅公众号支持数据接口探测", 409)

    import httpx

    from app.publish.credentials import load_credential
    from app.services.wechat_metrics import (
        METRIC_DENIED_CODES,
        WechatMetricsError,
        fetch_article_summary,
        stable_access_token,
    )

    yesterday = datetime.now(UTC).date() - timedelta(days=1)
    iso = yesterday.isoformat()
    try:
        creds = load_credential(account, ("app_id", "app_secret"), label="公众号")
        async with httpx.AsyncClient() as client:
            token = await stable_access_token(client, creds)
            await fetch_article_summary(client, token, iso, iso)
    except WechatMetricsError as exc:
        ok = False
        capability = "unavailable" if exc.errcode in METRIC_DENIED_CODES else "available"
        if capability == "available":
            raise AppError("metrics_test_failed", "数据接口探测失败，请稍后重试", 502) from None
    else:
        ok, capability = True, "available"
    meta = account.meta if isinstance(account.meta, dict) else {}
    meta["metrics_capability"] = capability
    account.meta = dict(meta)
    await session.commit()
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="account.metrics_test",
        actor=user,
        resource_type="account",
        resource_id=str(account.id),
        detail={"capability": capability},
        request=request,
    )
    return MetricsTestOut(capability=capability, ok=ok)
```

（`WechatMetricsError` 需在 Task 2 落地时带 `errcode` 属性；顶部补 `timedelta/UTC` import。非权限类失败直接 502，不改写 capability。）

4. `notifications.py`：
   - `KINDS = ("approval", "review", "failure", "topic", "metrics_unmatched")`
   - 新增查询函数并接入 `collect_notifications`：

```python
async def _unmatched_metrics_items(session, tenant_id) -> list[dict]:
    rows = (
        await session.execute(
            select(AnalyticsUnmatchedArticle)
            .where(
                AnalyticsUnmatchedArticle.tenant_id == tenant_id,
                AnalyticsUnmatchedArticle.resolved_at.is_(None),
            )
            .order_by(AnalyticsUnmatchedArticle.published_at.desc())
            .limit(min(ITEM_LIMIT, 5))
        )
    ).scalars().all()
    return [
        _item(
            kind="metrics_unmatched",
            source="metrics",
            severity="info",
            title="公众号数据未匹配文章",
            detail=_excerpt(row.title),
            href="/analytics",
            ref=row.id,
            at=row.created_at,
        )
        for row in rows
    ]


async def _metrics_disabled_items(session, tenant_id) -> list[dict]:
    rows = (
        await session.execute(
            select(PlatformAccount).where(
                PlatformAccount.tenant_id == tenant_id,
                PlatformAccount.platform == "wechat",
                PlatformAccount.status == "active",
            )
            .limit(ITEM_LIMIT)
        )
    ).scalars().all()
    return [
        _item(
            kind="failure",
            source="metrics",
            severity="error",
            title="公众号数据回收已停用",
            detail=f"{account.name} · 权限不足，请在账号设置重测",
            href="/accounts",
            ref=account.id,
            at=account.updated_at,
        )
        for account in rows
        if isinstance(account.meta, dict)
        and account.meta.get("metrics_capability") == "unavailable"
    ]
```

   - `collect_notifications` 里 `items.extend(await _unmatched_metrics_items(...))` 与 `items.extend(await _metrics_disabled_items(...))`。Ruling（记入 ledger）：spec 说「通知一次」，但通知是实时聚合查询没有已读表，「停用期间持续可见」比一次性更可发现；恢复（重测为 available）后条目自动消失，等效「恢复通知」。

- [ ] **Step 4: 跑测试**

Run: `cd backend && uv run pytest tests/test_wechat_metrics.py tests/test_notifications.py -q && uv run ruff check .`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add backend/app/publish/registry.py backend/app/api/accounts.py backend/app/services/notifications.py backend/tests/test_wechat_metrics.py backend/tests/test_notifications.py
git commit -m "feat(batch2): account metrics test and notification items"
```

---

### Task 6: worker 定时任务 metrics-refresh

**Files:**
- Modify: `backend/app/worker.py`
- Test: `backend/tests/test_worker.py`（追加）

**Interfaces:**
- Consumes: Task 3 `refresh_account_metrics`。
- Produces: `refresh_metrics_job`（cron `hour=22, minute=10, job_id="metrics-refresh"`，拉取近 7 天，按租户遍历 `platform='wechat' and status='active'` 账号；租户停用跳过；单账号失败回滚继续）。

- [ ] **Step 1: 写失败测试**

```python
async def test_refresh_metrics_job_iterates_active_wechat_accounts(db_session, monkeypatch):
    from app import worker
    from app.models.publish import PlatformAccount

    called = []

    async def fake_refresh(session, account, *, now, days=7):
        called.append((account.tenant_id, account.status, account.platform))
        return {"denied": False, "fetched": 0, "matched": 0, "unmatched": 0}

    monkeypatch.setattr(worker, "refresh_account_metrics", fake_refresh)
    active_tenant = str(uuid.uuid4())
    suspended_tenant = str(uuid.uuid4())
    await db_session.execute(
        __import__("sqlalchemy").insert(Tenant).values(
            [
                {"id": active_tenant, "name": "活跃", "slug": "a1", "status": "active"},
                {"id": suspended_tenant, "name": "停用", "slug": "s1", "status": "suspended"},
            ]
        )
    )
    for tenant, platform, status in [
        (active_tenant, "wechat", "active"),
        (active_tenant, "zhihu", "active"),
        (active_tenant, "wechat", "revoked"),
        (suspended_tenant, "wechat", "active"),
    ]:
        db_session.add(
            PlatformAccount(
                tenant_id=tenant,
                platform=platform,
                name=f"{platform}-{status}-{tenant[:4]}",
                credential_enc="",
                status=status,
                meta={},
            )
        )
    await db_session.commit()

    result = await worker.refresh_metrics_job(
        None,
        session_factory=lambda: _session_ctx(db_session),
    )
    assert called == [(active_tenant, "active", "wechat")]


async def test_refresh_metrics_job_isolates_failures(db_session, monkeypatch):
    from app import worker
    from app.models.publish import PlatformAccount

    attempts = []

    async def fake_refresh(session, account, *, now, days=7):
        attempts.append(account.name)
        if account.name == "坏号":
            raise RuntimeError("boom")
        return {"denied": False, "fetched": 1, "matched": 1, "unmatched": 0}

    monkeypatch.setattr(worker, "refresh_account_metrics", fake_refresh)
    for name in ("坏号", "好号"):
        db_session.add(
            PlatformAccount(
                tenant_id=DEFAULT_TENANT_ID,
                platform="wechat",
                name=name,
                credential_enc="",
                status="active",
                meta={},
            )
        )
    await db_session.commit()
    result = await worker.refresh_metrics_job(
        None, session_factory=lambda: _session_ctx(db_session)
    )
    assert attempts == ["坏号", "好号"]
```

（`_session_ctx` 为异步上下文管理器包装 `db_session`——参照 test_worker.py 里现有 `session_factory` 的测试模式；若已存在同类 helper 直接复用其名字。`DEFAULT_TENANT_ID`/`Tenant`/`uuid` 从文件头现有 import 或补充。）

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && uv run pytest tests/test_worker.py -q`
Expected: FAIL `AttributeError: refresh_metrics_job`。

- [ ] **Step 3: 实现（worker.py 追加，并在 cron_jobs 注册）**

```python
async def refresh_metrics_job(
    _ctx: dict | None = None,
    *,
    session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]] = SessionLocal,
    now: datetime | None = None,
) -> dict[str, dict] | None:
    """回收公众号近 7 天数据；单账号失败只记录，不影响其他账号。"""
    moment = now or datetime.now(UTC)
    summary: dict[str, dict] = {}
    async with session_factory() as session:
        accounts = (
            (
                await session.execute(
                    select(PlatformAccount).where(
                        PlatformAccount.platform == "wechat",
                        PlatformAccount.status == "active",
                    )
                )
            )
            .scalars()
            .all()
        )
    for account in accounts:
        async with session_factory() as session:
            tenant = await session.get(Tenant, account.tenant_id)
            if tenant is None or tenant.status != "active":
                continue
            try:
                result = await refresh_account_metrics(session, account, now=moment)
            except Exception:
                logger.exception("公众号数据回收失败 account=%s", account.id)
                await session.rollback()
                continue
            summary[str(account.id)] = result
    if summary:
        logger.info("公众号数据回收完成：%s 个账号", len(summary))
    return summary
```

（顶部补 `from app.services.wechat_metrics import refresh_account_metrics`。cron_jobs 列表追加 `cron(refresh_metrics_job, hour=22, minute=10, job_id="metrics-refresh")`。注意 fake 测试里 `refresh_account_metrics` 被 monkeypatch 在 `worker` 命名空间，函数内直接引用模块全局名即可。）

- [ ] **Step 4: 跑测试**

Run: `cd backend && uv run pytest tests/test_worker.py -q && uv run ruff check .`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add backend/app/worker.py backend/tests/test_worker.py
git commit -m "feat(batch2): metrics-refresh cron job"
```

---

### Task 7: 主题 token 校验服务与 wechat-themes CRUD API

**Files:**
- Create: `backend/app/services/wechat_themes.py`
- Create: `backend/app/api/wechat_themes.py`
- Modify: `backend/app/main.py`（注册 router，仿照现有 include 写法）
- Test: `backend/tests/test_wechat_themes.py`（追加）

**Interfaces:**
- Produces:
  - `THEME_TOKEN_KEYS = ("fontSize","lineHeight","color","headingColor","blockquoteBg","codeBg","imageRadius","sectionPadding")`
  - `validate_theme_tokens(tokens: dict) -> None`（非法 `AppError("invalid_theme_tokens", 中文, 422)`）
  - `GET /api/wechat-themes`（viewer）/ `POST`（editor, 201）/ `PATCH /{id}`（editor）/ `DELETE /{id}`（editor, 204）；审计 `wechat.theme.create/update/delete`（`record_best_effort`，detail 只含 name）。

- [ ] **Step 1: 写失败测试**

```python
async def test_theme_crud_lifecycle(client, db_session):
    created = await client.post(
        "/api/wechat-themes",
        json={
            "name": "品牌蓝",
            "tokens": {"fontSize": "16px", "color": "#1f2937"},
            "is_active": True,
        },
    )
    assert created.status_code == 201
    theme_id = created.json()["id"]

    listed = await client.get("/api/wechat-themes")
    assert [t["name"] for t in listed.json()] == ["品牌蓝"]

    patched = await client.patch(
        f"/api/wechat-themes/{theme_id}",
        json={"tokens": {"fontSize": "17px"}},
    )
    assert patched.status_code == 200
    assert patched.json()["tokens"] == {"fontSize": "17px"}

    deleted = await client.delete(f"/api/wechat-themes/{theme_id}")
    assert deleted.status_code == 204
    assert (await client.get("/api/wechat-themes")).json() == []


async def test_theme_tokens_reject_dangerous_values(client):
    for bad in [
        {"fontSize": "16px; color: red"},
        {"color": "expression(alert(1))"},
        {"codeBg": "url(javascript:1)"},
        {"blockquoteBg": "#11223"},
        {"imageRadius": "8"},
        {"sectionPadding": "1em 2em"},
        {"unknownKey": "1px"},
    ]:
        resp = await client.post(
            "/api/wechat-themes", json={"name": "坏主题", "tokens": bad}
        )
        assert resp.status_code == 422, bad


async def test_theme_cross_tenant_404(client, db_session):
    from sqlalchemy import select

    other = str(uuid.uuid4())
    db_session.add(WechatTheme(tenant_id=other, name="他人主题", tokens={}, is_active=True))
    await db_session.commit()
    row = (
        await db_session.execute(select(WechatTheme).where(WechatTheme.tenant_id == other))
    ).scalars().one()
    assert (await client.get("/api/wechat-themes")).json() == []
    assert (
        await client.patch(f"/api/wechat-themes/{row.id}", json={"name": "X"})
    ).status_code == 404
    assert (await client.delete(f"/api/wechat-themes/{row.id}")).status_code == 404
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && uv run pytest tests/test_wechat_themes.py -q`
Expected: FAIL（路由 404）。

- [ ] **Step 3: 实现**

`app/services/wechat_themes.py`：

```python
import re

from app.errors import AppError

THEME_TOKEN_KEYS = (
    "fontSize",
    "lineHeight",
    "color",
    "headingColor",
    "blockquoteBg",
    "codeBg",
    "imageRadius",
    "sectionPadding",
)

_SIZE_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?px$")
_LINE_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?(?:px|em|%)?$")
_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_RGBA_RE = re.compile(r"^rgba\(\s*\d+\s*,\s*\d+\s*,\s*\d+\s*,\s*(?:0|1|0?\.[0-9]+)\s*\)$")
_RADIUS_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)?(?:px|%)$")
_FORBIDDEN = ("expression(", "javascript:", "url(", ";")

_RULES = {
    "fontSize": _SIZE_RE,
    "lineHeight": _LINE_RE,
    "color": _COLOR_RE,
    "headingColor": _COLOR_RE,
    "blockquoteBg": _COLOR_RE,
    "codeBg": _COLOR_RE,
    "imageRadius": _RADIUS_RE,
    "sectionPadding": _RADIUS_RE,
}


def _is_colorish(key: str) -> bool:
    return key in {"color", "headingColor", "blockquoteBg", "codeBg"}


def validate_theme_tokens(tokens: dict) -> None:
    if not isinstance(tokens, dict) or not tokens:
        raise AppError("invalid_theme_tokens", "主题 token 不能为空", 422)
    unknown = [key for key in tokens if key not in THEME_TOKEN_KEYS]
    if unknown:
        raise AppError(
            "invalid_theme_tokens", f"不支持的 token：{'、'.join(sorted(unknown)[:5])}", 422
        )
    for key, value in tokens.items():
        if not isinstance(value, str):
            raise AppError("invalid_theme_tokens", f"token {key} 必须是字符串", 422)
        value = value.strip()
        if any(mark in value for mark in _FORBIDDEN):
            raise AppError("invalid_theme_tokens", f"token {key} 包含非法内容", 422)
        pattern = _RULES[key]
        if pattern.fullmatch(value) is None:
            raise AppError(
                "invalid_theme_tokens",
                f"token {key} 的值不符合安全格式",
                422,
            )
```

（`color/headingColor/blockquoteBg/codeBg` 允许 `_COLOR_RE` 或 `_RGBA_RE`：实现时 pattern 判断写成 `pattern.fullmatch(value) is None and (not _is_colorish(key) or _RGBA_RE.fullmatch(value) is None)` 才报错。）

`app/api/wechat_themes.py`：仿照 `app/api/analytics.py` 的 import-profiles CRUD 结构写 `ThemeIn`（`name 1-50`、`tokens: dict`、`is_active=True`，`extra="forbid"`）、`ThemePatch`（三字段可选但至少一个）、`ThemeOut`（`id/name/tokens/is_active/created_at`）、`_theme_out`、`_owned_theme`；POST/PATCH 前调 `validate_theme_tokens`（PATCH 只在 tokens 非空时校验，name/is_default 语义同 import-profiles 的 `is_default` 处理方式一致——本表 `is_active` 无唯一性约束，直接赋值）；`IntegrityError` → 409 `theme_exists`「主题名称重复」；审计 action `wechat.theme.create/update/delete`。router prefix `/wechat-themes`，tags `["wechat-themes"]`。

`app/main.py`：`from app.api.wechat_themes import router as wechat_themes_router` 并照现有模式 `app.include_router(wechat_themes_router, prefix="/api")`（按文件内现行写法对齐）。

- [ ] **Step 4: 跑测试**

Run: `cd backend && uv run pytest tests/test_wechat_themes.py -q && uv run ruff check .`
Expected: PASS。另跑 `uv run pytest -q` 全量确认无回归（重点 test_accounts / test_publish）。

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/wechat_themes.py backend/app/api/wechat_themes.py backend/app/main.py backend/tests/test_wechat_themes.py
git commit -m "feat(batch2): wechat theme tokens validation and CRUD API"
```

---

### Task 8: 前端主题库与排版预览

**Files:**
- Create: `web/src/wechatThemes.ts`
- Modify: `web/src/wechat.ts`（`markdownToWechat(markdown, theme?)`）
- Modify: `web/src/components/PlatformPreview.tsx`（主题下拉 + 实时预览）
- Test: `web/src/__tests__/wechatThemes.test.ts`、`web/src/__tests__/wechat.test.ts`（追加）

**Interfaces:**
- Produces:
  - `interface WechatThemeTokens`（8 个可选 token，键与后端白名单一致）
  - `BUILTIN_THEMES: {key,name,tokens}[]`（6 套：default/minimal/tech/art/academic/poster）
  - `resolveTokens(tokens?: Partial<WechatThemeTokens>): WechatThemeTokens`（缺省值 = 现行 STYLES 数值）
  - `markdownToWechat(markdown: string, theme?: WechatThemeTokens): string`

- [ ] **Step 1: 写失败测试**

`web/src/__tests__/wechatThemes.test.ts`：

```ts
import { describe, expect, it } from "vitest";

import { BUILTIN_THEMES, resolveTokens } from "../wechatThemes";

describe("wechatThemes", () => {
  it("exposes six builtin themes", () => {
    expect(BUILTIN_THEMES.map((theme) => theme.key)).toEqual([
      "default", "minimal", "tech", "art", "academic", "poster",
    ]);
  });

  it("defaults match current rendering values", () => {
    const tokens = resolveTokens(undefined);
    expect(tokens.fontSize).toBe("15px");
    expect(tokens.lineHeight).toBe("1.85");
    expect(tokens.color).toBe("#374151");
    expect(tokens.headingColor).toBe("#111827");
    expect(tokens.blockquoteBg).toBe("#f8fafc");
    expect(tokens.codeBg).toBe("#f3f4f6");
    expect(tokens.imageRadius).toBe("8px");
    expect(tokens.sectionPadding).toBe("");
  });

  it("merges partial tokens over defaults", () => {
    expect(resolveTokens({ fontSize: "17px" }).fontSize).toBe("17px");
    expect(resolveTokens({ fontSize: "17px" }).color).toBe("#374151");
  });
});
```

`web/src/__tests__/wechat.test.ts` 追加：

```ts
describe("markdownToWechat with theme", () => {
  it("applies theme tokens to paragraph styles", () => {
    const html = markdownToWechat("# 标题\n\n正文", {
      fontSize: "17px",
      lineHeight: "2",
      color: "#0f172a",
      headingColor: "#0f172a",
      blockquoteBg: "#eef2ff",
      codeBg: "#e2e8f0",
      imageRadius: "12px",
      sectionPadding: "",
    });
    expect(html).toContain("font-size:17px");
    expect(html).toContain("line-height:2");
    expect(html).toContain("color:#0f172a");
  });

  it("keeps default output identical when no theme is given", () => {
    expect(markdownToWechat("正文")).toBe(markdownToWechat("正文", undefined));
  });
});
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd web && npm test -- --run src/__tests__/wechatThemes.test.ts`
Expected: FAIL `Cannot find module "../wechatThemes"`。

- [ ] **Step 3: 实现**

`web/src/wechatThemes.ts`：

```ts
export interface WechatThemeTokens {
  fontSize: string;
  lineHeight: string;
  color: string;
  headingColor: string;
  blockquoteBg: string;
  codeBg: string;
  imageRadius: string;
  sectionPadding: string;
}

export type PartialThemeTokens = Partial<WechatThemeTokens>;

export interface WechatTheme {
  key: string;
  name: string;
  tokens: PartialThemeTokens;
}

const DEFAULTS: WechatThemeTokens = {
  fontSize: "15px",
  lineHeight: "1.85",
  color: "#374151",
  headingColor: "#111827",
  blockquoteBg: "#f8fafc",
  codeBg: "#f3f4f6",
  imageRadius: "8px",
  sectionPadding: "",
};

export function resolveTokens(tokens?: PartialThemeTokens): WechatThemeTokens {
  return { ...DEFAULTS, ...(tokens ?? {}) };
}

export const BUILTIN_THEMES: WechatTheme[] = [
  { key: "default", name: "默认", tokens: {} },
  { key: "minimal", name: "极简", tokens: { fontSize: "14px", lineHeight: "2", color: "#374151", headingColor: "#111827", blockquoteBg: "#fafafa", codeBg: "#f5f5f5" } },
  { key: "tech", name: "科技", tokens: { color: "#1e293b", headingColor: "#0f766e", blockquoteBg: "#ecfeff", codeBg: "#e0f2fe", imageRadius: "6px" } },
  { key: "art", name: "文艺", tokens: { fontSize: "15px", lineHeight: "2", color: "#44403c", headingColor: "#7c2d12", blockquoteBg: "#fef3c7", codeBg: "#fde68a", imageRadius: "14px" } },
  { key: "academic", name: "学术", tokens: { fontSize: "15px", lineHeight: "1.9", color: "#1f2937", headingColor: "#374151", blockquoteBg: "#f1f5f9", codeBg: "#e2e8f0", imageRadius: "4px" } },
  { key: "poster", name: "海报", tokens: { fontSize: "16px", lineHeight: "1.8", color: "#111827", headingColor: "#0f172a", blockquoteBg: "#e0e7ff", codeBg: "#c7d2fe", imageRadius: "16px" } },
];
```

`web/src/wechat.ts` 改造：`STYLES` 常量改为函数 `buildStyles(theme: WechatThemeTokens): Record<string, string>`，把现行 STYLES 中随 token 变化的值替换为插值（h1/h2/h3 color ← headingColor；p/li ← fontSize/lineHeight/color；blockquote background ← blockquoteBg；pre/code background ← codeBg；img border-radius ← imageRadius；根 section ← fontSize/lineHeight/color（+ padding 当 sectionPadding 非空））；`styleWechatHtml(html, theme?)` 与 `markdownToWechat(markdown, theme?)` 增加 optional 参数（theme 缺省时 resolveTokens() 输出与现行为逐字节一致——用 `wechat.test.ts` 既有断言回归锁定）。

`PlatformPreview.tsx`：weChat 区块增加主题下拉：

```tsx
const [themeKey, setThemeKey] = useState("default");
const [customThemes, setCustomThemes] = useState<{ id: string; name: string; tokens: Record<string, string> }[]>([]);
useEffect(() => {
  if (platform !== "wechat") return;
  api<{ id: string; name: string; tokens: Record<string, string> }[]>("/wechat-themes")
    .then(setCustomThemes)
    .catch(() => setCustomThemes([]));
}, [platform]);
```

（`api` 从 `../client` import，仿照 Analytics.tsx 的用法。）渲染 `<select>`：内置 6 项 + 自定义主题项（value 用 `custom:{id}` 与 `builtin:{key}` 区分）；`wechatHtml` 的 `useMemo` 依赖加 tokens：

```tsx
const activeTokens = useMemo(() => {
  if (themeKey.startsWith("custom:")) {
    const found = customThemes.find((t) => `custom:${t.id}` === themeKey);
    return found ? (found.tokens as PartialThemeTokens) : undefined;
  }
  return BUILTIN_THEMES.find((t) => `builtin:${t.key}` === themeKey)?.tokens;
}, [themeKey, customThemes]);
const wechatHtml = useMemo(
  () => (platform === "wechat" && body ? markdownToWechat(body, activeTokens) : ""),
  [platform, body, activeTokens],
);
```

- [ ] **Step 4: 跑测试与构建**

Run: `cd web && npm test -- --run && npm run build`
Expected: 全绿（含既有 wechat/preview 测试不回归）。

- [ ] **Step 5: Commit**

```bash
git add web/src/wechatThemes.ts web/src/wechat.ts web/src/components/PlatformPreview.tsx web/src/__tests__/wechatThemes.test.ts web/src/__tests__/wechat.test.ts
git commit -m "feat(batch2): wechat theme library and live preview"
```

---

### Task 9: 公众号素材上传与正文图片替换服务

**Files:**
- Create: `backend/app/services/wechat_media.py`
- Test: `backend/tests/test_wechat_media.py`

**Interfaces:**
- Produces:
  - `MATERIAL_URL = "https://api.weixin.qq.com/cgi-bin/material/add_material"`
  - `async def upload_image(client, token: str, *, filename: str, data: bytes, mime: str = "image/png") -> dict`（返回 `{"media_id", "url"}`；errcode → `PublishError`，message 只含 errcode/errmsg）
  - `async def replace_body_images(client, token, storage, project_id: str, html: str) -> tuple[str, list[str]]`（返回新 HTML 与未替换项列表；按内容 sha256 去重；本地相对路径用 `storage.read_bytes`，`http(s)` 用同一 client 下载，`data:`/`#`/其他 scheme 跳过）

- [ ] **Step 1: 写失败测试**

```python
import hashlib

import httpx
import respx
from httpx import Response

from app.services.wechat_media import MATERIAL_URL, replace_body_images, upload_image

PNG = b"\x89PNGfake"
IMG_URL = "https://mmbiz.qpic.cn/mmbiz/abc.png"


@respx.mock
async def test_upload_image_posts_multipart():
    route = respx.post(MATERIAL_URL).mock(
        return_value=Response(200, json={"media_id": "M1", "url": IMG_URL})
    )
    async with httpx.AsyncClient() as client:
        result = await upload_image(client, "T0", filename="cover.png", data=PNG)
    assert result == {"media_id": "M1", "url": IMG_URL}
    request = route.calls.last.request
    assert "access_token=T0" in str(request.url)
    assert request.headers["content-type"].startswith("multipart/form-data")


@respx.mock
async def test_upload_image_error_raises_publish_error():
    import pytest

    from app.publish.base import PublishError

    respx.post(MATERIAL_URL).mock(
        return_value=Response(200, json={"errcode": 40007, "errmsg": "invalid media"})
    )
    async with httpx.AsyncClient() as client:
        with pytest.raises(PublishError) as exc_info:
            await upload_image(client, "T0", filename="cover.png", data=PNG)
    assert "40007" in str(exc_info.value)
    assert "T0" not in str(exc_info.value)


class FakeStorage:
    def __init__(self, files: dict[str, bytes]):
        self.files = files

    def read_bytes(self, project_id: str, relpath: str) -> bytes:
        if relpath not in self.files:
            raise KeyError(relpath)
        return self.files[relpath]


@respx.mock
async def test_replace_body_images_dedup_and_local():
    html = (
        '<p><img src="images/a.png" alt="a"></p>'
        '<p><img src="https://cdn.example.com/a.png" alt="b"></p>'
        '<p><img src="images/b.png" alt="c"></p>'
    )
    # 本地 a.png 与 CDN a.png 内容相同 → 只上传一次，两处都替换
    respx.post(MATERIAL_URL).mock(
        return_value=Response(200, json={"media_id": "M1", "url": IMG_URL})
    )
    # b.png 上传失败（HTTP 500）→ 保留原图并列入未替换
    respx.post(MATERIAL_URL).mock(
        return_value=Response(500)
    )
    ...
```

（上面「两段 respx」不能对同一 URL 注册两次——正式测试写法：用 `respx.route(MATERIAL_URL)` 侧 effect 按调用次数返回，第 1 次成功、第 2 次 500；或对 b.png 的情况单独一个用例。落地时写两个独立用例：`test_replace_body_images_dedup_and_local`（全部成功：a 本地 + a CDN 同内容只上传 1 次，b 上传 1 次，两 URL 替换为返回 URL，`route.call_count == 2`）与 `test_replace_body_images_failure_keeps_original`（上传 500：返回原 html，failed 列表含两项）。）`data:`/`#` 跳过的断言也并入第一个用例（`<img src="data:image/png;base64,xxx">` 不触发任何上传路由）。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && uv run pytest tests/test_wechat_media.py -q`
Expected: FAIL `ModuleNotFoundError`。

- [ ] **Step 3: 实现 `app/services/wechat_media.py`**

```python
"""公众号永久素材上传与正文图片回链替换。"""

import hashlib
import re

import httpx

MATERIAL_URL = "https://api.weixin.qq.com/cgi-bin/material/add_material"
TIMEOUT = 30.0
_IMG_SRC_RE = re.compile(r'<img\s+src="([^"]+)"')

from app.publish.base import PublishError  # 放到文件顶部 import 区


def _check(data: dict) -> dict:
    errcode = data.get("errcode")
    if errcode:
        raise PublishError(f"公众号素材上传失败：{errcode} {str(data.get('errmsg', ''))[:100]}")
    media_id = data.get("media_id")
    url = data.get("url")
    if not isinstance(media_id, str) or not media_id or not isinstance(url, str) or not url:
        raise PublishError("公众号素材上传失败：缺少 media_id 或 url")
    return {"media_id": media_id, "url": url}


async def upload_image(
    client: httpx.AsyncClient,
    token: str,
    *,
    filename: str,
    data: bytes,
    mime: str = "image/png",
) -> dict:
    files = {"media": (filename, data, mime)}
    try:
        response = await client.post(
            MATERIAL_URL,
            params={"access_token": token, "type": "image"},
            files=files,
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        payload = response.json()
    except httpx.HTTPError as exc:
        raise PublishError(f"公众号素材上传失败（{type(exc).__name__}）") from None
    except ValueError:
        raise PublishError("公众号素材上传响应格式异常") from None
    if not isinstance(payload, dict):
        raise PublishError("公众号素材上传响应格式异常")
    return _check(payload)


async def replace_body_images(
    client: httpx.AsyncClient,
    token: str,
    storage,
    project_id: str,
    html: str,
) -> tuple[str, list[str]]:
    """把正文 img src 换成公众号图床 URL；失败保留原图并列入未替换。"""
    sources = _IMG_SRC_RE.findall(html)
    failed: list[str] = []
    cache: dict[str, str] = {}  # sha256 -> wechat url
    mapping: dict[str, str] = {}  # 原 src -> 新 url
    for src in dict.fromkeys(sources):  # 去重保序
        if src.startswith(("data:", "#")):
            continue
        try:
            if src.startswith(("http://", "https://")):
                response = await client.get(src, timeout=TIMEOUT)
                response.raise_for_status()
                data = response.content
            else:
                data = storage.read_bytes(project_id, src)
        except Exception:  # noqa: BLE001 - 单图失败不阻断整体
            failed.append(src)
            continue
        digest = hashlib.sha256(data).hexdigest()
        if digest in cache:
            mapping[src] = cache[digest]
            continue
        try:
            result = await upload_image(
                client, token, filename=f"{digest[:16]}.png", data=data
            )
        except PublishError:
            failed.append(src)
            continue
        cache[digest] = result["url"]
        mapping[src] = result["url"]
    replaced = html
    for src, url in mapping.items():
        replaced = replaced.replace(f'src="{src}"', f'src="{url}"')
    return replaced, failed
```

- [ ] **Step 4: 跑测试**

Run: `cd backend && uv run pytest tests/test_wechat_media.py -q && uv run ruff check .`
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/wechat_media.py backend/tests/test_wechat_media.py
git commit -m "feat(batch2): wechat material upload and body image replacement"
```

---

### Task 10: 一键公众号草稿（后端渲染 + 素材上传 + draft/add + external_id 回写）

**Files:**
- Create: `backend/app/services/wechat_render.py`
- Modify: `backend/app/publish/wechat.py`（adapter 增 `create_draft`，`publish()` 复用）
- Modify: `backend/app/api/publish.py`（`POST /jobs/{job_id}/wechat-draft`）
- Test: `backend/tests/test_wechat_draft.py`

**Interfaces:**
- Consumes: Task 7 `validate_theme_tokens`（已存主题已校验，直接用 tokens）、Task 9 `upload_image/replace_body_images`、Task 2 `stable_access_token`。
- Produces:
  - `render_wechat_html(markdown_text: str, tokens: dict) -> str`（Python 侧与前端 token 同规则的内联样式渲染；tokens 为空 dict 时输出与现行适配器 `markdown.markdown` + 默认内联样式一致口径）
  - `WeChatMPAdapter.create_draft(*, creds, title, html_body, thumb_media_id) -> str`（返回 media_id）
  - `POST /api/publish/jobs/{job_id}/wechat-draft`（editor，body `{"theme_id": uuid | None}`）→ `JobOut`；成功写 `job.external_id`、审计 `publish.wechat.draft`；`PublishConfigError` → 409 `account_misconfigured`；`PublishError` → 502 `publish_failed`。

- [ ] **Step 1: 写失败测试**

`backend/tests/test_wechat_draft.py`：

```python
import uuid
from datetime import UTC, datetime

import respx
from httpx import Response

from app.models.base import DEFAULT_TENANT_ID
from app.models.project import Content, ContentVersion, Project
from app.models.publish import PlatformAccount, PublishJob
from app.services.wechat_render import render_wechat_html

TOKEN_URL = "https://api.weixin.qq.com/cgi-bin/stable_token"
DRAFT_URL = "https://api.weixin.qq.com/cgi-bin/draft/add"
MATERIAL_URL = "https://api.weixin.qq.com/cgi-bin/material/add_material"

MARKDOWN = "# 标题\n\n正文段落"
COVER_PATH = "images/cover.png"


async def _seed_job(db_session, *, account_id=None):
    project = Project(tenant_id=DEFAULT_TENANT_ID, title="P")
    db_session.add(project)
    await db_session.flush()
    content = Content(
        tenant_id=DEFAULT_TENANT_ID, project_id=project.id, platform="wechat", title="标题"
    )
    db_session.add(content)
    await db_session.flush()
    version = ContentVersion(
        tenant_id=DEFAULT_TENANT_ID,
        content_id=content.id,
        version=1,
        title="标题",
        body=MARKDOWN,
        meta={"cover": COVER_PATH},
    )
    db_session.add(version)
    job = PublishJob(
        tenant_id=DEFAULT_TENANT_ID,
        content_id=content.id,
        content_version=1,
        platform="wechat",
        account_id=account_id,
        status="draft",
        idempotency_key=f"{content.id}:1:wechat:",
    )
    db_session.add(job)
    await db_session.commit()
    return job


def test_render_wechat_html_default_tokens():
    html = render_wechat_html(MARKDOWN, {})
    assert "<h1" in html
    assert 'font-size:15px' in html
    assert 'color:#111827' in html  # heading
    assert html.startswith("<section")
    assert 'style="margin:32px 0 16px;font-size:24px;font-weight:700;line-height:1.4;color:#111827;"' in html


def test_render_wechat_html_custom_tokens():
    html = render_wechat_html(
        MARKDOWN,
        {"fontSize": "17px", "lineHeight": "2", "color": "#0f172a", "headingColor": "#0f766e"},
    )
    assert "font-size:17px" in html
    assert "color:#0f766e" in html


@respx.mock
async def test_wechat_draft_endpoint(client, db_session, tmp_path, monkeypatch):
    from app.storage import LocalStorage

    from app.api.publish import router  # noqa: F401 - 确认可导入
    from app.main import app
    from app.storage import get_storage

    storage = LocalStorage(tmp_path)
    storage.save_bytes(DEFAULT_TENANT_ID, COVER_PATH, b"\x89PNGfake")
    app.dependency_overrides[get_storage] = lambda: storage
    try:
        from app.security import encrypt_secret
        import json

        account = PlatformAccount(
            tenant_id=DEFAULT_TENANT_ID,
            platform="wechat",
            name="草稿号",
            credential_enc=encrypt_secret(json.dumps({"app_id": "a", "app_secret": "s"})),
            status="active",
            meta={},
        )
        db_session.add(account)
        await db_session.commit()
        job = await _seed_job(db_session, account_id=account.id)

        respx.post(TOKEN_URL).mock(return_value=Response(200, json={"access_token": "T0"}))
        respx.post(MATERIAL_URL).mock(
            return_value=Response(200, json={"media_id": "THUMB", "url": "https://x/1.png"})
        )
        respx.post(DRAFT_URL).mock(
            return_value=Response(200, json={"media_id": "DRAFT1"})
        )
        resp = await client.post(f"/api/publish/jobs/{job.id}/wechat-draft", json={})
        assert resp.status_code == 200
        assert resp.json()["external_id"] == "DRAFT1"
        draft_request = respx.get_call(  # 取 draft/add 请求体断言
            lambda call: call.request.url == DRAFT_URL
        )
        ...
    finally:
        app.dependency_overrides.pop(get_storage, None)
```

（`respx.get_call` 按函数过滤不直观——落地改为遍历 `respx.calls` 找到 DRAFT_URL 的请求，断言其 json body：`content` 含 `font-size:15px`、`thumb_media_id == "THUMB"`、title=="标题"。另补用例：非 wechat 平台 409；无 account_id 409 `account_missing`；PublishError（draft errcode）→ 502。）

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && uv run pytest tests/test_wechat_draft.py -q`
Expected: FAIL（模块/路由不存在）。

- [ ] **Step 3: 实现**

`app/services/wechat_render.py`：

```python
"""按主题 token 把 Markdown 渲染成公众号内联样式 HTML。

token 键与前端/白名单一致；缺省值与前端 resolveTokens 的默认一致，
保证后端重新生成与前端所见一致。
"""

import re

import markdown as markdown_lib

DEFAULT_TOKENS = {
    "fontSize": "15px",
    "lineHeight": "1.85",
    "color": "#374151",
    "headingColor": "#111827",
    "blockquoteBg": "#f8fafc",
    "codeBg": "#f3f4f6",
    "imageRadius": "8px",
    "sectionPadding": "",
}


def render_wechat_html(markdown_text: str, tokens: dict) -> str:
    merged = dict(DEFAULT_TOKENS)
    merged.update(tokens or {})
    body = markdown_lib.markdown(
        markdown_text or "", extensions=["extra", "sane_lists"]
    )
    styles = {
        "h1": f"margin:32px 0 16px;font-size:24px;font-weight:700;line-height:1.4;color:{merged['headingColor']};",
        "h2": f"margin:28px 0 14px;font-size:21px;font-weight:700;line-height:1.4;color:{merged['headingColor']};",
        "h3": f"margin:24px 0 12px;font-size:18px;font-weight:600;line-height:1.5;color:{merged['headingColor']};",
        "p": f"margin:0 0 16px;font-size:{merged['fontSize']};line-height:{merged['lineHeight']};color:{merged['color']};",
        "ul": "margin:0 0 16px;padding-left:22px;",
        "ol": "margin:0 0 16px;padding-left:22px;",
        "li": f"margin:0 0 8px;font-size:{merged['fontSize']};line-height:{merged['lineHeight']};color:{merged['color']};",
        "blockquote": f"margin:0 0 16px;padding:12px 16px;border-left:3px solid #93c5fd;background:{merged['blockquoteBg']};color:#475569;",
        "pre": f"margin:0 0 16px;padding:14px 16px;background:{merged['codeBg']};border-radius:8px;overflow-x:auto;font-size:13px;line-height:1.6;",
        "code": f"font-family:Menlo,Consolas,monospace;font-size:13px;background:{merged['codeBg']};padding:2px 5px;border-radius:4px;color:#be185d;",
        "a": "color:#2563eb;text-decoration:none;border-bottom:1px solid #bfdbfe;",
        "img": f"display:block;max-width:100%;height:auto;margin:16px auto;border-radius:{merged['imageRadius']};",
        "hr": "border:none;border-top:1px solid #e5e7eb;margin:24px 0;",
    }
    pattern = re.compile(r"<(h[123]|p|ul|ol|li|blockquote|pre|code|a|img|hr)(\s[^>]*)?>")

    def _inject(match: re.Match) -> str:
        tag, attrs = match.group(1), match.group(2) or ""
        return f"<{tag}{attrs} style=\"{styles[tag]}\">"

    styled = pattern.sub(_inject, body)
    padding = (
        f"padding:{merged['sectionPadding']};" if merged["sectionPadding"] else ""
    )
    root = (
        f'<section style="font-size:{merged["fontSize"]};'
        f'line-height:{merged["lineHeight"]};color:{merged["color"]};'
        f'{padding}word-break:break-word;">'
    )
    return f"{root}{styled}</section>"
```

`app/publish/wechat.py`：adapter 增公开方法并把 `publish()` 的 token/draft 逻辑抽出复用：

```python
    async def create_draft(
        self,
        *,
        creds: dict[str, str],
        title: str,
        html_body: str,
        thumb_media_id: str,
        account: PlatformAccount | None = None,
    ) -> str:
        """上传指定 HTML 正文并创建公众号草稿，返回 media_id。"""
        meta = account.meta if account is not None and isinstance(account.meta, dict) else {}
        article = {
            "title": title.strip()[:MAX_TITLE] or "未命名",
            "author": meta.get("author", "") if isinstance(meta.get("author"), str) else "",
            "digest": self._digest(html_body),
            "content": html_body,
            "thumb_media_id": thumb_media_id,
            "need_open_comment": self._meta_int(meta, "need_open_comment"),
            "only_fans_can_comment": self._meta_int(meta, "only_fans_can_comment"),
        }
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            token = await self._token(client, creds)
            data = await self._post(
                client, DRAFT_URL, params={"access_token": token}, payload={"articles": [article]}
            )
        errcode = data.get("errcode")
        if errcode:
            raise PublishError(f"公众号草稿创建失败：{errcode} {data.get('errmsg', '')}")
        media_id = data.get("media_id")
        if not isinstance(media_id, str) or not media_id:
            raise PublishError("公众号草稿创建失败：缺少 media_id")
        return media_id
```

（`publish()` 改为组装 html 后调用 `create_draft`；账号 meta 的 `thumb_media_id` 逻辑保留在 `publish()` 原路径。）

`app/api/publish.py` 追加端点：

```python
class WechatDraftIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    theme_id: uuid.UUID | None = None


@router.post("/jobs/{job_id}/wechat-draft", response_model=JobOut)
async def create_wechat_draft(
    job_id: str,
    payload: WechatDraftIn,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
    storage: StorageBackend = Depends(get_storage),  # noqa: B008
) -> JobOut:
    import httpx

    from app.models.wechat import WechatTheme
    from app.publish.wechat import WeChatMPAdapter
    from app.services.wechat_media import upload_image, replace_body_images
    from app.services.wechat_metrics import stable_access_token
    from app.services.wechat_render import render_wechat_html

    job = await _owned_job(session, job_id, user)
    if job.platform != "wechat":
        raise AppError("platform_mismatch", "仅公众号任务支持一键草稿", 409)
    version = (
        await session.execute(
            select(ContentVersion).where(
                ContentVersion.content_id == job.content_id,
                ContentVersion.version == job.content_version,
                ContentVersion.tenant_id == user.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if version is None or not version.body.strip():
        raise AppError("empty_content", "发布版本不存在或正文为空", 409)
    content = (
        await session.execute(
            select(Content).where(
                Content.id == job.content_id, Content.tenant_id == user.tenant_id
            )
        )
    ).scalar_one_or_none()
    if content is None:
        raise AppError("not_found", "内容不存在", 404)

    tokens: dict = {}
    if payload.theme_id is not None:
        theme = (
            await session.execute(
                select(WechatTheme).where(
                    WechatTheme.id == payload.theme_id,
                    WechatTheme.tenant_id == user.tenant_id,
                )
            )
        ).scalar_one_or_none()
        if theme is None:
            raise AppError("not_found", "主题不存在", 404)
        tokens = theme.tokens if isinstance(theme.tokens, dict) else {}

    if job.account_id is None:
        raise AppError("account_missing", "请先选择并授权发布账号", 409)
    account = (
        await session.execute(
            select(PlatformAccount).where(
                PlatformAccount.id == job.account_id,
                PlatformAccount.tenant_id == user.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if account is None or account.status != "active":
        raise AppError("account_inactive", "账号已停用", 409)

    html = render_wechat_html(version.body, tokens)
    cover_path = version.meta.get("cover") if isinstance(version.meta, dict) else None

    adapter = WeChatMPAdapter()
    try:
        creds = load_credential(account, ("app_id", "app_secret"), label="公众号")
        async with httpx.AsyncClient() as client:
            token = await stable_access_token(client, creds)
            html, _failed = await replace_body_images(
                client, token, storage, str(content.project_id), html
            )
            if isinstance(cover_path, str) and cover_path:
                data = storage.read_bytes(str(content.project_id), cover_path)
                uploaded = await upload_image(
                    client, token, filename="cover.png", data=data
                )
                thumb_media_id = uploaded["media_id"]
            else:
                meta = account.meta if isinstance(account.meta, dict) else {}
                thumb = meta.get("thumb_media_id")
                if not isinstance(thumb, str) or not thumb.strip():
                    raise PublishConfigError(
                        "公众号草稿需要封面图，请上传封面或配置 thumb_media_id"
                    )
                thumb_media_id = thumb.strip()
        media_id = await adapter.create_draft(
            creds=creds,
            title=version.title,
            html_body=html,
            thumb_media_id=thumb_media_id,
            account=account,
        )
    except PublishConfigError as exc:
        raise AppError("account_misconfigured", str(exc), 409) from exc
    except PublishError as exc:
        raise AppError("publish_failed", str(exc), 502) from exc

    job.external_id = media_id
    await session.commit()
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="publish.wechat.draft",
        actor=user,
        resource_type="publish_job",
        resource_id=str(job.id),
        detail={"theme": str(payload.theme_id) if payload.theme_id else "builtin"},
        request=request,
    )
    await session.refresh(job)
    return _out(job, content.kind)
```

（顶部按需补 import：`load_credential` from `app.publish.credentials`、`PublishError`。`PublishConfigError` 已在 import。）

- [ ] **Step 4: 跑测试**

Run: `cd backend && uv run pytest tests/test_wechat_draft.py tests/test_publish.py -q 2>/dev/null || uv run pytest tests/test_wechat_draft.py -q; uv run ruff check .`
（先跑本文件；再跑全量 `uv run pytest -q` 确认 publish 相关无回归。）
Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/wechat_render.py backend/app/publish/wechat.py backend/app/api/publish.py backend/tests/test_wechat_draft.py
git commit -m "feat(batch2): one-click wechat draft with theme render and media upload"
```

---

### Task 11: 前端接入（草稿按钮、未匹配列表与指派、通知 kind）

**Files:**
- Create: `web/src/analyticsUnmatched.ts`
- Modify: `web/src/pages/Publish.tsx`（公众号草稿按钮 + 主题选择）
- Modify: `web/src/pages/Analytics.tsx`（未匹配文章区 + 指派表单）
- Modify: `web/src/notifications.ts`（kind 扩展）
- Test: `web/src/__tests__/analyticsUnmatched.test.ts`、`web/src/__tests__/notifications.test.ts`（追加）

**Interfaces:**
- Consumes: 后端 `/analytics/unmatched`、`/analytics/unmatched/{id}/assign`、`/publish/jobs/{id}/wechat-draft`、`/wechat-themes`。
- Produces（纯函数，vitest node 环境锁定）:
  - `unmatchedMetricsSummary(metrics): {views, likes, shares, saves}`（对 `metrics.daily` 各日求和；缺字段按 0）
  - `assignDisabled(contentId: string): boolean`（空串 disabled）
  - `NotificationKind` 增 `"metrics_unmatched"`

- [ ] **Step 1: 写失败测试**

`web/src/__tests__/analyticsUnmatched.test.ts`：

```ts
import { describe, expect, it } from "vitest";

import { assignDisabled, unmatchedMetricsSummary } from "../analyticsUnmatched";

describe("unmatchedMetricsSummary", () => {
  it("sums daily metrics", () => {
    expect(
      unmatchedMetricsSummary({
        daily: {
          "2026-11-25": { views: 10, likes: 1, shares: 2, saves: 0 },
          "2026-11-26": { views: 5, likes: 0, shares: 1, saves: 1 },
        },
        totals: {},
      }),
    ).toEqual({ views: 15, likes: 1, shares: 3, saves: 1 });
  });

  it("tolerates missing fields and empty metrics", () => {
    expect(unmatchedMetricsSummary({})).toEqual({
      views: 0, likes: 0, shares: 0, saves: 0,
    });
    expect(
      unmatchedMetricsSummary({ daily: { "2026-11-25": { views: 3 } } }),
    ).toEqual({ views: 3, likes: 0, shares: 0, saves: 0 });
  });
});

describe("assignDisabled", () => {
  it("disables empty selection", () => {
    expect(assignDisabled("")).toBe(true);
    expect(assignDisabled("  ")).toBe(true);
    expect(assignDisabled("abc")).toBe(false);
  });
});
```

`web/src/__tests__/notifications.test.ts` 追加：

```ts
it("counts metrics_unmatched kind", () => {
  const feed: NotificationFeed = {
    items: [
      {
        id: "metrics_unmatched:1", kind: "metrics_unmatched", source: "metrics",
        severity: "info", title: "公众号数据未匹配文章", detail: "标题",
        href: "/analytics", created_at: null,
      },
    ],
    counts: { approval: 0, review: 0, failure: 0, topic: 0, metrics_unmatched: 1 },
  };
  expect(feed.counts.metrics_unmatched).toBe(1);
  expect(kindLabel("metrics_unmatched")).toBe("数据回收");
});
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd web && npm test -- --run src/__tests__/analyticsUnmatched.test.ts`
Expected: FAIL `Cannot find module`。

- [ ] **Step 3: 实现**

`web/src/analyticsUnmatched.ts`：

```ts
export interface UnmatchedMetrics {
  daily?: Record<string, Partial<{ views: number; likes: number; shares: number; saves: number }>>;
  totals?: Record<string, number>;
}

export function unmatchedMetricsSummary(metrics: UnmatchedMetrics | null | undefined): {
  views: number; likes: number; shares: number; saves: number;
} {
  const totals = { views: 0, likes: 0, shares: 0, saves: 0 };
  for (const day of Object.values(metrics?.daily ?? {})) {
    totals.views += day.views ?? 0;
    totals.likes += day.likes ?? 0;
    totals.shares += day.shares ?? 0;
    totals.saves += day.saves ?? 0;
  }
  return totals;
}

export function assignDisabled(contentId: string): boolean {
  return !contentId.trim();
}
```

`web/src/notifications.ts`：`NotificationKind` 加 `"metrics_unmatched"`；`EMPTY_FEED.counts` 加 `metrics_unmatched: 0`；`KIND_LABELS` 加 `metrics_unmatched: "数据回收"`；`SOURCE_LABELS` 加 `metrics: "数据回收"`。

`web/src/pages/Publish.tsx`：公众号任务的卡片操作区加「生成公众号草稿」按钮 + 主题下拉（复用 Task 8 的 `BUILTIN_THEMES` 与 `/wechat-themes` 拉取的租户主题）：

```tsx
async function createWechatDraft(jobId: string, themeId: string | null) {
  await api(`/publish/jobs/${jobId}/wechat-draft`, {
    method: "POST",
    body: JSON.stringify({ theme_id: themeId }),
  });
}
```

成功后 invalidate 任务列表 query（沿用页面现有 queryClient 用法）并提示 `external_id`；失败展示 `InlineError`（沿用现有错误展示模式）。按钮仅 `platform === "wechat"` 的任务渲染。

`web/src/pages/Analytics.tsx`：页面底部新增「公众号数据未匹配」区块：

- `useQuery(["analytics", "unmatched"], () => api<UnmatchedItem[]>("/analytics/unmatched"))`
- 表格列：标题 / 发布日期 / 阅读·点赞·分享·收藏（`unmatchedMetricsSummary`）/ 指派
- 指派交互：行内展开一个 `<select>`（项目，来自页面已有 projects 查询）→ 选中后加载该项目内容列表（`api(`/projects/${projectId}/contents`)`，若该接口返回结构不同以现有 `types.ts` 为准）→ 再一个 `<select>`（内容）→「指派」按钮（`assignDisabled` 控制）POST `/analytics/unmatched/{id}/assign` body `{"content_id"}`，成功后 invalidate `["analytics", "unmatched"]` 与 overview/insights 相关 query，并给出成功提示。
- 空态文案：「没有未匹配的公众号文章」。

（页面改动的具体 JSX 位置由实现者按页面现有结构落位；验收以浏览器可见为准。）

- [ ] **Step 4: 跑测试与构建**

Run: `cd web && npm test -- --run && npm run build`
Expected: 全绿。

- [ ] **Step 5: Commit**

```bash
git add web/src/analyticsUnmatched.ts web/src/pages/Publish.tsx web/src/pages/Analytics.tsx web/src/notifications.ts web/src/__tests__/analyticsUnmatched.test.ts web/src/__tests__/notifications.test.ts
git commit -m "feat(batch2): wechat draft entry, unmatched list and assign UI"
```

---

### Task 12: 文档、全量验证与浏览器验收

**Files:**
- Modify: `docs/ops.md`、`docs/原生AI新媒体运营系统-开发文档.md`

**Interfaces:** 无代码接口；产出为文档段落与验证记录。

- [ ] **Step 1: 更新 ops.md**

追加「公众号数据回收」小节：`metrics-refresh` cron（UTC 22:10 = 北京时间次日 06:10，拉取近 7 天）、`analytics_unmatched_articles` 人工指派流程、`POST /accounts/{id}/metrics-test` 重测、48001/61023 停用语义、`/wechat-themes` 主题 token 白名单、`/publish/jobs/{id}/wechat-draft` 一键草稿流程（正文图片上传替换、封面素材上传、external_id 回写）。

- [ ] **Step 2: 更新开发文档**

在数据回收/公众号相关章节登记：新表 `wechat_themes`、`analytics_unmatched_articles`、新接口清单（对照 spec §7 批次 2 行）、字段映射 `WECHAT_METRIC_MAP`、合并 upsert 语义（保留 comments/followers_delta）。

- [ ] **Step 3: 全量验证**

Run（按序）:

```bash
cd backend && uv run pytest -q && uv run ruff check . && uv run alembic heads
cd web && npm test -- --run && npm run build
```

Expected: 后端全绿 + 单头 `f6a7b8c9d3e4`；前端全绿。

- [ ] **Step 4: 浏览器验收（dev 环境，启动方式沿用批次 1：uvicorn 127.0.0.1:8000 + vite 5173）**

1. 通知铃铛出现新 kind 徽标（造一条未匹配数据即可看到「公众号数据未匹配文章」项）。
2. Analytics 页「未匹配文章」列表可见，指派到某内容后快照出现、overview 数字更新、列表项消失。
3. 账号页对公众号账号点「重测数据接口」（无凭据时返回 502/409 属预期，UI 不崩）。
4. 发布页公众号任务：主题下拉（6 内置 + 自定义）切换后预览即时变化；「生成公众号草稿」在无凭据时给出可读错误。
5. `POST /api/wechat-themes` 建一个自定义主题，PlatformPreview 下拉出现并在排版预览生效。
6. 真实回收验收（`refresh_account_metrics` 直接调 dev DB 里的真实公众号账号）：需要已配置的公众号凭据——**验收时向用户确认是否使用生产凭据或提供一对 AppID/Secret**；拿到后在 dev 库建号跑一次，核对近 7 天快照与洞察。此步若凭据不可得，记入 ledger 为「待真实凭据」，不阻塞其余验收。

- [ ] **Step 5: Commit**

```bash
git add docs/ops.md "docs/原生AI新媒体运营系统-开发文档.md"
git commit -m "docs(batch2): wechat metrics and theme operations"
```

---

## Self-Review 结论（写计划时已核对）

- Spec 覆盖：§B2 全部条目 → Task 2/3/4/5/6/11；§C 主题库/自定义主题/图床上传/草稿回写 → Task 7/8/9/10/11；§6 迁移 → Task 1；§7 批次 2 接口行 → Task 4/5/7/10；§8 安全与审计约束散布在各任务 Global Constraints；§10 批次 2 验收标准 → Task 12 Step 4。
- 类型一致性：`WechatTheme.tokens`/前端 `WechatThemeTokens` 键集一致；`upsert_wechat_metrics` 的 row 形状在 Task 2/3/4 三处使用一致；`unmatched.metrics["daily"]` 结构在 Task 3 写入与 Task 4/11 读取一致。
- 已知 ruling（执行时记入 ledger）：getarticletotal 只并入未匹配 totals 不写快照；停用通知为持续项而非一次性；`fetch_article_total` 作为服务能力保留并单测锁定。
