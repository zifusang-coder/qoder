# 运维与配置手册

本文件承接 README 中移出的运行、配置与验收细节。仓库设计背景见
[原生AI新媒体运营系统-开发文档.md](原生AI新媒体运营系统-开发文档.md)，平台能力见
[platforms.md](platforms.md)。

## 1. 本地开发

### 1.1 前置要求

- Docker 与 Docker Compose v2（`docker compose` 需支持 `up --wait`），且 Docker daemon 已启动。
- GNU Make（macOS 需 Xcode Command Line Tools，`xcode-select --install`）：下文所有命令均通过 `make` 调用。
- `uv`：Makefile 通过 `uv sync` / `uv run` 安装后端依赖；uv 会自行获取兼容的 Python 3.11+ 解释器。`requires-python` 为 `>=3.11`，仓库不提供 `.python-version` 固定版本。
- Node.js `^20.19.0 || >=22.12.0`（Vite 8 的引擎要求）与 npm。
- PostgreSQL / Redis 由 Compose 提供（宿主机端口 15432 / 16379），后端与前端在宿主机运行（8000 / 5173）：这四个端口需空闲。

### 1.2 启动

```bash
make setup       # 复制 .env（若不存在）并安装后端依赖
make up          # PostgreSQL + Redis（等待 db/redis 健康检查通过）
make migrate     # alembic upgrade head
make dev         # uvicorn app.main:app --reload --port 8000
```

另开终端：

```bash
cd web && npm install && npm run dev
```

打开 http://localhost:5173 。本地开发默认账号取自 `.env`，模板默认
`admin@local` / `admin12345`。这些默认值仅限本地开发：`ENV` 非 `dev` 时应用会拒绝占位符
`JWT_SECRET` / `MASTER_KEY` 并启动失败，默认管理员密码也必须修改。

`make down` 停止容器并保留 `pgdata` 卷。

### 1.3 worker

定时发布、媒体生成、Agent/工作流/团队运行都与 API 进程分离，需要 Redis 已启动：

```bash
make worker
```

等价于 `cd backend && uv run arq app.worker.WorkerSettings`。worker 负责：

- 每分钟扫描 `approved` 且到期的发布任务并执行（公众号图文、抖音视频、头条视频）；执行前对账卡在 `publishing` 的陈旧任务。
- 消费 `process_media_job`，执行短视频/配音/AI 封面生成。
- 消费 `run_agent_job` / `run_workflow_job`，执行 Agent、协作团队与工作流运行。
- 每分钟对账心跳超时的运行；每天 03:15 归档过期审计日志。

未启动 worker 时，媒体、Agent、工作流与定时发布任务会停留在 `queued`。生产编排中 worker
是独立容器（见第 9 节）。

## 2. 数据导入与内容日历

`POST /api/analytics/import` 接收 UTF-8 CSV（上限 5MB）。必需列为
`content_id,platform,captured_at`，六项指标列可留空（按 0 处理）；额外列会被忽略：

```text
content_id,platform,captured_at,views,likes,comments,shares,saves,followers_delta
```

`captured_at` 必须为 `YYYY-MM-DD`；`platform` 必须与内容自身平台一致。同一内容、平台、日期重复导入会覆盖指标而不是新增行。

**导入模板**：`POST /api/analytics/import-profiles` 保存「CSV 列 → 指标字段」映射（目标仅限
`content_id|external_id|title|captured_at|views|likes|comments|shares|saves|followers_delta`，
每个平台仅一个默认模板）。携带 `profile_id` 时：

- 表头只校验映射用到的列，缺失报 `CSV 缺少映射列：…`；
- 内容依次尝试 `content_id` → `external_id`（对应 `publish_jobs.external_id`）→ `title`（去空格精确匹配，同名歧义视为找不到），但 `content_id` 非空却无法解析（非法 UUID 或不属于当前租户）时该行直接判失败、不回退到后两者，失败提示「找不到对应内容」；
- `POST /api/analytics/import/preview?profile_id=` 只校验不落库，返回 `rows_total/rows_valid/rows_invalid/errors/sample`。

`dry_run=true` 不依赖导入模板：不带 `profile_id` 时同样可用，`POST /api/analytics/import?dry_run=true` 复用同一解析结果但不写库，只返回有效行数与错误列表。

`GET /api/calendar?start=<ISO>&end=<ISO>` 聚合指定时间范围内有定时时间或发布时间、且未取消的发布任务；`start`/`end` 必须带时区，范围最长 90 天。前端 `/calendar` 提供周一开始的月视图，已发布、待审核/已通过、失败任务分色显示。

### 2.1 公众号数据回收

worker 的 arq cron `metrics-refresh` 每天 UTC 22:10（即北京时间次日 06:10）执行：对启用租户中 `active` 的公众号账号各拉取近 7 天数据；逐账号独立会话，单账号失败只记日志，不影响其他账号。回收依赖 worker（`make worker`），未启动 worker 时不会拉取。

- **拉取与匹配**：先以 `stable_token` 换取 access_token，再按日调用数据统计 `getarticlesummary`；字段映射 `WECHAT_METRIC_MAP`：`int_page_read_user→views`、`like_user→likes`、`share_user→shares`、`add_to_fav_user→saves`。文章标题去空白后在租户内精确匹配内容，唯一命中写入 `analytics_snapshots`（`raw` 记 `source: wechat_api` 与 `msgid`）；未命中或命中多个则记入 `analytics_unmatched_articles`。`getarticletotal` 是累计口径，只并入未匹配行的 `metrics["totals"]`，不写快照，避免双写重复计数。
- **合并 upsert**：快照按（租户 × 内容 × 平台 × 日期）冲突时只覆盖 `views/likes/shares/saves` 与 `raw`，已存在行的 `comments/followers_delta` 保留原值（公众号接口不提供这两项口径；手动 CSV 导入的全字段 upsert 会覆盖它们，两套语义刻意分开）；新插入行这两项写 0。
- **未匹配人工指派**：「分析」页「未匹配文章」列表（`GET /api/analytics/unmatched`，仅返回未解决项）把文章指派到某内容（`POST /api/analytics/unmatched/{id}/assign`，editor 及以上），服务把 `metrics["daily"]` 逐日回写为快照并标记 `resolved_*`，列表项随即消失、overview 数字随之更新；通知中心同步展示 `metrics_unmatched` 条目。审计 `analytics.metrics.assign`。
- **停用语义（48001/61023）**：回收中遇到接口权限被拒（errcode 48001 / 61023）即把账号 `meta.metrics_capability` 置 `unavailable`，后续回收跳过该账号；通知中心持续显示 failure 条目「公众号数据回收已停用」——这是持续项而非一次性提醒，不会自动恢复，需在账号页重测。
- **重测数据接口**：`POST /api/accounts/{id}/metrics-test`（admin 及以上，仅公众号，无凭据/无权限时返回 502 或 409 属预期）用昨日 `getarticlesummary` 探测：权限拒绝 → 能力改写为 `unavailable`（返回 200、`ok=false`）；其他失败 → 502 `metrics_test_failed` 且不改写能力；成功 → 写回 `available`，账号次日恢复回收。审计 `account.metrics_test`。
- **主题 token 白名单**：`GET/POST /api/wechat-themes`、`PATCH/DELETE /api/wechat-themes/{id}`（读 viewer 及以上，写 editor 及以上，租户内名称唯一，重名 409 `theme_exists`）。`tokens` 仅允许 8 个键：`fontSize/lineHeight/color/headingColor/blockquoteBg/codeBg/imageRadius/sectionPadding`；值必须符合白名单格式（px/em/% 尺寸、十六进制或 rgba 颜色），包含 `expression(`、`javascript:`、`url(`、`;` 一律 422 `invalid_theme_tokens` 拒绝——这些值会直接渲染进公众号 HTML，不可携带脚本或外链。
- **一键草稿**：`POST /api/publish/jobs/{id}/wechat-draft`（editor 及以上，仅公众号任务，请求体可选 `theme_id`，审计 `publish.wechat.draft`）依次执行：按主题 tokens 渲染 HTML → 正文 `<img src>` 逐个上传公众号永久素材并替换为回链 URL（相同图片按 sha256 去重；单图失败保留原图，不阻断整体）→ 封面：版本 `meta.cover` 有图则上传为封面素材，否则回退账号 `meta.thumb_media_id`，两者皆缺返回 409 → `draft/add` 创建草稿，`media_id` 回写 `publish_jobs.external_id`。

## 3. 对象存储

默认 `STORAGE_BACKEND=local`，产物写入 `OUTPUTS_DIR`。切换到 S3 兼容存储（AWS S3 / MinIO / 腾讯云 COS 的 S3 网关）时：

