# 热榜稳定性（批次 3 / 模块 D）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 三源热榜在 403/401 下可见地降级而不是静默变空：多端点候选 + 可选 Cookie + 聚合源 + 来源健康度可见 + 阈值通知。

**Architecture:** 抓取层重构为「每来源多端点候选 + 统一重试回退」，抓取结果带回每来源成败；新增非租户表 `trend_source_health` 由 `sync_trends` 顺手落库；`GET /trends/sources` 暴露健康度，选题页顶部渲染徽标；通知中心派生 `trend_source` kind（失败阈值 3 次 + 恢复窗口 24h）；可选聚合源 `TRENDS_AGGREGATOR_URL` 归一化进 `TrendItem`。

**Tech Stack:** Python 3.12 + SQLAlchemy async + Alembic + httpx + respx（测试）；React + TS + vitest。

**Spec:** `docs/superpowers/specs/2026-11-29-gap-closure-design.md` §「D. 热榜稳定性（批次 3）」与 §10 验收标准。

## Global Constraints

- 外部 HTTP 一律 `respx` 打桩，真实外网不进 CI。
- Cookie 只进请求头，绝不写日志/审计/响应（错误消息只含 errcode/异常类型名）。
- 单来源失败只跳过并记日志，不阻断其他来源；每来源最多 2 次指数退避重试。
- 不做代理池（spec §2 明确排除）。
- 聚合源默认不启用：`TRENDS_AGGREGATOR_URL` 未配置时零行为变化。
- 迁移链保持单一 head（当前 `f6a7b8c9d3e4`），新表为非租户表。
- 后端命令一律 `cd backend && uv run ...`；前端命令在 `web/` 下 `npm ...`。
- 每任务收尾跑受影响测试 + `uv run ruff check .`；批次收尾跑全量。
- 提交信息沿用仓库风格（中文短句，feat/fix/test/docs 前缀）。

---

### Task 1: 抓取层多端点候选、请求头、Cookie 与重试回退

**Files:**
- Modify: `backend/app/services/trends.py`（抓取部分，行 16–156）
- Modify: `backend/app/config.py`（Settings 增 4 个可选配置）
- Test: `backend/tests/test_trends.py`

**Interfaces:**
- Produces: `TrendSourceOutcome`（dataclass：`platform: str`、`records: list[TrendRecord]`、`ok: bool`、`error_code: str`、`endpoint_index: int`）；`fetch_all_sources(client: httpx.AsyncClient | None, now) -> list[TrendSourceOutcome]`；保留 `fetch_trends(client=None) -> list[TrendRecord]`（取所有 ok 来源的记录拼接，兼容既有测试）。
- Consumes: 既有 `TrendRecord`、`PARSERS`、`upsert_trends`。

设计细节（照抄进实现）：

```python
# 每来源多端点候选：(url, parser)。候选顺序尝试；HTTP 200 且解析出非空记录才算该候选成功。
SOURCE_CANDIDATES: dict[str, list[tuple[str, ParserFunc]]] = {
    "weibo": [
        ("https://weibo.com/ajax/side/hotSearch", parse_weibo),
        (
            "https://m.weibo.cn/api/container/getIndex?containerid=106003type%3D25%26t%3D3%26filter_hot%3D1",
            parse_weibo_mobile,
        ),
    ],
    "zhihu": [
        ("https://www.zhihu.com/api/v3/feed/topstory/hot-lists/total?limit=50", parse_zhihu),
        ("https://api.zhihu.com/topstory/hot-list?limit=50", parse_zhihu),
    ],
    "toutiao": [
        ("https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc", parse_toutiao)
    ],
}

SOURCE_HEADERS = {
    "weibo": {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        "Referer": "https://weibo.com/",
        "Accept-Language": "zh-CN,zh;q=0.9",
    },
    "zhihu": {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        "Referer": "https://www.zhihu.com/hot",
        "Accept-Language": "zh-CN,zh;q=0.9",
    },
    "toutiao": {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        "Referer": "https://www.toutiao.com/",
        "Accept-Language": "zh-CN,zh;q=0.9",
    },
}
```

