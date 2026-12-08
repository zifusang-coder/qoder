# 审稿协作（批次 2）

## 能力

- 行内评论：锚定正文选中文字，跨版本自动重新定位；定位失败显示为「已失效定位」，不静默丢弃。
- 免登录审稿：`view` / `comment` 两种作用域，有效期 1 / 7 / 30 天，可随时吊销。
- 版本对比：行级 diff，正文两侧合计超过 200KB 时提示改用版本切换。
- 审稿状态：`draft → in_review → approved`，`approved → in_review` 可退回；发布前检查给出「稿件尚未通过审稿」警告，不阻断发布。

## 权限

| 操作 | 最低角色 |
|---|---|
| 查看评论 / 版本 / diff / 审稿链接列表 | viewer |
| 创建、解决、重开评论 | editor |
| 删除评论 | 作者本人或 admin |
| 状态流转 | editor |
| 创建审稿链接 | editor |
| 吊销审稿链接 | 创建者或 admin |

## API

| 方法 | 路径 |
|---|---|
| GET | `/api/contents/{id}/comments?version=` |
| POST | `/api/contents/{id}/comments` |
| PATCH | `/api/comments/{id}` |
| DELETE | `/api/comments/{id}` |
| GET | `/api/contents/{id}/versions/{a}/diff/{b}` |
| PATCH | `/api/contents/{id}/status` |
| POST / GET | `/api/contents/{id}/review-shares` |
| DELETE | `/api/review-shares/{id}` |
| GET | `/api/public/review/{token}` |
| POST | `/api/public/review/{token}/comments` |
| GET | `/api/public/review/{token}/files?ref=&exp=&sig=` |

## 访客与安全

- 审稿令牌为独立 JWT（`typ=review_share`），数据库按 `jti` 支持吊销；过期或吊销返回 410。
- 访客评论只允许顶层评论，昵称 ≤40 字、正文 ≤2000 字；每令牌每 IP 每分钟 5 条、每小时 30 条。
- 图片通过 15 分钟 HMAC 签名 URL 提供，签名绑定令牌、资源引用与过期时间；响应带 `nosniff`，审稿页 `Referrer-Policy: no-referrer`。
- 图片引用支持项目文件与素材库两种：`public_review` 会把正文中的 `nm-asset:{id}` 列入 `files`，`GET /files?ref=nm-asset:{id}` 校验签名后按租户读取未删除素材；素材软删除或跨租户时返回 404，正文保留原图。
- 审计只记录审稿链接创建/吊销与状态流转，不记录令牌、签名、正文或访客昵称。

## 已知限制

- 评论锚点按字符码点存储；含 emoji 等增补平面字符的正文里，锚点可能偏移一个字符宽度。
- 免登录审稿页不展示被评论文字的原句，只显示评论内容与锚点状态。

## 错误码

| code | HTTP | 场景 |
|---|---|---|
| `content_not_found` / `comment_not_found` / `review_share_not_found` | 404 | 不存在或跨租户 |
| `review_share_expired` | 410 | 令牌过期或已吊销 |
| `review_share_scope_denied` | 403 | view 令牌尝试评论 |
| `guest_comment_rate_limited` | 429 | 访客评论超频 |
| `diff_too_large` | 422 | 版本对比正文过大 |
| `invalid_anchor` | 400 | 评论锚点越界或超过 300 字 |
| `invalid_parent` | 400 | 回复层级超过一层 |
| `invalid_status_transition` | 409 | 审稿状态流转不允许 |
| `review_file_signature_invalid` | 403 | 图片签名错误或过期 |
| `content_not_approved` | —（precheck warn） | 发布前检查警告 |

## 验收步骤

1. `make dev` 启动后端，`cd web && npm run dev` 启动前端，登录管理员账号。
2. 项目详情创建内容与至少两个版本；选中正文文字添加评论；在另一版本确认评论重新定位。
3. 提交审稿 → 标记通过 → 退回，确认状态与审计记录。
4. 生成「可评论 / 7 天」链接，在无痕窗口打开 `/review/{token}`，确认图片可见、访客可评论、`view` 链接不能评论。
5. 发布页创建发布任务并执行检查，确认出现「稿件尚未通过审稿」警告且任务仍可继续；任务卡片显示待处理评论数。