```bash
cd backend && uv sync --extra s3
```

```text
STORAGE_BACKEND=s3
STORAGE_S3_ENDPOINT=http://127.0.0.1:9000   # AWS S3 可留空
STORAGE_S3_BUCKET=newmedia
STORAGE_S3_ACCESS_KEY=...
STORAGE_S3_SECRET_KEY=...
STORAGE_S3_REGION=
STORAGE_S3_PREFIX=
STORAGE_S3_USE_SSL=false
STORAGE_S3_PATH_STYLE=true                  # MinIO 需要
```

项目文件仍通过相对路径暴露，下载接口为 `GET /api/projects/{project_id}/files/download?path=...`。对象存储凭据只从环境读取，不写入日志或接口响应。

## 4. 画像记忆向量检索（pgvector）

`docker-compose.yml` 的数据库镜像为 `pgvector/pgvector:pg16`；`make migrate` 会自动启用 `vector` 扩展，并为 `profile_memories.embedding` 建立 1024 维 HNSW 余弦索引。

```text
EMBEDDING_MODEL=text-embedding-v3
```

启用后复用默认 OpenAI 兼容提供商的 `base_url` 与密钥调用 `POST {base_url}/embeddings`（固定 `dimensions=1024`，模型需支持该维度）。写入记忆时同步生成向量；对话、技能、一稿多改与复盘按查询文本做语义检索，调用失败时自动回退到权重排序。历史记忆可用 `make embed-backfill` 补齐；未设置 `EMBEDDING_MODEL` 时保持原有权重排序，不发起嵌入请求。

画像上下文注入片段包含账号名、定位、受众、语气、禁区、目标、重点平台与栏目（`content_pillars`）；栏目随技能、对话、助理调用技能与媒体任务进入提示词，工作流 Agent 节点与团队运行时通过 `profile.*` 工具读取画像；前端在画像页维护并按逗号分隔解析。

## 5. 媒体生成（短视频 / 口播配音 / AI 封面）

内置 `short-video`、`tts-voiceover` 与 `cover-image` 三个媒体技能：`short-video` 由 LLM 生成分镜文案，用 Pillow 渲染卡片、ffmpeg 合成竖屏 MP4，可选 edge-tts 配音与 SRT 字幕；`tts-voiceover` 清洗口播文本后生成 MP3 与 SRT；`cover-image` 用 DashScope 图像模型生成封面底图并叠加标题、副标题与品牌角标（见 5.1）。渲染结果由项目媒体接口导入项目存储（`media/<run_id>/`），并创建 `video`/`audio`/`image` 类型的内容与版本。

前置依赖：

- `ffmpeg` 与 `ffprobe` 需在 `PATH` 中（本地已用 Homebrew 版本验证；镜像内已安装）。
- edge-tts 依赖通过媒体可选依赖安装：`make media-setup`（等价于 `cd backend && uv sync --extra media`）。
- edge-tts 需要访问微软在线语音服务；网络不可达时任务失败并返回可读错误，不会生成半成品内容。

接口：

```text
POST /api/projects/{project_id}/media/short-video        # 202，返回媒体任务
POST /api/projects/{project_id}/media/tts-voiceover      # 202，返回媒体任务
POST /api/projects/{project_id}/media/cover-image        # 202，AI 封面（见 5.1）
POST /api/publish/jobs/{job_id}/cover                    # 202，为发布任务内容生成封面
GET  /api/projects/{project_id}/media/jobs/{job_id}      # 查询任务状态
GET  /api/projects/{project_id}/media/jobs/{job_id}/stream   # SSE 快照，终态关闭
POST /api/projects/{project_id}/media/jobs/{job_id}/retry
GET  /api/projects/{project_id}/media
GET  /api/projects/{project_id}/files/preview?path=media/<run_id>/video.mp4
```

生成请求先写入 `media_jobs` 并入队，API 立即返回 `202`；任务在 worker 中执行，状态依次为
`queued` → `running` → `succeeded`/`failed`。前端订阅 SSE 快照而非轮询，成功后自动刷新媒体列表，
失败时展示错误并提供重试按钮。队列不可用时接口返回 `503 queue_unavailable` 并把任务落为失败，便于稍后重试。

预览接口按扩展名白名单返回 `video/mp4`、`audio/mpeg`、图片或纯文本，响应带 `Content-Disposition: inline` 与 `X-Content-Type-Options: nosniff`。前端不能给 `<video>` 直接加 Bearer 头，因此媒体预览组件的流程是：先用带鉴权的 `fetchBlob` 取回二进制，再以 Object URL 播放；组件卸载时释放 URL。

生成请求字段：`topic`（短视频必填）或 `text`（配音必填）、`title`、`platform`、`duration_seconds`（8–180）、`voice`、`voice_name`、`theme`、`rate`、`instructions`。任务失败会记录结构化 `error_code`（如 `llm_rate_limited`、`llm_unavailable`），不会落库半成品。`tts-voiceover` 在 LLM 清洗失败时会降级为直接使用原始口播稿合成，音频元数据标记 `llm_fallback`，前端展示黄色提示。

### 5.1 AI 封面（cover-image）

`cover-image` 生成封面图：执行器调用 DashScope 图像模型（默认 `wanx2.1-t2i-turbo`）按比例生成底图，再由后处理脚本 `scripts/render_cover.py` 用 Pillow 精确重采样到目标像素并叠加标题、副标题与品牌角标。

- **输入**：`title`（必填，≤60 字符）、`subtitle?`（≤80）、`style`（画面风格，默认 杂志简约）、`ratio` ∈ `wechat_cover`（900×383，公众号封面）/ `xhs_first`（1080×1440，小红书首图）/ `video_cover`（1280×720，视频封面）。
- **输出**：`files[].path`（PNG，像素与所选比例精确匹配）；产物随媒体任务导入项目存储并创建 `image` 类型内容与版本。
- **入口**：项目媒体页「AI 封面」（`POST /api/projects/{project_id}/media/cover-image`）与发布页公众号任务的「生成封面」（`POST /api/publish/jobs/{job_id}/cover`，取内容标题前 60 字符，成功后封面回链内容当前版本 `meta.cover`）；「生成公众号草稿」会把它自动上传为封面素材并携带 `thumb_media_id`。
- **前置配置**：租户 admin 在「设置」页的「图像模型」卡片配置（`GET/PUT /api/settings/imagegen`；写需要 admin，读只返回 `configured` 与 `model`，密钥只写不读，落库加密）。配置存数据库（`llm_providers` 表 `kind=dashscope` 单行），**本功能不引入任何新环境变量**。
- **计费**：按 `cover-image` 媒体任务次数计量，计费维度 `media.images`（「AI 封面生成」，单位 次），为非计费项——只在账单明细中展示用量，不参与超额计费。

**错误码与处置**（均为终态错误码；提交阶段仅网络错误与上游 5xx 自动重试，重试 2 次指数退避，4xx 一律终态不再重试）：

| 错误码 | 含义 | 处置建议 |
| --- | --- | --- |
| `image_not_configured` | 租户未配置图像模型（或密钥无法解密） | 设置页「图像模型」配置 DashScope Key 后重试 |
| `image_quota_exceeded` | DashScope 额度耗尽或被限流（429/Throttling/AllocationQuota） | 等待限流窗口或充值额度后重试 |
| `image_content_rejected` | 内容审核拒绝（上游 `DataInspectionFailed` / `IPInfringementSuspect`） | 人工调整标题/副标题/风格后重新发起；**系统不自动重试，避免反复烧额度** |
| `image_timeout` | 生图任务轮询或下载超时（默认 180 秒） | 直接重试通常可恢复；持续超时再排查网络 |
| `image_request_failed` | 上游请求失败（网络不可达、5xx 重试后仍失败、任务异常终止等） | 查看后端日志中 DashScope 错误码与 request_id 后再决定重试 |

任务失败时前端展示错误码与可读信息并提供重试按钮；与短视频/配音一致，媒体任务走 arq 后台执行 + SSE 订阅，不会落库半成品。

## 6. AI 助理与 Agent 运行时（第 1 层）