- `parse_weibo_mobile(payload)`：微博移动端容器接口。`payload["data"]["cards"]` 里 `card_type == 11` 的卡片 `mblog` 结构；条目 `page_info`/`title` 常为空——实际用 `desc` 或 `text`（取纯文本前 60 字）作为 title，`scheme` 作为 url。实现为：遍历 `cards`，`card["card_group"]` 内 `desc` 非空即成一条；title=`desc[:300]`，url=`str(card.get("scheme") or "")[:500]`，heat=None，rank=序号。解析不到任何条目返回空列表（触发候选回退）。
- Cookie：`Settings` 增 `trends_weibo_cookie: str = ""`、`trends_zhihu_cookie: str = ""`。构造请求头时，对应来源若配置了 cookie 则加 `{"Cookie": value}`。**异常消息与日志只含异常类型名/HTTP 状态码，绝不含 cookie/URL 之外的头内容（URL 本身无敏感）。**
- 重试：`_fetch_one_source(client, platform, retries=2)`——对候选列表顺序尝试；每个候选最多重试 2 次（指数退避 0.5s、1s，`asyncio.sleep`，测试注入 `sleep` 可避免真等待：参数 `backoff: Callable[[float], Awaitable[None]]`，默认 `asyncio.sleep`，测试传 `async def _no_sleep(_): pass`）。候选成功（200 + 非空记录）即返回；全部候选失败时 `error_code` 取最后一次异常类型名（如 `HTTPStatusError`）或 HTTP 状态码字符串。
- `_fetch_with_fallback` 即上述函数名 `_fetch_one_source` 的对外包装 `fetch_all_sources`：返回 `[TrendSourceOutcome(...)]`，每来源一个（含失败来源，`records=[]`）。
- `fetch_trends(client=None)` 改为调用 `fetch_all_sources` 并拼接 ok 来源 records（旧行为兼容：失败来源不再静默，但返回值仍只是记录列表）。

**Step 1（RED）** 新增测试（写入 `test_trends.py`）：

```python
import asyncio

async def test_fetch_all_sources_falls_back_to_second_candidate(respx_mock_style_via_respx):
    # 主端点 403，备用端点成功：来源整体 ok，endpoint_index==1
    respx.get("https://weibo.com/ajax/side/hotSearch").mock(
        return_value=httpx.Response(403)
    )
    respx.get(url__startswith="https://m.weibo.cn/").mock(
        return_value=httpx.Response(200, json=WEIBO_MOBILE_PAYLOAD)
    )
    outcomes = await fetch_all_sources(None, now=NOW)
    weibo = next(o for o in outcomes if o.platform == "weibo")
    assert weibo.ok and weibo.endpoint_index == 1 and weibo.records

async def test_fetch_all_sources_reports_failure_without_raising():
    # 全部端点 403：outcome.ok=False，error_code 含 "403"，其他来源不受影响
    respx.get(url__regex=r"weibo|zhihu|toutiao|m\.weibo").mock(
        return_value=httpx.Response(403)
    )
    outcomes = await fetch_all_sources(None, now=NOW)
    assert all((not o.ok) for o in outcomes)
    assert "403" in outcomes[0].error_code

async def test_weibo_cookie_sent_when_configured(monkeypatch):
    # 设置 trends_weibo_cookie 后请求头带 Cookie；响应正常
    ...
```

（具体测试代码由实现者按现有 `test_trends.py` 的 respx 风格补全；`WEIBO_MOBILE_PAYLOAD` 是 `parse_weibo_mobile` 的最小样例：`{"data": {"cards": [{"card_group": [{"desc": "热搜词", "scheme": "https://..."}]}]}}`。）

**Step 2** 跑 `cd backend && uv run pytest tests/test_trends.py -q` 确认失败（函数不存在）。
**Step 3** 实现最小代码（含 `app/config.py` 两个 cookie 字段）。
**Step 4** 跑测试确认 GREEN；`uv run ruff check .`。
**Step 5** 提交 `feat(trends): 多端点候选、请求头与 Cookie 回退抓取`。

