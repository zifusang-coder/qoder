# 原生 AI 新媒体运营系统 — 开发文档

| 项 | 内容 |
|---|---|
| 版本 | v1.0 |
| 日期 | 2026-10-26 |
| 状态 | 待评审 |
| 参考竞品 | [ZJU-REAL/Easel](https://github.com/ZJU-REAL/Easel)(Apache 2.0) |
| 架构决策 | 方案 C:双引擎混合(确定性流水线 + 受控 Agent 技能执行器) |

---

## 1. 项目概述

### 1.1 定位

一个自建的原生 AI 新媒体运营系统:以账号画像为上下文,完成「创作 → 发布 → 归因 → 回写画像」的闭环,让 AI 产出随使用越来越贴合账号。

与 Easel 的关系:**借鉴其方法论与可复用资产,重写其架构与发布合规路径。**

### 1.2 产品形态与目标用户

- **Phase 1:单租户工具**。自己 / 小团队使用,部署在自有腾讯云服务器。
- **架构预留 SaaS 演进**:所有业务表带 `tenant_id`,认证层预留 RBAC,存储用对象存储抽象而非本地路径耦合。Phase 3 开多租户与权限，Phase 4 交付套餐、计量与账单。
- 目标用户画像:1-5 人的新媒体团队 / 个人创作者,已有公众号或计划运营多平台账号,愿意自配 LLM API Key。

### 1.3 核心价值主张

1. **画像驱动**:六维画像 + 归因回写,输出越用越准,区别于一次性生成工具。
2. **闭环而非清单**:创作、发布、复盘在同一系统内流转,产物项目化归档。
3. **合规优先**:发布默认人工审核,优先官方 API,不把平台风控当免费午餐。

### 1.4 MVP 范围(已确认)

创作 + 发布 + 归因最小闭环;视频 / TTS / 短剧等重媒体能力放二期;发现层(热榜聚合)二期接入,一期用「手动投喂选题 + AI 扩展」替代。

---

## 2. 竞品结论与资产决策

### 2.1 Easel 结论摘要

- 五层工作流(发现/策划/创作/发布/归因)、113 技能、画像六维度、项目化产物管理——方法论成熟,值得抄。
- 工程侧短板:OpenClaw 强绑定、单机 CLI 架构、Playwright 逆向发布(平台风控与合规风险)、Windows 兼容未完成、v0.3 API 不稳定。
- 因此:**不 fork 二开,不做纯复刻,自建架构 + 搬运资产。**

### 2.2 资产盘点

#### A. 直接搬运(Apache 2.0,Easel `skills/*/scripts` 与 `skills/shared/`)

| 资产 | Easel 位置 | 用途 |
|---|---|---|
| 媒体处理脚本(ffmpeg 封装、卡片渲染、图片增强、抠图) | `skills/builtin/card-*`, `image-*`, `remove-bg`, `skills/shared/scripts` | 原样移植,运行时无关 |
| 平台排版规则与字数约束 | 各 `skill-*-publisher/SKILL.md` | 转成 `platform_rules` 配置 |
| 热榜 API 清单 | `skills/shared/hotlist-apis.md` | 二期发现层直接采用 |
| 画像六维度字段定义 | `profiles/_template/` | 数据库 schema 参考 |
| 产物目录规约 | `docs/SKILL-SPEC.md` 产物管理章节 | 内容库文件布局 |
| 技能测试样例格式 | 各 skill `tests/*.prompt/expected` | 技能 eval 用例 |

> 搬运时保留 LICENSE 声明与出处注释;不复制 `assets/` 大文件仓库。

#### B. 改造搬迁

| 资产 | 改造方式 |
|---|---|
| SKILL.md 方法论 | 拆成 `prompt.md`(执行指令)+ `references/`(领域知识)+ `manifest.yaml`(参数 schema) |
| 质量门禁(quality-gate)/ 风险扫描(risk-scanner) | 重写为服务端校验模块,不依赖 LLM 自觉 |
| 人设一致性评分(persona_gate) | 改为「LLM 评分 + 阈值提示」,默认只提示不阻断 |
| 发布脚本(Playwright) | 仅保留其选择器与流程知识,降级为「导出辅助 / 实验性模块」,不作为默认发布路径 |

#### C. 弃用

| 资产 | 原因 |
|---|---|
| OpenClaw runtime 与 profile 机制 | 强绑定、单机、不可服务化 |
| `easel` CLI / venv 安装形态 | 产品形态是 Web 服务 |
| 默认 Playwright 自动发布 | 平台风控与合规风险;账号安全 |
| 113 技能全量迁移 | 范围失控;按 MVP 清单逐批搬 |

---

## 3. 总体架构

### 3.1 架构总览

```
┌────────────────────────────────────────────────────────────────┐
│  React 19 + Vite + TS  前端(工作台 / 对话 / 内容库 / 发布中心)      │
│         REST + SSE(流式)                                        │
└──────────────────────────┬─────────────────────────────────────┘
                           │
┌──────────────────────────▼─────────────────────────────────────┐
│                     FastAPI 后端(API 层)                        │
│  auth | profiles | projects | contents | skills | publish       │
│  analytics | conversations | settings                           │
├────────────────────────────────────────────────────────────────┤
│  受控 Agent 引擎                    确定性引擎                    │
│  ┌──────────────────────┐        ┌──────────────────────────┐  │
│  │ 意图识别(函数调用)     │        │ 发布任务编排(状态机)        │  │
│  │ 技能匹配(注册表)       │        │ 归因采集(定时 + 手动录入)    │  │
│  │ 参数抽取(schema)      │        │ 日历与排期(arq 定时)        │  │
│  │ 上下文组装(画像/参考)   │        │ 文件与产物归档              │  │
│  │ LLM 流式生成          │        └──────────────────────────┘  │
│  │ 后处理脚本(沙箱)       │                                      │
│  └──────────┬───────────┘                                       │
│             │                                                   │
│  ┌──────────▼───────────┐   ┌───────────────────────────────┐  │
│  │ LLM Gateway          │   │ 发布通道层 PublisherAdapter     │  │
│  │ 多供应商 / 密钥加密     │   │  WeChatMP | Bilibili | Douyin  │  │
│  │ 模型档位路由 / 成本统计 │   │  Export(小红书/知乎/快手/视频号) │  │
│  └──────────────────────┘   └───────────────────────────────┘  │
├────────────────────────────────────────────────────────────────┤
│  PostgreSQL(业务 + pgvector 记忆) | Redis(队列/缓存) | COS/MinIO │
└────────────────────────────────────────────────────────────────┘
```

### 3.2 双引擎边界

| 维度 | 确定性引擎 | 受控 Agent 引擎 |
|---|---|---|
| 负责 | 发布状态机、归因采集、日历排期、归档、质检结果落库 | 意图理解、内容生成、改写、评分、复盘叙述 |
| 特点 | 纯代码、可单测、可重放、无 token 成本 | LLM 参与、流式输出、有 token 成本 |
| 原则 | 涉及「对外副作用」的动作一律走确定性引擎 | 所有工具调用走白名单,不开放任意 shell / 网络 |

**受控 Agent 的边界纪律**:LLM 只决定「调用哪个技能、用什么参数、生成什么文本」;技能脚本在沙箱内执行(固定命令白名单、路径限制在项目目录内、超时与并发上限),发布动作由后端状态机发起,LLM 无权直接触发。

### 3.3 技术选型

| 层 | 选型 | 理由 |
|---|---|---|
| 后端 | FastAPI + Pydantic v2 + SQLAlchemy 2.0(async) + Alembic | 与 Easel 技能脚本同语言,搬运零摩擦 |
| 任务 | arq(Redis 队列) | asyncio 原生,比 Celery 轻;媒体处理放 worker |
| 数据库 | PostgreSQL 16 + pgvector(二期启用) | 业务关系 + 记忆向量一体 |
| 缓存/队列 | Redis 7 | 会话缓存、限流、arq |
| 对象存储 | 腾讯云 COS(本地开发 MinIO) | 贴近现有云环境,便于 SaaS 化 |
| 前端 | React 19 + Vite + TypeScript + Tailwind CSS + TanStack Query | 参考 Easel 的克制依赖策略 |
| Markdown | marked + DOMPurify | 与 Easel 一致,防 XSS |
| 媒体 | ffmpeg + Pillow(一期);rembg / edge-tts / faster-whisper(二期) | 直接复用 Easel 脚本 |
| LLM | OpenAI-compatible 网关,支持 Anthropic 原生协议 | 用户自带 Key,多供应商可切换 |
| 部署 | Docker Compose(api / worker / web / postgres / redis / minio) | 单机起步,后期可拆 K8s |

### 3.4 部署拓扑(MVP)

```
腾讯云 CVM(自有服务器)
├── Nginx(HTTPS,反向代理 / → web static,/api → api)
├── api 容器(FastAPI,uvicorn)
├── worker 容器(arq:技能脚本、归因采集、定时发布)
├── postgres 容器(数据卷持久化)
├── redis 容器
└── COS 桶(素材与产物,内网直连)
```
单机阶段不暴露 7860 类无认证端口;所有接口需登录态。每日 `pg_dump` + COS 版本化备份。

---

## 4. 核心模块设计

### 4.1 技能(Skill)系统

#### 4.1.1 技能单元结构

```
skills/
  wechat-article/
    manifest.yaml        # 元数据 + 参数 schema + 模型档位 + 后处理
    prompt.md            # 系统提示词(由 Easel SKILL.md 改造)
    references/          # 领域知识,按需注入(不常驻上下文)
      wechat-style.md
    scripts/             # 后处理脚本(搬运或新写)
      format_check.py
    tests/               # 输入/期望关键字
      01-basic.prompt
      01-basic.expected
```

#### 4.1.2 manifest 规范

```yaml
id: wechat-article
name: 公众号长文创作
version: 1.0.0
layer: produce                # discover | plan | produce | publish | attribute | general
description: 基于选题与账号画像生成公众号长文,输出标题、正文与摘要
inputs:
  topic: {type: string, required: true}
  angle: {type: string}
  target_length: {type: integer, default: 1800}
context:
  profile: required           # required | optional | none
  references: [references/wechat-style.md]
outputs:
  format: markdown
  schema: {title: string, body_md: string, summary: string}
llm:
  tier: standard              # fast | standard | premium(映射到用户配置的模型)
  temperature: 0.7
tools: [web_search]           # 工具白名单,默认空
postprocess:
  - script: scripts/format_check.py
    args: ["--max-chars", "20000"]
cost_estimate_tokens: 6000
```

#### 4.1.3 执行流程(受控 Agent)

```
用户消息
  → 意图识别:LLM function-calling,候选函数 = 已启用技能清单(技能少时可用规则/小模型降本)
  → 技能匹配与参数抽取:按 manifest.inputs 校验,缺参数则反问(最多 2 轮)
  → 上下文组装:
       系统提示词 = 技能 prompt.md
                   + 画像凝练(六维度摘要,≤800 token)
                   + references 按 manifest 注入(≤2000 token)
                   + 项目历史摘要(可选)
  → LLM 流式生成(SSE 直通前端)
  → 后处理:脚本校验 / 卡片渲染 / 敏感词扫描
  → 产物落库:contents + assets + skill_runs(审计:输入、输出、token、耗时)
```

#### 4.1.4 MVP 首批技能(12 个,均从 Easel 改造或搬运)

| 技能 | 来源 | 层 |
|---|---|---|
| topic-evaluator 选题评估 | skill-topic-evaluator 改造 | plan |
| article-outline 大纲 | skill-article-outline | plan |
| wechat-article 公众号长文 | 新写(prompt 参考 gzh-design/SKILL.md 方法论) | produce |
| xhs-note 小红书笔记 | xhs-note-creator 改造 | produce |
| copywriting 通用文案 | copywriting 改造 | produce |
| title-hook 标题生成 | skill-hook-generator | produce |
| content-repurposing 一稿多平台 | skill-content-repurposing | produce |
| cover-card 封面卡片图 | card-xiaohongshu + card-quote 脚本搬运 | produce |
| quality-gate 质量门禁 | skill-quality-gate 重写为规则 + LLM 双段 | general |
| risk-scan 敏感/版权扫描 | skill-risk-scanner 重写为关键词库 + LLM 复核 | general |
| persona-check 人设一致性 | persona_gate 改造 | general |
| postmortem 复盘报告 | skill-content-postmortem 改造 | attribute |

二期再按需搬视频/TTS/字幕/短剧等重媒体技能,原则:**一次只搬会被用到的技能**。

#### 4.1.5 技能质量保障

- `scripts/validate_skills.py`:校验 manifest schema、prompt 存在性、脚本路径、参数漂移(参考 Easel 两道校验脚本)。
- 技能 eval:`tests/*.prompt` + `*.expected` 关键字匹配,CI 中跑冒烟;人工定期抽检质量。
- 技能版本化:`skills.version` 升版,`skill_runs` 记录所用版本,便于回滚。

### 4.2 账号画像系统

#### 4.2.1 六维度模型

| 维度 | 字段 | 说明 |
|---|---|---|
| 定位 | `positioning` | 账号赛道、人设一句话、差异化 |
| 风格 | `style` | 语气、句式偏好、emoji 使用、禁用表达 |
| 受众 | `audience` | 画像、痛点、阅读场景 |
| 平台 | `platforms` (jsonb) | 平台、账号、平台特定约束 |
| 偏好与红线 | `preferences_redlines` (jsonb) | 必做、禁做、敏感话题 |
| 长期记忆 | `profile_memories` 表 | 归因沉淀的规律、反馈、指标结论 |

#### 4.2.2 记忆回写机制

```
归因数据(阅读/互动/评论)
  → 复盘技能生成结论(哪些结构有效/无效)
  → 抽取候选记忆(kind: pattern | feedback | metric)
  → 写 profile_memories,带 source_ref 指向数据快照
  → 二期:pgvector 索引,技能执行时按选题相似度检索 Top-K 注入
```
一期用 `kind + 时间 + 平台` 过滤注入(≤800 token);二期上向量检索,不做全量拼接。

#### 4.2.3 画像注入格式

统一用标记包裹,便于调试与防注入:
```
=== ACCOUNT PROFILE BEGIN ===
定位 / 风格 / 受众 / 红线(凝练摘要)
长期记忆(按权重取前 5 条)
=== ACCOUNT PROFILE END ===
```
用户可编辑的画像内容与系统指令分区存储,拼接时转义 `===` 标记,防止画像文本逃逸出上下文区。

### 4.3 内容生产流水线

```
选题(手动/AI 推荐) → 大纲 → 草稿(母版) → 多平台改写 → 质检 → 审核 → 排期/发布
```

- **母版内容**:一次创作产出母版,各平台版本由 `content-repurposing` + `platform_rules` 派生。
- **版本管理**:每次改写/编辑生成 `content_versions` 记录,可回滚。
- **产物归档**:每个选题 = 一个 `project`,文件落 `storage/projects/<project_id>/`(COS 同构):
  ```
  <project_id>/
    final.md / final.mp4 / cover.png     # 成品
    assets/                              # 中间件
    manifest.json                        # 项目元数据(DB 为准,文件为快照)
  ```

#### 4.3.1 审稿协作(批次 2 已落地)

- 行内评论:新表 `content_comments`(见 5.1)按内容与版本保存评论,锚点为正文码点区间加引用与前后文;跨版本按引用自动重定位,失败时标记为已失效而不是丢弃。评论支持一层回复、解决/重开;创建/解决/重开为 editor 及以上,删除仅作者本人或 admin。
- 免登录审稿:新表 `review_shares` 保存 `view` / `comment` 两种作用域与 1 / 7 / 30 天有效期,令牌为独立 JWT(`typ=review_share`),按 `jti` 支持吊销,过期或吊销返回 410 `review_share_expired`;访客评论只允许顶层,昵称 ≤40 字、正文 ≤2000 字,每令牌每 IP 每分钟 5 条、每小时 30 条(`guest_comment_rate_limited`)。公开接口只暴露单篇内容,正文图片经 15 分钟 HMAC 签名 URL 提供,签名绑定令牌、资源引用与过期时间。
- 版本对比:`GET /contents/{id}/versions/{a}/diff/{b}` 返回行级 diff;两侧正文合计超过 200KB 返回 422 `diff_too_large`,提示改用版本切换。查看评论、版本、diff 与审稿链接列表为 viewer 及以上。
- 审稿状态:内容 `status` 按 `draft → in_review → approved` 流转,`approved → in_review` 可退回,非法流转返回 409 `invalid_status_transition`,每次流转写 `content.review_status` 审计;发布前检查在未通过审稿时追加 `content_not_approved` 警告但不阻断发布。审稿链接创建/吊销写 `review_share.create` / `review_share.revoke` 审计,detail 不含令牌、签名、正文或访客昵称。

### 4.4 发布中心

#### 4.4.1 通道抽象

```python
class PublisherAdapter(Protocol):
    platform: str
    capability: Literal["auto", "semi_auto", "manual_export"]

    async def precheck(self, account: Account, content: Content,
                       profile: Profile) -> PrecheckReport: ...
    async def adapt(self, content: Content, rules: PlatformRules) -> AdaptedContent: ...
    async def publish(self, account: Account, adapted: AdaptedContent) -> PublishReceipt: ...
    async def export(self, adapted: AdaptedContent, dest: Path) -> Path: ...
```

#### 4.4.2 平台接入矩阵(全覆盖、分层落地)

| 平台 | 通道 | 能力级别 | 前置条件 | 落地阶段 |
|---|---|---|---|---|
| 微信公众号 | 官方 API(素材上传 → 草稿箱 → 发布) | auto | 微信认证的订阅号/服务号(发布接口需认证) | MVP |
| B 站 | biliup 上传工具(社区成熟项目) | auto(社区工具通道,视频二期) | 实名 + 扫码登录态 | Phase 2 |
| 抖音 | 开放平台视频发布 API | auto | **企业资质 + 应用审核** | Phase 2(资质先行申请) |
| 小红书 | 导出包 + 人工发布(可选实验性 Playwright,默认关闭) | manual_export | 无 | MVP 导出 |
| 知乎 | 导出包(富文本/图片) | manual_export | 无 | MVP 导出 |
| 快手 | 导出包(视频时随 Phase 2) | manual_export | 无 | MVP 导出 |
| 微信视频号 | 导出包 | manual_export | 无 | Phase 2 |

> 设计原则:**能力级别是数据,不是代码分支**。新增平台 = 新增 adapter + 配置,不改发布状态机。
> 小红书自动发布不内建为默认能力:平台风控与合规风险不可控,实验模块需显式开启并弹风险确认。

#### 4.4.3 发布状态机

```
draft: submit→prechecking, export→exporting, cancel→cancelled
prechecking: pass→awaiting_review, fail→precheck_failed
precheck_failed: submit→prechecking, cancel→cancelled
awaiting_review: approve→approved, reject→draft, export→exporting, cancel→cancelled
approved: publish→publishing, fail→publish_failed(系统), export→exporting, cancel→cancelled
exporting: export_done→exported, fail→export_failed
export_failed: retry→exporting, cancel→cancelled
publishing: succeed→published, fail→publish_failed
publish_failed: retry→approved, cancel→cancelled
cancelled: reopen→draft
exported / published: 终态
```
- 不变量:导出失败(`export_failed`)重试只回到 `exporting`,不能绕过人工审核到达 `approved`;`approved` 仅来自人工 `approve` 或发布失败(`publish_failed`)后的重试;`approved → fail` 仅由后台 worker 在确定性失败时使用,用户动作不暴露;`reopen` 仅用于幂等重放的内部路径。
- 幂等:`idempotency_key = content_id + version + platform + account_id`,有意不包含 `scheduled_at`;改期走独立接口(`PATCH /publish/jobs/{id}/schedule`),且仅允许在执行前修改。
- 手动导出:可从 `draft`、`awaiting_review`、`approved` 发起导出;`exported` 仅记录被导出的版本,不等于已发布;导出失败重试不能绕过审核。
- 审核快照:审核通过时冻结内容版本,之后修改需重新审核。
- 定时发布:arq worker 每分钟扫描已审核通过(`approved`)且到期的公众号任务并执行;precheck 与人工审核发生在排期之前,触发时不再二次审核。
- 动作边界:`submit` 为 precheck 内部调用的系统动作,用户动作仅 `approve` / `reject` / `cancel` / `retry`。

#### 4.4.4 发布前检查(precheck,Task 1.13 已落地)

已实现确定性检查(不含 LLM 语义检查):

1. 空正文报错;缺少标题给警告。
2. 正文去除空白后的长度对比平台下限(公众号 300 / 小红书 80 / 知乎 200,其他平台 0),上限 20000 字。
3. 广告法/平台高风险词库与人设禁区分别扫描标题和正文,报告命中的字段、位置及全部出现次数。
4. 扫描前做 NFKC 与零宽字符归一化。

接口 `POST /publish/jobs/{id}/precheck` 读取任务快照版本与项目人设禁区,执行后把报告(违禁词、长度、标题、人设禁区)写入任务的 `checks` 字段。提交(`submit`)是 precheck 内部动作,不作为用户动作暴露。

后续扩展(尚未实现):图片/视频规则、版权提示、人设一致性评分、结构完整性检查。

#### 4.4.5 公众号自动发布(Task 1.14 已落地)

- 账号绑定:`POST /accounts` 提交 AppID/Secret,Fernet 加密落库;所有响应仅返回 `credential_masked`,每个值恒为 `****`,不下发任何前缀。`PATCH /accounts/{id}` 可轮换凭据或补全 `meta`(合并语义);`DELETE /accounts/{id}` 软停用并清空密文与 meta,停用后的名称可复用(仅 active 行参与唯一约束)。
- 发布流程:`stable_token` 获取 access_token → `draft/add` 创建草稿,`media_id` 作为 `external_id` 回写。默认只建草稿,群发仍由人工在公众号后台完成;`thumb_media_id` 必填,`author` 与评论开关来自账号 `meta`。
- 人工审核边界:`POST /publish/jobs/{id}/execute` 只接受 `approved` 任务;平台异常落 `publish_failed` 并可人工 `retry`,最多 5 次;配置类错误(缺封面、凭据失效)返回 409 `account_misconfigured` 且不消耗尝试次数。
- 安全:凭据与 access_token 不入响应与日志;httpx/httpcore 日志级别固定 WARNING;失败落库再失败只记录任务 id。
- 遗留:进程崩溃导致 `publishing` 悬挂的恢复已由 4.4.7 对账实现;超时重试可能产生重复草稿,仍需人工在平台核对。

#### 4.4.6 手动导出(Task 1.15 已落地)

- 适用平台:小红书 / 知乎 / 快手 / 视频号;接口 `POST /publish/jobs/{id}/export`,可从 `draft` / `awaiting_review` / `approved` 发起;其他平台返回 409 `export_unsupported`。
- 产物:确定性 ZIP(`manifest.json` / `content.md` / `publish_guide.md`),路径 `exports/{platform}-{job_id}-v{version}.zip`,始终固定任务创建时的内容版本,后续新增版本不影响已创建的导出任务。
- 并发与幂等:导出前持久提交 `exporting` 与租约标记再执行 I/O;60 秒内的重复请求返回 409 `export_in_progress`;已 `exported` 的任务重复导出幂等返回 200;陈旧租约可恢复,重试原子覆盖同一路径。
- 失败:导出失败落 `export_failed`,返回 500 `导出失败，请稍后重试`,原始异常只进日志;写库竞态下若另一路径已完成导出,返回真实成功结果。
- 边界:`exported` 仅表示已生成人工发布包,不等于已发布;系统不提供绕过人工审核的自动发布路径。

#### 4.4.7 定时发布 worker(Task 1.16 已落地)

- 触发与范围:arq cron 每分钟扫描 `approved` + 公众号 + `scheduled_at` 已到期的任务,按到期时间排序,每批最多 10 个;跨租户扫描是系统进程行为,执行时仍按任务所属租户校验内容与账号。Phase 0/1 通过 `make worker` 单独启动,不纳入 docker-compose。
- 防重入与超时:cron 使用固定 `job_id`,上一轮未结束时不会重复入队;`job_timeout = 600s`,单批有界;每个任务独立会话,单个失败不影响后续任务。
- 悬挂对账:`publishing` 超过 `STALE_PUBLISH_SECONDS = 900` 视为结果未知,落 `publish_failed` 并提示到平台核对已有草稿,`attempts` 不变;执行与对账并发迁移时静默跳过。
- 确定性失败:缺账号 / 账号停用 / 平台不一致 / 尝试次数达上限 / 版本缺失 / 审核后内容被修改,直接置 `publish_failed` 并写 `scheduler` 事件,避免每分钟重复报错;该 `fail` 边仅系统可用。
- 重试语义:发布失败后人工 `retry` 回到 `approved`,原 `scheduled_at` 保留,下一轮扫描会再次执行;超时重试可能重复建草稿,需先在平台确认。
- 后续扩展:定时触发时补做 precheck、图片/视频规则、发布结果自动回填。

#### 4.4.8 一键公众号草稿与排版主题(批次 2 已落地)

- 排版主题:新表 `wechat_themes`(见 5.1)保存租户自定义主题,`tokens` 白名单 8 键 `fontSize/lineHeight/color/headingColor/blockquoteBg/codeBg/imageRadius/sectionPadding`,值须为 px/em/% 尺寸或十六进制/rgba 颜色,含 `expression(`、`javascript:`、`url(`、`;` 的值 422 拒绝——token 会直接渲染进公众号 HTML,不可携带脚本或外链。接口 `GET/POST /wechat-themes`、`PATCH/DELETE /wechat-themes/{id}`:读 viewer 及以上、写 editor 及以上,租户内名称唯一(409 `theme_exists`),创建/更新/删除写 `wechat.theme.*` 审计。前端发布页主题下拉为 6 套内置主题 + 自定义主题,切换后排版预览即时变化。
- 一键草稿:`POST /publish/jobs/{id}/wechat-draft`(editor 及以上,仅公众号任务,请求体可选 `theme_id`)依次执行:按主题 tokens 渲染 HTML → 正文 `<img src>` 逐个上传公众号永久素材并替换为图床回链 URL(相同图片按 sha256 去重;单图失败保留原图,不阻断整体)→ 封面:优先把版本 `meta.cover` 上传为封面素材,否则回退账号 `meta.thumb_media_id`,两者皆缺返回 409 → `draft/add` 创建草稿并把 `media_id` 回写 `publish_jobs.external_id`;审计 `publish.wechat.draft`(detail 记主题来源 builtin/自定义)。
- 边界:该接口只建草稿不群发,与 4.4.5 一致;账号停用或凭据缺失返回 409,平台侧失败 502。

### 4.5 归因与画像回写

- **数据采集**:
  - 一期已落地:手动 CSV 导入(见 4.5.1)。
  - 批次 2 已落地:公众号官方数据统计接口(阅读、点赞、分享、收藏)的每日定时拉取与未匹配文章人工指派(见 4.5.3)。
  - 其它平台:一期手动录入/CSV 导入(字段映射模板),二期探索官方开放数据或授权采集。
- **指标快照**:`analytics_snapshots` 按 `内容 × 平台 × 日期` 唯一,六项指标(阅读/点赞/评论/转发/收藏/涨粉)使用 bigint,保留原始 `raw` jsonb 以便指标扩展。
- **复盘报告**:`postmortem` 技能基于最新快照 + 画像生成结论(有效结构、失败原因、下步建议),结果随内容归档(Task 1.18 已落地,见 4.5.2)。
- **回写**:复盘结果自动抽取最多 3 条记忆写入 `profile_memories`,标注来源 `postmortem`,可人工删除;非法或低质量候选不落库。

#### 4.5.1 CSV 指标导入与项目概览(Task 1.17 已落地)

- 导入:`POST /api/analytics/import`,multipart CSV,5MB 上限;必需列 `content_id / platform / captured_at`;逐行校验租户归属、严格 `YYYY-MM-DD`、ASCII 非负整数、平台与内容一致、拒绝 NUL/控制字符;坏行跳过并返回错误列表(最多 100 条),不中断整批。
- 幂等:按 `(tenant_id, content_id, platform, captured_at)` 使用方言 `INSERT ... ON CONFLICT DO UPDATE` 批量 upsert,同一日期重复导入覆盖指标与原始行;`upserted` 统计成功处理行数。
- 导入模板:`GET/POST /api/analytics/import-profiles` 与 `PATCH/DELETE /api/analytics/import-profiles/{id}` 维护「CSV 列 → 指标字段」映射;目标仅限 `content_id|external_id|title|captured_at|views|likes|comments|shares|saves|followers_delta`,必须含 `captured_at` 及 `content_id|external_id|title` 之一,列名不可重复;同一平台仅一个默认模板,名称在租户内同平台唯一。
- 映射解析:携带 `profile_id` 时表头只校验映射用到的列,缺失报 `CSV 缺少映射列：…`;内容依次尝试 `content_id` → `external_id`(对应 `publish_jobs.external_id`)→ `title`(去空格精确匹配,同名歧义视为找不到),但 `content_id` 非空却无法解析(非法 UUID 或不属于当前租户)时该行直接判失败、不回退到后两者,失败提示「找不到对应内容」;映射后仍走既有校验(含 NUL/控制字符)。
- 预览与试运行:`POST /api/analytics/import/preview?profile_id=` 只校验不落库,返回 `rows_total/rows_valid/rows_invalid/errors/sample`;`POST /api/analytics/import?profile_id=&dry_run=true` 复用同一解析结果但不写库。
- 概览:`GET /api/analytics/overview?project_id=`,按租户校验项目;用窗口函数一次取出每个内容的最新快照,合计只累加最新值,并计算互动率 `(点赞+评论+转发+收藏)/阅读`;无数据内容返回 `has_data=false`。
- 错误语义:缺少/重复列、编码错误、CSV 结构错误 → 422 `invalid_csv`;超限 → 413 `file_too_large`;并发冲突 → 409 `import_conflict`;数值/写入数据错误 → 422 `invalid_data`。
- 边界:平台维度必须与内容自身平台一致(内容本身即单平台,跨平台内容通过一稿多改生成独立内容);未接入平台官方自动采集。

#### 4.5.2 复盘与画像记忆回写(Task 1.18 已落地)

- 接口:`POST /api/analytics/contents/{content_id}/postmortem`,请求体 `{"skill_id":"postmortem"}`;内容与项目按租户过滤,无指标返回 409 `no_metrics`,技能停用返回 409 `skill_disabled`,未知技能在加载 LLM 网关前返回 404。
- 输入:最新快照六项指标、按 `content.current_version` 固定的版本正文摘录(500 字)、标题 / 平台 / 快照日期;画像存在时注入画像描述与按权重排序的前 12 条记忆。
- 执行:内容 / 指标 / 技能校验通过后才解析租户默认 LLM 提供商(未配置返回 400 `llm_not_configured`),经 `SkillExecutor` 执行并写 `skill_runs` 审计。
- 输出清洗:必须是 JSON 对象;候选 `content` 必须为非空字符串(截断 200 字),`kind` 回退 `insight`,权重仅接受有限数值并钳制 0–1(缺省 0.5),每次最多回写 3 条;按“去空白 → 截断 → 压缩空白”与既有记忆及本批候选去重。
- 归档:报告、`postmortem_at`、`postmortem_run_id` 合并写入 `content.meta`;项目无画像时仍生成报告但不回写。
- 错误语义:`ManifestError` → 404;输入 schema → 422 `skill_inputs_invalid`;沙箱脚本 → 500 `skill_script_failed`;输出异常 → 502 `skill_output_invalid`(固定文案,细节仅进 `skill_runs.error`)。
- 边界:无批量复盘与定时复盘;`publish_time` 暂用快照采集日期;生成记忆权重与手工记忆量纲尚未统一。

#### 4.5.3 公众号数据回收(批次 2 已落地)

- 定时:worker cron `metrics-refresh` 每天 UTC 22:10(即北京时间次日 06:10)执行,对启用租户中 `active` 的公众号账号各拉取近 7 天数据;跨租户扫描为系统行为,逐账号独立会话,单账号失败只记日志不影响其他账号。
- 字段映射 `WECHAT_METRIC_MAP`:`int_page_read_user→views`、`like_user→likes`、`share_user→shares`、`add_to_fav_user→saves`;公众号接口无 `comments/followers_delta` 口径。
- 匹配:文章标题去空白后在租户内精确匹配 `contents.title`,唯一命中落快照(`raw` 记 `source: wechat_api` 与 `msgid`);未命中或歧义命中聚合写入 `analytics_unmatched_articles`(按日合并 `metrics["daily"]`;`getarticletotal` 为累计口径,只并入未匹配行的 `metrics["totals"]`,不写快照,避免双写重复计数)。
- 合并 upsert:快照按(租户 × 内容 × 平台 × 日期)冲突时只覆盖 `views/likes/shares/saves` 与 `raw`,已存在行的 `comments/followers_delta` 保留原值(新行写 0),不复用 CSV 导入的全字段 upsert(后者会清零这两个口径)。
- 人工指派:`GET /analytics/unmatched` 列出未解决项,`POST /analytics/unmatched/{id}/assign` 把 `metrics["daily"]` 逐日回写为快照并置 `resolved_*`,列表项随即消失;跨租户的未匹配行/内容一律按不存在处理(404)。
- 停用与重测:回收遇接口权限被拒(errcode 48001 / 61023)即置 `meta.metrics_capability = unavailable` 并在后续回收跳过该账号,通知中心持续显示「公众号数据回收已停用」;`POST /accounts/{id}/metrics-test`(admin)用昨日 `getarticlesummary` 探测,权限拒绝改写为 `unavailable`,其他失败返回 502 且不改写能力,成功写回 `available`。

### 4.6 内容日历与排期

- 日历条目:`idea / draft / scheduled / published / activity` 五种类型。
- 与 `publish_jobs.scheduled_at` 联动;拖拽改期 = 更新排期并重建定时任务。
- 节日/节点:一期内置静态节日表(JSON),二期接入 Easel `event-calendar` 方法论与外部数据源。

### 4.7 对话入口(受控 Agent)

- 会话与消息落库(`conversations` / `messages`),支持多会话、按项目绑定。
- SSE 流式:文本增量 + 工具调用状态事件(`skill_started / skill_progress / skill_done / error`)。
- 工具白名单 = 已启用技能 + 只读查询工具(项目/画像/内容检索),**不含**发布、删除、任意网络请求。
- 多轮参数补齐:缺参反问,最多 2 轮,超限降级为表单引导。

### 4.8 设置与模型网关

- 供应商配置:名称、协议(openai-compatible / anthropic)、base_url、api_key(加密)、可用模型列表。
- 模型档位映射:`fast / standard / premium` 各绑定一个模型,技能 manifest 只引用档位,便于全局换模型控成本。
- 连通性自测 + 模型列表拉取(参考 Easel Web 设置页交互)。
- API Key 使用 Fernet(密钥在环境变量)加密落库,前端只回显掩码。

### 4.9 运行归档与选题清理

- 归档:`POST /api/workflow-runs/{id}/archive` 仅接受终态运行(`succeeded/failed/cancelled`),发起人或 admin/owner 可操作,活跃运行返回 `409 workflow_run_active`;`DELETE /api/workflow-runs/{id}/archive` 取消归档,未归档返回 `409 workflow_run_not_archived`;分别写 `workflow.run.archive` / `workflow.run.unarchive` 审计。
- 列表与读取:`GET /api/workflows/{id}/runs` 默认只返回未归档运行,`include_archived=true` 返回全部;运行详情、节点记录与审计不受归档影响,始终可读。
- 不硬删:归档只写 `workflow_runs.archived_at`(迁移新增列),不删除 `workflow_node_runs`、运行结果与审计。
- 选题清理:工作流运行被取消或因审批驳回而失败时,自动删除本次运行及其 agent 子运行写入、且 `project_id IS NULL` 的选题;`topic_ideas.source_run_id` 标记写入来源,已转项目的选题保留。
- 审计:清理写 `topic.cleanup`(actor=system),detail 仅含 `deleted` 数量与 `reason`(`cancelled` / `rejected` / `approval_rejected`;工作流层审批或审核节点驳回记 `rejected`,agent 子运行内工具审批驳回记 `approval_rejected`),不含选题正文;无删除时不写审计。

---

## 5. 数据模型

> 所有业务表从 Day 1 带 `tenant_id`(MVP 固定 `default`),为 SaaS 演进预留。时间统一 `timestamptz`。

### 5.1 核心表

| 表 | 关键字段 | 说明 |
|---|---|---|
| `tenants` | id, name, plan, created_at | MVP 仅 default 一行 |
| `users` | id, tenant_id, email, password_hash, role | role: owner/editor/viewer(预留) |
| `profiles` | id, tenant_id, name, positioning, style, audience, platforms(jsonb), preferences_redlines(jsonb) | 画像主体 |
| `profile_memories` | id, tenant_id, profile_id, kind, content, weight, source, tags(jsonb) | 长期记忆;(tenant_id, profile_id) 外键兜底;复盘回写 source=postmortem |
| `projects` | id, tenant_id, profile_id, title, topic, status, created_at | 一个选题 = 一个项目 |
| `contents` | id, project_id, platform, content_type, title, body_md, adapted(jsonb), status, current_version | 平台版本 |
| `content_versions` | id, content_id, body_md, assets(jsonb), change_note, created_at | 版本快照 |
| `assets` | id, project_id, content_id?, kind, storage_key, meta(jsonb) | 图片/音频/视频 |
| `platform_accounts` | id, tenant_id, platform, name, credential_enc, status, meta(jsonb) | 平台账号;密文落库、响应恒为掩码;停用清空密文;名称仅在 active 行唯一 |
| `publish_jobs` | id, content_id, platform_account_id, mode, status, scheduled_at, idempotency_key, checks(jsonb) | 发布任务,`checks` 存 precheck 报告 |
| `publish_receipts` | id, publish_job_id, platform_post_id, url, published_at, raw(jsonb) | 发布回执 |
| `analytics_snapshots` | id, tenant_id, content_id, platform, captured_at, views/likes/comments/shares/saves/followers_delta(bigint), raw(jsonb) | 指标快照,内容×平台×日期唯一 |
| `analytics_import_profiles` | id, tenant_id, name, platform, mappings(jsonb), is_default | CSV 列 → 指标字段映射;唯一 `(tenant_id, platform, name)`;部分唯一 `(tenant_id, platform) WHERE is_default` 保证每平台仅一个默认模板 |
| `analytics_unmatched_articles` | id, tenant_id, platform, title, published_at, metrics(jsonb), account_id?, resolved_content_id?, resolved_at?, resolved_by | 数据回收未匹配文章(批次 2);唯一 `(tenant_id, platform, title, published_at)`;`metrics` 按日聚合 daily 与累计 totals,指派后逐日回写快照 |
| `wechat_themes` | id, tenant_id, name, tokens(jsonb), is_active | 公众号排版主题(批次 2);唯一 `(tenant_id, name)`;`tokens` 8 键白名单校验,见 4.4.8 |
| `skills` | id, skill_id, name, layer, version, manifest(jsonb), enabled | 技能注册表 |
| `skill_runs` | id, skill_id, skill_version, content_id?, input(jsonb), output(jsonb), prompt_tokens, completion_tokens, cost, status, error, started_at, finished_at | 审计与成本 |
| `conversations` / `messages` | id, tenant_id, profile_id, title / id, conversation_id, role, content, tool_calls(jsonb) | 对话 |
| `calendar_entries` | id, profile_id, date, kind, content_id?, note | 内容日历 |
| `llm_providers` | id, tenant_id, name, protocol, base_url, api_key_encrypted, models(jsonb) | 模型供应商 |
| `settings` | tenant_id, key, value(jsonb) | 系统设置(模型档位映射等) |

### 5.2 关键约束

- `publish_jobs.idempotency_key` 唯一索引,防重复发布。
- `contents (project_id, platform, current_version)` 唯一。
- `analytics_snapshots (publish_receipt_id, captured_at::date)` 唯一,同日重复采集走 upsert。
- 删除策略:项目软删除(status=archived),对象存储保留 30 天后清理。

---

## 6. API 设计

### 6.1 约定

- Base:`/api/v1`;认证:`Authorization: Bearer <JWT>`;错误体:`{code, message, detail?}`。
- 列表接口统一分页:`?page=&page_size=`(最大 100)。
- 流式接口用 SSE(`text/event-stream`),事件类型:`message / progress / done / error`。

### 6.2 主要端点

| 模块 | 端点 | 说明 |
|---|---|---|
| 认证 | `POST /auth/login` `POST /auth/logout` `GET /auth/me` | MVP 邮箱 + 密码,JWT |
| 画像 | `GET/POST /profiles` `GET/PATCH/DELETE /profiles/{id}` `GET /profiles/{id}/memories` `DELETE /memories/{id}` | 记忆可人工删除 |
| 项目 | `GET/POST /projects` `GET/PATCH /projects/{id}` `POST /projects/{id}/archive` | |
| 内容 | `GET/POST /contents` `GET/PATCH /contents/{id}` `POST /contents/{id}/versions` `POST /contents/{id}/repurpose` | 多平台改写 |
| 技能 | `GET /skills` `POST /skills/{id}/run` `POST /skills/{id}/run/stream`(SSE) `GET /skill-runs` | 执行与审计 |
| 工作流 | `POST/DELETE /workflow-runs/{id}/archive` `GET /workflows/{id}/runs?include_archived=` | 归档仅限终态运行,发起人或 admin/owner 可操作,活跃运行 409;列表默认隐藏已归档运行 |
| 对话 | `POST /conversations` `GET /conversations/{id}/messages` `POST /chat/stream`(SSE) | 受控 Agent 入口 |
| 发布 | `POST /publish/jobs` `GET /publish/jobs` `GET /publish/jobs/{id}` `PATCH /publish/jobs/{id}/schedule` `POST /publish/jobs/{id}/actions` `POST /publish/jobs/{id}/precheck`(Task 1.13 已落地) `POST /publish/jobs/{id}/execute`(Task 1.14 已落地,仅公众号) `POST /publish/jobs/{id}/export`(Task 1.15 已落地,手动导出四平台) `POST /publish/jobs/{id}/wechat-draft`(批次 2,一键公众号草稿,见 4.4.8) | 状态机驱动;precheck 报告写入任务 `checks`;用户动作仅 `approve` / `reject` / `cancel` / `retry`,`submit` 由 precheck 内部调用;执行前先落 `publishing`;到期任务由 arq worker 每分钟扫描执行(Task 1.16 已落地) |
| 账号 | `GET/POST /accounts` `PATCH/DELETE /accounts/{id}` `POST /accounts/{id}/metrics-test`(批次 2,数据接口探测) | 公众号 AppID/Secret 绑定;凭据加密落库、响应仅掩码;DELETE 为软停用 |
| 主题 | `GET/POST /wechat-themes` `PATCH/DELETE /wechat-themes/{id}`(批次 2) | 公众号排版主题;tokens 白名单校验(见 4.4.8);读 viewer 及以上,写 editor 及以上 |
| 归因 | `POST /analytics/import` `GET /analytics/overview`(Task 1.17 已落地) `POST /analytics/contents/{id}/postmortem`(Task 1.18 已落地) `GET/POST /analytics/import-profiles` `PATCH/DELETE /analytics/import-profiles/{id}` `POST /analytics/import/preview` `POST /analytics/import?profile_id=&dry_run=`(批次 1) `GET /analytics/unmatched` `POST /analytics/unmatched/{id}/assign`(批次 2,见 4.5.3) | CSV 导入 + 项目概览 + 复盘与画像记忆回写;导入模板、映射预览与试运行;公众号数据回收的未匹配文章列表与人工指派 |
| 日历 | `GET/POST /calendar` `PATCH/DELETE /calendar/{id}` | |
| 媒体 | `POST /projects/{id}/media/{skill_id}`(202 入队) `GET /projects/{id}/media/jobs/{job_id}` `POST /projects/{id}/media/jobs/{job_id}/retry` `GET /projects/{id}/media` `GET /projects/{id}/files/preview` | 生成走 arq worker;`media_jobs` 记录状态与错误;失败可重试;预览按 MIME 白名单 |
| 设置 | `GET/PUT /settings/llm-providers` `POST /settings/llm-providers/{id}/test` `GET /settings/models` | 密钥掩码返回 |

### 6.3 异步任务

- `POST /skills/{id}/run` 同步短任务(<30s)直接返回;长任务返回 `202 + task_id`,前端轮询或 SSE 订阅。
- 视频/批量处理一律走 arq worker;媒体任务以 `media_jobs.status` 为对外状态源,`skill_runs` 保留执行审计。LLM 失败时 `tts-voiceover` 可降级为原始稿合成并记录 `llm_fallback`。
- 定时发布由 arq cron 每分钟扫描 `approved` 且到期的公众号任务;worker 通过 `make worker` 启动,与 API 进程分离。

---

## 7. 非功能性设计

### 7.1 安全

- 密码:argon2id;JWT 短有效期(24h),MVP 不做 refresh token。
- 密钥:LLM Key、平台 Secret、登录态一律 Fernet 加密落库,日志中打码。
- 技能脚本沙箱:限定工作目录、命令白名单、超时(默认 120s)、并发上限;禁止 `shell=True` 拼接用户输入。
- Prompt 注入防护:用户内容与系统指令分区;画像注入标记转义;工具白名单;输出渲染走 DOMPurify。
- 限流:登录 5 次/分钟;LLM 生成接口按租户并发上限(默认 2)。
- SSRF:仅允许配置化的供应商 base_url 域名白名单;工具层不开放任意 URL 抓取。

### 7.2 合规

- 发布默认「人工审核」模式;自动发布需账号级显式开启。
- 不内建逆向自动发布;实验性通道需二次确认 + 风险提示。
- 敏感词库 + 版权来源提示 + 生成内容标注「AI 辅助创作」选项。
- 数据留存:用户内容与登录态可一键删除;备份保留 30 天。

### 7.3 可观测

- 结构化日志(structlog JSON):request_id、tenant_id、skill_id、耗时。
- 成本报表:`skill_runs` 聚合 token 与费用,按技能/模型/天维度展示。
- 健康检查:`/healthz`(进程)、`/readyz`(DB/Redis/存储)。

### 7.4 测试

- 后端:pytest + pytest-asyncio,覆盖率目标 70%(核心状态机与 adapter 90%)。
- 技能 eval:`tests/*.prompt/expected` 冒烟,LLM 输出断言用关键字与结构校验,不比对全文。
- 前端:关键页面组件测试 + 播放式 E2E(Playwright 测自己的应用,与平台自动化无关)。
- CI:lint(ruff)+ 类型(mypy 基础检查)+ 单测 + 技能校验脚本。

### 7.5 性能与成本

- 流式优先,首 token 延迟为目标指标(<3s,取决于供应商)。
- 技能上下文预算:系统提示 + 画像 + references 合计 ≤ 4000 token(manifest 声明,校验脚本拦截超限)。
- 缓存:热榜/素材元数据短缓存;同一内容重复改写命中技能结果缓存(按内容 hash)。
- 模型档位化:低价值任务用 fast 档,创作主任务用 standard/premium。

---

## 8. 开发路线图

### Phase 0 — 脚手架(第 1 周)

- 仓库初始化、Docker Compose、Alembic 初始迁移、登录、LLM 供应商设置页、`/healthz`。
- **验收**:本地一键起服务;页面配置模型后流式对话返回内容。

### Phase 1 — MVP 闭环(第 2-5 周)

- 画像 CRUD + prompt 注入;技能执行器 + 首批 12 技能;创作会话;内容库;版本管理。
- 公众号发布全链路:素材上传 → 草稿 → 提交(默认人工审核);导出包(小红书/知乎/快手/视频号格式)。
- 归因:手动录入 + CSV 导入;复盘报告;画像记忆回写。
- **验收**:
  1. 从选题到公众号发布(人工审核)全流程 ≤ 10 分钟;
  2. 发布前检查能拦截超长标题、敏感词、缺封面;
  3. 复盘报告生成并可一键写回画像;
  4. 一键导出小红书/知乎格式包。

### Phase 2 — 平台与媒体扩展(第 6-8 周)

- 抖音企业资质就绪后接官方发布 API;B 站视频发布;视频号导出。
- 搬运视频/TTS/字幕技能(ffmpeg + edge-tts + faster-whisper + rembg)。
- 内容日历 + 定时发布;评论洞察;pgvector 记忆检索;热榜发现层接入。
- **验收**:定时发布可重放且幂等;视频技能产出可在内容库预览。
- **进展(2026-11-04)**:定时发布与重排已在 Phase 1 交付;对象存储抽象(本地/S3 兼容,真实 MinIO 已联调)、内容日历、pgvector 记忆检索(真实千问 embedding + HNSW)已交付。`short-video` 与 `tts-voiceover` 媒体技能已交付:千问分镜 → edge-tts → ffmpeg → 媒体 API 导入 → 鉴权预览全链路真实环境验收通过。媒体生成已改为 arq 后台任务 + 前端轮询,失败可重试;配音在 LLM 限流/不可用时降级为原始稿合成。抖音/B 站自动发布仍待平台资质;搬运视频(faster-whisper)与抠图(rembg)未实现。

### Phase 3 — SaaS 化(第 9-12 周)

- 多租户隔离验证、租户管理、订阅计费、团队成员与权限、审计日志。
- **验收**:两个租户数据互不可见;计费与用量报表准确。

### Phase 4 — 商业化(第 13-16 周)

- 可配置套餐（平台级 `plans`）、租户套餐绑定、分项计量（输入/输出 token 计费，运行次数与媒体用量为指标）。
- 北京时间自然月账期；平台管理员关账生成不可变账单，支持重开重算；租户账单页与跨租户用量总览。
- **验收**:两个租户用量与账单互不可见；关账金额等于月费加分项向上取整费用；改价与删数据不影响已关账账单。

---

## 9. 风险与对策

| 风险 | 影响 | 对策 |
|---|---|---|
| 抖音/视频号等平台 API 资质不确定 | 自动发布延期 | 能力分层 + 导出兜底;资质提前申请,roadmap 不依赖单一平台 |
| LLM 输出不稳定 | 内容质量波动 | 结构化输出 + references few-shot + 质量门禁 + 默认人工审核 |
| Token 成本失控 | 运营成本高 | 档位化模型、上下文预算校验、缓存、成本看板 |
| 范围蔓延(113 技能诱惑) | 永远发不了版 | MVP 技能清单冻结;一次只搬被用到的技能 |
| 平台 API 变更 | 发布失败 | Adapter 隔离 + 契约测试 + 失败告警 |
| 单人维护 | 交付慢 | YAGNI;先跑通闭环再加能力;自动化测试保底线 |
| 逆向发布诱惑 | 封号/合规 | 默认关闭实验模块;文档与 UI 双提示 |

---

## 10. 附录

### 10.1 Easel 资产搬运映射

| 本项目路径 | 来源 |
|---|---|
| `skills/*/scripts/*.py`(卡片/图片/媒体) | `Easel/skills/builtin/{card-*,image-*,remove-bg,poster-hero}/scripts` |
| `skills/shared/`(ffmpeg 封装、通用工具) | `Easel/skills/shared/scripts` |
| `skills/*/references/*.md`(平台规则) | 对应 `Easel/skills/builtin/skill-*-publisher/SKILL.md` 与方法论文档 |
| `skills/*/tests/*` | 对应 Easel 技能 tests,改写断言格式 |
| `docs/platform-rules/` | 由 Easel 各 publisher skill 规则整理 |
| 二期:热榜源 | `Easel/skills/shared/hotlist-apis.md` |
| 二期:视频/TTS 脚本 | `Easel/skills/builtin/{ai-video-gen,tts-voiceover,auto-subtitle,video-editing,...}/scripts` |

搬运约定:保留 Apache 2.0 声明与出处注释;不引入其 OpenClaw 相关依赖;脚本入本项目后纳入 lint 与测试。

### 10.2 发布适配器伪代码

```python
class WeChatMPAdapter:
    platform = "wechat_mp"
    capability = "auto"

    async def precheck(self, account, content, profile):
        issues = []
        if len(content.title) > 64:
            issues.append(Issue(level="block", msg="标题超过 64 字"))
        issues += await scan_risk_words(content.body_md)
        issues += await persona_check(content, profile)   # 仅 warning
        return PrecheckReport(issues=issues)

    async def adapt(self, content, rules):
        html = render_markdown_to_wechat_html(content.body_md, content.assets)
        return AdaptedContent(title=content.title, html=html, images=content.images)

    async def publish(self, account, adapted):
        token = await self._get_access_token(account)     # 缓存至过期前 5 分钟
        media_ids = [await self._upload_image(token, img) for img in adapted.images]
        draft_id = await self._add_draft(token, adapted, media_ids)
        publish_id = await self._freepublish(token, draft_id)   # 需认证号权限
        return PublishReceipt(platform_post_id=publish_id)
```

### 10.3 参考资料

- Easel 仓库与文档:`SKILL-SPEC.md`、`docs/prompt-stack.md`、`skills/shared/hotlist-apis.md`
- 微信公众号开放文档:素材管理 / 草稿箱 / 发布接口 / 数据统计
- 抖音开放平台:视频发布能力与资质要求
- biliup 项目: B 站投稿工具
- 方案 C 方法论:确定性工作流 + 受控 Agent 的边界设计(本文件 §3.2)