- **入口**：前端 `/assistant`；后端 `/api/agent`。editor 及以上可发起并查看任务；viewer 仅能调用只读接口（前端入口对 editor 及以上可见）。
- **运行方式**：`POST /api/agent/runs` 返回 `202` 并入队 arq 的 `run_agent_job`；运行状态为 `queued → running → succeeded / failed / cancelled`，命中审批时为 `waiting_approval`。
- **流式**：对话 `POST /api/chat/stream` 按 token 流式输出并以 `[DONE]` 结束；Agent 运行另有 `/api/agent/runs/{id}/stream` 快照流。
- **预算**：请求可传 `max_steps` / `max_tokens` / `max_tool_calls` / `max_seconds`，服务端分别夹紧到 `AGENT_MAX_STEPS_CEILING`（默认 30）/ 200000 / 40 / 900；默认值见 `.env.example`。
- **工具**：只读工具与低风险写工具默认可自动执行；`publish.create_draft_job` 只创建 `status=draft`、`scheduled_at=None` 的任务，不触发真实发布；本期不注册任何高风险工具。
- **审批**：租户可把任意工具收紧为 `confirm` 或 `deny`（`PUT /api/agent/policy`），不能把默认确认的工具放宽。命中 `confirm` 时运行挂起，由发起人之外的管理员在 `/assistant` 或 `POST /api/agent/approvals/{id}/decide` 处理；超过 `AGENT_APPROVAL_TTL_HOURS` 自动过期并使运行失败。
- **恢复**：worker 每分钟对账心跳超时的运行，未超过 2 次尝试则重新入队；步骤与写工具以 `(run_id, step_index)` 幂等，重启不产生重复产物。
- **配额**：同一用户最多 2 个活跃运行；租户当日 token 超过 `AGENT_DAILY_TOKEN_QUOTA` 返回 `429 agent_daily_quota_exceeded`；队列不可用返回 `503 queue_unavailable`。

真实模型验收（前置条件：可连接的开发 PostgreSQL，且该租户已配置默认 LLM 提供商；缺失时用例报错而非跳过）：

```bash
cd backend && RUN_AGENT_E2E=1 uv run pytest tests/test_agent_e2e.py -q
```

## 7. 工作流（第 2 层）

- **入口**：`/workflows` 列表与内置模板；`/workflows/:id` 画布编辑器；`/workflows/:id/runs/:runId` 运行详情。admin/owner 可编辑与发布，editor 可运行已发布版本，viewer 只读。
- **内置模板**：每周选题、批量平台改写、发布后复盘、内容团队、热点选题成稿。热点选题成稿（`hot_topic_launch`）流程为热点关键词 → 选题 Agent（`trend.list`/`topic.list`/`topic.create`）→ 人工确认 → 成稿 Agent → 审稿 → `project.create` 建草稿；成稿 Agent 的提示词会带入关键词与选题 Agent 的产出文本。选题 Agent 在人工确认前即写入选题池；运行被取消或因审批驳回而失败时，本次运行（含 agent 子运行）写入且尚未转项目的选题会自动删除（见下方「选题清理」），已转项目的选题保留，需清理时到选题页手动处理。
- **节点**：输入、工具、Agent、条件、审核、输出六类；DAG 支持并行分支与汇合，条件节点用 `true`/`false` 两条出边，汇合节点在全部活跃分支结束后执行一次。
- **版本**：草稿自动保存（`draft_revision` 乐观锁），发布生成不可变 `workflow_versions`；编辑草稿不影响已发布版本与历史运行，可把任意历史版本恢复为草稿。
- **运行**：`POST /api/workflows/{id}/runs` 返回 `202` 并入队 arq 的 `run_workflow_job`；按 `WORKFLOW_TIME_SLICE_SECONDS` 分片推进，崩溃由心跳对账续跑，失败可从失败处续跑（`resume_count < 10`）。
- **归档**：`POST /api/workflow-runs/{id}/archive` 仅接受终态运行（`succeeded/failed/cancelled`），发起人或 admin/owner 可操作，活跃运行返回 `409 workflow_run_active`；`DELETE` 取消归档。`GET /api/workflows/{id}/runs` 默认只返回未归档运行，`include_archived=true` 可查看全部；运行详情与审计始终可读。归档不删除节点记录与结果。
- **选题清理**：运行被取消或因审批驳回而失败时，自动删除本次运行（含 agent 子运行）写入且尚未转项目的选题，并写 `topic.cleanup` 审计（detail 仅含数量与原因）。
- **观测**：`GET /api/workflow-runs/{id}/stream` 推送运行快照，终态自动关闭；前端不再轮询。
- **审批与发布边界**：命中租户策略 `confirm` 的工具或审核节点挂起为 `waiting_approval`，由非发起人的 admin/owner 决定；工作流只调用注册表里已有的工具，真实发布与排期仍无工具，只创建 `status=draft` 的发布任务。
- **定时**：`POST /api/workflows/{id}/schedules` 支持每日/每周（星期 1=周一 … 7=周日）+ 本地时间与时区；`(schedule_id, scheduled_for)` 唯一约束保证到点只触发一次，工作流已有活跃运行时跳过并写 `workflow.schedule.skipped` 审计。
- **配置**：6 个 `WORKFLOW_*` 见 `.env.example`。

真实模型验收：

```bash
cd backend && RUN_WORKFLOW_E2E=1 uv run pytest tests/test_workflow_e2e.py -q
```

## 8. 协作团队（第 3 层）

- **五角色**：Planner（Lead，决策与委派）、Scout（调研）、Creator（创作，必选）、Critic（审稿）、Publisher（交付）。角色是「系统提示词 + 工具子集 + 预算」的组合，复用第 1 层运行时 `run_agent` 串行执行，不引入第三方框架或新执行内核。租户角色配置只能收窄工具、调低预算，放宽返回 `422 policy_not_loosenable`；`planner`/`creator` 不可禁用。
- **黑板**：`agent_team_entries` 追加式共享上下文，编排器在每步结束后代表 Lead 追加条目（`goal/delegation/result/critic/final`），入库前脱敏与截断，运行时注入最近 `AGENT_TEAM_BLACKBOARD_INJECT`（默认 12）条。
- **Critic 返工**：Creator 交付后 Critic 强制审稿，不通过强制返工，上限 `AGENT_TEAM_REWORK_LIMIT`（默认 2）轮；超限落 `critic_rejected` 并保留草稿与问题清单。循环检测、预算耗尽（`team_budget_exhausted`）、角色失败（`role_failed`）等收敛为失败时，黑板与已产产物保留现场。
- **团队预算**：默认 120000 tokens / 40 工具调用 / 12 轮 / 900 秒；发起请求可上调至 `AGENT_TEAM_TOKEN_CEILING`（默认 200000）/ `AGENT_TEAM_SECONDS_CEILING`（默认 1800），其余 `AGENT_TEAM_*` 配置见 `.env.example`。运维注记：前端团队预算上限（`web/src/agentTeam.ts` TEAM_CEILINGS）为默认值常量，租户收窄与实际上限以服务端校验为准。
- **审批唤醒**：子运行命中 `confirm` 时父团队同步挂起为 `waiting_approval`，由发起人之外的 admin/owner 经 `POST /api/agent/approvals/{id}/decide` 批准后唤醒父团队续跑；驳回落 `approval_rejected`，超时过期失败。团队详情页审批卡带「团队 · 角色」标签，助理页审批卡展示团队上下文与详情链接。
- **双入口**：AI 助理页 `/assistant` 的「协作团队」页签直接发起，详情页 `/assistant/teams/:id` 提供角色时间线、黑板与产物；工作流画布新增 `team` 节点与内置「内容团队」模板（输入 → team → 输出），发布后可手动或定时运行，审批挂起与失败重试均从断点续跑。
- **观测**：`GET /api/agent/team/runs/{id}/stream` 推送团队快照，终态自动关闭。
- **权限矩阵**：admin/owner 可改角色配置、发起、审批（非发起人）与取消任意团队运行；editor 可发起、取消本人运行并查看配置与运行；viewer 只读，无发起/审批/取消入口。所有查询按租户过滤，跨租户返回 404。
- **发布边界**：注册表没有真发布、排期或导出工具，Publisher 只能调用 `publish.create_draft_job`，强制 `status=draft`、`scheduled_at=None`——真发布与排期结构上不可达。

真实模型验收：

```bash
cd backend && RUN_TEAM_E2E=1 uv run pytest tests/test_team_e2e.py -q
```

## 9. 生产部署

`docker-compose.yml` 中 `app` profile 提供 api / worker / migrate / web / bot 五个服务，db 与 redis 复用开发编排（独立端口与卷不变）；bot 服务即第 15 节的 publisher-bot。

```bash
# 首次或配置变更后
make docker-build
make docker-up      # 自动执行迁移，等待全部健康检查通过
make docker-logs    # 跟踪 api / worker 日志
make docker-down    # 停止容器，保留 pgdata 与 outputs 卷
```

前置：`.env` 中的 `JWT_SECRET`、`MASTER_KEY`、`ADMIN_PASSWORD` 必须是真实值（占位符会让应用启动失败）；`ENV=production` 已在编排中设置。可选变量：