### Task 2: trend_source_health 模型、迁移与 sync 落库

**Files:**
- Create: `backend/app/models/trend_health.py`（或在 `models/topic.py` 内追加，沿用现有文件组织——topic.py 已有 TrendItem，追加即可，不新建文件）
- Modify: `backend/app/models/topic.py`、`backend/app/services/trends.py`（`sync_trends`）
- Create: `backend/alembic/versions/<新迁移>.py`
- Test: `backend/tests/test_trends.py`（或新建 `tests/test_trend_health.py`）

**Interfaces:**
- Produces: 模型 `TrendSourceHealth(Base, UUIDMixin, TimestampMixin)`：`platform: str = String(32) unique`、`last_success_at: datetime | None`、`consecutive_failures: int = 0`、`last_status: str = String(16) default "ok"`、`last_error_code: str = String(64) default ""`、`recovered_at: datetime | None`。服务函数 `update_source_health(session: AsyncSession, platform: str, *, ok: bool, error_code: str, now: datetime) -> None`（upsert by platform；成功→清零 + `last_success_at=now`，若原 `consecutive_failures > 0` 置 `recovered_at=now`；失败→`consecutive_failures += 1`、`last_status="failed"`、`last_error_code`）。
- `sync_trends(session, *, now)` 扩展：改为内部调用 `fetch_all_sources`，对每来源 `update_source_health`，返回 dict 增键 `"sources": {"weibo": ok/fail, ...}`（保持旧键 fetched/inserted/matched）。`sync_trends` 必须自己提交健康度写入（它已有 commit）。

- [ ] Step 1（RED）测试：`update_source_health` 成功清零并置 recovered_at（仅当之前有失败）；失败累加 consecutive_failures 并记 error_code；sync_trends 在 respx 全 403 下写 3 行 failed 健康度、正常路径写 ok 行。跑测试确认失败。
- [ ] Step 2 实现 `TrendSourceHealth` + `update_source_health` + `sync_trends` 接线。
- [ ] Step 3 `uv run alembic revision` 手写迁移：create_table `trend_source_health`（id uuid PK、platform varchar(32) unique not null、last_success_at timestamptz null、consecutive_failures integer not null server_default '0'、last_status varchar(16) not null server_default 'ok'、last_error_code varchar(64) not null server_default ''、recovered_at timestamptz null、created_at/updated_at），downgrade drop_table。`uv run alembic heads` 确认单一 head；本地 PG（`docker exec newmedia-db-1`… 由控制者执行）upgrade 由验收阶段统一做，测试用 sqlite 建表自动建（测试库由 metadata create_all——确认测试夹具用 `Base.metadata.create_all`，模型导入即可建表）。
- [ ] Step 4 全量 `uv run pytest tests/test_trends.py -q` + ruff；提交 `feat(trends): 来源健康度落库与 sync 接线`。

### Task 3: GET /trends/sources 健康度 API

**Files:**
- Modify: `backend/app/api/topics.py`
- Test: `backend/tests/test_topics.py`（或新文件）

**Interfaces:**
- Produces: `TrendSourceOut(BaseModel)`：`platform: str`、`status: Literal["normal","degraded","failed","unknown"]`、`consecutive_failures: int`、`last_success_at: datetime | None`、`last_error_code: str`；`TrendSourceList(BaseModel): items: list[TrendSourceOut]`。路由 `GET /trends/sources`（`viewer_access`），返回官方三源 + （配置了聚合源时）`aggregator` 的健康度；无健康行或未启用聚合源时该源 `status="unknown"`、`consecutive_failures=0`。状态推导纯函数 `source_status(consecutive_failures: int) -> str`：0→normal、1-2→degraded、≥3→failed。注意：路由顺序放在 `GET /trends/""` 之后无冲突（路径不同）；但 `GET /trends/sources` 必须先于任何 `/trends/{param}` 类路由（现无）。

