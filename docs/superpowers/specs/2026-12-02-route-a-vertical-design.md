# A 路线（公众号 × 私域内容运营）差距补齐设计

**日期：** 2026-12-02
**状态：** 待用户评审
**范围：** 审稿协作、素材库（DAM）、公众号深化（留言管理 / 排版增强 / 指标错误映射）、运维保障（备份与恢复）

---

## 1. 背景与目标

系统已完成 Phase 0–4 与短板补齐批次 1–5，具备 Agent 运行时、工作流引擎、多 Agent 团队、多租户计费、公众号发布与指标回收等能力。与顶级系统相比，剩余差距集中在四类：

1. 团队协作原语缺失：只能单人编辑，无法「围着同一篇稿子改」。
2. 素材无法沉淀：文件按项目存放，跨项目无法复用，没有标签、检索与品牌套件。
3. 公众号能力偏浅：只有排版预览与复制，无留言管理，指标接口异常未映射。
4. 运维无兜底：生产库无自动备份，无恢复演练。

本设计的路线选择为 **A：垂直冠军**——深耕「公众号 + 私域内容」运营闭环，把产品从「单人 + AI 工具」升级为「团队可用的公众号内容工作台」。不追求全平台数据面与社媒收件箱，那属于 B/C 路线。

**成功标准（可验证）：**

- 两名编辑可以基于同一篇内容完成「评论 → 修改 → 版本对比 → 标记通过」，外部审稿人可凭链接免登录查看与评论。
- 一篇稿子可以从素材库插入图片，并在公众号草稿中正确换成微信图床。
- 运营可在系统内查看、回复、精选、删除公众号文章留言。
- 生产数据库每日自动备份，恢复演练可在 1 小时内完成且数据校验通过。

## 2. 范围与非目标

**本轮范围：**

- 批次 1：运维保障（数据库与产物备份、恢复演练、失败告警）
- 批次 2：审稿协作（行内评论、免登录审稿链接、版本对比、审稿状态）
- 批次 3：素材库（租户级素材、标签检索、品牌套件、内容引用追踪）
- 批次 4：公众号深化（留言管理、排版主题增强、`WechatMetricsError` 错误映射）

**非目标（显式不做）：**

- 非公众号平台的统一收件箱（评论/私信）；全平台数据回收（B 路线）。
- 多级审批流（编辑→主编→终审），本轮只做评论 + 单级「通过/退回」状态。
- 移动端 App / 小程序；白标客户门户；SSO/SCIM；支付与自助开通。
- 素材 AI 自动生成（AI 封面已有）、视频理解、在线图片编辑。
- 公众号自动群发；发布仍保持「人工确认后执行」，留言管理只做互动管理，不做自动回复机器人。
- 代理池、Cookies 绕过风控（沿用既有约束）。

## 3. 已确认决策

| 决策 | 结论 |
|---|---|
| A 路线范围 | 四块全量纳入：审稿协作、素材库、公众号深化、运维保障 |
| 审稿协作深度 | 行内评论 + 免登录审稿链接（时效令牌）+ 版本对比 |
| 留言管理 | 纳入本轮；接口权限不足时明确降级提示，不伪造成功 |
| 素材库粒度 | 租户级全局素材库，支持标签检索与品牌套件 |
| 审稿是否阻断发布 | 不阻断。审稿状态作为发布前检查的警告项（`content_not_approved`），发布流程保持现状 |
| 公众号发布方式 | 默认仍只建草稿；新增账号级可选 `publish_mode=freepublish`，开启后才调用发布接口，为留言管理提供文章定位 |
| 外部审稿人权限 | 令牌区分 `view` / `comment` 两种作用域；评论需填写昵称；受频率限制；不可见租户其他数据 |
| 素材删除语义 | 软删除，物理文件保留，避免已发布文章图片 404；新引用不可再用 |

## 4. 总体架构

四条批次相互独立，共享以下扩展点：

