# 批次 4：发布覆盖与多平台分发（E1 publisher-bot + E2 浏览器适配器 + E3 多平台分发）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 新建 Playwright publisher-bot 服务（扫码登录、草稿填写、人工确认后提交），接入小红书/视频号/快手/B站四个浏览器平台，并支持一个内容版本一键分发到 N 个平台账号。

**Architecture:** `bot/` 独立 FastAPI 服务（Chromium headless、bearer token 鉴权、storage_state 会话持久化、截图落 outputs），后端通过 `app/services/bot_client.py` httpx 客户端调用；`app/publish/browser.py:BrowserAdapter` 实现 `PublisherAdapter` 协议把 bot 任务接入既有发布状态机（人工确认后发布）；`distribution_tasks/distribution_targets` 两张新表聚合多目标进度。

**Tech Stack:** FastAPI、Playwright（Chromium）、httpx/respx、SQLAlchemy + Alembic、arq、React + react-query。

**Spec:** `docs/superpowers/specs/2026-11-29-gap-closure-design.md` §E（行 127–163）。

## Global Constraints

- 自动发布底线：**人工确认后发布**——bot 只填写内容停在提交前，`POST /publish/{task_id}/confirm` 才真正提交。
- bot 日志/响应绝不包含 Cookie、storage_state、token；任务结束即清内存中的正文。
- bot 只绑 `127.0.0.1:8090`，不经 nginx 暴露；所有接口要求 `Authorization: Bearer $BOT_TOKEN`。
- `awaiting_confirm` 任务 30 分钟未确认自动取消；同一 `account_id` 同时只跑一个任务；任务间随机延迟 30–120s（同账号）。
- 每账号每日自动发布上限默认 5，可在系统设置修改；失败即停并保留截图；全部动作写审计。
- 注册表能力变更：`xiaohongshu(note)`、`channels(video)`、`kuaishou(video)`、`bilibili(video)` 由 manual/pending 改为 `auto_publish`，但**仅在账号 `meta.browser_enabled=true` 且 bot 会话有效时**可执行，否则执行接口返回 `platform_not_available`（保持现有错误码语义）。
- 凭据字段改为 `bot_session`（非 secret，展示会话到期时间）。
- 迁移链续在 `9254f02b291f` 之后，保持单头。
- 后端命令一律 `cd backend && uv run ...`；前端在 `web/` 下 `npm ...`。
- 新增环境变量：`BOT_URL`（默认 `http://127.0.0.1:8090`）、`BOT_TOKEN`（默认空=未启用）。compose `bot` service 挂 `--profile app`、`browser-profiles` 卷、共享 `outputs` 卷。
- 不做规避平台风控的伪装（无 stealth 伪装）；只保证正常渲染（`--disable-blink-features=AutomationControlled` 属常规配置可用）。

## 关键裁决（写计划时已定）

1. **platform_mismatch 放宽**：现有 `create_job` 要求 `content.platform == payload.platform`（api/publish.py:409-411）。分发场景（同一内容 → N 平台）在 `POST /distributions` 专用路径按目标平台校验 `content.kind ∈ spec.content_capabilities`，不再要求 `content.platform` 相等；单平台 `POST /publish/jobs` 旧路径行为不变。
2. **awaiting_confirm 的落库**：`publish_jobs` 新增两列 `bot_state str(32) default ""`、`bot_screenshot str(1000) default ""`（合入批次 4 迁移）。BrowserAdapter.execute 后 job 走既有 `publishing → published` 状态机，`external_id = bot task_id`、`bot_state="awaiting_confirm"`、`bot_screenshot` 存 outputs 相对路径；确认成功后更新 `external_id/external_url` 并清 `bot_state`。语义：published=「内容已进平台草稿箱等待确认」，前端以 `bot_state` 区分展示。
3. **浏览器平台执行路径**：`execute_job` 对浏览器平台照常走状态机（复用审批门禁：仍需 `approved`）；BrowserAdapter.publish() 调 `bot POST /publish`（mode=draft）同步等待 bot 返回 awaiting_confirm（bot 侧填表 < 60s），不做长轮询。
4. **每日上限检查位置**：`execute_job` 内浏览器平台分支（API 执行与 worker 定时执行都会经过），统计同账号 24h 内 `bot_state 已确认/published` 的发布数。