- [ ] Step 1（RED）测试：写健康行（0/2/3 次失败）后 `GET /api/trends/sources` 返回对应 normal/degraded/failed + last_success_at；未抓取过的来源返回 unknown；无凭据 viewer 也可读（200）。
- [ ] Step 2 实现路由 + schema + 状态推导；ruff；提交 `feat(trends): 来源健康度 API`。

### Task 4: trend_source 通知 kind 与恢复窗口

**Files:**
- Modify: `backend/app/services/notifications.py`、`web/src/notifications.ts`
- Test: `backend/tests/test_notifications*.py`、`web/src/__tests__/notifications.test.ts`

**Interfaces:**
- Produces: `KINDS` 增 `"trend_source"`；`_trend_source_items(session) -> list[dict]`（全局表，无租户过滤，接到 `collect_notifications` 的 items 拼接处）：`consecutive_failures >= 3` → kind `trend_source`、severity `error`、title `热榜来源持续失败`、detail f`"{platform_label} · 连续失败 {n} 次"`、href `/topics`、ref=platform、at=row.updated_at；`recovered_at` 在 24h 内 → severity `info`、title `热榜来源已恢复`、ref=f`"{platform}:recovered"`、at=recovered_at。`PLATFORM_LABELS = {"weibo": "微博", "zhihu": "知乎", "toutiao": "头条", "aggregator": "聚合源"}`。
- 前端 `notifications.ts`：kind 类型与 label map 增 `trend_source: "热榜"`，counts 初始增 `trend_source: 0`。

- [ ] Step 1（RED）后端测试：健康行 failures=3 → feed 含一条 trend_source error 项；failures=2 → 无；`recovered_at` 1h 前 → 恢复项；24h 前 → 无。前端测试：kindLabel("trend_source")==="热榜"、counts 计入。跑失败确认。
- [ ] Step 2 实现两侧；后端 ruff + 前端 `npm test -- --run`；提交 `feat(notifications): 热榜来源健康通知`。

### Task 5: 可选聚合源接入

**Files:**
- Modify: `backend/app/services/trends.py`、`backend/app/config.py`（已加 aggregator 两字段）
- Test: `backend/tests/test_trends.py`

**Interfaces:**
- Produces: `parse_aggregator(payload: dict, source_name: str) -> list[TrendRecord]`：接受顶层 list 或 `{"items": [...]}`；每项取 `title`（必填非空）、`id`/`url`/`hot`/`heat` 可选；`platform=f"agg:{source_name}"`（≤32 字符，超长截断）、`external_id=f"agg:{source_name}:{id or title}"`（≤128 截断）、title[:300]、url[:500]、heat=_heat(hot/heat)。`fetch_all_sources` 在 `settings.trends_aggregator_url` 非空时追加来源 `"aggregator"`：GET 该 URL（超时同 TIMEOUT；配置 token 时带 `Authorization: Bearer`），成功解析入 records + 健康度写 `aggregator`；失败同其他来源处理。`Settings` 字段：`trends_aggregator_url: str = ""`、`trends_aggregator_token: str = ""`。
- Consumes: Task 2 的 `update_source_health`、`fetch_all_sources` 结构。
- 注意：`sync_trends` 无需感知聚合源特例——`fetch_all_sources` 的 outcome 列表自然包含。

- [ ] Step 1（RED）测试：`parse_aggregator` 归一化（顶层 list 与 items 包裹两形态、缺 title 跳过、external_id 前缀不与官方冲突）；未配置 URL 时 outcomes 不含 aggregator；配置后 respx 打桩返回 items → 记录 platform 为 `agg:rsshub`（source_name 默认 `rsshub`）且健康度行 platform=`aggregator`；403 时 aggregator outcome ok=False。跑失败确认。
- [ ] Step 2 实现；ruff；提交 `feat(trends): 可选聚合源接入`。
- [ ] Step 3 `docker-compose.yml` 的 app-env 环境块补 4 个可选变量（`TRENDS_WEIBO_COOKIE`、`TRENDS_ZHIHU_COOKIE`、`TRENDS_AGGREGATOR_URL`、`TRENDS_AGGREGATOR_TOKEN`，值留空或 `${...:-}` 风格与现有行一致），单独提交 `chore(compose): 热榜可选环境变量透传`。

