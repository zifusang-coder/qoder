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
- 一键公众号草稿会读取素材字节并上传微信图床（与项目文件图片共用去重缓存）；素材已删除或读取失败时保留原图并列入未替换，并在 `publish.wechat.draft` 审计 detail 的 `unreplaced` 字段记录未替换数量。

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