---

### Task 1: bot 服务骨架与鉴权

**Files:**
- Create: `bot/__init__.py`、`bot/main.py`、`bot/auth.py`、`bot/settings.py`、`bot/test_main.py`（或 `bot/tests/`，用 httpx AsyncClient + ASGITransport 直接测 app）
- Modify: `backend/app/config.py`（Settings 加 `bot_url: str = "http://127.0.0.1:8090"`、`bot_token: str = ""`）、`docker-compose.yml`（bot service + `browser-profiles` 卷 + BOT_URL/BOT_TOKEN 环境透传）、`backend/pyproject.toml`（新增 `[project.optional-dependencies] bot = ["playwright>=1.49", "fastapi>=0.115", "uvicorn>=0.30"]`；bot/ 目录为独立 Python 包，可与 backend 共用 uv 项目）

**Interfaces:**
- Produces: `bot.main:app`（FastAPI）；`bot.settings.BotSettings`（`bot_token: str = ""`、`profiles_dir: Path`、`outputs_dir: Path`，从 `BOT_TOKEN`/`BROWSER_PROFILES_DIR`/`OUTPUTS_DIR` 环境读取）；`require_token` 依赖（token 为空时所有非 /health 接口 503 `bot_disabled`；错 token 401）。
- 后端消费：`app/services/bot_client.py`（Task 4 建）。

- [ ] Step 1（RED）`bot/test_main.py`：health 无鉴权返回 `{"status":"ok"}`；`/sessions/x/login` 无 token 401；`settings.bot_token=""` 时 503 `bot_disabled`。先跑失败。
- [ ] Step 2 实现 `bot/main.py`（`GET /health` 公开；其余路由挂 `Depends(require_token)` 的 router 占位结构）、`bot/auth.py`、`bot/settings.py`。bot 依赖安装：`uv sync --extra bot` 于 backend（与 media/s3 extra 同模式）。测试通过。
- [ ] Step 3 `docker-compose.yml`：`bot` service（profile app、镜像同 worker 构建、command uvicorn bot.main:app --host 127.0.0.1 --port 8090、挂 `outputs:/data/outputs` 与 `browser-profiles:/data/browser-profiles`、`BOT_TOKEN=${BOT_TOKEN:-}`、`BROWSER_PROFILES_DIR=/data/browser-profiles`、`OUTPUTS_DIR=/data/outputs`、depends_on migrate）。`docker compose --profile app config` 校验通过。
- [ ] Step 4 提交 `feat(bot): publisher-bot 服务骨架与鉴权`。

### Task 2: bot 会话管理（扫码登录与会话检查）

**Files:**
- Create: `bot/browser.py`（Playwright 封装：`launch_chromium()`、`load_profile(account_id)`、`save_profile(account_id, state)`、`capture_qr_png(page)`）、`bot/pages.py`（各平台登录页/创作中心 URL 与选择器常量 `LOGIN_PAGES`、`CREATOR_PAGES`）、`bot/sessions.py`（会话状态机）、`bot/routes/sessions.py`
- Test: `bot/test_sessions.py`（注入 fake browser 封装；不启动真 Chromium）

**Interfaces:**
- `POST /sessions/{platform}/login` body `{account_id}` → `{session_id, qr_png_base64}`；`GET /sessions/{platform}/login/{session_id}` → `{state: "pending"|"scanned"|"confirmed"|"expired", account_id}`；成功后 storage_state 写 `browser-profiles/{account_id}.json`。
- `GET /sessions/{platform}/{account_id}` → `{valid: bool, checked_at}`（打开创作中心判定是否登录态）。
- 平台集合 `BROWSER_PLATFORMS = ("xiaohongshu", "channels", "kuaishou", "bilibili")`；登录页：xiaohongshu `https://creator.xiaohongshu.com/login`、channels `https://channels.weixin.qq.com/login`（视频号助手）、kuaishou `https://cp.kuaishou.com/login`、bilibili `https://member.bilibili.com/platform/login`。
- 会话内存态：`SESSIONS: dict[session_id, LoginSession]`（platform、account_id、state、created_at、Playwright page 句柄）；轮询接口驱动 Playwright 等待登录跳转（实现为 fake-browser 可注入接口 `wait_login(page) -> bool`）。