- **统一鉴权与作用域**：登录用户走既有 JWT + 角色；审稿链接走独立 JWT（`typ=review_share`）+ 数据库记录（支持吊销）。
- **统一存储**：复用 `StorageBackend`，新增素材命名空间（不改动项目文件语义）。
- **统一审计**：所有写操作调用 `record` / `record_best_effort`，敏感字段不落库。
- **统一错误码**：新增错误码集中在 `app/errors.py` 的既有 `AppError` 体系内，前端按 code 展示。

批次间依赖：

- 批次 3（素材库）为批次 2 的审稿页与批次 4 的排版提供图片能力，但不互为前置；批次 2 可先用项目文件图片。
- 批次 4 的排版模板可引用批次 3 的品牌套件（Logo、二维码、色板），属于软依赖。
- 批次 1 无依赖，建议最先执行。

**推荐执行顺序：批次 1 → 批次 2 → 批次 3 → 批次 4。** 批次 1 工作量最小、风险收益最高；批次 4 含平台接口不确定性，放在最后并先做真机验证。

## 5. 模块设计

### 5.1 批次 1：运维保障（备份与恢复）

**目标：** 生产数据库每日自动备份、产物文件每周备份、失败告警、季度恢复演练可执行。

**方案：**

1. 备份脚本 `scripts/backup.sh`（仓库内，部署时同步到 `/opt/newmedia/scripts/`）：
   - 数据库：`sudo docker compose exec -T db pg_dump -U <db_user> -d <db_name> --no-owner | gzip > backups/db-YYYYMMDD-HHMM.sql.gz`
   - 产物：`tar czf backups/outputs-YYYYMMDD.tar.gz`，对 `outputs` 卷做只读挂载后打包（每周一次）。
   - 保留策略：数据库 14 天、产物 4 周；超期文件删除。
   - 权限：备份目录 `700`，文件 `600`；不备份 `.env` 与密钥文件。
2. 调度：宿主机 cron（`/etc/cron.d/newmedia-backup`），数据库每日 03:40（Asia/Shanghai），产物每周日 04:30。原因：容器内无法直接执行 db 容器的 `pg_dump`；宿主机 cron 最简单可靠。
3. 失败告警：脚本任一命令失败即退出非零，并调用既有告警 Webhook（`ALERT_WEBHOOK_URL`，未配置时写日志）；同时写状态文件 `backups/last-status.json`（时间、大小、结果）。
4. 新鲜度检查：worker 增加每日 cron `backup_freshness_check`，读取 `/backups/last-status.json`；服务器本地 compose override 为 worker 增加只读挂载 `./backups:/backups:ro`，超过 26 小时未成功则发通知中心告警。
5. 恢复演练：`scripts/restore.sh <备份文件>` 恢复到临时库 `newmedia_restore_check`，校验：
   - `alembic current` 与迁移头一致；
   - 关键表行数（tenants / users / projects / contents / publish_jobs）与备份时记录一致（备份时同时导出 `counts.json`）；
   - 校验通过后自动 `dropdb`；失败保留现场并告警。
6. 文档：`docs/ops.md` 新增「备份与恢复」章节，写清 RPO 24 小时、RTO 1 小时、演练步骤与回滚。

**验收：**

- 手动执行一次备份，生成 db 与 counts 文件，权限正确。
- 在临时库完成一次恢复演练并通过行数校验。
- 将 cron 时间临时改为 1 分钟后，确认自动触发与状态文件更新；恢复原时间。
- 人为制造失败（如错误的库名），确认告警触发且状态文件记录失败。

### 5.2 批次 2：审稿协作

**目标：** 内容支持行内评论、外部免登录审稿、版本对比，以及「草稿 → 审稿中 → 已通过」状态流转（不阻断发布）。

**数据模型：**

