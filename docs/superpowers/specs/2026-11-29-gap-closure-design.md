# 短板补齐（Gap Closure）设计文档

日期：2026-11-29
分支：`phase-3-saas-foundation`
前置：`docs/superpowers/plans/2026-11-29-oss-inspired-upgrade.md`（四模块已交付未提交）

## 1. 背景与目标

OSS 对标升级交付后，系统仍存在六项短板。本文档给出补齐方案：把「能发的平台」做宽、把「发完之后的数据」接回来、把「选题来源」做稳、把「公众号排版」做深、把「图片」从排版升级到生成，并清掉遗留小债。

目标状态：

- 一次创作可分发到公众号 + 抖音/头条/百家号（官方 API）+ 小红书/视频号/快手（浏览器自动化，人工确认），并在一个视图看到各平台进度。
- 发布效果数据自动回收（公众号）或半自动导入（其余平台），复盘闭环不再依赖手工整理 CSV。
- 热榜来源在上游反爬时可见地降级而不是静默变空。
- 公众号排版支持主题库、租户自定义主题、图床上传与一键草稿回写。
- 封面可由 AI 生成并叠字，直接进入发布链路。

## 2. 范围与非目标

**范围**：小债清理、数据回收（CSV 增强 + 公众号数据接口）、公众号深度、热榜稳定性、发布覆盖与多平台分发（含浏览器自动化）、AI 封面/配图。

**非目标（显式不做，含取舍理由）**：

- **代理池**：热榜反爬不通过代理池绕过。理由：运维成本高、IP 质量不可控、有合规风险；改用可选 Cookie + 备选接口 + 聚合源。
- **无人值守自动发布**：浏览器自动化通道一律停在提交前，需人工确认。理由：账号风控与误发不可逆。
- **Excel（.xlsx）导入**：批次 1 只做 CSV/TSV，避免新增解析依赖；平台导出的 Excel 可另存为 CSV。
- **无权限平台的官方 API**：抖音/头条/B站/小红书开放平台的数据与发布接口需要资质，未取得前不写死对接，只保留适配器接口位。
- **飞书/钉钉/企微推送**：仍留作后续，与本方案无耦合。
- **小红书开放平台自动发布**：需要企业资质与内容发布权限，当前不具备；由浏览器自动化通道替代，接口层保持可切换。

## 3. 已确认决策

| 决策点 | 选择 |
|---|---|
| 无开放平台发布能力的平台 | 浏览器自动化为主（扫码登录一次、会话持久化、人工确认后提交） |
| 平台资质现状 | 公众号已认证（可用素材上传与数据统计接口）；其余平台无 API 权限 |
| 自动发布安全底线 | 人工确认后发布，不做无人值守 |
| AI 图像能力 | 千问图像（DashScope wanx / qwen-image），Key 由用户提供 |

## 4. 总体架构

三条通道，共用现有 `publish_jobs` 状态机与审计：

```
内容版本 ──┬─→ 官方 API 通道（公众号/抖音/头条/百家号）→ 平台
           │
           ├─→ 浏览器自动化通道 ──HTTP──> publisher-bot（Playwright，独立容器）
           │                              ├─ 会话卷 browser-profiles（storage_state）
           │                              └─ 两段式：填好停在提交前 → 系统确认 → 提交 → 截图
           │
           └─→ 导出包通道（无自动化能力的平台）

数据回流 ──┬─→ 公众号数据接口（认证账号，定时）─┐
           └─→ CSV 导入（列映射模板 + 预览校验）─┴─→ analytics_snapshots → 复盘/洞察
```

新增服务 `publisher-bot`（目录 `bot/`，FastAPI + Playwright，独立镜像）：Chromium 依赖与 api/worker 隔离，可单独重启与扩容；只监听内网 `127.0.0.1:8090`，用共享 `BOT_TOKEN` 鉴权；共享 `outputs` 卷用于取素材与写截图。

其余模块都在现有 api/worker/web 内扩展，不新增服务。

## 5. 模块设计