| 变量 | 作用 | 默认 |
| --- | --- | --- |
| `API_WORKERS` | uvicorn worker 进程数 | 2 |
| `METRICS_TOKEN` | `/metrics` 访问令牌，留空则端点 404 | 空 |
| `ALERT_WEBHOOK_URL` | 运行失败告警 Webhook | 空 |

编排要点：

- `migrate` 一次性执行 `alembic upgrade head`，`api`/`worker` 等它成功后再启动；`api` 健康检查通过后 `web` 才启动。
- api 只绑定 `127.0.0.1:8010`，web 绑定 `127.0.0.1:8080`；对外入口统一走 web 的 nginx。本机抓取指标用 `http://127.0.0.1:8010/metrics`。
- nginx 反代 `/api/` 时关闭 `proxy_buffering`、读超时 3600s，对话与运行 SSE 才能实时下发；同时生成 `X-Request-ID`。
- api 与 worker 共享名为 `outputs` 的卷（容器内 `/data/outputs`），本地对象存储的产物与导出对两侧都可见。
- 后端镜像以非 root 用户运行，内置 ffmpeg、edge-tts 与 Noto CJK 字体（封面卡片与小红书卡片渲染）；前端镜像为多阶段构建 + nginx 静态托管。

排障：若 `make docker-build` 报 buildx 会话错误（如 `x-docker-expose-session-sharedkey` 含非打印字符），属本机 Docker Desktop builder 状态问题而非镜像缺陷，可重启 Docker Desktop，或临时用经典构建器逐镜像构建：`DOCKER_BUILDKIT=0 docker build -t newmedia-api:verify -f backend/Dockerfile .`（web 同理，上下文为 `web/`）。

## 10. 可观测性

- **请求 ID**：入口读取 `X-Request-ID`（缺失则生成），响应头回显同一值；日志格式 `时间 级别 [request_id] logger: 消息`，访问日志只包含方法、路由模板、状态码与耗时，不含查询串。
- **指标**：`GET /metrics` 输出 Prometheus 文本格式，含 `newmedia_http_requests_total{method,path,status}` 与 `newmedia_run_failures_total{kind,code}`；`path` 为路由模板，基数有界。启用时设置 `METRICS_TOKEN`，请求带 `Authorization: Bearer <token>` 或 `X-Metrics-Token`。
- **失败告警**：每次运行终态失败（Agent/团队/工作流/媒体）累加计数；配置 `ALERT_WEBHOOK_URL` 后尽力投递 JSON（3 秒超时，失败只记日志）。告警体只含应用名、事件、类型、资源 ID、租户 ID 与错误码，不含提示词、消息正文或凭据。
- **健康检查**：`GET /health`；compose 中 api 用该端点，worker 用 `arq --check`，web 用 nginx `location = /healthz`。
- **热点雷达**：worker 每 20 分钟执行一次 `trend-refresh`（分钟 0/20/40），抓取公开热榜；单个来源失败只记日志并跳过、不影响其他来源，任务整体异常时回滚该次会话。热榜属外部公开数据，健康检查不依赖它。若通知中心处于饱和态，铃铛的选题计数可能为 0，以「选题」页为准。来源级稳定性（Cookie、健康度、聚合源）见 10.1。

### 10.1 热榜来源稳定性

官方三源抓取内置多端点容灾：微博先走主端点、失败后换 m.weibo.cn 移动端点；知乎先走 v3、失败后换 api.zhihu.com 旧版端点；头条单端点。每个来源携带各自的 UA / Referer / Accept-Language 请求头，失败时最多做 2 次指数退避重试。迁移 `9254f02b291f` 创建 `trend_source_health` 表记录每来源的 `last_success_at` / `consecutive_failures` / `last_status` / `last_error_code` / `recovered_at`；升级现有库执行 `make migrate`。

**降级/失败/恢复语义**（由连续失败次数推导）：

- 0 次 → `normal`（正常）；1–2 次 → `degraded`（降级）；≥3 次 → `failed`（失败），同时触发通知中心 `trend_source` 类 error 项「热榜来源持续失败」（详情如「微博 · 连续失败 3 次」，链接到选题页）。
- 任一次抓取成功即清零失败计数并写 `recovered_at`；处于失败态的来源在 24 小时窗口内恢复时，通知中心追加 `trend_source` 类 info 项「热榜来源已恢复」。恢复后两种状态互斥，不会同时出现。

**健康度 API 与前端徽标**：`GET /api/trends/sources`（viewer 及以上）返回每个来源的 `platform` / `status`（`normal|degraded|failed|unknown`）/ `consecutive_failures` / `last_success_at` / `last_error_code`；尚未采集过的来源为 `unknown`。「选题」页顶部为每个来源渲染健康徽标：正常 / 降级 / 失败 / 未采集，无需手工排查即可看到哪一源挂了。

**可选环境变量**（全部默认为空，留空时行为与此前版本完全一致；生产编排已在 `docker-compose.yml` 的 `x-app-env` 中透传，从 `.env` 读取，本地开发同样写入 `.env`）：

| 变量 | 作用 | 默认 |
| --- | --- | --- |
| `TRENDS_WEIBO_COOKIE` | 微博请求 Cookie，遇到 403/风控拒绝时注入请求头恢复抓取 | 空 |
| `TRENDS_ZHIHU_COOKIE` | 知乎请求 Cookie，作用同上 | 空 |
| `TRENDS_AGGREGATOR_URL` | 聚合热榜源（如 RSSHub）地址，配置后启用第四个「聚合源」 | 空 |
| `TRENDS_AGGREGATOR_TOKEN` | 聚合源 Bearer token（聚合源需要鉴权时才设） | 空 |

**聚合源**：设置 `TRENDS_AGGREGATOR_URL` 后，热榜抓取会在三源之外追加一个单端点的 `aggregator` 来源（可选 Bearer token 鉴权），趋势列表与来源健康徽标会多出一行「聚合源」，失败/恢复语义与官方源相同。默认关闭——URL 留空时不发起任何聚合请求、徽标不出现该行，零行为变化。

> **安全提醒**：`TRENDS_WEIBO_COOKIE` / `TRENDS_ZHIHU_COOKIE` 是登录凭据，绝不能写入日志、错误码或任何接口输出（实现已保证：日志与错误码只含状态码与来源名，不含 Cookie 值）。运维排查时也不要外传——不要把 Cookie 粘贴到工单、聊天或截图中；怀疑泄露时立即在对应平台退出该会话并更换。

## 11. 测试与验收

后端测试使用内存 SQLite 与 respx 模拟外部接口，前端测试与构建同样不依赖 Docker：

```bash
make test                   # 后端：uv run pytest -q
cd backend && uv run pytest ../bot -q   # publisher-bot 测试（42 个，见第 15.6 节）
npm --prefix web run test   # 前端单测（vitest run）
npm --prefix web run build  # 前端类型检查 + 构建（tsc -b && vite build）
```

首次运行前安装依赖：`make setup`（后端）与 `npm --prefix web install`（前端）。只有本地联调与人工验收需要 `make up` 启动 PostgreSQL 和 Redis。

端到端冒烟（Playwright）覆盖登录、创建画像、创建项目、助手会话与工作流/AI 助理入口：

```bash
npm --prefix web run test:e2e
```

该命令自动在 8001/5321 端口拉起独立后端与前端：后端使用 `newmedia_e2e` 数据库（本机自动通过 `newmedia-db-1` 创建，CI 复用服务容器），不会污染开发数据。首次运行需 `npx --prefix web playwright install chromium`。

真实模型用例默认跳过：`RUN_AGENT_E2E=1`、`RUN_WORKFLOW_E2E=1`、`RUN_TEAM_E2E=1` 分别启用 Agent、工作流与团队验收。

## 12. Phase 2 / Phase 3 记录

### Phase 2 工程基础

- 对象存储抽象已完成：本地与 S3 兼容后端共用读写/列表接口，文件下载同时支持两种后端；已用真实 MinIO 验证上传、列表、下载与导出链路。
- 内容日历已完成：后端按时间范围聚合任务，前端提供月视图。
- pgvector 记忆检索已完成：数据库镜像切换到 `pgvector/pgvector:pg16`，新增 1024 维向量列与 HNSW 余弦索引；写入时生成向量，检索失败回退权重排序，并提供 `make embed-backfill` 回填命令。
- 媒体技能已完成：`short-video` 与 `tts-voiceover` 产出 MP4/MP3/SRT，项目媒体接口导入存储并生成内容版本，前端提供生成表单与鉴权预览；生成改为 arq 后台任务 + SSE 订阅，失败可重试，配音在 LLM 限流时降级为原始稿合成。
- 真实 LLM（千问）与公众号草稿创建已在本地完成冒烟；真实短视频链路（千问分镜 + edge-tts + ffmpeg + 存储 + 预览）已通过验收。COS 等其他 S3 兼容存储尚未逐家联调，生产部署前需按环境复核。

