# 公众号留言管理与排版主题

面向运维与运营：公众号已发布文章的留言同步、回复/精选/删除/留言开关，以及排版主题 token 扩展、关注引导/二维码/往期推荐组件与「另存为主题」。能力不可用时系统会明确降级提示，不会伪造成功。

## 1. 前置条件

- **留言接口权限**：公众号需在后台具备留言接口权限。后台「接口权限」未开通时，调用会返回 `wechat_comment_unsupported`，需先在公众号后台确认留言相关接口已授权。
- **IP 白名单**：服务器出口 IP 必须加入公众号后台 IP 白名单，否则调用返回 `wechat_ip_not_allowed`。换机、换出口或新增 worker 节点后要同步更新白名单。
- **发布模式 `publish_mode`**：默认 `draft`，系统只创建草稿，由人工在公众号后台发布。仅当账号显式设为 `freepublish` 时，审核通过执行任务才会提交发布接口（轮询 5 次 × 2 秒，`publish_status=0` 视为成功）。**超时不等于失败**：先到公众号后台核实是否已发布，再决定是否重试，避免重复发布。账号编辑表单要求 `thumb_media_id` 非空，与后端校验一致。
- **留言定位**：留言按 `msg_data_id + article_index` 定位，多图文只管理第 0 篇。拿不到定位信息时，文章仍会落库，但留言能力标记为 `unavailable`：留言开关按钮禁用、回复/精选/删除入口隐藏并展示说明。
- **手动关联**：需要文章 URL（仅 http/https）与标题，`msg_data_id` 可选；用于系统未自动记录定位信息的历史文章。

## 2. 数据模型

模型定义见 `backend/app/models/wechat.py`，迁移为 `c4d5e6f7a8b9`。

**`wechat_articles`（已发布文章）**

| 字段 | 说明 |
|---|---|
| `account_id` | 所属公众号账号；账号删除时级联删除 |
| `job_id` | 关联的发布任务；发布任务删除时置空 |
| `publish_id` / `article_id` / `msg_data_id` | 平台标识，均可空 |
| `article_index` | 多图文序号，默认 0 |
| `article_url` / `title` | 文章链接与标题 |
| `published_at` | 发布时间；手动关联时可为空 |
| `comment_capability` | `unknown` / `available` / `unavailable` |
| `synced_at` | 最近同步时间 |

约束：唯一约束 `(tenant_id, account_id, publish_id)`；索引 `(tenant_id, published_at)`。

**`wechat_comments`（留言）**

| 字段 | 说明 |
|---|---|
| `article_id` | 所属文章；文章删除时级联删除 |
| `platform_comment_id` | 平台留言标识 |
| `nickname` / `content` | 昵称与正文；昵称缺失时 API 输出「读者」 |
| `platform_created_at` | 平台侧留言时间 |
| `is_elected` | 是否精选 |
| `reply_content` / `reply_at` | 已同步的回复内容与时间 |
| `synced_at` | 最近同步时间 |

约束：唯一约束 `(article_id, platform_comment_id)`；索引 `(tenant_id, article_id)`。

**脱敏**：不保存读者的平台侧用户标识；界面与接口只展示昵称与正文。

## 3. 同步策略

- **定时同步**：worker 每日 22:40 触发 job `wechat-comments`，时间按 worker 系统时区：UTC 部署即 UTC 22:40 / 北京时间次日 06:40（与 `docs/ops.md` 中 `metrics-refresh` 的 UTC 口径一致）。
- **全量同步范围**（定时任务与空 body 手动同步）：每个账号只同步 `comment_capability != 'unavailable'` 且近 30 天（`published_at IS NULL OR published_at >= cutoff`）的文章，最多 50 篇（按发布时间倒序，空值排后）；单篇最多 100 条（每页 50 条）。
- **截断保护**：单篇留言超过上限时只标记 `truncated`，不删除平台侧已消失的旧留言，避免误删。
- **手动同步**：`POST /api/wechat/articles/sync` 支持四种模式：

| 请求体 | 行为 |
|---|---|
| `{article_id}` | 刷新单篇文章留言 |
| `{job_id}` | 按发布任务定位文章并同步 |
| 空 body | 同步所有账号近 30 天文章 |
| `{account_id, title, article_url, msg_data_id?}` | 手动关联文章并同步 |

- **并发**：同租户同账号的同步串行执行——PostgreSQL 使用会话级 advisory lock，SQLite（本地/测试）使用进程内锁。

## 4. 权限与操作

| 操作 | 最低角色 |
|---|---|
| 文章列表、留言列表 | viewer+ |
| 同步、手动关联、留言能力探测、分析页刷新 | admin+ |
| 回复（≤600 字）、精选/取消精选、删除、留言开关 | editor+ |

- **审计 action**：`wechat.article.record`、`wechat.article.sync`、`wechat.comment.reply`、`wechat.comment.elect`、`wechat.comment.unelect`、`wechat.comment.delete`、`wechat.comment.toggle`、`account.comment_test`、`analytics.refresh`；detail 记录文章/评论标识、模式/计数（`wechat.article.sync` 的 `mode` 与 `articles`/`comments`/`denied`/`unsupported`）与布尔/能力状态（如 `publish_id`、`capability`），不含读者个人信息。
- **前端**：`/wechat-comments`（viewer+ 导航「留言」）。留言开关与删除均以接口返回结果为准；开关可逆，无二次确认；删除有二次确认；回复提交进行中，该留言卡片表单禁用，避免重复提交。

## 5. 错误码 → 处理指引