### A. 小债清理（批次 1）

**A1 运行历史归档**

- `WorkflowRun` 增加 `archived_at: datetime | None`（索引 `(tenant_id, archived_at)`）。助理运行（`AgentRun`，含团队运行）已有硬删除接口，语义保持不变。
- 接口：`POST /workflow-runs/{id}/archive`、`DELETE /workflow-runs/{id}/archive`；权限 `editor_access` 且（`triggered_by == user.id` 或 `role ∈ {admin, owner}`）；仅终态运行可归档，否则 409 `workflow_run_active`。
- 列表：`GET /workflows/{id}/runs` 增加 `include_archived: bool = False`，默认过滤 `archived_at IS NULL`；`WorkflowRunOut` 增加 `archived_at`。
- 前端：运行详情页（`WorkflowRunDetail.tsx`）头部提供「归档/取消归档」，沿用助理运行删除的确认交互。当前没有工作流运行列表页（列表页只显示 `last_run` 摘要），批次 1 不新增列表页；`include_archived` 只服务 API 与后续消费者。审计 `workflow.run.archive` / `workflow.run.unarchive`。
- 不硬删运行：运行是审计与用量计费的证据链。

**A2 选题驳回自动清理**

- `TopicIdea` 增加 `source_run_id: uuid | None`（索引）。`topic.create` 工具写入 `uuid.UUID(ctx.run_id)`：工作流工具节点的 `ctx.run_id` 是 `WorkflowRun.id`（`engine.py:1313`），Agent 子运行的是 `AgentRun.id`（`runtime.py:709`），两种都要能被回收，与既有 `meta.agent_key` 回放守卫并存。
- 新服务函数 `app/services/topics.py:cleanup_run_topics(session, *, run_id, tenant_id) -> int`：删除 `source_run_id ∈ {run_id} ∪ {AgentRun.id WHERE AgentRun.workflow_run_id == run_id}` 且 `project_id IS NULL` 的行；已转项目的选题是人工成果，一律保留。不按 `status` 过滤——`topic.create` 写入的是 `selected`，`status` 无法区分「机器生成」与「人工挑选」。
- 挂钩点：`lifecycle.fail_waiting_run`（审批驳回终结挂起运行）、`lifecycle.cancel_run`（用户取消）、`engine._agent_failed` 的 `approval_rejected` 分支；清理条数只写入审计 `topic.cleanup` 的 detail（`{"deleted": n, "reason": ...}`），不回写 `run.result`——这些路径的运行行已在条件更新中改写，再写一次会与并发终态竞争。
- 效果：`hot_topic_launch` 的「确认选题角度」被驳回后，选题池不再残留机器生成的建议。

**A3 剪贴板复制降级**

- `PlatformPreview` 复制按钮在 `!window.isSecureContext || !navigator.clipboard?.write` 时不再静默失败：`copyState` 增加 `"unsupported"`，展示「当前环境不支持自动复制」+「显示 HTML 源码」按钮，点开 textarea 并自动全选，附「全选文本」按钮。
- 现有 `clipboard.write` → `execCommand` 两级路径保留；失败文案区分「复制失败」与「环境不支持」。

**A4 发布页正文拉取失败重试**

- `Publish.tsx` 的 `previewBodies` 由 `Record<string, string>` 改为 `Record<string, {status: "loading"|"ok"|"error"; body: string}>`；失败不再缓存空串，展示 `InlineError` + 「重试」按钮重新拉取最新版本正文。

### B. 数据回收

**B1 CSV 导入增强（批次 1）**

现状：`POST /analytics/import` 只接受固定表头 `content_id,platform,captured_at,views,likes,comments,shares,saves,followers_delta`（`app/services/analytics.py:REQUIRED_COLUMNS/METRIC_FIELDS`），平台导出的 CSV 无法直接用。