### Phase 3 多租户 SaaS 基础

- **租户生命周期**：新增 `tenants` 表与平台管理员权限位；平台管理员可创建/改名/停用/启用/删除租户，创建时同步开通 owner 账号并返回一次性临时密码。不提供公开注册。删除租户需输入租户标识确认（无需先停用），会清空该租户的业务数据，且不能删除自己所在的租户。
- **四级角色**：`viewer < editor < admin < owner`。viewer 只读；editor 可创作、跑技能、生成媒体、导入数据、导出与创建发布任务；admin 可管理发布账号、审核/执行/排期发布、管理模型设置；owner 可管理成员与租户信息。平台管理员与业务角色解耦，即使角色为 viewer 仍可管理租户。
- **成员管理**：owner 可创建成员、改角色、停用/启用/永久删除；临时密码只返回一次，首次登录强制改密；最后一名 owner 不可被降级或停用，不能修改自己的角色或停用自己。永久删除只允许对已停用成员执行，且不能删除自己。
- **会话失效**：JWT 增加 `ver` 声明并与 `users.token_version` 比对；改密、改角色、停用用户、停用租户都会使旧 token 立即失效。
- **审计**：新增 `audit_logs` 表，记录登录、改密、成员、租户、发布账号、模型提供商、技能启停、发布与媒体事件；审计按租户隔离、只追加，`password`/`token`/`secret`/`api_key` 等字段写库前脱敏。
- **登录限流**：同一邮箱与同一 IP 双维度计数，默认 5 次 / 20 次每 5 分钟；计数存放在 Redis，多实例共享，超限返回 `429 too_many_attempts` 与 `Retry-After`；Redis 不可用时放行登录，只记录错误日志。
- **强制首次改密**：`must_change_password` 为真时，除 `/api/auth/me` 与 `/api/auth/change-password` 外的业务接口统一返回 `403 password_change_required`，不再依赖前端拦截。
- **并发保护**：成员变更在统计 owner 前锁定租户行（`SELECT ... FOR UPDATE`），避免两个并发降级同时通过“最后一名 owner”校验。
- **审计归档**：worker 每天 03:15 把超过 `AUDIT_RETENTION_DAYS`（默认 180 天，`<=0` 关闭）的审计日志按批导出为 NDJSON 到对象存储 `_audit_archive` 命名空间后再删除；先归档后删除，失败保留数据等待次日重试。
- **前端**：新增 `/change-password`、`/team`、`/audit`、`/tenants`；导航按角色过滤，只读角色的写入表单与按钮隐藏。

升级现有数据库执行 `make migrate`。迁移会插入默认租户、把原管理员回填为 `owner` 并删除 `users.is_admin`；首次启动时 `ensure_admin` 将首位管理员提升为平台管理员。所有旧 token 均失效，升级后需要重新登录。

新增接口：

```text
GET/POST         /api/members
PATCH/DELETE     /api/members/{id}
DELETE           /api/members/{id}/permanent      # 仅限已停用成员
GET/POST         /api/tenants
PATCH            /api/tenants/{id}
DELETE           /api/tenants/{id}                # body 传 {"confirm_slug": "..."}
GET              /api/audit-logs
POST             /api/auth/change-password
GET/POST/PATCH   /api/billing/plans                # 套餐目录与维护（平台管理员）
PATCH            /api/billing/tenants/{id}/plan    # 指派套餐（平台管理员）
GET              /api/billing/plan|usage|statements # 租户套餐、用量与账单
GET              /api/billing/platform/usage       # 跨租户用量（平台管理员）
POST             /api/billing/platform/statements/{tenant_id}/{period}/close|reopen
```

Phase 3/4 已知限制：一人一租户；无公开注册与在线支付（套餐、计量与账单已交付，关账由平台管理员手工触发）；审计 IP 只取直连地址（不信任 `X-Forwarded-For`）；登录限流依赖 Redis，单机部署下 Redis 故障期间限流暂时失效。

## 13. 已知限制与约定

- 发布默认人工审核；LLM 不直接触发发布。
- 平台密钥仅加密存储，接口只返回掩码。
- 公众号账号的 `meta`（封面素材 ID、作者、评论设置）仅在创建授权时写入，之后只能重命名或更新 AppID/AppSecret；需要调整 `meta` 时请停用后重新授权。
- 停用账号会立即销毁加密凭据且不可恢复；已有发布任务仍保留，但再次执行会因账号不可用而失败。

### 13.1 删除语义

- `DELETE /api/projects/{id}`：删除项目并级联删除其内容、版本、媒体与数据快照，审计记录 `project.delete`。
- `DELETE /api/contents/{id}`：删除单条内容并级联删除版本、快照与发布任务，审计记录 `content.delete`。
- `DELETE /api/profiles/{id}`：删除账号画像并级联删除其记忆；引用该画像的项目保留，`profile_id` 置空。审计记录 `profile.delete`。
- `DELETE /api/accounts/{id}/permanent`：仅 admin 及以上；账号须已停用，且没有发布记录，否则返回 409。审计记录 `account.delete`。
- `DELETE /api/members/{id}/permanent`：仅 owner；成员须已停用，不能删除自己，也不能删除最后一名 owner。审计记录 `member.delete`。
- `DELETE /api/tenants/{id}`：仅平台管理员；提交 `{"confirm_slug": "<租户标识>"}` 即可删除（无需先停用），不能删除自己所在租户。会按表清理该租户全部业务数据（成员、项目、内容、媒体、账号、密钥、审计、计费账单 `billing_statements` 等）后删除租户本身，审计记录写入操作者所属租户。
- `DELETE /api/workflows/{id}`：admin 及以上；软归档，从列表隐藏但保留运行历史与审计（`workflow.update`，`archived: true`）；存在活跃运行时返回 409 `workflow_run_active`。
- `DELETE /api/agent/runs/{id}`：仅限已结束（成功/失败/取消）的运行，创建人本人或 admin 及以上；级联删除步骤、审批、团队运行与黑板记录，审计记录 `agent.run.delete`。
- 删除只清理数据库记录，不回收对象存储中的文件；需要节省存储时另行清理 `outputs/` 或存储桶。
- 产物写入 `outputs/<project_id>/`（项目内容）或 `outputs/adhoc/<tenant_id>/<run>/`（技能与对话临时产物），不进版本库。
- 后处理脚本以独立子进程运行，初始工作目录设为技能目录，环境变量白名单、默认 30 秒超时、无 shell；这不是 OS 级隔离，多租户生产环境应把执行放到容器或沙箱（见 [skills/README.md](../skills/README.md) 的治理清单）。
- 流式预览接口 `/api/skills/{id}/stream` 不写审计、不做输出校验与后处理；需要完整审计时使用非流式接口。

### 13.2 计费与月初对账

- 账期按北京时间（UTC+8）自然月切分，`period` 形如 `2026-11`；当前月只做实时预览，已结束月份才允许关账。
- 每月初在「账单」页核对上月用量后，由平台管理员关闭上一个北京月份账单；关账金额 = 套餐月费 + 各计费维度超额费用。
- 关账前删除技能运行、媒体任务等源数据会改变该月用量与预计金额；关账后账单写入套餐与用量快照，源数据删除、套餐改价都不再影响已关账金额。
- 已关账账单不可直接修改；需要按最新源数据重算时先「重开」，再重新关账。删除租户会连同其全部账单记录一起清除。

## 14. 对外 API 与密钥

管理员在「系统设置 → 对外 API 密钥」签发租户级密钥，供外部脚本或内部系统调用 Agent 与工作流。

- 明文仅在创建响应中出现一次，关闭提示后无法再次查看；数据库只保存 sha256 摘要，泄露数据库也无法还原密钥。
- 密钥绑定租户与创建者。调用以创建者身份执行，继承其角色、每用户并发限制、租户策略与配额。
- 创建者被停用、角色降级或租户停用后，密钥立即被拒绝。
- 吊销不可恢复；如需继续调用请重新签发。

### 14.1 权限范围

| 范围 | 能力 |
| --- | --- |
| `agent:run` | 创建 Agent 运行（需要创建者角色 ≥ editor） |
| `agent:read` | 读取 Agent 运行详情与步骤 |
| `workflow:run` | 按已发布版本触发工作流（需要创建者角色 ≥ editor） |
| `workflow:read` | 读取工作流运行详情、节点与待审批项 |