- `content_comments`（租户级）
  - `content_id`（FK contents，级联删除，索引）、`version`（评论所锚定的版本号）
  - `parent_id`（自关联，一层回复）
  - `body`（≤2000 字）
  - `anchor` JSON：`{start, end, quote, prefix, suffix}`；`quote` ≤300 字，`prefix/suffix` 各 ≤50 字，用于跨版本重新定位
  - `author_user_id`（可空）、`author_name`（登录用户显示名或访客昵称，≤40 字）、`is_guest`
  - `resolved_at` / `resolved_by`
- `review_shares`（租户级）
  - `content_id`、`scope`（`view` / `comment`）、`token_jti`（唯一）、`expires_at`、`revoked_at`、`created_by`、`last_used_at`、`use_count`

**锚定与跨版本定位：**

- 评论锚定创建时的版本；渲染新版本时执行「重新锚定」：先按 `start` 附近窗口搜索 `quote`，失败则全文搜索唯一 `quote`，仍失败则标记为「已失效评论」并折叠展示，不静默丢弃。
- 重新锚定为纯函数（后端 Python + 前端 TS 各一份，行为一致），单测覆盖：命中、偏移漂移、重复引文、删除段落。

**版本对比：**

- 后端用 `difflib.SequenceMatcher` 做行级 diff，返回 `equal / insert / delete` 片段与行号；正文超过 200KB 时返回 422（`diff_too_large`），前端提示改用版本切换。
- 前端并排/内联两种视图，默认内联。

**状态流转：**

- `Content.status` 增加 `in_review` / `approved`（字符串列，无需迁移枚举）。
- 接口 `PATCH /contents/{id}/status`，仅允许 `draft → in_review → approved`，以及 `approved → in_review`（退回）；每次写审计 `content.review_status`。
- 发布前检查新增警告项 `content_not_approved`（warn 级，不阻断）；发布页展示「稿件尚未通过审稿」。
- 处理中：评论未解决数量在内容列表与项目详情中显示角标。

**免登录审稿链接：**

- 令牌 = JWT HS256，payload 含 `typ="review_share"`、`jti`、`cid`、`tid`、`scope`、`exp`；默认 7 天，可由创建者选 1/7/30 天。
- 每次访问校验：JWT 有效 + 数据库中 `jti` 存在、未吊销、未过期；更新 `last_used_at` 与 `use_count`。
- `view`：只读渲染内容标题、正文（图片换成短时效签名 URL）、全部评论（已解决折叠）；`comment`：额外允许新增评论（含昵称），但只允许新建顶层评论、不可回复他人，降低滥用面。
- 访客评论频率：每令牌每 IP 每分钟 5 条、每小时 30 条，超限 429；昵称与正文长度校验；纯文本渲染，HTML 转义。
- 图片签名 URL：`/public/review/{token}/files?ref=<编码后的资源引用>&sig=...`，TTL 15 分钟；签名 = HMAC(密钥, jti + ref + 过期时间)，绑定令牌与资源，不暴露租户信息。批次 2 支持项目文件引用，批次 3 起追加素材引用（`asset:<id>`）。
- 审计：`review_share.create` / `review_share.revoke`；访问与访客评论只记聚合计数，不逐条写审计，避免噪声。

**API：**

| 方法 | 路径 | 权限 |
|---|---|---|
| GET | `/contents/{id}/comments?version=` | viewer+ |
| POST | `/contents/{id}/comments` | editor+ |
| PATCH | `/comments/{id}`（解决/重开） | editor+ |
| DELETE | `/comments/{id}` | 作者本人或 admin+ |
| GET | `/contents/{id}/versions/{a}/diff/{b}` | viewer+ |
| PATCH | `/contents/{id}/status` | editor+ |
| POST | `/contents/{id}/review-shares` | editor+ |
| GET | `/contents/{id}/review-shares` | editor+ |
| DELETE | `/review-shares/{id}` | 创建者或 admin+ |
| GET | `/public/review/{token}` | 令牌 |
| POST | `/public/review/{token}/comments` | `comment` 作用域令牌 |

**前端：**