### Task 6: 选题页来源健康徽标

**Files:**
- Modify: `web/src/pages/Topics.tsx`、`web/src/api.ts`（或该页现有取数文件）
- Test: `web/src/__tests__/`（新 `topicsSources.test.ts`）

**Interfaces:**
- Consumes: Task 3 的 `GET /trends/sources` 响应形状。
- Produces: 纯函数 `sourceBadge(status: string) -> {label: string; cls: string}`（normal→`正常` 绿色系、degraded→`降级` 琥珀、failed→`失败` 红、unknown→`未采集` 灰），放独立 `web/src/trendSources.ts` 便于单测；Topics 页顶部一行徽标：每源「微博/知乎/头条(/聚合源) + 状态 + 最近成功 `x 小时前/天前`（`relativeTime` 复用现有工具若有，否则简单分钟/小时/天格式化函数一并放 trendSources.ts 并测试）」。

- [ ] Step 1（RED）`web/src/__tests__/trendSources.test.ts`：`sourceBadge` 四态映射；时间格式化函数（<1h→`x 分钟前`、<24h→`x 小时前`、≥24h→`x 天前`、null→`尚未成功`）。跑 `npm test -- --run` 确认失败。
- [ ] Step 2 实现纯函数 + Topics 页接入（加载时并行 `api<TrendSourceList>("/trends/sources")`，失败静默不渲染该行）；组件渲染测试可用页面测试既有模式（若有组件测试框架则补一条「渲染四态徽标」）；`npm test -- --run` + `npm run build`。
- [ ] Step 3 提交 `feat(topics): 来源健康度徽标`。

### Task 7: 文档、迁移与全量验证

**Files:**
- Modify: `docs/ops.md`（或 README 对应节：新增 4 个环境变量说明、聚合源开启方式、健康度 API 与通知行为）、`docs/superpowers/specs/2026-11-29-gap-closure-design.md` 不改。
- Verify: 本地 PG 迁移 + 浏览器验收（控制者执行）。

- [ ] Step 1 文档补 4 环境变量 + 降级/恢复语义说明（Cookie 绝不落日志的提醒）。
- [ ] Step 2 全量：`cd backend && uv run pytest -q && uv run ruff check .`；`cd web && npm test -- --run && npm run build`。
- [ ] Step 3 提交 `docs(trends): 热榜稳定性配置与语义`。
- [ ] Step 4 浏览器验收（控制者）：本地 `alembic upgrade head`；选题页徽标四态（可临时改库制造 degraded/failed 行验证后还原）；通知中心 trend_source 项；真实验证三源抓取可用性。验收结果写 SDD 台账。

## 批次 3 验收标准（对照 spec §10）

- 三源在 403/401 下降级且来源健康度可见（徽标 + API + 通知）
- 连续失败 ≥3 触发通知、恢复清零并发恢复通知（24h 窗口近似「一次性」）
- 配置 Cookie 后微博/知乎恢复（浏览器验收阶段用真实验证）
- 聚合源开关可用（默认关闭零行为变化）

## Self-Review 结论（写计划时已检查）

- 覆盖 spec §D 四点（多端点/Cookie、健康度+徽标+通知、聚合源、不做代理池）✓
- 无占位符；类型/签名在任务间一致（`TrendSourceOutcome`、`update_source_health`、`TrendSourceOut.status` 枚举四处一致）✓
- 冲突检查：Task 1 改 `trends.py` 抓取层、Task 2 改 `sync_trends`、Task 5 复用 1/2 的结构——顺序执行无冲突；通知 kind 前后端两处同步增改（Task 4 内完成两侧）✓