### 14.2 认证与接口

请求头二选一：

```http
X-API-Key: nmk_xxxxxxxxxxxxxxxx
Authorization: Bearer nmk_xxxxxxxxxxxxxxxx
```

| 方法 | 路径 | 所需范围 |
| --- | --- | --- |
| POST | `/api/public/agent/runs` | `agent:run` |
| GET | `/api/public/agent/runs/{run_id}` | `agent:read` |
| POST | `/api/public/workflows/{workflow_id}/runs` | `workflow:run` |
| GET | `/api/public/workflow-runs/{run_id}` | `workflow:read` |

创建类接口支持 `Idempotency-Key` 请求头，重复提交返回同一条运行，不会重复入队。

```bash
curl -X POST http://localhost:8000/api/public/agent/runs \
  -H "X-API-Key: $NEWMEDIA_API_KEY" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: weekly-report-2026-11-23" \
  -d '{"goal": "生成本周品牌周报并给出三个选题"}'
```

### 14.3 审计

- 密钥管理写 `api_key.create` / `api_key.revoke`。
- 每次公共接口调用写 `api_key.access`，记录接口、方法、HTTP 状态、密钥前缀与名称；请求体、密钥明文均不进入审计。
- 创建运行仍会额外写 `agent.run.create` / `workflow.run.create`，可在审计页按动作筛选。

## 15. 发布覆盖与多平台分发（publisher-bot）

四个无开放发布接口的平台——小红书（`xiaohongshu`）、视频号（`channels`）、快手（`kuaishou`）、B 站（`bilibili`）——经仓库根目录的 `bot/` 服务以浏览器自动化方式覆盖：机器人用 Playwright Chromium 打开平台创作中心，填好草稿后停在「等待人工确认」，由人在发布页点确认才真正提交。不使用逆向接口、抓包重放或绕过平台限制。

### 15.1 架构与配置

- `bot/` 是独立的 FastAPI 服务（默认 8000 以外端口，编排中为 8090）：`GET /health` 公开，其余接口一律要求 `Authorization: Bearer <BOT_TOKEN>`。`BOT_TOKEN` 未配置时 bot 对非健康检查接口返回 `503 bot_disabled`；后端未配置令牌时返回 `503 bot_not_configured`，bot 不可达时返回 `502 bot_unreachable`（`backend/app/services/bot_client.py` 不回显 URL、令牌或请求体）。
- 后端 api / worker 经 `BOT_URL` 调用 bot（默认 `http://127.0.0.1:8090`，compose 内为 `http://bot:8090`，服务不对外暴露端口）；`BOT_TOKEN` 两端需一致。
- bot 自身目录（`bot/settings.py`）：`BROWSER_PROFILES_DIR`（默认仓库根 `browser-profiles/`，扫码登录后按账号落 `<account_id>.json` 的 storage_state，即登录态 cookie——必须持久化，丢失则需重扫码）；`OUTPUTS_DIR`（默认仓库根 `outputs/`，草稿截图写入 `outputs/bot/<task_id>/screen-1.png`，与后端产物共用 outputs 卷）。
- 媒体与封面路径必须位于 `OUTPUTS_DIR` 内，bot 拒绝目录外的路径（`invalid_media_path`）。

本地运行（依赖装在后端环境里，bot 复用同一 uv 环境）：

```bash
cd backend && uv sync --extra bot      # 安装 playwright
uv run playwright install chromium
BOT_TOKEN=<随机长串> uv run uvicorn bot.main:app --port 8090
```

后端 `.env` 同步写入 `BOT_TOKEN`（`BOT_URL` 默认即本地 8090）。二维码选择器可按平台用 `QR_SELECTOR_<PLATFORM大写>` 环境变量覆盖（如 `QR_SELECTOR_XIAOHONGSHU`）。

生产编排：`docker-compose.yml` 的 `app` profile 已含 `bot` 服务（同后端镜像，镜像内已安装 playwright 与 chromium，见 `backend/Dockerfile`），挂 `outputs` 与 `browser-profiles` 两个卷，`BOT_TOKEN` 从 `.env` 透传。`make docker-up` 一并拉起；健康检查为容器内 `/health`。

### 15.2 扫码登录（Accounts 页「扫码登录」）

每个平台账号上线时扫一次码建立会话：

- 账号页对小红书/视频号/快手/B 站账号点「扫码登录」：后端代理 `POST /api/accounts/{id}/bot-login`（admin），bot 打开平台登录页截图二维码回传展示；前端轮询 `GET /api/accounts/{id}/bot-login/{session_id}`。
- 会话状态机 `pending → scanned → confirmed | expired`，TTL 600 秒（10 分钟）；`confirmed` 时 bot 落盘 storage_state、后端回写 `bot_session` 凭据并置 `browser_enabled`，`expired` 需重新发起。
- 「检查会话」走 `GET /api/accounts/{id}/bot-session`：bot 用已存的登录态打开创作页校验有效性，并同步账号的 `browser_enabled` 标记；平台侧登出后标记自动回落，需重新扫码。

### 15.3 发布语义（awaiting_confirm 与人工确认）

浏览器平台的执行链路与其余平台不同：任务状态 `filling → awaiting_confirm → published | failed | cancelled`。

- 执行任务时 bot 填好平台草稿箱并截图，返回 `awaiting_confirm`——**已进平台草稿箱等待人工确认，尚未真正发布**。后端任务此时状态为 `published` + `bot_state=awaiting_confirm`，发布页展示截图与「确认」按钮。
- 人工点确认走 `POST /api/publish/jobs/{id}/confirm`：bot 在提交前做 **30–120 秒随机延迟**（模拟真人节奏，降低风控风险），然后同账号串行（per-account 锁）提交并抓取平台发布结果（外部 ID 与链接回写）。
- **30 分钟未确认自动取消**：任务转 `cancelled`、释放浏览器上下文并清空正文，需要发布时重新执行。
- 同一账号的填表与提交互不交错；任务终态后仍可查询状态与截图。

### 15.4 每日上限

浏览器平台按租户 × 账号在 24 小时窗口内计数（进入草稿箱即计一次）。上限为租户级系统设置 `publish_daily_limit`，默认 5，admin 在系统设置中读写（`GET/PUT /api/settings/publish-daily-limit`，取值 1–50，变更写审计 `settings.publish_daily_limit`）。超限时执行接口返回 `429 publish_rate_limited`，任务落 `failed`。开放接口类平台不受此上限约束。

### 15.5 一稿多平台分发（Distributions 页）

发布页/项目页可把同一内容一键分发到多个平台账号，生成分发矩阵：`POST /api/distributions` 以内容为源勾选多个（平台 × 账号）目标，逐目标创建独立发布任务；`GET /api/distributions` / `GET /api/distributions/{task_id}` 查看矩阵与各目标进度（浏览器平台目标同样走 awaiting_confirm），`POST /api/distributions/{task_id}/cancel` 取消尚未执行的目标。写入审计 `distribution.create` / `distribution.cancel`。

### 15.6 bot 测试

bot 的 42 个测试在仓库根 `bot/` 下，复用后端 uv 环境提供的 fastapi / pytest / playwright 依赖（浏览器层经 fake backend 注入，不需要真实浏览器）：

```bash
cd backend && uv run pytest ../bot -q
```

## 16. 备份、恢复与告警

生产环境：`81.70.51.191` / `opt/newmedia`（`sudo docker compose`，80 端口由服务器本地 override 提供）。
相关文件：`scripts/backup.sh`、`scripts/restore.sh`、`scripts/newmedia-backup.cron`；所有备份与状态集中在
仓库根 `backups/`（已被 `.gitignore` 忽略，不进入版本库）。

### 16.1 目标与指标

- **RPO**：数据库 24 小时（每日 03:40 Asia/Shanghai 全量备份）；outputs 为 7 天（每周日 04:30 备份，接受一周内的产物丢失）。
- **RTO**：1 小时，按 16.6 的恢复演练与 16.7 的正式恢复流程，在 1 小时内完成临时库校验与正式恢复。
- 备份用于灾难恢复、误删回滚与发版前留档，**不是**跨环境迁移工具：`.env`、密钥与外部平台凭据需另行配置。

### 16.2 备份内容与位置

| 对象 | 产物 | 内容 | 不包含 |
| --- | --- | --- | --- |
| 数据库 | `backups/db/newmedia-<UTC时间戳>.dump` | `pg_dump -Fc` 自定义格式：schema、全部租户业务数据、`alembic_version` | 数据库角色/权限（恢复用 `--no-owner --no-privileges`，角色由镜像初始化提供） |
| outputs | `backups/outputs/outputs-<UTC时间戳>.tar.gz` | `outputs` 卷内 `/data/outputs` 全部文件（项目媒体、技能/对话产物、bot 截图） | `.env`、`browser-profiles` 登录态 |
| 状态 | `backups/last-status.json` | 见下方字段，每次执行覆盖写 | 历史记录（历史在日志里） |