- 新表 `analytics_import_profiles`（`TenantScoped`）：`name(50)`、`platform(32)`、`mappings` JSONB（源列名 → 目标字段，目标字段限定 `content_id|external_id|title|captured_at|views|likes|comments|shares|saves|followers_delta`）、`is_default: bool`；唯一约束 `(tenant_id, platform, name)`。
- 内容解析：无 `content_id` 时依次尝试 `external_id`（匹配 `PublishJob.external_id`）→ `title`（租户内 `Content` 精确匹配，忽略首尾空白）；都匹配不到则该行报错「找不到对应内容」。
- 新接口 `POST /analytics/import/preview`（`editor_access`）：入参 CSV + `profile_id?`，返回 `{rows_total, rows_valid, rows_invalid, errors[:100], sample[:10]}`，不落库。
- `POST /analytics/import` 增加 `profile_id?` 与 `dry_run: bool = false`；映射后走既有校验（日期格式、指标非负整数、NUL/控制字符、平台一致性、5MB 上限）与既有 upsert 冲突更新，保持错误行格式 `第 N 行：原因`。
- 映射模板 CRUD：`GET/POST/PATCH/DELETE /analytics/import-profiles`；写操作 `record_best_effort` 审计 `analytics.import_profile.*`；detail 不含 CSV 内容。
- 前端：Analytics 页导入区改为「选择模板 → 上传 → 预览校验（显示有效/无效行数与错误）→ 确认导入」，并可把当前映射存为模板。

**B2 公众号数据自动回收（批次 2）**

- 新服务 `app/services/wechat_metrics.py`：`fetch_article_summary(token, begin, end)`（`datacube/getarticlesummary`）、`fetch_article_total(token, begin, end)`（`datacube/getarticletotal`）。字段映射固定为模块常量 `WECHAT_METRIC_MAP` 并被单测锁定：`int_page_read_user→views`、`like_user→likes`、`share_user→shares`、`add_to_fav_user→saves`。
- 公众号数据接口没有评论数与粉丝增量口径，因此回收走「按字段合并」的 upsert：只更新 `views/likes/shares/saves`，同键已存在行的 `comments/followers_delta` 保留原值（不被清零），新插入行这两项写 0；`raw` 记 `{"source": "wechat_api", "msgid": ...}` 以区分 CSV 导入。合并语义由服务层实现并单测覆盖，不复用 CSV 导入的全字段 upsert。
- 文章关联：系统只创建公众号草稿、由用户在公众号后台发布，因此拿不到 `msgid`，无法用外部 ID 直连。关联按「文章标题 + 发布日期」在租户内匹配 `Content`（标题精确、忽略首尾空白）：唯一命中则自动关联；多义或无命中进入「未匹配文章」列表（通知 kind `metrics_unmatched`，Analytics 页可查看），由人工指派到某个内容后补写快照。指派动作写审计 `analytics.metrics.assign`。
- 定时任务 `metrics-refresh`：`cron(refresh_metrics_job, hour=22, minute=10, job_id="metrics-refresh")`（arq cron 走 UTC，等于北京时间次日 06:10），拉取近 7 天；按租户遍历 `platform='wechat'` 且 `status='active'` 的账号；`access_token` 复用 `app/publish/wechat.py:_token` 的稳定 token 逻辑。
- 新表 `analytics_unmatched_articles`（`TenantScoped`）：`platform(32)`、`title(300)`、`published_at(date)`、`metrics` JSONB、`account_id(uuid, nullable)`、`resolved_content_id(uuid, nullable)`、`resolved_at/resolved_by`；唯一约束 `(tenant_id, platform, title, published_at)` 保证重复回收不产生重复条目。
- 权限不足（如 `errcode` 48001/61023）：把账号 `meta.metrics_capability` 置为 `unavailable`，停止后续重试并通知一次；恢复由用户在账号设置里手动重测。
- 回收成功后触发既有复盘建议链路（`app/services/analytics.py` 洞察 + 通知），不重复实现复盘。

### C. 公众号深度（批次 2）