- [ ] Step 1（RED）`bot/test_sessions.py`：fake browser —— login 发起返回 session_id + qr（非空 base64 字符串）；poll pending →（fake 触发扫码）→ confirmed 后 profiles 目录出现 `{account_id}.json`；10 分钟过期路径；check_session 无 profile → valid=false。
- [ ] Step 2 实现（Playwright 真代码在 `bot/browser.py`，测试注入 fake；qr 抓取用选择器可配置，真环境验收阶段再校准）。测试通过。
- [ ] Step 3 提交 `feat(bot): 扫码登录与会话管理`。

### Task 3: bot 发布任务（草稿填写 → 确认提交）

**Files:**
- Create: `bot/routes/publish.py`、`bot/tasks.py`（任务注册表：`BotTask` dataclass `task_id/platform/account_id/mode/state("filling"|"awaiting_confirm"|"published"|"failed"|"cancelled")/content/screenshot_path/created_at/confirmed_at`；单账号串行 `asyncio.Lock` per account；30 分钟自动取消协程；30–120s 随机延迟在 confirm 前 sleep（可注入 `delay_fn` 测试置 0））
- Modify: `bot/pages.py`（各平台创作页表单选择器常量 `PUBLISH_PAGES`：标题输入、正文输入、图片/视频上传 input、提交按钮）
- Test: `bot/test_publish.py`（fake browser fill/submit 各阶段断言）

**Interfaces:**
- `POST /publish` body `{task_id?, platform, account_id, mode: "draft"|"confirm", content: {title, body_html|body_text, media: [绝对路径], cover, tags, category}}` → `{task_id, state: "awaiting_confirm", screenshot}`（mode=draft；mode=confirm 留待 v2，本期仅 draft 流）。**media 绝对路径必须位于 OUTPUTS_DIR 下，否则 400 `invalid_media_path`**（防路径穿越）。
- `POST /publish/{task_id}/confirm` → `{state: "published"|"failed", external_id, url, screenshot}`。
- `GET /publish/{task_id}` → `{state, external_id, url, screenshot, created_at}`。
- 截图写 `outputs/bot/{task_id}/screen-1.png`；日志/响应不含 Cookie；任务结束（published/failed/cancelled）即从注册表清掉正文 content。
- 30 分钟未 confirm → state=cancelled，释放上下文。

- [ ] Step 1（RED）`bot/test_publish.py`：happy path（fill → awaiting_confirm + 截图文件存在 → confirm → published + external_id/url）；media 路径越界 400；同账号串行（第二个任务排队等待）；超时取消（用注入时钟）；响应不含 content 正文。
- [ ] Step 2 实现并全绿。
- [ ] Step 3 提交 `feat(bot): 发布草稿与人工确认流程`。

### Task 4: 后端 bot 客户端与 BrowserAdapter

**Files:**
- Create: `backend/app/services/bot_client.py`（httpx AsyncClient 封装：`bot_publish(...)`、`bot_confirm(task_id)`、`bot_task_status(task_id)`、`bot_login(platform, account_id)`、`bot_login_status(session_id)`、`bot_check_session(platform, account_id)`；全部带 Bearer token；`bot_token` 为空时抛 `AppError("bot_not_configured", "publisher-bot 未配置", 503)`）
- Create: `backend/app/publish/browser.py`（`BrowserAdapter`：`platform` 动态、`capability="auto_publish"`；`publish(*, account, content, storage) -> PublishResult` 调 `bot_publish`，返回 `PublishResult(external_id=task_id, raw={"state": "awaiting_confirm", "screenshot": relpath})`）
- Modify: `backend/app/publish/adapters.py`（`BROWSER_ADAPTER_PLATFORMS = ("xiaohongshu", "channels", "kuaishou", "bilibili")`，`adapter_for` 对这些平台返回 `BrowserAdapter(platform=platform)`）、`backend/app/publish/registry.py`（四个平台能力改 `CAP_AUTO`；credential_fields 改 `bot_session`（`CredentialField("bot_session", "bot 会话", secret=False, required=False, placeholder="扫码后自动生成")`）；meta_fields 增 `browser_enabled`、`session_expires_at`）
- Modify: `backend/app/api/accounts.py`（`_clean_meta` 增 `browser_enabled: bool`、`session_expires_at: str ≤32`；`PlatformOut` 已动态返回无需改；新增会话代理接口：`POST /accounts/{id}/bot-login` → 转发 bot login 返回 `{session_id, qr_png_base64}`（admin）、`GET /accounts/{id}/bot-login/{session_id}` 轮询（editor）、`GET /accounts/{id}/bot-session` 会话有效性（editor）、写审计 `account.bot_login` 等）
- Test: `backend/tests/test_bot_client.py`（respx mock bot 各端点 + token header 断言 + 未配置 503）、`backend/tests/test_publish_browser.py`（BrowserAdapter happy/失败；fake storage media 读取）、`backend/tests/test_accounts.py` 增 meta 校验与 bot-login 接口测试（bot_client 以 monkeypatch fake）