状态文件字段：`status`（`ok|failed`）、`kind`（`db|outputs`）、`file`（产物绝对路径）、`size_bytes`、
`duration_seconds`、`finished_at`（UTC ISO8601）、`error`（成功时为空）。写入方式是先写
`last-status.json.tmp` 再原子替换，容器不会读到半个 JSON。

**不备份的内容**（需要时另行处理）：

- `.env` 与其中所有密钥（`JWT_SECRET`、`MASTER_KEY`、`ALERT_WEBHOOK_URL` 等）：单独走密钥管理，禁止放进备份归档。
- Docker 镜像：由仓库 `backend/Dockerfile` 与 compose 重建，不占备份空间。
- Redis：只承载队列、限流计数与 arq 元数据，丢失后重新入队/重新登录即可，不做持久化备份。
- `browser-profiles` 卷：扫码登录态（cookie），丢失后需在账号页重新扫码（见 15.2）。
- 宿主机 nginx override、TLS 证书：由服务器本地维护，另行备份。

**保留策略**：数据库 14 天、outputs 28 天，超期文件由 `backup.sh` 用
`find -mtime +N -delete` 自动删除；可用 `DB_RETENTION_DAYS` / `OUTPUTS_RETENTION_DAYS` 覆盖。
**状态文件只记录最近一次执行**：周日 outputs 备份失败后，次日数据库备份成功会把状态覆盖回 `ok`；
失败事实仍保留在 `/var/log/newmedia-backup.log` 与当时的 webhook 中，排查时以日志为准。

### 16.3 权限（刻意设计，请勿“修复”）

| 路径 | 权限 | 原因 |
| --- | --- | --- |
| `backups/` | `0755` | 容器内 `appuser`（uid 10001）需要**穿越**该目录读取状态文件；`backup.sh` 每次运行都会 `chmod 755` |
| `backups/last-status.json` | `0644` | api/worker 以只读方式挂载 `./backups:/backups:ro` 并读取状态；内容不含任何凭据 |
| `backups/db/`、`backups/outputs/` | `0700` | 仅 root/部署用户可进入，容器无法穿越 |
| `*.dump`、`*.tar.gz` | `0600` | 备份数据最小可见范围，属主为执行脚本的用户（生产为 root） |

因此 `backups/` 顶层与 `last-status.json` **不能**改回 `0700/0600`：否则 worker 读取状态会得到
`unreadable`，通知中心持续报“备份失败”。反过来，dump/归档也不应放宽到 `0644`。

### 16.4 首次安装（生产，需要 sudo）

```bash
cd /opt/newmedia
sudo mkdir -p backups && sudo chmod 755 backups   # backup.sh 首次运行也会自动设成 755/0700/0644
sudo chmod +x scripts/backup.sh scripts/restore.sh
date   # 确认主机时区：UTC 主机直接使用模板；CST 主机按下方说明改两行
sudo install -m 644 -o root -g root scripts/newmedia-backup.cron /etc/cron.d/newmedia-backup
sudo touch /var/log/newmedia-backup.log
sudo chmod 600 /var/log/newmedia-backup.log
sudo /opt/newmedia/scripts/backup.sh db           # 手动跑一次
cat /opt/newmedia/backups/last-status.json
```

- cron 文件名必须是 `/etc/cron.d/newmedia-backup`：**不能带点**（cron 会忽略 `cron.d` 下含 `.` 的文件），权限 `0644`、属主 `root:root`。
- 模板内的命令写绝对路径 `/opt/newmedia/scripts/backup.sh`，脚本再按自身位置推导仓库根，因此从任何目录执行都正确。
- **UTC 与 CST 主机**：模板按 UTC 主机编排——`40 19 * * *`（= 次日 03:40 CST）与 `30 20 * * 6`（= 周日 04:30 CST）。若 `date` 显示 `CST`/`Asia/Shanghai`，把两行时间改为 `40 3 * * *` 与 `30 4 * * 0`，不要同时改其他字段。
- 修改 `/etc/cron.d/` 后无需重启 cron（cron 会自动重读）；若怀疑未生效可 `sudo systemctl restart cron`。
- 运行依赖：`docker compose`（root 可用）、镜像 `newmedia-migrate` / `newmedia-worker` 已构建、`python3`（写状态文件用）。

### 16.5 手动备份与查看状态

```bash
cd /opt/newmedia
sudo ./scripts/backup.sh db          # 数据库全量
sudo ./scripts/backup.sh outputs     # outputs 归档（会 docker compose run worker）
python3 -c "import json;print(json.load(open('backups/last-status.json')))"
sudo tail -n 50 /var/log/newmedia-backup.log
sudo ls -lh backups/db backups/outputs
```

脚本接受 `db|outputs`，省略参数时默认 `db`，其他值退出码 2。成功输出以 `[backup] <UTC时间> ...完成` 结束，
失败会写 `status=failed`、`error` 字段与退出码，并尝试投递 webhook（见 16.8）。
`outputs` 备份需要 `newmedia-worker` 镜像存在；代码变更后先
`sudo docker compose --profile app build migrate worker`。

### 16.6 恢复演练（建议每月一次，发版后加跑）

```bash
cd /opt/newmedia
sudo ./scripts/restore.sh "$(sudo ls -1 backups/db/*.dump | tail -n1)"
```

脚本行为：还原到临时库 `newmedia_restore_check`（开始时先删残留，`trap EXIT` 保证结束再删）→ 校验
`alembic heads` 只有一个 head 且与临时库 `alembic_version` 一致 → 打印
`tenants/users/projects/contents/publish_jobs` 五行行数 → 要求 `tenants >= 1` → 输出
`恢复演练通过：alembic head=<revision>`。**全程不触碰生产库**，演练后临时库必须不存在：

```bash
docker exec newmedia-db-1 psql -U app -d postgres -tAc \
  "SELECT 1 FROM pg_database WHERE datname='newmedia_restore_check'"   # 应无输出
```

注意：演练使用 `docker compose run migrate` 取当前代码的 head。如果拿很久以前的 dump 演练，版本不一致
属预期（dump 确实落后于代码），应换用最新 dump；不要为此修改 dump 或跳过校验。

### 16.7 正式恢复（故障时，人工执行）

> **破坏性、必须人工执行，脚本不提供、也不得自动化**：恢复会用 dump 覆盖生产库，期间的新写入全部丢失。
> 只有在确认数据库损坏或数据必须回滚时才执行，并先完成第 2 步的现场备份。

1. **停止业务写入**：

   ```bash
   cd /opt/newmedia
   sudo docker compose --profile app stop api worker bot
   ```

2. **保留现场**（成功与否都先做；失败也保留旧库）：

   ```bash
   sudo ./scripts/backup.sh db
   ```

3. **确认安全备份可用**：第 2 步失败（非零退出或 `status=failed`）时禁止继续，先排除磁盘/数据库故障。

   ```bash
   cd /opt/newmedia
   python3 - <<'PY'
   import json, os
   d = json.load(open("backups/last-status.json"))
   assert d["status"] == "ok" and d["kind"] == "db" and d["size_bytes"] > 0, d
   assert os.path.getsize(d["file"]) == d["size_bytes"]
   PY
   ```

   校验不通过（断言失败、文件缺失或大小不符）时同样禁止继续，直到拿到可信的安全备份。

4. **重建并导入**（`DROP DATABASE ... WITH (FORCE)` 会断开现有连接）：

   ```bash
   sudo docker compose exec -T db psql -U app -d postgres -c 'DROP DATABASE newmedia WITH (FORCE)'
   sudo docker compose exec -T db createdb -U app newmedia
   sudo docker compose exec -T db pg_restore -U app -d newmedia --no-owner --no-privileges \
     < backups/db/<目标>.dump
   ```

5. **补齐迁移**（dump 早于当前代码时；已是 head 则无操作，可安全重复）：

   ```bash
   sudo docker compose --profile app run --rm migrate
   ```

6. **启动并验证**：

   ```bash
   sudo docker compose --profile app up -d --wait
   curl -fsS http://127.0.0.1:8010/health
   ```

7. **回归确认**：登录抽查租户/项目/发布任务；重跑 16.6 演练确认 head 与行数符合预期；记录实际耗时是否满足 RTO 1 小时。