- **主题库**：`web/src/wechatThemes.ts` 内置 6 套主题（默认、极简、科技、文艺、学术、海报），每套是排版 token（正文字号/行高/颜色、标题样式、引用块、代码块、图片圆角、段间距）；`markdownToWechat(markdown, theme?)` 扩展签名并保持默认行为不变；`PlatformPreview` 增加主题下拉与实时预览。纯前端，无新依赖。
- **自定义主题**：新表 `wechat_themes`（`TenantScoped`）：`name(50)`、`tokens` JSONB、`is_active: bool`；唯一 `(tenant_id, name)`。token 键白名单（`fontSize,lineHeight,color,headingColor,blockquoteBg,codeBg,imageRadius,sectionPadding`），值必须匹配安全正则（数字+单位、`#rrggbb`/`#rgb`、`rgba()`），拒绝 `expression(`、`javascript:`、`url(`、`;`。API CRUD + 校验单测；写操作审计。
- **图床上传**：`app/services/wechat_media.py:upload_image(client, token, path) -> {media_id, url}` 调 `cgi-bin/material/add_material?type=image`；发布/建草稿前把正文中的外链与本地图片按内容 hash 去重上传并替换 URL，失败保留原图并在结果里列出未替换项。凭据缺失时报 `PublishConfigError`，不消耗发布尝试次数。
- **草稿回写**：`POST /publish/jobs/{id}/wechat-draft`（`editor_access`，body `{theme_id?}`）→ 后端按指定主题（缺省用内置默认主题）从内容版本的 Markdown 重新生成排版 HTML，保证结果可复现、与前端所见一致 → 上传封面得 `thumb_media_id` → 调既有 `draft/add`；成功写 `PublishJob.external_id` 与审计 `publish.wechat.draft`。

### D. 热榜稳定性（批次 3）

- **抓取层**：`app/services/trends.py` 每来源支持多端点候选与统一 `_fetch_with_fallback`：修正 UA / `Referer` / `Accept-Language`；可选 Cookie 环境变量 `TRENDS_WEIBO_COOKIE`、`TRENDS_ZHIHU_COOKIE`（只进请求头，绝不写日志/审计/响应）；每来源最多 2 次指数退避重试；单来源失败只跳过并记日志（保持现有行为）。
- **来源健康度**：新表 `trend_source_health`（非租户，`platform` 唯一）：`last_success_at`、`consecutive_failures`、`last_status`、`last_error_code`、`updated_at`；`GET /trends/sources` 返回；选题页顶部展示每源徽标（正常/降级/失败 + 最近成功时间）；连续失败 ≥3 触发一次性通知（kind `trend_source`），恢复成功后清零并发一次恢复通知。
- **可选聚合源**：`TRENDS_AGGREGATOR_URL` + `TRENDS_AGGREGATOR_TOKEN` 配置后启用 `parse_aggregator`，把第三方热榜/RSSHub JSON 归一化为 `TrendRecord`（platform 用来源标记，`external_id` 加前缀避免与官方源冲突）；默认不启用。
- **不做代理池**（见 §2）。

### E. 发布覆盖与多平台分发（批次 4）

**E1 publisher-bot 服务**

- 目录 `bot/`：FastAPI 应用 + Playwright（Chromium headless，`--disable-blink-features=AutomationControlled` 等常规反检测配置不做规避风控的伪装，只保证正常渲染）。
- 接口（全部要求 `Authorization: Bearer $BOT_TOKEN`）：
  - `GET /health`
  - `POST /sessions/{platform}/login`：打开登录页，返回 `{session_id, qr_png_base64}`；`GET /sessions/{platform}/login/{session_id}` 轮询扫码状态；成功后把 `storage_state` 落到 `browser-profiles/{account_id}.json`。
  - `GET /sessions/{platform}/{account_id}`：会话有效性检查（打开创作中心判定是否登录）。
  - `POST /publish`：入参 `{task_id, platform, account_id, mode: "draft"|"confirm", content:{title, body_html|body_text, media:[绝对路径], cover, tags, category}}`；bot 填好内容后停在提交前，返回 `{state: "awaiting_confirm", screenshot}`。
  - `POST /publish/{task_id}/confirm`：提交并回传 `{state:"published"|"failed", external_id, url, screenshot}`。
  - `GET /publish/{task_id}`：状态与截图路径查询。