**Interfaces:**
- Consumes: Task 1–3 的 bot HTTP 接口形状。
- Produces: `bot_publish(platform: str, account_id: str, *, mode, title, body_html, body_text, media_paths: list[str], cover, tags, category) -> dict`（含 task_id/state/screenshot）；`BrowserAdapter(platform="xiaohongshu"|...)`。
- 平台能力注册表快照（`AUTO_PUBLISH_PAIRS` 等）自动更新——worker `list_due_jobs` 的扫描过滤将自动包含浏览器平台。

- [ ] Step 1（RED）三组测试先行（bot_client respx；BrowserAdapter 用 respx mock bot_client 的目标 URL；accounts meta/API）。跑失败。
- [ ] Step 2 实现全绿；`uv run pytest tests/test_platform_registry.py -q` 确认能力快照更新后既有断言修正（xiaohongshu/kuaishou/channels/bilibili 相关 capability 断言需同步更新）。
- [ ] Step 3 提交 `feat(publish): 浏览器平台接入 bot 发布适配器`。

### Task 5: 发布任务接线与人工确认端点

**Files:**
- Create: `backend/migrations/versions/<rev>_add_publish_bot_state.py`（`down_revision = "9254f02b291f"`：`publish_jobs` 增 `bot_state String(32) server_default ""`、`bot_screenshot String(1000) server_default ""`）——注意本迁移同时含 Task 6 的两张表（合并为一个迁移，见 Task 6）
- Modify: `backend/app/models/publish.py`（PublishJob 增 `bot_state`、`bot_screenshot` 列）、`backend/app/services/publish.py`（`execute_job`：浏览器平台分支——调 BrowserAdapter 后把 `raw["state"]/raw["screenshot"]` 写入 `bot_state/bot_screenshot`（MUTABLE_JOB_FIELDS 白名单增两字段）；每日上限检查：浏览器平台且 `account.meta["browser_enabled"]` 时统计该账号 24h 内已发布（status=published 且 bot_state 非空 或 非 bot 任务）数量 ≥ `daily_limit` → `AppError("publish_rate_limited", ...)`；上限读取 `SystemSetting` 键 `publish_daily_limit` 默认 5——若无 SystemSetting 表则存 `TenantScoped` 设置模型现有机制，探索后按实际落地）、`backend/app/api/publish.py`（`POST /publish/jobs/{job_id}/confirm`：editor_access；job 需 `status=="published"` 且 `bot_state=="awaiting_confirm"`；调 `bot_confirm(job.external_id)`；成功 → 更新 external_id/external_url、`bot_state="confirmed"`、审计 `publish.bot_confirm`；bot 返回 failed → `apply_action("fail")` 保留截图；JobOut 增 `bot_state/bot_screenshot` 字段）
- Test: `backend/tests/test_publish_browser_jobs.py`（execute 浏览器平台 → published + bot_state=awaiting_confirm + 截图字段；confirm 成功/失败路径；rate limit 触发；非浏览器平台不受影响回归）

**Interfaces:**
- Consumes: Task 4 `bot_confirm`/`BrowserAdapter`。
- Produces: `POST /publish/jobs/{id}/confirm`（editor）；JobOut.bot_state/bot_screenshot；`publish_rate_limited` 错误码。

- [ ] Step 1（RED）测试先行。
- [ ] Step 2 实现全绿 + `test_worker.py` 既有断言回归（FakeAdapter 路径不受影响）。
- [ ] Step 3 提交 `feat(publish): 浏览器发布接线与人工确认端点`。