`outputs` 的恢复是独立的人工步骤（覆盖同名文件，先确认目标卷状态）：

```bash
cd /opt/newmedia
sudo docker compose --profile app run --rm -T worker sh -c 'tar -xzf - -C /data/outputs' \
  < backups/outputs/outputs-<UTC时间戳>.tar.gz
```

### 16.8 告警

备份有三条互相独立的告警路径：

1. **失败即时 webhook（脚本侧）**：`backup.sh` 失败时读取环境变量或 `.env` 中的 `ALERT_WEBHOOK_URL`，
   3 秒超时 POST，事件名 **`backup_failed`**，体含 `app/event/kind/resource_id/tenant_id/error_code`；
   投递失败只写日志。脚本不会打印 URL 或任何凭据，`last-status.json` 也不含凭据。
2. **每日新鲜度巡检（worker 侧）**：arq cron `backup-freshness` 每天 **05:10 UTC**（13:10 CST）读取
   `/backups/last-status.json`；`finished_at` 超过 `BACKUP_MAX_AGE_HOURS`（默认 26 小时，给每日备份留 2 小时余量）
   或状态非 `ok` 时调用 `report_failure(kind="backup", resource_id="last-status", error_code=<reason>)`：
   累加 Prometheus `newmedia_run_failures_total{kind="backup",code=...}` 并投递 webhook，事件名为
   **`run_failed`**（与应用内 Agent/工作流/媒体失败共用同一通道，用 `kind=backup` 区分）。
   可能的 `reason`：`missing`（状态文件不存在）、`invalid`（JSON 不可解析/缺 `finished_at`）、
   `failed`（最近一次失败）、`stale`（超过 26 小时）、`unreadable`（权限或 IO 读不到）。
3. **通知中心**：平台管理员（且仅平台管理员）在铃铛看到 `kind=ops` 的 error 条目，标题为
   「生产备份未更新」（`missing`/`stale`）或「生产备份失败」（`failed`/`invalid`/`unreadable`），详情说明原因
   （`stale` 时含年龄/阈值），链接到 `/settings`。该条目与巡检使用同一判定（26 小时阈值），但按请求实时读取状态文件，不受 05:10 执行时间限制。

**`backup_failed` 与 `run_failed` 的区别**：前者只由 `backup.sh` 失败产生，带备份类型与产物路径，没有租户，
也不写 Prometheus 指标（指标在应用进程内）；后者是应用运行时统一失败事件，备份新鲜度也走它。
两条都可能到达同一个 webhook，按 `event` 路由：`backup_failed` 立即排查脚本日志，`run_failed` 且
`kind=backup` 说明巡检发现状态异常（常伴随前者的遗漏或 cron 未安装）。

**开关**：上述 worker 巡检与通知中心条目都受 `BACKUP_CHECK_ENABLED` 控制。`docker-compose.yml` 中
`BACKUP_CHECK_ENABLED: ${BACKUP_CHECK_ENABLED:-true}`，生产默认开启；直接 `uv run arq` 的裸环境默认关闭
（`Settings.backup_check_enabled` 默认 `false`）。本地开发不想看到 ops 噪音时：

```bash
# .env 或 shell 中设置
BACKUP_CHECK_ENABLED=false
# compose 环境需要重建 worker 才生效
docker compose --profile app up -d worker
```

关闭后不再有巡检、指标与通知中心条目，但 `backup.sh` 失败时的即时 `backup_failed` webhook 仍然生效；
生产环境不要关闭。

### 16.9 日志与轮转

- cron 每次执行追加 `>> /var/log/newmedia-backup.log 2>&1`，文件 `0600 root:root`。
  每行以 `[backup] <UTC ISO8601> ...` 开头；失败行含退出码，webhook 投递失败也会记一行。
- `last-status.json` 只保留最近一次，跨天追查失败请用日志。
- 日志不会自动轮转，需在宿主机加 logrotate（示例，按需调整周期与份数）：

  ```text
  /var/log/newmedia-backup.log {
      weekly
      rotate 8
      compress
      missingok
      notifempty
      copytruncate
  }
  ```

  `copytruncate` 适配 cron 每次以 `>>` 重新打开文件的用法，无需重启 cron。
- 容器侧细节（`docker compose run` 的输出、db 容器日志）用 `docker compose logs` 查看，不在本文件轮转范围。

### 16.10 故障排查

| 现象 | 检查与处置 |
| --- | --- |
| cron 未执行、没有新 dump | `systemctl status cron`；`sudo tail -n 100 /var/log/newmedia-backup.log`；确认 `/etc/cron.d/newmedia-backup` 权限 `0644 root:root` 且文件名不含点；`date` 核对时区与模板是否匹配 |
| 状态 `missing` | cron 未安装或脚本从未成功运行；确认 `backups/last-status.json` 路径、`BACKUP_STATUS_PATH=/backups/last-status.json` 与挂载 |
| 状态 `invalid` | JSON 被截断/手改；删除后重跑 `sudo ./scripts/backup.sh db`；确认 `python3` 可用（写状态依赖它） |
| 状态 `stale` | `finished_at` 超过 26 小时：cron 停摆、主机时钟漂移或时区错；比对 `date -u` 与 `finished_at` |
| 状态 `failed` | 读 `error` 字段与日志末尾，按具体失败原因（数据库不可达、磁盘满、镜像缺失）处理，修复后手动重跑 |
| 状态 `unreadable`（容器内读不到） | 权限被改回 0700/0600：`chmod 755 backups && chmod 644 backups/last-status.json`；确认 compose 有 `./backups:/backups:ro`，且 api/worker 以 uid 10001 运行 |
| `docker` 未运行 / 连接失败 | `docker compose ps`；启动 Docker daemon 后重跑；cron 环境 PATH 已由模板固定 |
| `permission denied` 读文件或写 backups | 用 `sudo` 执行；确认属主为 root 且 `backups/db` 为 0700；不要把 dump 改成全局可读 |
| 磁盘满、dump 变小/失败 | `df -h`、`du -sh backups/*`；临时降低保留天数或清理旧文件；`pg_dump` 写满会留下 `.tmp`，脚本退出时会清理 |
| `python3: command not found` | 安装 python3；脚本用它写状态文件，缺失会导致失败路径也无法记录状态 |
| pg_dump 失败 | `docker compose ps db`、`docker compose exec -T db pg_isready -U app`；确认 `DB_NAME/DB_USER` 与库名一致 |
| outputs 备份失败 | 确认镜像存在：`docker compose --profile app build worker`；确认 `outputs` 卷已挂载到 worker 的 `/data/outputs` |
| 演练报 alembic 版本不一致 | 用了过旧的 dump；换最新 dump。不要改 dump 或跳过校验；生产恢复后需执行 16.7 第 5 步补迁移 |
| 巡检误报 / 通知中心一直有 ops 告警 | 检查 `last-status.json` 的 `finished_at` 与主机时间；确认挂载 `./backups:/backups:ro` 与 `BACKUP_STATUS_PATH`；确认没有把状态文件权限改小 |
| webhook 未收到 | 检查 `.env` 的 `ALERT_WEBHOOK_URL` 是否为空；用 `curl -fsS -X POST -d '{"event":"test"}' <url>` 验证网络；确认失败发生在脚本内（应用侧事件是 `run_failed`） |

### 16.11 生产上架交接（由用户执行/确认）

仓库内交付完成后，生产机器还需安装 cron 并跑一次手工备份（需 sudo）：

```bash
ssh root@81.70.51.191
cd /opt/newmedia
git pull
sudo mkdir -p backups && sudo chmod 755 backups
sudo chmod +x scripts/backup.sh scripts/restore.sh
date   # UTC 主机直接用模板；CST 主机改两行时间为 40 3 * * * / 30 4 * * 0
sudo install -m 644 -o root -g root scripts/newmedia-backup.cron /etc/cron.d/newmedia-backup
sudo /opt/newmedia/scripts/backup.sh db
sudo /opt/newmedia/scripts/restore.sh "$(sudo ls -1 backups/db/*.dump | tail -n1)"
sudo docker compose --profile app up -d --wait   # 应用新 env 与 mounts
```

确认项：

- `backups/last-status.json` 为 `ok`、`size_bytes` 为正数；`/var/log/newmedia-backup.log` 有对应记录。
- 通知中心（平台管理员）没有新增 ops 告警；`BACKUP_CHECK_ENABLED` 在生产为 `true`。
- `docker inspect newmedia-api-1 --format '{{json .Mounts}}'` 含 `/backups`，且容器内可读：
  `docker compose --profile app exec -T api cat /backups/last-status.json`。
- 演练以「恢复演练通过」结束，且 `newmedia_restore_check` 已删除。