- 生命周期：`awaiting_confirm` 任务 30 分钟未确认自动取消并释放浏览器上下文；单账号串行（同一 `account_id` 同时只跑一个任务）；截图写 `outputs/bot/{task_id}/`，通过既有 outputs 相对路径规则暴露给前端。
- 安全：bot 不落库正文，任务结束即清；日志不含 Cookie/token；截图前遮蔽可能的账号敏感区域不做特殊处理，但截图仅保存在租户 outputs 下并按租户鉴权访问。

**E2 worker 侧适配器**

- `app/publish/browser.py:BrowserAdapter` 实现 `PublisherAdapter` 协议，`capability="auto_publish"`，`publish()` 只创建 bot 任务并返回 `state=awaiting_confirm` 的 `PublishResult(external_id=task_id)`；新增 `POST /publish/jobs/{id}/confirm`（`editor_access`，且遵循现有审批门禁）触发 bot confirm。
- `app/publish/registry.py`：`xiaohongshu`(note)、`channels`(video)、`kuaishou`(video)、`bilibili`(video) 的能力从 `pending` 改为 `auto_publish`，但**仅在账号开启 `browser_enabled` 且 bot 会话有效时**可执行；否则执行接口按现有能力门禁返回 `platform_not_supported`。凭据字段改为 `bot_session`（非 secret，展示会话到期时间）。
- 账号设置新增开关 `browser_enabled`（默认 false）与会话管理入口（扫码、查看到期、重新登录）。

**E3 多平台分发（Wechatsync 式）**

- 新表 `distribution_tasks`（`TenantScoped`）：`content_id`、`content_version`、`title`、`status`（`draft|running|partial|succeeded|failed|cancelled`）、`created_by`、`summary` JSONB；`distribution_targets`：`task_id`、`platform`、`account_id`、`job_id`（→ `publish_jobs`）、`status`、`error_code`。
- `POST /distributions`（`editor_access`）：一次为一个内容版本创建 N 个 `PublishJob`（复用既有发布前检查、审批、排期与状态机），返回聚合任务；`GET /distributions`、`GET /distributions/{id}` 提供进度矩阵；`POST /distributions/{id}/cancel` 取消未开始的目标。
- 前端：发布页新增「一键多平台分发」入口（选择内容版本 + 目标账号 + 各平台模式），以及分发进度矩阵视图（行=平台账号，列=检查/草稿/审批/发布/数据）。
- 风控：每账号每日自动发布上限（默认 5，可在设置里改）、任务间随机延迟 30–120s、失败即停并保留截图、全部动作写审计。

### F. AI 封面与配图（批次 5）

- **设置**：系统设置新增「图像模型」区块（`provider=dashscope`、`base_url`、`api_key`、`model`），复用现有 LLM 提供商的加密存储与只写不回显约定；未配置时相关入口禁用并提示。
- **服务**：`app/services/imagegen.py:generate_image(prompt, *, size, negative_prompt?) -> {path, width, height}`；DashScope 图像为异步任务（提交 → 轮询 → 下载），超时 180s，重试 2 次；错误分类 `image_quota_exceeded`、`image_content_rejected`、`image_timeout`，映射到既有 `AppError` 体系；下载图写入 outputs 并按租户鉴权访问。
- **技能**：新增 `cover-image` 技能（`skills/cover-image/`）：inputs `{title, subtitle?, style, ratio}`，`ratio` 预设 `wechat_cover(900x383)`、`xhs_first(1080x1440)`、`video_cover(1280x720)`；LLM 生成图像描述后调用 imagegen，postprocess 用 Pillow 叠标题/副标题/品牌角标（复用 xhs-cards 的字体与排版基础设施，镜像已内置 Noto CJK）。
- **接入**：项目媒体页与发布页提供「生成封面」；生成结果通过既有 `MediaTask` 管线入库为 `image` 类型媒体；公众号场景在发布/建草稿前自动走 C 模块的素材上传拿 `thumb_media_id`。
- **计费**：图像生成次数并入现有用量聚合（媒体用量指标），账单分项可见。