- 项目详情内容区：正文选中文字弹出「评论」；右侧评论面板（按版本过滤、未解决筛选、解决/删除、回复）。
- 版本区：版本切换 + 「对比上一版」；行内 diff 高亮。
- 顶部操作：状态切换、复制审稿链接（选择作用域与有效期）、链接管理与吊销。
- 新页面 `/review/:token`：免登录审稿页（移动端友好），访客填写昵称后评论。
- 内容列表、项目详情与发布页展示未解决评论数角标。

### 5.3 批次 3：素材库（DAM）

**目标：** 租户级素材沉淀与复用：上传、标签、检索、品牌套件、引用追踪、插入到内容。

**数据模型：**

- `assets`（租户级）
  - `kind`（image / video / audio / doc）、`title`、`filename`、`mime`、`size`、`checksum`（sha256）
  - `storage_key`（`assets/{tenant_id}/{asset_id}{ext}`）、`thumb_key`（图片生成 320px 缩略图）
  - `width` / `height` / `duration_ms`、`source`（upload / ai / skill / import）、`created_by`、`deleted_at`
- `asset_tags`：`asset_id` + `tag`（小写规范化），联合主键，`tag` 建索引。
- `brand_kits`：每租户一条；`logo_asset_id`、`qr_asset_id`、`colors` JSON（`[{name, hex}]`）、`fonts` JSON（`[{role, family, fallback}]`）、`updated_by`。
- `content_asset_refs`：`content_id` + `asset_id` + `version`，唯一约束；用于「使用了该素材的内容」与删除保护提示。

**存储：**

- `StorageBackend` 新增素材方法：`save_asset(tenant_id, asset_id, ext, data)`、`read_asset(...)`、`delete_asset(...)`，物理根与项目文件分离（`assets/` 命名空间），复用既有路径安全校验。
- 上传限制：单文件 20MB；允许 `image/jpeg|png|webp|gif`、`video/mp4`、`audio/mpeg`、`application/pdf`；拒绝 SVG（XSS 风险）。图片用 Pillow 校验真实格式并读尺寸，生成缩略图。
- 内容引用协议：正文中使用 `![alt](nm-asset:{asset_id})`。渲染与发布时解析：
  - 应用内预览与审稿页 → 转成短时效签名 URL；
  - 公众号草稿 → 读取素材字节并调用既有 `upload_image` 上传微信图床（扩展现有 `replace_body_images`，增加 `nm-asset:` 解析分支，复用其去重缓存）。
  - 非图片素材（视频/音频/PDF）不内嵌正文，仅提供下载/引用链接。

**检索：**

- `GET /assets?kind=&tag=&q=&sort=created_desc&page=&page_size=`；`q` 对标题与文件名做 `ILIKE`；标签为精确匹配；分页默认 24。
- 租户用量：`GET /assets/usage` 返回总大小、按类型分布，用于展示配额（本轮只展示，不硬限）。

**品牌套件：**

- 设置页新增「品牌套件」：Logo、二维码、色板（最多 8 色）、字体（标题/正文）。批次 4 的公众号排版主题可一键引用。

**API：**

| 方法 | 路径 | 权限 |
|---|---|---|
| POST | `/assets`（multipart） | editor+ |
| GET | `/assets` | viewer+ |
| GET | `/assets/usage` | viewer+ |
| GET | `/assets/{id}/file`（在线预览，支持签名） | viewer+ 或签名 |
| GET | `/assets/{id}/download` | viewer+ |
| PATCH | `/assets/{id}`（标题、标签） | editor+ |
| DELETE | `/assets/{id}`（软删除） | editor+ |
| GET | `/assets/{id}/usage`（引用该素材的内容） | viewer+ |
| GET / PUT | `/brand-kit` | viewer+ / admin+ |

**前端：**