### Task 6: 分发模型与服务

**Files:**
- Create: `backend/migrations/versions/<rev>_add_distribution.py`（**与 Task 5 同一迁移文件**：`publish_jobs.bot_state/bot_screenshot` + 新表 `distribution_tasks`（TenantScoped：`content_id` UUID FK、`content_version int`、`title str(200)`、`status str(32) default "draft"`、`created_by UUID`、`summary JSONType`；索引 `(tenant_id, created_at)`）+ `distribution_targets`（`task_id UUID FK`、`platform str(32)`、`account_id UUID`、`job_id UUID FK publish_jobs`、`status str(32) default "draft"`、`error_code str(64) default ""`；唯一 `uq_distribution_targets_task_platform_account`））
- Create: `backend/app/models/distribution.py`、`backend/app/services/distribution.py`（`create_distribution(session, *, tenant_id, content, targets: list[{platform, account_id, mode}], user) -> DistributionTask`：复用 `create_job` 内部逻辑（提取或镜像其校验：content_version 锁定、平台-内容类型校验（**不要求 content.platform 相等**）、账号校验、idempotency key `f"{content.id}:{version}:{platform}:{account_id}"` 命中既有 job 则复用）；`aggregate_status`：任一 failed → partial（除非全部 failed→failed）、全部 published→succeeded、全部 cancelled→cancelled、任一已开跑（非 draft）→running、否则 draft；`cancel_distribution`：对 status∈{draft, precheck_failed} 的目标 job 执行 `apply_action("cancel")`；`sync_distribution`：从 job 状态回写 target.status/error_code 与 task.status/summary）
- Test: `backend/tests/test_distribution.py`（创建 N 目标 job；重复幂等复用；聚合状态全迁移；取消只动未开始；双租户隔离）

- [ ] Step 1（RED）测试先行。
- [ ] Step 2 实现全绿 + alembic 单头校验（`uv run alembic heads` 输出一个）。
- [ ] Step 3 提交 `feat(distribution): 多平台分发任务模型与服务`。

### Task 7: 分发 API 与风控设置

**Files:**
- Modify: `backend/app/api/publish.py`（或新 `backend/app/api/distributions.py` 挂 `/distributions`）：`POST /distributions`（editor_access；body `{content_id, targets: [{platform, account_id, mode?}]}` ≥1 ≤10 目标；调 `create_distribution` + 审计 `distribution.create`）、`GET /distributions`（分页 list）、`GET /distributions/{id}`（进度矩阵：每 target 平台/账号/job 状态链 checks→draft→审批→published/bot_state）、`POST /distributions/{id}/cancel`（editor_access + 审计）；读取时 `sync_distribution` 刷新聚合
- Modify: `backend/app/api/settings.py` 或现有系统设置存储：`publish_daily_limit`（int 1–50 默认 5）读写端点（admin）——按现有 settings 存储机制落地（探索后选择：LLMProvider 表不适合，若存在通用 kv 设置则用之，否则 `SystemSetting` 新模型入 Task 6 迁移）
- Test: `backend/tests/test_distribution_api.py`（HTTP 全流程 + 角色门禁 viewer 403 + 审计行 + 取消语义）

- [ ] Step 1（RED）测试先行。
- [ ] Step 2 实现全绿。
- [ ] Step 3 提交 `feat(distribution): 分发 API 与每日发布上限设置`。

### Task 8: 前端账号页浏览器会话管理

**Files:**
- Create: `web/src/botSessions.ts`（纯函数：`browserPlatforms`、`sessionStatusLabel(valid) -> "有效"|"已失效"|"未登录"`、`qrDataUrl(pngBase64)`）
- Modify: `web/src/pages/Accounts.tsx`（浏览器平台账号卡片：`browser_enabled` 开关（PATCH meta）；「扫码登录」按钮 → `POST /accounts/{id}/bot-login` 显示二维码图 + 每 3s 轮询 `GET .../bot-login/{session_id}` 直至 confirmed/expired；「检查会话」→ `GET /accounts/{id}/bot-session` 显示状态与会话到期）
- Test: `web/src/__tests__/botSessions.test.ts`（纯函数）；`web/src/__tests__/accountsBot.test.ts`（若可提纯轮询状态逻辑则测，否则以纯函数覆盖为准）