## 6. 数据模型与迁移

新增/变更（迁移链续在 `b2c3d4e5f6a7` 之后，保持单头）：

| 迁移 | 变更 |
|---|---|
| 批次 1 | `workflow_runs.archived_at`（+索引）；`topic_ideas.source_run_id`（+索引）；新表 `analytics_import_profiles` |
| 批次 2 | 新表 `wechat_themes`、`analytics_unmatched_articles`；`platform_accounts.meta` 增加 `metrics_capability`（JSON 内，无需迁移） |
| 批次 3 | 新表 `trend_source_health`（非租户） |
| 批次 4 | 新表 `distribution_tasks`、`distribution_targets`；`platform_accounts.meta.browser_enabled`（JSON 内） |
| 批次 5 | 无（设置项走现有 settings 存储） |

所有业务表继承 `TenantScoped`（`trend_source_health` 例外，属全局运行状态），并按既有约定补两租户隔离测试。

## 7. 接口清单

| 批次 | 方法与路径 | 权限 |
|---|---|---|
| 1 | `POST/DELETE /workflow-runs/{id}/archive` | editor + 归属校验 |
| 1 | `GET /workflows/{id}/runs?include_archived=` | viewer |
| 1 | `POST /analytics/import/preview` | editor |
| 1 | `POST /analytics/import?profile_id=&dry_run=` | editor |
| 1 | `GET/POST/PATCH/DELETE /analytics/import-profiles` | viewer / editor |
| 2 | `POST /publish/jobs/{id}/wechat-draft` | editor |
| 2 | `GET/POST/PATCH/DELETE /wechat-themes` | viewer / editor |
| 2 | `POST /accounts/{id}/metrics-test` | admin |
| 2 | `GET /analytics/unmatched`、`POST /analytics/unmatched/{id}/assign` | viewer / editor |
| 3 | `GET /trends/sources` | viewer |
| 4 | `POST /publish/jobs/{id}/confirm` | editor |
| 4 | `POST/GET /distributions`、`GET /distributions/{id}`、`POST /distributions/{id}/cancel` | editor / viewer |
| 4 | `POST /accounts/{id}/bot-session/login`、`GET /accounts/{id}/bot-session` | admin |
| 5 | `POST /media/image-cover`（复用媒体任务） | editor |

bot 内部接口（`127.0.0.1:8090`，`BOT_TOKEN`）：`/health`、`/sessions/*`、`/publish*`。

## 8. 错误处理与安全

- 凭据、Cookie、access_token、BOT_TOKEN 只存加密字段或环境变量；绝不写入日志、审计 detail、HTTP 响应体（沿用现有脱敏约定）。
- 外部调用统一分类错误：配置缺失 → `PublishConfigError`/`config_missing`（不消耗尝试次数）；上游 4xx/5xx → 可重试或降级；内容审核拒绝 → 终态并提示。
- 浏览器自动化：默认关闭、账号级开关、人工确认、每日上限、随机延迟、失败截图、单账号串行、会话过期显式报错 `browser_session_expired`。
- 所有写操作 `record`（同事务）或 `record_best_effort`（提交后）；跨租户访问一律 404。
- 自定义主题与排版 HTML 继续走白名单 + DOMPurify 双层清洗（批次 2 不放松现有规则）。

## 9. 测试策略

- 外部 HTTP 一律用 `respx` 打桩（热榜、公众号数据接口、DashScope）；bot 侧对 worker 用 `respx` 打桩，bot 自身的浏览器行为不进 CI，由人工在真实账号上验收一次。
- 每个新表补两租户隔离测试；每个新接口补权限与归属校验测试（viewer 只读、editor 写、admin/owner 越权可见）。
- 前端纯函数（映射模板解析、主题 token 校验、进度矩阵聚合）走 vitest node 环境；不新增前端依赖。
- 每批次收尾跑全量：`uv run pytest -q`、`uv run ruff check .`、`npm test -- --run`、`npm run build`，并做浏览器验收。