- 新导航页「素材库」（viewer+ 可见，editor+ 可写）：网格 + 类型筛选 + 标签 + 搜索 + 上传（拖拽/多选）+ 详情抽屉（预览、元数据、标签编辑、引用位置、复制引用、删除）。
- 内容编辑区与发布页支持「从素材库插入」，插入后正文写 `nm-asset:` 协议；预览即时显示。
- 设置页「品牌套件」表单。

**删除语义：**

- 软删除并保留物理文件；被正文引用的素材在删除时提示「已有 N 篇内容引用，删除后不再可插入，已发布文章图片不受影响」。

### 5.4 批次 4：公众号深化

**目标：** 留言管理、排版主题增强、指标错误映射。

#### 5.4.1 留言管理

**前置事实（实现前必须真机验证）：** 留言接口需要文章的 `msg_data_id` / `article_id` 等定位信息。当前系统只创建草稿，文章由人工在公众号后台发布，因此系统拿不到定位信息。为此：

- 新增账号级 `meta.publish_mode`：`draft`（默认，现状）或 `freepublish`（用户确认后调用发布接口）。
- `freepublish` 模式下，发布成功记录 `publish_id`，再查询文章详情并持久化可用的定位信息（`msg_data_id`、`article_id`、`article_url`）。若接口不返回 `msg_data_id`，留言能力标记为 `unavailable` 并在 UI 明确提示，不猜测、不伪造。
- 对历史文章：提供「同步已发布文章」入口（按文章 URL/标题手动关联），仅在能拿到定位信息时启用留言管理。

**数据模型：**

- `wechat_articles`：`account_id`、`job_id`、`publish_id`、`article_id`、`msg_data_id`、`article_url`、`published_at`、`comment_capability`、`synced_at`。
- `wechat_comments`：`article_id`（FK wechat_articles）、`platform_comment_id`、`nickname`（脱敏展示）、`content`、`platform_created_at`、`is_elected`、`reply_content`、`reply_at`、`synced_at`；唯一约束 `(article_id, platform_comment_id)`。

**能力探测：**

- 账号设置沿用 `metrics-test` 的模式新增「留言能力探测」：`comment/open` 或 `comment/list` 试调用；权限拒绝（`48001` 等）写 `comment_capability=unavailable`，其他错误不降级。

**同步与操作：**

- worker 每日 cron 同步近 30 天文章的留言（翻页，单篇上限 100 条），或用户手动「刷新」。
- 操作：回复（`comment/reply/add`）、设为精选/取消（`markelect` / `unmarkelect`）、删除（`comment/delete`）、关闭/开启留言（`comment/close` / `open`）。每次操作后重新同步该文章，保证 UI 与平台一致。
- 审计：`wechat_comment.reply` / `elect` / `unelect` / `delete` / `toggle`，detail 只存文章与评论标识，不存用户 openid。

**API：**

| 方法 | 路径 | 权限 |
|---|---|---|
| GET | `/wechat/articles` | viewer+ |
| POST | `/wechat/articles/sync` | admin+ |
| GET | `/wechat/articles/{id}/comments` | viewer+ |
| POST | `/wechat/comments/{id}/reply` | editor+ |
| POST | `/wechat/comments/{id}/elect` | editor+ |
| POST | `/wechat/comments/{id}/delete` | editor+ |
| POST | `/wechat/articles/{id}/comment-switch` | editor+ |

**前端：**

- 发布页/文章详情新增「留言」抽屉或独立页 `/wechat-comments`：文章列表（按发布时间）→ 评论列表（昵称、内容、时间、精选标记）→ 回复输入、精选/删除按钮；能力不可用时显示明确说明与解决指引。

#### 5.4.2 排版主题增强

- 在既有 `wechat_themes.tokens` 上扩展可选字段（向后兼容，旧主题不受影响）：
  - 版式：页边距、行高、段间距、首行缩进、引用块样式、分割线样式
  - 图片：圆角、阴影、图注字号与颜色
  - 组件：顶部「关注引导」、底部二维码（取品牌套件 `qr_asset_id`）、文末「往期推荐」占位（纯静态，不自动拉取）