- [ ] Step 1（RED）纯函数测试先行。
- [ ] Step 2 实现全绿 + `npm run build`。
- [ ] Step 3 提交 `feat(accounts): 浏览器账号扫码与会话管理`。

### Task 9: 前端发布页确认按钮与分发矩阵

**Files:**
- Create: `web/src/pages/Distributions.tsx`（分发页：创建表单（选内容版本 + 多选目标账号 + 各平台模式）→ `POST /distributions`；进度矩阵表（行=平台账号，列=检查/草稿/审批/发布/数据状态点）+ 取消按钮）、`web/src/distribution.ts`（类型与纯函数：`targetStage(job) -> "checks"|"draft"|"review"|"published"|"data"|"failed"|"cancelled"` 阶段推导、`matrixCellClass`）
- Modify: `web/src/pages/Publish.tsx`（job 卡片：`bot_state=="awaiting_confirm"` 时显示截图缩略（`previewApiPath` 走项目文件预览？——截图在 outputs/bot 下，需经 bot_screenshot 相对路径 → 既有 outputs 预览通道探索后接入；若通道缺失则先显示「已生成截图」文本 + 路径）与「确认发布」按钮 → `POST /publish/jobs/{id}/confirm`）、`web/src/App.tsx` + `web/src/nav.ts`（新增路由 `/distributions` 导航「分发」）、`web/src/pages/ProjectDetail.tsx`（创建发布任务处加「多平台分发」入口链接）
- Test: `web/src/__tests__/distribution.test.ts`（targetStage 全状态映射；矩阵类名）

**Interfaces:**
- Consumes: Task 7 API 形状 `{items: [{id, content_id, title, status, created_at, targets: [{platform, account_id, job_id, status, error_code}]}]}`。

- [ ] Step 1（RED）纯函数测试先行。
- [ ] Step 2 实现全绿 + `npm run build`。
- [ ] Step 3 提交 `feat(web): 分发矩阵与浏览器发布确认界面`。

### Task 10: 文档与全量验证

**Files:**
- Modify: `docs/ops.md`（bot 服务部署：`uv sync --extra bot` + `playwright install chromium`、`BOT_URL`/`BOT_TOKEN` 配置、browser-profiles 卷、上线时小红书/视频号/快手（及 B 站）各扫一次码建立会话、awaiting_confirm 30 分钟语义、每日上限设置、随机延迟说明）、`README.md`（bot 目录一句说明）
- Verify: 全量 `cd backend && uv run pytest -q && uv run ruff check .`；`cd web && npm test -- --run && npm run build`；`docker compose --profile app config`；`bot/` 测试执行方式（`cd backend && uv run pytest ../bot` 或独立 vitest——按 Task 1 落地方式写进 docs）

- [ ] Step 1 文档。
- [ ] Step 2 全量验证。
- [ ] Step 3 提交 `docs(bot): publisher-bot 部署与分发运维说明`。
- [ ] Step 4 浏览器验收（控制者）：本地起 bot（token=dev 值）+ 后端 + 前端；账号页对 xiaohongshu 账号开启 browser_enabled 并走「扫码登录」到二维码展示（真扫码留待用户上线时做，验收到二维码渲染即算通过）；发布页对浏览器平台执行 → awaiting_confirm + 截图展示 + 确认按钮；分发页创建矩阵并查看进度；每日上限触发一次（临时把 limit 调成 1）。

## Self-Review 结论

- spec §E1/E2/E3 四点全覆盖：E1 = Task 1–3，E2 = Task 4–5，E3 = Task 6–9，运维 = Task 10。
- 无占位符；类型/签名一致（`bot_publish` 返回 dict 形状在 Task 3/4/5 三处一致；`bot_state` 取值 awaiting_confirm/confirmed 贯穿 Task 5/9）。
- 冲突检查：Task 4 改 registry 能力快照会影响 `test_platform_registry.py`/`test_worker.py` 既有断言 → Task 4 Step 2 明确要求同步修正；Task 5/6 共用一个迁移（单头保持）→ 已合并说明；`publish_daily_limit` 存储机制依赖现有设置模型 → Task 6/7 标注「探索后按实际落地」并给了默认方案。