| 错误码 | HTTP | 指引 |
|---|---|---|
| `wechat_comment_unsupported` | 409 | 缺定位信息或无留言权限：同步/手动关联文章，检查后台留言设置 |
| `wechat_ip_not_allowed` | 409 | 把服务器出口 IP 加入公众号后台白名单 |
| `wechat_rate_limited` | 429 | 接口频率受限，稍后重试 |
| `wechat_comment_failed` | 502 | 留言接口失败，稍后重试 |
| `wechat_comment_no_article` | 409 | 还没有可定位文章，先发布或手动关联 |
| `wechat_metrics_denied` | 409 | 数据接口权限不足，确认公众号后台接口权限 |
| `wechat_metrics_failed` | 502 | 数据接口失败，稍后重试 |

其余校验/配置类错误码（如 `validation_error`、`account_not_found`、`account_inactive`、`invalid_article_url`、`invalid_comment_id`、`comment_reply_empty`、`account_misconfigured`、`article_not_found`、`comment_not_found`）后端返回中文 message，前端 `wechatErrorText` 对未知码直接展示该 message。

前端文案与 `web/src/wechatComments.ts` 保持一致；分析页刷新失败返回可读提示（HTTP 200，不出现裸 500）。

## 6. 降级

- 拿不到 `msg_data_id` 时：文章照常落库，能力标 `unavailable`，留言开关按钮禁用、回复/精选/删除入口隐藏，并展示说明；**绝不伪造成功**。
- `unavailable` 只是能力标记，不代表永久失败，但定时同步会跳过这类文章，不会自动重试。修复时优先用已发布文章 URL 与 `msg_data_id` 手动关联，再按 `article_id` 手动同步；重新发布仅限尚未群发的文章（已群发文章重新发布会产生重复文章，且违背 §1「超时不等于失败」的避免重复原则）。若因账号接口权限受限导致整批文章被标 `unavailable`，权限恢复后直接按 `article_id` 手动同步即可翻回 `available`，无需重新关联。
- **真实公众号验证尚未完成**：真实公众号留言读写与 `freepublish` 发布流程尚未验证。所需环境步骤：服务器出口 IP 加入公众号后台白名单、公众号开通留言接口权限、准备一篇可操作的已发布文章（或在测试账号发布一篇）。

## 7. 主题增强

排版主题共 20 个 token（8 个原有 + 12 个新增），仍走 `wechat_themes.tokens` 白名单校验：

| 分类 | token | 取值/说明 |
|---|---|---|
| 原有 8 个 | `fontSize`、`lineHeight`、`color`、`headingColor`、`blockquoteBg`、`codeBg`、`imageRadius`、`sectionPadding` | 与既有主题一致 |
| 版式 | `paragraphSpacing` | 段间距 |
| 版式 | `firstLineIndent` | 首行缩进 |
| 版式 | `blockquoteStyle` | `bar` / `card` |
| 版式 | `dividerStyle` | `line` / `dashed` / `none` |
| 图片 | `imageShadow` | `none` / `soft` |
| 图片 | `captionFontSize`、`captionColor` | 图注字号与颜色 |
| 组件 | `followGuide` | `off` / `on`，顶部关注引导开关 |
| 组件 | `followGuideText` | 关注引导文案，缺省「关注我们」 |
| 组件 | `showQr` | `off` / `on`，底部二维码开关 |
| 组件 | `showRelatedPosts` | `off` / `on`，文末往期推荐占位开关 |
| 组件 | `relatedPostsTitle` | 往期推荐标题，缺省「往期推荐」 |

- **兼容性**：默认 token 下纯正文逐字节不变（除 `li` 行高外，`li` 跟随主题 `lineHeight`，默认 1.85），新样式只在非默认值时注入。
- **受控组件**：
  - 顶部关注引导：`点击上方蓝字关注「{text}」`，文案缺省「关注我们」。
  - 底部二维码：160×160，仅接受 http(s) 地址；无 URL 时省略。
  - 往期推荐：纯静态占位，标题缺省「往期推荐」。
- **二维码来源**：前端取品牌套件 `qr_asset_id` 的签名预览 URL；「一键草稿」由后端上传微信图床后注入，上传失败时省略二维码且不阻塞草稿。
- **自动发布**：worker 自动发布沿用纯 Markdown 渲染，不注入主题组件（批次 2 现状）。
- **复制一致性**：前端预览与「复制到公众号」共用同一份清洗后 HTML；表格、代码 `language-*` class 保留；`li` 行高跟随主题 `lineHeight`（默认 1.85）。
- **另存为主题**：发布页可将当前排版另存为自定义主题（POST 201，保存后出现在主题下拉列表）。

## 8. 常用 API

| 方法 | 路径 | 角色 |
|---|---|---|
| GET | `/api/wechat/articles` | viewer+ |
| GET | `/api/wechat/articles/{id}/comments` | viewer+ |
| POST | `/api/wechat/articles/sync` | admin+ |
| POST | `/api/wechat/comments/{id}/reply` | editor+ |
| POST | `/api/wechat/comments/{id}/elect` | editor+ |
| POST | `/api/wechat/comments/{id}/delete` | editor+ |
| POST | `/api/wechat/articles/{id}/comment-switch` | editor+ |
| POST | `/api/wechat/comment-test` | admin+ |
| POST | `/api/analytics/refresh` | admin+ |

操作后前端会重新拉取文章/留言列表，以平台与接口返回为准。相关设计与验收记录见 `docs/superpowers/specs/2026-12-02-route-a-vertical-design.md` §5.4 与 §15。