- 新增「从当前排版另存为主题」：把当前 token 组合存为自定义主题（复用现有 CRUD）。
- 渲染仍保持内联样式 + 白名单清洗；新增组件只输出受控 HTML，不引入脚本。
- 排版预览页提供主题切换与「复制到公众号编辑器」，复制内容与预览一致。

#### 5.4.3 指标错误映射

- 新增统一映射函数 `map_wechat_error(exc)`：
  - `WechatMetricsError(errcode in METRIC_DENIED_CODES)` → `409 wechat_metrics_denied`（「公众号接口权限不足」）
  - IP 白名单错误（`40164`） → `409 wechat_ip_not_allowed`（附「请将出口 IP 加入白名单」）
  - 频率限制（`45009` / `45047`） → `429 wechat_rate_limited`
  - 其他 → `502 wechat_metrics_failed`
- 应用于：`metrics-test` 端点、指标回收 worker 任务（任务失败记录 error code 并进通知中心）、分析页手动刷新入口。
- 前端按 code 展示可操作提示，不再出现裸 500。

## 6. 数据模型与迁移

| 批次 | 迁移内容 |
|---|---|
| 1 | 无（脚本与文档） |
| 2 | 新表 `content_comments`、`review_shares`（含 content_id / jti 索引） |
| 3 | 新表 `assets`、`asset_tags`、`brand_kits`、`content_asset_refs` |
| 4 | 新表 `wechat_articles`、`wechat_comments`；`platform_accounts.meta` 增加 `publish_mode` / `comment_capability`（JSON 内，无需列迁移） |

约定：全部继承 `TenantScoped`；外键删除策略——内容/素材/文章级联删除其评论与引用；`brand_kits.logo_asset_id` / `qr_asset_id` 外键为 `SET NULL`（仅物理删除触发）；素材软删除时由应用层清空这两个引用，且软删除后素材在列表/详情/usage/file/download 等接口返回 404（签名文件接口对缺失/已删除素材统一返回 403 `asset_signature_invalid`），不触发文件删除。

## 7. 接口清单（汇总）

见各模块表格。统一约定：

- 列表接口返回 `{items, total?}` 或既有分页格式，与现有 API 保持一致。
- 写接口写审计；租户隔离由 `_owned_*` 校验，跨租户一律 404。
- 访客接口前缀 `/public/review/`，不经过登录依赖，仅校验令牌与频率限制。

## 8. 权限、审计与安全

**权限矩阵：**

- 查看：viewer+（素材、留言、评论、版本 diff）。
- 写：editor+（评论、状态流转、审稿链接、素材上传/编辑/删除、留言回复与操作）。
- 品牌套件：admin+ 修改，viewer+ 查看。
- 审稿链接吊销：创建者或 admin+。
- 访客：仅 `view`/`comment` 两种作用域，且只能看到该篇内容。

**安全要求：**

- 审稿令牌：HS256 签名 + 数据库可吊销；默认 7 天；不在 URL 外泄漏；响应头 `Referrer-Policy: no-referrer`。
- 访客评论：频率限制（令牌+IP）、长度限制、纯文本转义、昵称过滤控制字符；不写审计明细，只计数。
- 素材：MIME 白名单 + Pillow 真实格式校验；拒绝 SVG；文件名净化；签名 URL TTL 15 分钟；下载接口带 `X-Content-Type-Options: nosniff`。
- 公众号：所有调用沿用「只暴露异常类名与 errcode/errmsg，不回显 URL/token/secret」；留言只存昵称与内容，不存 openid。
- 备份：目录 700 / 文件 600；不备份 `.env` 与密钥；恢复脚本只连本机临时库。
- 审计脱敏沿用既有规则；新增 action 见各模块。

## 9. 错误码

说明：`content_not_approved` 是发布前检查的规则名（warn 级，非 HTTP 错误），其余为 `AppError.code`。