## 10. 批次划分与验收标准

| 批次 | 内容 | 验收标准 |
|---|---|---|
| 1 | A1–A4 小债 + B1 CSV 导入增强 | 工作流运行可归档且默认隐藏；驳回 `hot_topic_launch` 后选题池无残留；非安全上下文下复制有可用回退；发布页正文失败可重试；平台导出 CSV 经模板映射后预览校验并成功入库 |
| 2 | B2 公众号数据回收 + C 公众号深度 | 真实认证公众号拉近 7 天数据并回填快照、洞察与复盘可用；6 套主题预览正确；自定义主题通过白名单校验；正文图片上传替换；一键生成公众号草稿成功 |
| 3 | D 热榜稳定性 | 三源在 403/401 下降级且来源健康度可见、通知只发一次；配置 Cookie 后微博/知乎恢复；聚合源开关可用 |
| 4 | E 发布覆盖与分发 | 扫码建立小红书会话；一条内容分发到 ≥2 个平台并停在提交前；人工确认后真实发布成功并回传链接与截图；进度矩阵正确；每日上限与延迟生效 |
| 5 | F AI 封面 | 用真实 Key 生成三种比例封面并叠字；封面进入项目媒体与发布链路；公众号场景自动取得 `thumb_media_id`；用量计入账单 |

每批次各自出实施计划，按 SDD（子代理逐任务 + 任务审查 + 终审）连续执行。

## 11. 配置与运维

新增环境变量（`.env` 由用户维护，实施时只更新 `.env.example` 与文档，不改 `.env`）：

- `BOT_URL`、`BOT_TOKEN`（批次 4）
- `TRENDS_WEIBO_COOKIE`、`TRENDS_ZHIHU_COOKIE`、`TRENDS_AGGREGATOR_URL`、`TRENDS_AGGREGATOR_TOKEN`（批次 3，均可选）

compose：批次 4 新增 `bot` service（`--profile app`）、`browser-profiles` 卷、共享 `outputs` 卷；bot 只绑 `127.0.0.1:8090`，不经 nginx 暴露。生产更新沿用 `docker compose --profile app build api worker && docker compose --profile app up -d --wait`，批次 4 起追加 `bot`；迁移走 `migrate` profile；worker 必须重启才能加载新定时任务。

## 12. 风险与合规

| 风险 | 缓解 |
|---|---|
| 浏览器自动化可能违反平台条款、触发账号风控 | 默认关闭 + 账号级开关 + 人工确认 + 每日上限 + 随机延迟 + 失败截图；文档明确风险自担；不做反检测伪装 |
| 会话过期导致发布失败 | 会话有效性预检 + `browser_session_expired` 显式错误 + 通知重新扫码 |
| 公众号数据接口权限不足 | 预检接口 + `metrics_capability=unavailable` 停止重试 + 一次性通知 |
| 公众号文章按标题匹配产生歧义或错配 | 只有唯一命中才自动关联；多义/无命中进未匹配列表由人工指派；指派写审计且可追溯 |
| 上游热榜反爬升级 | 多端点候选 + 可选 Cookie + 聚合源 + 来源健康度可见 |
| 图像内容被审核拒绝 | 明确错误码与用户提示，不重试消耗额度；保留提示词审计（不含密钥） |
| CSV 映射错配导致数据污染 | 预览校验先行、错误行不落库、upsert 幂等、导入写审计 |

## 13. 待用户提供

- DashScope 图像 API Key（批次 5 开始前）。
- 批次 4 上线时，小红书 / 视频号 / 快手（及 B站，如走自动化）各扫一次码建立会话。
- 公众号 AppID/AppSecret 已配置且账号已认证（已确认）。