| code | HTTP | 场景 |
|---|---|---|
| `content_not_approved` | —（warn 规则） | 发布前检查警告 |
| `comment_not_found` / `review_share_not_found` | 404 | 资源不存在或跨租户 |
| `review_share_expired` | 410 | 令牌过期或已吊销 |
| `review_share_scope_denied` | 403 | view 令牌尝试评论 |
| `guest_comment_rate_limited` | 429 | 访客评论超频 |
| `diff_too_large` | 422 | 版本对比正文过大 |
| `asset_type_unsupported` | 415 | 素材类型不允许 |
| `asset_too_large` | 413 | 素材超过 20MB |
| `asset_in_use` | —（提示） | 删除被引用素材时前端提示，仍允许软删除 |
| `wechat_metrics_denied` | 409 | 指标接口权限不足 |
| `wechat_ip_not_allowed` | 409 | 公众号 IP 白名单未放行 |
| `wechat_rate_limited` | 429 | 平台频率限制 |
| `wechat_metrics_failed` | 502 | 其他公众号接口失败 |
| `wechat_comment_unsupported` | 409 | 文章缺少定位信息或账号无留言权限 |

## 10. 前端页面与交互

- 新增页面：素材库 `/assets`、免登录审稿 `/review/:token`、公众号留言 `/wechat-comments`。
- 修改页面：项目详情（评论面板、版本对比、状态与审稿链接）、发布页（未审稿警告、留言入口、素材插入）、设置页（品牌套件）、工作流/团队运行详情（评论角标）。
- 导航：素材库对 viewer+ 可见；留言管理对 viewer+ 可见但写操作按角色隐藏；审稿页在登录外壳之外。
- 交互一致性：沿用既有 `card` / `input` / `btn-*` / `badge` 与浅色粉彩主题；破坏性操作沿用二次确认模式（与选题删除、运行批量删除一致）。

## 11. 测试策略

**后端（pytest）：**

- 纯函数：锚定重新定位、行级 diff、标签规范化、主题 token 校验、微信错误映射。
- API：评论 CRUD、状态流转、审稿链接创建/吊销/过期/越权、访客评论频率与转义、素材上传/检索/软删除/引用计数、品牌套件、留言同步与操作（httpx MockTransport 模拟微信响应）。
- 租户隔离：新增资源全部补双租户测试（A 租户不可见/不可改 B 租户）。
- 回归：全量 `uv run pytest -q` 与 `uv run ruff check .` 必须绿。

**前端（vitest）：**

- 纯函数：锚定渲染、diff 视图模型、素材筛选参数、评论计数、状态标签。
- 交互组件按现有测试风格补关键路径；`npm run build` 必须通过。

**浏览器验收（每批次）：**

- 批次 1：本机执行备份与恢复演练；生产 cron 配置后由用户确认。
- 批次 2：两个账号（editor + 访客浏览器无状态会话）完成评论、外链评论、版本对比、状态流转。
- 批次 3：上传图片 → 打标签 → 搜索 → 插入正文 → 公众号草稿中确认已换成微信图床 URL。
- 批次 4：真实公众号账号验证留言能力与错误映射（需用户提供可操作文章或授权发测试文章）。

## 12. 批次划分与验收标准

| 批次 | 内容 | 预估 | 验收标准 |
|---|---|---|---|
| 1 | 运维保障 | 2–3 天 | 自动备份 + 恢复演练 + 失败告警全部实测通过 |
| 2 | 审稿协作 | 1.5–2 周 | 行内评论、外链审稿、版本 diff、状态流转全链路通过；租户隔离测试绿 |
| 3 | 素材库 | 1–1.5 周 | 上传/标签/检索/插入/微信图床替换/软删除全部通过 |
| 4 | 公众号深化 | 1.5–2 周 | 留言管理真机通过（或明确降级）；主题增强后排版正确；错误映射无裸 500 |

每批次独立出实施计划，按 SDD（子代理逐任务 + 任务审查 + 终审）连续执行；每批次收尾跑全量测试并做浏览器验收。

## 13. 风险与合规

| 风险 | 缓解 |
|---|---|
| 公众号留言接口权限或 `msg_data_id` 获取路径不确定 | 批次 4 先做真机验证任务；不可用时明确降级，不伪造成功 |
| 开启 `freepublish` 改变「只建草稿」现状 | 账号级显式开关，默认关闭；文档与 UI 双重提示；仍需人工确认 |
| 外链审稿泄漏内容 | 令牌时效 + 可吊销 + 作用域 + 频率限制；页面 `no-referrer`；访客无其他数据 |
| 素材库增长失控 | 单文件 20MB + 类型白名单；展示租户用量；后续可加硬配额 |
| 备份占用磁盘 | 保留 14 天/4 周；脚本检查剩余空间，低于 10% 告警并跳过产物备份 |
| 跨版本评论定位失败 | 显示为「已失效评论」而非隐藏；提供重新锚定入口（人工选择段落） |

## 14. 遗留与后续

- 统一收件箱（其他平台评论/私信）、全平台数据回收、移动端、白标与 SSO 仍不在本轮；它们是 B/C 路线或商业化阶段的内容。
- 多级审批流、自动回复机器人、素材 AI 生成留到后续版本。
- 热榜源稳定性（微博/知乎）与发布覆盖（头条图文/百家号/B站）仍受平台限制，维持现状。

## 15. 待用户确认 / 依赖

1. 批次 4 需要一篇可在公众号后台操作的已发布文章（或授权用测试账号发一篇），用于验证 `msg_data_id` 获取与留言接口权限。
2. 是否允许在账号设置中开启 `publish_mode=freepublish`（默认关闭，开启后仍由人工确认触发）。
3. 生产服务器 cron 与备份目录需要 `sudo`；由用户确认后我提供命令或代为执行。
4. 品牌套件首次配置需要 Logo 与公众号二维码图片（可后补）。

### 批次 4 验收结论

**本地已验证：**

- 后端全量 pytest 1850 passed / 5 skipped，ruff clean；前端 vitest 483 tests 全绿，`npm run build` 成功。
- Alembic 迁移往返（临时库）：`upgrade head` → `downgrade b3a4c5d6e7f8` → `upgrade head` 成功，`wechat_articles` / `wechat_comments` 表存在。
- PostgreSQL advisory lock 双并发冒烟：两任务严格串行（serialized True）；SQLite 走进程内锁。
- 浏览器（本地新栈）：登录；留言页空态；`comment-test` 在无文章时的提示；手动关联无 `msg_data_id` 时文章落库且能力为 `unavailable`、留言开关按钮禁用、回复/精选/删除入口隐藏并有说明；账号 `publish_mode` 由 `freepublish` 改回 `draft` 的 PATCH 往返成功且保留其它 meta 键；分析页刷新遇到 `40164` 返回映射文案（HTTP 200，无裸 500）。
- 富主题预览：渲染顶部关注引导（「点击上方蓝字关注「关注我们，获取更多行业洞察」」）与「往期推荐」占位；未配置二维码时提示「未配置二维码，预览不含二维码」；通过品牌套件 API 绑定 `qr_asset_id` 后预览渲染 160×160 二维码图、提示消失；「另存为主题」POST 201 成功并出现在下拉列表。

**未验证（需真实公众号环境）：**

- 真实公众号留言读写（回复、精选/取消、删除、留言开关、同步）与 `freepublish` 真实发布流程**未验证**。所需环境步骤：1）将服务器出口 IP 加入公众号后台白名单；2）公众号开通留言接口权限；3）准备一篇可操作的已发布文章（或授权测试账号发布一篇）。
- headless 浏览器下「复制到公众号」的剪贴板写入与富文本全量对齐**未验证**。UI 已有降级提示（「复制失败，请展开排版预览或显示 HTML 源码后手动复制」），验收时以 HTML 源码路径人工核对为准。
