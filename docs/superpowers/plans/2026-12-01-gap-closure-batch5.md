# 短板补齐 批次 5（F AI 封面）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 用 DashScope（通义万相）实现 AI 封面：设置页图像模型配置 → imagegen 服务 → cover-image 技能（LLM 描述 + 生图 + Pillow 叠字）→ 媒体/发布链路接入 → 用量计费。

**Architecture:** 复用 LLMProvider 表新增 kind="dashscope" 单行存储图像模型配置（加密、只写不回显）；新增 `app/services/imagegen.py` 封装 DashScope 异步任务（提交→轮询→下载）；技能执行器新增 `imagegen` 钩子在 LLM 与后处理脚本之间生图；cover-image 技能走既有 MediaJob 管线产出 `kind="image"` 媒体；公众号场景通过既有 `version.meta["cover"]` → 素材上传自动取得 `thumb_media_id`；计费新增 `media.images` 维度。

**Tech Stack:** FastAPI + SQLAlchemy（无迁移）、httpx、Pillow、React + TypeScript + TanStack Query。

**Spec:** `docs/superpowers/specs/2026-11-29-gap-closure-design.md` §F（155–162 行）、§6（163–175 行）、§10/§12/§13。

## Global Constraints

- 批次 5 **无数据库迁移**（spec §6：设置项走现有 settings 存储）。
- 密钥复用 `encrypt_secret`/`decrypt_secret` Fernet 加密，**只写不回显**；任何响应/日志/审计不得出现明文或密文 Key。
- DashScope 异步图像 API（wanx2.1 及以下）：`POST {base_url}/api/v1/services/aigc/text2image/image-synthesis`（header `X-DashScope-Async: enable`）→ `GET {base_url}/api/v1/tasks/{task_id}` 轮询 → `output.results[0].url` 下载（24h 有效）。size 约束：宽高均 [512,1440]。
- 错误码映射：`image_quota_exceeded`、`image_content_rejected`、`image_timeout`、`image_request_failed`、`image_not_configured`，全部走 `AppError` 体系。
- 图像内容审核拒绝（`DataInspectionFailed`、`IPInfringementSuspect`）**不重试**，避免烧额度（spec §12）。
- 比例预设（spec §F）：`wechat_cover(900x383)`、`xhs_first(1080x1440)`、`video_cover(1280x720)`。
- 后端命令一律 `cd backend && uv run ...`（pytest/ruff）；前端命令在 `web/` 下 `npm ...`。
- **不改 `.env`**（本批次无需新环境变量，配置入 DB）。
- 所有新代码按既有租户隔离约定补双租户测试（无新表，主要是 API 层隔离断言）。
- 提交到 `phase-3-saas-foundation` 并推送（PR #2），每任务一次或多次小提交。
- 生成的图像文件落 `outputs_dir`，按租户目录隔离；技能脚本只能用 runner 注入的 `OUTPUTS_DIR` 环境变量，**不向脚本传任何密钥**。

---

### Task 1: 图像模型设置（后端 API + 配置加载）

**Files:**
- Create: `backend/app/services/imagegen.py`
- Modify: `backend/app/api/settings.py`
- Test: `backend/tests/test_imagegen_settings.py`

**Interfaces:**
- Produces（后续任务依赖）:
  - `app/services/imagegen.py` 常量：`DEFAULT_IMAGE_BASE_URL = "https://dashscope.aliyuncs.com"`、`DEFAULT_IMAGE_MODEL = "wanx2.1-t2i-turbo"`、`RATIO_SIZES = {"wechat_cover": (900, 383), "xhs_first": (1080, 1440), "video_cover": (1280, 720)}`
  - `@dataclass(frozen=True) class ImagegenConfig: base_url: str; api_key: str; model: str`
  - `async def load_imagegen_config(session, tenant_id: str) -> ImagegenConfig | None`
  - API：`GET /api/settings/imagegen`（登录成员即可，返回 `{"configured": bool, "model": str}`，不含任何密钥信息）；`PUT /api/settings/imagegen`（admin，写后返回同 GET 结构 + `api_key_masked`）
  - 存储：`llm_providers` 表每租户至多一行 `kind="dashscope"`（`name="dashscope-image"`、`base_url`、`api_key_enc`、`tiers={"image": model}`、`is_default=False`）

- [ ] **Step 1: RED 测试**

`backend/tests/test_imagegen_settings.py`（复用 conftest 既有 client/admin 夹具，参考 `backend/tests/test_settings.py` 的写法）：

```python
import uuid


async def test_imagegen_read_defaults_to_unconfigured(client):
    resp = await client.get("/api/settings/imagegen")
    assert resp.status_code == 200
    assert resp.json() == {"configured": False, "model": ""}


async def test_imagegen_put_requires_admin(client, member_token_headers):
    resp = await client.put(
        "/api/settings/imagegen",
        json={"base_url": "https://dashscope.aliyuncs.com", "api_key": "sk-test-123456", "model": "wanx2.1-t2i-turbo"},
        headers=member_token_headers,
    )
    assert resp.status_code == 403


async def test_imagegen_roundtrip_masks_key(client, admin_token_headers):
    payload = {
        "base_url": "https://dashscope.aliyuncs.com",
        "api_key": "sk-secret-key-123456",
        "model": "wanx2.1-t2i-plus",
    }
    resp = await client.put("/api/settings/imagegen", json=payload, headers=admin_token_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["configured"] is True
    assert body["model"] == "wanx2.1-t2i-plus"
    assert "sk-secret-key-123456" not in body.values()
    # 只写不回显：再次 GET（成员）拿不到密钥与掩码之外的任何信息
    resp = await client.get("/api/settings/imagegen")
    assert resp.json() == {"configured": True, "model": "wanx2.1-t2i-plus"}
    # 密钥以密文落库
    from sqlalchemy import select
    from app.models.settings import LLMProvider
    from app.db import session_scope  # 按项目夹具实际入口调整
    async with session_scope() as session:
        row = (await session.execute(select(LLMProvider))).scalar_one()
        assert row.kind == "dashscope"
        assert row.is_default is False
        assert row.api_key_enc != "sk-secret-key-123456"
        assert row.tiers == {"image": "wanx2.1-t2i-plus"}


async def test_imagegen_put_rejects_bad_key(client, admin_token_headers):
    resp = await client.put(
        "/api/settings/imagegen",
        json={"base_url": "https://dashscope.aliyuncs.com", "api_key": "短", "model": "wanx2.1-t2i-turbo"},
        headers=admin_token_headers,
    )
    assert resp.status_code == 422
```

按仓库夹具实际可用的 `session_scope`/事务入口调整 DB 断言部分（test_settings.py 有同款断言可抄）。

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && uv run pytest tests/test_imagegen_settings.py -v`
Expected: FAIL（404 路由不存在）

- [ ] **Step 3: 实现**

`backend/app/services/imagegen.py`：

```python
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.settings import LLMProvider
from app.security import decrypt_secret

DEFAULT_IMAGE_BASE_URL = "https://dashscope.aliyuncs.com"
DEFAULT_IMAGE_MODEL = "wanx2.1-t2i-turbo"
RATIO_SIZES: dict[str, tuple[int, int]] = {
    "wechat_cover": (900, 383),
    "xhs_first": (1080, 1440),
    "video_cover": (1280, 720),
}


@dataclass(frozen=True)
class ImagegenConfig:
    base_url: str
    api_key: str
    model: str


async def load_imagegen_config(session: AsyncSession, tenant_id: str) -> ImagegenConfig | None:
    row = (
        await session.execute(
            select(LLMProvider)
            .where(LLMProvider.tenant_id == tenant_id, LLMProvider.kind == "dashscope")
            .order_by(LLMProvider.created_at, LLMProvider.id)
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    try:
        api_key = decrypt_secret(row.api_key_enc)
    except Exception:
        return None
    return ImagegenConfig(
        base_url=row.base_url or DEFAULT_IMAGE_BASE_URL,
        api_key=api_key,
        model=(row.tiers or {}).get("image") or DEFAULT_IMAGE_MODEL,
    )
```

`backend/app/api/settings.py` 追加（模式照抄 providers 路由与 publish-daily-limit 的 SystemSetting 审计写法）：

```python
class ImagegenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_url: str = Field(default="https://dashscope.aliyuncs.com", max_length=500)
    api_key: Annotated[str, StringConstraints(strip_whitespace=True, min_length=8, max_length=512)]
    model: str = Field(default="wanx2.1-t2i-turbo", max_length=100)

    # 复用 ProviderIn 的 base_url/api_key 校验器（http 前缀、ASCII）


class ImagegenOut(BaseModel):
    configured: bool
    model: str


class ImagegenAdminOut(ImagegenOut):
    api_key_masked: str
```

路由：
- `GET /settings/imagegen`：依赖现有登录成员鉴权（用非 admin 的对应依赖，看 `app/permissions.py` 提供的最低门槛依赖，如 `authenticated`/`member_access`），查询 `load_imagegen_config`，返回 `ImagegenOut`。
- `PUT /settings/imagegen`：`admin_access`；upsert `kind="dashscope"` 行（先查后改/插），`encrypt_secret(api_key)`，`tiers={"image": model}`，`is_default=False`；写审计 `record(...)`，动作名 `"settings.imagegen.update"`；返回 `ImagegenAdminOut`（`api_key_masked` 用既有 `_mask`）。
- 审计 detail 不得含明文/密文 Key（只记 model 与 base_url）。

- [ ] **Step 4: 验证通过**

Run: `cd backend && uv run pytest tests/test_imagegen_settings.py -v && uv run ruff check app`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/imagegen.py backend/app/api/settings.py backend/tests/test_imagegen_settings.py
git commit -m "feat(imagegen): 图像模型设置与加密配置加载"
```

---

### Task 2: imagegen 服务（DashScope 异步生图）

**Files:**
- Modify: `backend/app/services/imagegen.py`
- Test: `backend/tests/test_imagegen.py`

**Interfaces:**
- Consumes: Task 1 的 `load_imagegen_config`/`ImagegenConfig`/`DEFAULT_IMAGE_*`。
- Produces（Task 3 依赖）:
  - `async def generate_image(prompt: str, *, size: tuple[int, int], negative_prompt: str | None = None, session: AsyncSession, tenant_id: str, client: httpx.AsyncClient | None = None, poll_interval: float = 2.0, timeout: float = 180.0, retries: int = 2) -> dict`
  - 返回 `{"path": str(绝对路径), "width": int, "height": int}`（width/height 为 `size` 精确值）。
  - `size` 为目标最终像素；内部换算 DashScope 请求尺寸（两边均 [512,1440]），下载后用 Pillow 精确重采样到 `size`。

- [ ] **Step 1: RED 测试**

`backend/tests/test_imagegen.py`（用 `httpx.MockTransport` 注入伪 DashScope；不依赖真实 Key）：

```python
import httpx
import pytest
from app.errors import AppError
from app.services.imagegen import generate_image

SUBMIT_PATH = "/api/v1/services/aigc/text2image/image-synthesis"


def _routes(states, *, submit_status=200, submit_body=None, fail_code=None):
    calls = {"submit": 0, "poll": 0, "download": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if SUBMIT_PATH in str(request.url.path):
            calls["submit"] += 1
            if submit_status >= 500 and calls["submit"] == 1:
                return httpx.Response(500)
            return httpx.Response(submit_status, json=submit_body or {"output": {"task_id": "t1", "task_status": "PENDING"}})
        if "/api/v1/tasks/" in str(request.url.path):
            calls["poll"] += 1
            return httpx.Response(200, json={"output": {"task_id": "t1", "task_status": states[min(calls["poll"] - 1, len(states) - 1)],
                **({"code": fail_code} if fail_code else {}),
                "results": [{"url": "https://dashscope-result-wlcb.oss-cn-wulanchabu.aliyuncs.com/1.png"}]}})
        calls["download"] += 1
        return httpx.Response(200, content=_png_bytes(64, 40))

    return handler, calls


def _png_bytes(w, h):
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (10, 120, 90)).save(buf, format="PNG")
    return buf.getvalue()


async def test_generate_image_success(db_session, tenant_id, configured_imagegen):
    handler, calls = _routes(["RUNNING", "SUCCEEDED"])
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await generate_image(
            "中国山水", size=(900, 383), session=db_session, tenant_id=tenant_id, client=client, poll_interval=0
        )
    assert result["width"] == 900 and result["height"] == 383
    from pathlib import Path
    p = Path(result["path"])
    assert p.exists()
    assert tenant_id in p.parts
    assert calls == {"submit": 1, "poll": 2, "download": 1}


async def test_generate_image_content_rejected_no_retry(db_session, tenant_id, configured_imagegen):
    handler, calls = _routes(["FAILED"], fail_code="DataInspectionFailed")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(AppError) as exc:
            await generate_image("x", size=(900, 383), session=db_session, tenant_id=tenant_id, client=client, poll_interval=0)
    assert exc.value.code == "image_content_rejected"
    assert calls["submit"] == 1  # 不重试


async def test_generate_image_quota_exceeded(db_session, tenant_id, configured_imagegen):
    handler, _ = _routes(["PENDING"])
    def quota_handler(request):
        if SUBMIT_PATH in str(request.url.path):
            return httpx.Response(429, json={"code": "Throttling", "message": "quota"})
        return httpx.Response(200, json={"output": {"task_status": "PENDING"}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(quota_handler)) as client:
        with pytest.raises(AppError) as exc:
            await generate_image("x", size=(900, 383), session=db_session, tenant_id=tenant_id, client=client, poll_interval=0)
    assert exc.value.code == "image_quota_exceeded"


async def test_generate_image_timeout(db_session, tenant_id, configured_imagegen):
    handler, _ = _routes(["RUNNING"])
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(AppError) as exc:
            await generate_image("x", size=(900, 383), session=db_session, tenant_id=tenant_id, client=client, poll_interval=0, timeout=0.05)
    assert exc.value.code == "image_timeout"


async def test_generate_image_retries_server_error(db_session, tenant_id, configured_imagegen):
    handler, calls = _routes(["SUCCEEDED"], submit_status=500)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await generate_image("x", size=(1280, 720), session=db_session, tenant_id=tenant_id, client=client, poll_interval=0)
    assert calls["submit"] == 2  # 1 次 500 + 重试成功
    assert result["width"] == 1280


async def test_generate_image_not_configured(db_session, tenant_id):
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500))) as client:
        with pytest.raises(AppError) as exc:
            await generate_image("x", size=(900, 383), session=db_session, tenant_id=tenant_id, client=client, poll_interval=0)
    assert exc.value.code == "image_not_configured"
```

夹具 `configured_imagegen`（放本文件或 conftest）：向 `llm_providers` 插入 `kind="dashscope"` 行（`encrypt_secret("sk-test")`、`tiers={"image": "wanx2.1-t2i-turbo"}`）。timeout 测试把轮询间隔调 0、总超时 0.05s。500 重试需要退避可注入（见下）。

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && uv run pytest tests/test_imagegen.py -v`
Expected: FAIL（generate_image 不存在）

- [ ] **Step 3: 实现**

`generate_image` 关键逻辑（错误映射参考 `app/llm/gateway.py:_raise_for_upstream_error`，重试参考 `app/services/trends.py:_fetch_one_source`）：

1. `config = await load_imagegen_config(session, tenant_id)`；None → `AppError("image_not_configured", "图像模型未配置", 400)`。
2. 请求尺寸换算：目标 `(w, h)` → 放大 `min(w, h)` 至 ≥512 且 `max` ≤1440（`scale = max(512 / min(w, h), ...)` 再钳制），`f"{rw}*{rh}"`；`wechat_cover` → 约 `1203*512`。
3. 提交（`retries + 1` 次循环，`await asyncio.sleep(0.5 * 2**attempt)` 退避；为测试可加 `backoff=asyncio.sleep` 注入参数，默认即可）：
   - `POST {config.base_url}{SUBMIT_PATH}`，headers `{"Authorization": f"Bearer {config.api_key}", "X-DashScope-Async": "enable"}`，json `{"model": config.model, "input": {"prompt": prompt, **({"negative_prompt": negative_prompt} if negative_prompt else {})}, "parameters": {"size": req_size, "n": 1, "watermark": False}}`。
   - 响应 429 或 body code 含 `Throttling`/`AllocationQuota` → `AppError("image_quota_exceeded", ..., 429)`（终态，不重试）；code `DataInspectionFailed`/`IPInfringementSuspect` → `AppError("image_content_rejected", ..., 400)`（终态）；4xx 其他 → `image_request_failed`（终态）；5xx/`httpx.RequestError` → 重试，耗尽 → `image_request_failed`（502）。
   - 成功 → `task_id = body["output"]["task_id"]`。
4. 轮询：`GET {base_url}/api/v1/tasks/{task_id}`，间隔 `poll_interval`，累计耗时 > `timeout` → `AppError("image_timeout", ..., 504)`。终态：`SUCCEEDED` → 取 `output["results"][0]["url"]`；`FAILED` → 按 code 映射（同上）；`CANCELED/UNKNOWN` → `image_request_failed`。
5. 下载：URL 必须为 https 且 host 以 `.aliyuncs.com` 结尾（SSRF 防护，参考 `wechat_media.py` 的域校验做法），否则 `image_request_failed`。流式下载，上限 20MB，超限 → `image_request_failed`。
6. `PIL.Image.open` 校验为图片，`resize(size, Image.LANCZOS)`，保存 PNG 到 `get_settings().outputs_dir / "imagegen" / tenant_id / f"{uuid4().hex}.png"`，返回 `{"path": str(path), "width": size[0], "height": size[1]}`。
7. 日志只记 model、size、task 状态与 request_id，**绝不记 api_key**（参考 gateway 的 `_sanitize` 思路）。

- [ ] **Step 4: 验证通过**

Run: `cd backend && uv run pytest tests/test_imagegen.py -v && uv run ruff check app`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/imagegen.py backend/tests/test_imagegen.py
git commit -m "feat(imagegen): DashScope 异步生图服务（轮询/下载/错误映射）"
```

---

### Task 3: 技能执行器 imagegen 钩子 + cover-image 技能定义

**Files:**
- Create: `skills/cover-image/manifest.yaml`、`skills/cover-image/prompt.md`
- Modify: `backend/app/skills/manifest.py`、`backend/app/skills/executor.py`
- Test: `backend/tests/test_cover_image_skill.py`

**Interfaces:**
- Consumes: Task 2 `generate_image`、`RATIO_SIZES`。
- Produces:
  - manifest 新可选键 `imagegen: bool`（默认 False）；`SkillManifest.imagegen` 字段。
  - executor 行为：`manifest.imagegen` 为真时，LLM JSON 解析后、后处理脚本前，调用 `generate_image(data["image_prompt"], size=RATIO_SIZES[inputs["ratio"]], negative_prompt=data.get("negative_prompt"), session=self.session, tenant_id=self.tenant_id)`，把结果并入 `data["image"] = {"path", "width", "height"}` 传给脚本（payload 结构 `{"inputs": {...}, "output": data}`，脚本从 `output.image.path` 取底图）。
  - 技能 `cover-image`：inputs `{title(必填), subtitle, style(必填), ratio(必填, enum wechat_cover/xhs_first/video_cover)}`，`llm: {tier: fast, temperature: 0.5}`，`tools: [llm, script]`，`imagegen: true`，`postprocess: scripts/render_cover.py`，`postprocess_timeout: 300`。

- [ ] **Step 1: RED 测试**

`backend/tests/test_cover_image_skill.py`：

```python
import json
from pathlib import Path

from app.skills.manifest import load_skill
from app.skills.registry import get_registry


def test_manifest_declares_imagegen():
    skill = get_registry().get("cover-image")
    assert skill.manifest.imagegen is True
    props = skill.manifest.inputs["properties"]
    assert props["ratio"]["enum"] == ["wechat_cover", "xhs_first", "video_cover"]
    assert set(skill.manifest.inputs["required"]) == {"title", "style", "ratio"}


def test_manifest_defaults_to_no_imagegen():
    skill = get_registry().get("xhs-cards")
    assert skill.manifest.imagegen is False


async def test_executor_calls_imagegen_and_injects_image(
    monkeypatch, tmp_path, db_session, tenant_id, fake_llm_gateway
):
    skill = get_registry().get("cover-image")
    # 伪 LLM：返回图像描述 JSON
    fake_llm_gateway.responses = [
        json.dumps({"image_prompt": "极简中国山水插画，大量留白，柔和蓝绿", "negative_prompt": "text, words, letters"})
    ]
    captured = {}

    async def fake_generate_image(prompt, *, size, negative_prompt=None, session, tenant_id, **kw):
        captured["prompt"] = prompt
        captured["size"] = size
        captured["negative_prompt"] = negative_prompt
        img = tmp_path / "base.png"
        img.write_bytes(_png_bytes(*size))
        return {"path": str(img), "width": size[0], "height": size[1]}

    monkeypatch.setattr("app.skills.executor.generate_image", fake_generate_image)
    # 伪后处理脚本：直接回显收到的 payload
    stub = tmp_path / "stub.py"
    stub.write_text(
        "import json,sys\n"
        "payload=json.load(sys.stdin)\n"
        "print(json.dumps({'echo': payload}))\n"
    )
    monkeypatch.setattr(skill.manifest, "postprocess", str(stub))  # frozen dataclass 时改用 monkeypatch.setattr(type(...)) 或构造替换
    from app.skills.executor import SkillExecutor
    executor = SkillExecutor(get_registry(), fake_llm_gateway, db_session, tenant_id)
    result = await executor.run(
        "cover-image",
        {"title": "储能进阶指南", "style": "杂志简约", "ratio": "wechat_cover"},
    )
    echo = result.data["echo"]
    assert captured["size"] == (900, 383)
    assert captured["negative_prompt"] == "text, words, letters"
    assert echo["output"]["image"]["width"] == 900
    assert echo["output"]["image"]["path"].endswith("base.png")
```

`fake_llm_gateway` 参考 `tests/test_skills*.py` 既有夹具/手写桩（gateway.complete 返回 responses 队列）。frozen dataclass 的 postprocess 替换如果 monkeypatch 不动，就在测试里直接构造 `SkillManifest` 副本（`dataclasses.replace`）。

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && uv run pytest tests/test_cover_image_skill.py -v`
Expected: FAIL（manifest 无 imagegen 字段 / cover-image 技能不存在）

- [ ] **Step 3: 实现**

`backend/app/skills/manifest.py`：`SkillManifest` 增加 `imagegen: bool = False`；`load_skill` 解析 `imagegen` 键（必须为 bool，否则 ManifestError）。

`backend/app/skills/executor.py`：`from app.services.imagegen import RATIO_SIZES, generate_image`（模块级导入便于 monkeypatch）；`run()` 在 JSON 解析成功后插入：

```python
if skill.manifest.imagegen:
    ratio = str(inputs.get("ratio") or "")
    if ratio not in RATIO_SIZES:
        raise AppError("image_ratio_invalid", f"未知封面比例 {ratio}", 400)
    if not isinstance(data, dict) or not str(data.get("image_prompt") or ""):
        raise AppError("image_prompt_missing", "模型未返回图像描述", 502)
    data["image"] = await generate_image(
        str(data["image_prompt"]),
        size=RATIO_SIZES[ratio],
        negative_prompt=(str(data["negative_prompt"]) if data.get("negative_prompt") else None),
        session=self.session,
        tenant_id=self.tenant_id,
    )
```

`skills/cover-image/manifest.yaml`：

```yaml
id: cover-image
name: AI 封面
version: "0.1.0"
layer: produce
description: 用 AI 生成封面底图并用 Pillow 叠标题/副标题/品牌角标，支持公众号/小红书/视频三种比例
inputs:
  type: object
  required: [title, style, ratio]
  properties:
    title:
      type: string
      maxLength: 60
    subtitle:
      type: string
      maxLength: 80
    style:
      type: string
      maxLength: 60
      description: 画面风格描述，如 杂志简约/国潮插画/科技渐变
    ratio:
      type: string
      enum: [wechat_cover, xhs_first, video_cover]
context:
  profile: false
  references: []
outputs:
  format: json
llm:
  tier: fast
  temperature: 0.5
tools: [llm, script]
imagegen: true
postprocess: scripts/render_cover.py
postprocess_timeout: 300
cost_estimate_tokens: 600
```

`skills/cover-image/prompt.md`：指示 LLM 读取 title/subtitle/style，输出严格 JSON `{"image_prompt": "...", "negative_prompt": "..."}`；image_prompt 用中文或英文描述画面（构图、色调、元素），**明确要求画面不含任何文字/字母/数字**（文字由后续叠字渲染）；negative_prompt 至少包含 `text, words, letters, watermark`；不要输出 JSON 以外内容。

- [ ] **Step 4: 验证通过**

Run: `cd backend && uv run pytest tests/test_cover_image_skill.py -v && uv run ruff check app`
Expected: PASS（executor 钩子不破坏既有技能测试——顺带跑 `uv run pytest tests/test_skills*`）

- [ ] **Step 5: Commit**

```bash
git add backend/app/skills/manifest.py backend/app/skills/executor.py skills/cover-image backend/tests/test_cover_image_skill.py
git commit -m "feat(cover-image): 技能定义与执行器 imagegen 钩子"
```

---

### Task 4: cover-image 渲染脚本（Pillow 叠字）

**Files:**
- Create: `skills/cover-image/scripts/render_cover.py`
- Test: `backend/tests/test_cover_image_script.py`

**Interfaces:**
- Consumes: Task 3 传入脚本的 payload：`{"inputs": {title, subtitle?, style, ratio}, "output": {image_prompt, image: {path, width, height}}}`。
- Produces（Task 5 依赖，`generate_media` 的 files 契约）: stdout JSON `{"files": [{"name": "cover.png", "path": "<绝对路径>", "kind": "image"}], "cover": "cover.png"}`；图片精确为 RATIO_SIZES[ratio] 像素。

- [ ] **Step 1: RED 测试**

`backend/tests/test_cover_image_script.py`（模式抄 `tests/test_xhs_cards.py`：subprocess 调脚本，`env` 带 `OUTPUTS_DIR`）：

```python
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "skills/cover-image/scripts/render_cover.py"


def _png_bytes(w, h):
    import io
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (30, 60, 120)).save(buf, format="PNG")
    return buf.getvalue()


def _run(payload, tmp_path):
    base = tmp_path / "base.png"
    base.write_bytes(_png_bytes(1203, 512))
    payload["output"]["image"] = {"path": str(base), "width": 1203, "height": 512}
    out_dir = tmp_path / "runs" / uuid.uuid4().hex
    env = {**os.environ, "OUTPUTS_DIR": str(out_dir)}
    proc = subprocess.run(
        [sys.executable, str(SCRIPT)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout), out_dir


def test_render_cover_wechat_ratio(tmp_path):
    payload = {
        "inputs": {"title": "储能进阶指南", "subtitle": "从入门到落地", "style": "杂志简约", "ratio": "wechat_cover"},
        "output": {"image_prompt": "x"},
    }
    data, _ = _run(payload, tmp_path)
    assert data["cover"] == "cover.png"
    assert len(data["files"]) == 1
    cover = Image.open(data["files"][0]["path"])
    assert cover.size == (900, 383)
    assert data["files"][0]["kind"] == "image"


def test_render_cover_without_subtitle(tmp_path):
    payload = {
        "inputs": {"title": "只用标题的封面", "style": "国潮", "ratio": "xhs_first"},
        "output": {"image_prompt": "x"},
    }
    data, _ = _run(payload, tmp_path)
    cover = Image.open(data["files"][0]["path"])
    assert cover.size == (1080, 1440)


def test_render_cover_rejects_missing_image(tmp_path):
    payload = {"inputs": {"title": "x", "style": "y", "ratio": "video_cover"}, "output": {}}
    proc = subprocess.run(
        [sys.executable, str(SCRIPT)],
        input=json.dumps(payload), capture_output=True, text=True,
        env={**os.environ, "OUTPUTS_DIR": str(tmp_path)}, timeout=60,
    )
    assert proc.returncode != 0
```

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && uv run pytest tests/test_cover_image_script.py -v`
Expected: FAIL（脚本不存在）

- [ ] **Step 3: 实现**

`skills/cover-image/scripts/render_cover.py`（结构抄 `skills/xhs-cards/scripts/render_cards.py`）：
- 读 stdin JSON；校验 `output.image.path` 存在且文件存在，缺失 → stderr 报错退出 1。
- `RATIO_SIZES` 本地常量（脚本自包含，与后端值一致：900x383/1080x1440/1280x720）。
- 打开底图 → `ImageOps.fit(img, RATIO_SIZES[ratio], Image.LANCZOS)`（裁剪对齐比例）→ RGB。
- 叠字（复用 xhs-cards 的字体加载器写法：候选 `/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc`、wqy-zenhei，`load_default` 兜底）：
  - 底部渐变遮罩：高约 `H*0.30`，自下而上 黑(60%) → 透明。
  - 标题：白色，字号约 `W//18`（wechat_cover 用 `W//16`），自动换行（抄 xhs-cards `wrap()`），最多 2 行，垂直锚在底部上方；有 subtitle 时标题略上移。
  - 副标题：白色 80% 透明度，字号约标题 55%。
  - 品牌角标：右下角小号白字「云AI新媒体运营系统」+ 半透明圆角底条（`rounded_rectangle`）。
- 输出目录：`inputs.output_dir`（若提供）否则 `Path(os.environ["OUTPUTS_DIR"]) / "imagegen" / uuid4().hex`（`mkdir(parents=True)`）；保存 `cover.png`。
- stdout 打印 `{"files": [{"name": "cover.png", "path": str(cover_path), "kind": "image"}], "cover": "cover.png"}`。

- [ ] **Step 4: 验证通过**

Run: `cd backend && uv run pytest tests/test_cover_image_script.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add skills/cover-image/scripts/render_cover.py backend/tests/test_cover_image_script.py
git commit -m "feat(cover-image): Pillow 叠字渲染脚本"
```

---

### Task 5: 媒体管线接入（cover-image 走 MediaJob + 封面回链内容）

**Files:**
- Modify: `backend/app/services/media.py`、`backend/app/api/projects.py`、`backend/app/api/publish.py`
- Test: `backend/tests/test_media_cover.py`

**Interfaces:**
- Consumes: Task 3/4 的 cover-image 技能与 files 契约。
- Produces:
  - `MediaIn` 新字段：`subtitle: str | None = None`、`style: str = "杂志简约"`、`ratio: Literal["wechat_cover","xhs_first","video_cover"] = "wechat_cover"`、`link_content_id: uuid.UUID | None = None`。
  - `POST /api/projects/{project_id}/media/cover-image`（202，MediaJobOut，editor）：校验 `title` 非空。
  - `POST /api/publish/jobs/{job_id}/cover`（202，MediaJobOut，editor）：按 job 解析 content → 项目，创建 cover-image MediaJob，`title=content.title`、`link_content_id=job.content_id`；job 的 content 缺失 → 400 `content_missing`。
  - `generate_media` 对 `skill_id=="cover-image"` 产出 `Content.kind="image"`；`list_project_media` 包含 `"image"`。
  - `run_media_job` 成功后：`skill_id=="cover-image"` 且 payload 含 `link_content_id` → 把封面文件 storage 相对路径写入关联内容当前版本的 `meta["cover"]`（沿用 wechat-draft 既有取用逻辑 `api/publish.py:877-900`）。
  - 用量：无需改（MediaJob 自动计入 media.jobs；Task 6 加 media.images）。

- [ ] **Step 1: RED 测试**

`backend/tests/test_media_cover.py`（复用既有 media 测试夹具，把 executor 的 imagegen 钩子与 LLM 打桩——参考 `tests/test_media.py`/`tests/test_media_jobs.py` 的打桩方式）：

```python
async def test_create_cover_media_job(client, admin_token_headers, project_id):
    resp = await client.post(
        f"/api/projects/{project_id}/media/cover-image",
        json={"title": "储能指南", "style": "杂志简约", "ratio": "wechat_cover"},
        headers=admin_token_headers,
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["skill_id"] == "cover-image"
    assert body["status"] == "queued"


async def test_create_cover_requires_title(client, admin_token_headers, project_id):
    resp = await client.post(
        f"/api/projects/{project_id}/media/cover-image",
        json={"style": "杂志简约", "ratio": "wechat_cover"},
        headers=admin_token_headers,
    )
    assert resp.status_code == 422


async def test_cover_job_produces_image_content_and_links_version(
    db_session, tenant_id, project, content, version, monkeypatch, tmp_path
):
    # 打桩 executor：跳过 LLM/imagegen/脚本，直接产出 files 契约
    ...  # 参考 test_media_jobs.py 的 run_media_job 桩
    job = await create_media_job(
        session=db_session, registry=get_registry(), tenant_id=tenant_id, project=project,
        skill_id="cover-image",
        payload={"title": "储能指南", "style": "杂志简约", "ratio": "wechat_cover", "link_content_id": str(content.id)},
    )
    await run_media_job(session=db_session, job_id=job.id, registry=get_registry(), storage=fake_storage)
    job = await db_session.get(MediaJob, job.id)
    assert job.status == "succeeded"
    from sqlalchemy import select
    image_content = (await db_session.execute(select(Content).where(Content.kind == "image"))).scalar_one()
    assert image_content.title == "储能指南"
    await db_session.refresh(version)
    assert version.meta["cover"]  # 相对路径 media/.../cover.png


async def test_list_media_includes_image(client, admin_token_headers, project_id, db_session, tenant_id, project):
    # 造一条 kind="image" Content（走上面同样的桩或直接插入）
    ...
    resp = await client.get(f"/api/projects/{project_id}/media", headers=admin_token_headers)
    assert any(item["kind"] == "image" for item in resp.json()["items"])


async def test_publish_job_cover_route(client, admin_token_headers, wechat_job, content):
    resp = await client.post(
        f"/api/publish/jobs/{wechat_job.id}/cover",
        json={"style": "杂志简约", "ratio": "wechat_cover"},
        headers=admin_token_headers,
    )
    assert resp.status_code == 202
    assert resp.json()["skill_id"] == "cover-image"
```

（`items` 结构按 `list_project_media` 实际返回字段名调整；`run_media_job` 打桩方式直接抄既有 test_media_jobs.py。）

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && uv run pytest tests/test_media_cover.py -v`
Expected: FAIL

- [ ] **Step 3: 实现**

- `services/media.py`：`MEDIA_SKILLS` 加 `"cover-image"`；`_INPUT_KEYS["cover-image"] = ("title", "subtitle", "style", "ratio")`（`link_content_id`/`platform` 不进技能输入）；`generate_media` 的 ContentKind：`kind = {"short-video": "video", "cover-image": "image"}.get(skill_id, "audio")`；`platform` 缺省 `"wechat"`（cover-image 时）。
- `run_media_job` 成功分支：若 `job.skill_id == "cover-image"` 且 `job.payload.get("link_content_id")`：加载该 Content（同租户校验）与其当前版本，取 `data["files"]` 中 `name=="cover.png"` 的 storage 相对路径（`generate_media` 已保存并返回 meta，复用其返回或按 `media/{run_id}/cover.png` 拼接——按 `generate_media` 实际可得的 relpath），写 `version.meta["cover"]`，`flag_modified` 或直接 dict 赋值后 commit。
- `api/projects.py`：`MediaIn` 加四字段；`create_project_media` 对 `skill_id=="cover-image"` 校验 `payload.title` 非空（422）；`list_project_media` 的 `Content.kind.in_({"video","audio","image"})`。
- `api/publish.py`：新增 `POST /publish/jobs/{job_id}/cover`，`CoverIn(BaseModel): style: str = "杂志简约"; ratio: Literal[...] = "wechat_cover"; subtitle: str | None = None`；解析 job（404 语义照抄其他 job 路由）、`content_id` 缺失 → 400；按 content→project 调 `create_media_job` + 入队（复用 `api/projects.py` 的 `_enqueue_media_job`，如不可导入则抽到共用位置或在 publish.py 内重复 3 行入队逻辑）；写审计 `media.create`（detail 记 job_id/content_id，不记密钥）；返回 202 `MediaJobOut`。

- [ ] **Step 4: 验证通过**

Run: `cd backend && uv run pytest tests/test_media_cover.py tests/test_media*.py tests/test_publish.py -v && uv run ruff check app`
Expected: PASS（不破坏既有 media/publish 测试）

- [ ] **Step 5: Commit**

```bash
git add backend/app/services/media.py backend/app/api/projects.py backend/app/api/publish.py backend/tests/test_media_cover.py
git commit -m "feat(cover-image): 媒体管线接入与公众号封面回链"
```

---

### Task 6: 计费 media.images 维度

**Files:**
- Modify: `backend/app/billing/dimensions.py`、`backend/app/billing/usage.py`
- Test: `backend/tests/test_billing_usage.py`（追加用例；若文件名不同按实际调整）

**Interfaces:**
- Produces: `DIMENSIONS` 增加 `Dimension("media.images", "AI 封面生成", "次")`（非 billable，与 media.jobs 同档）；`compute_usage` 返回多一个 `"media.images"` 键 = 期间内 `skill_id=="cover-image"` 的 MediaJob 行数。

- [ ] **Step 1: RED 测试**

```python
async def test_media_images_counts_cover_jobs_only(db_session, tenant_id, project_factory):
    # 造 2 条 cover-image MediaJob + 1 条 short-video MediaJob（tenant 隔离：另一租户 1 条 cover-image 不计）
    usage = await compute_usage(db_session, tenant_id, period_of_today)
    assert usage["media.images"] == 2
    assert usage["media.jobs"] == 3
```

（`period_of_today` 用 `billing.periods` 既有周期格式，如 "2026-12"；夹具照抄该文件里 media 相关既有用例。）

- [ ] **Step 2: 运行确认失败**

Run: `cd backend && uv run pytest tests/test_billing_usage.py -v`
Expected: FAIL（KeyError "media.images"）

- [ ] **Step 3: 实现**

- `dimensions.py`：`DIMENSIONS` 追加 `Dimension("media.images", "AI 封面生成", "次")`（放在 media.seconds 后）。
- `usage.py`：`_media_usage` 的 select 增加 `MediaJob.skill_id`，统计 `skill_id == "cover-image"` 的行数并返回三元组；`compute_usage` 组装 `"media.images": cover_images`。
- `build_charges` 按 `DIMENSIONS` 迭代、`limits.get(key, 0)`，旧行为不变（新维度非 billable 不产生超量费用，账单 usage/明细可见）。

- [ ] **Step 4: 验证通过**

Run: `cd backend && uv run pytest tests/test_billing*.py -v && uv run ruff check app`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add backend/app/billing/dimensions.py backend/app/billing/usage.py backend/tests/test_billing_usage.py
git commit -m "feat(billing): media.images AI 封面用量维度"
```

---

### Task 7: 前端接入（设置区块 + 项目媒体 + 发布页生成封面）

**Files:**
- Modify: `web/src/pages/Settings.tsx`、`web/src/pages/ProjectDetail.tsx`、`web/src/pages/Publish.tsx`
- Test: 视抽出的纯函数而定（见 Step 1）

**Interfaces:**
- Consumes: Task 1 `GET/PUT /api/settings/imagegen`、Task 5 `POST /api/projects/{pid}/media/cover-image`、`POST /api/publish/jobs/{jid}/cover`、媒体任务既有轮询 `GET /api/projects/{pid}/media/jobs/{job_id}`。
- Produces:
  - `Settings.tsx`「图像模型」卡片（admin 表单：Base URL / API Key / 模型名；未配置时显示空态，保存后显示「已配置 · {model}」，不回显 Key）。
  - `ProjectDetail.tsx` AI 媒体生成模式按钮第三项 `["cover-image", "AI 封面"]`：表单字段 标题/副标题/风格/比例（三选一），提交建 job 并轮询；媒体产物卡支持 `kind==="image"` 预览（`<img src={previewApiPath(...)}>`）。
  - `Publish.tsx` wechat 任务卡新增「生成封面」按钮：调 `POST /publish/jobs/{job.id}/cover`（body `{style, ratio:"wechat_cover"}`），按钮旁显示任务状态（排队/生成中/完成/失败+重试链接文案），完成后提示「封面已挂到该内容，生成草稿时将自动上传为封面素材」；图像模型未配置（`GET /settings/imagegen` 返回 `configured:false`）时按钮禁用 + tooltip「先在 设置 → 图像模型 配置 DashScope Key」。
  - `web/src/types.ts`：如需 `ImagegenStatus` 类型则补充。

- [ ] **Step 1: 抽纯函数并写 RED 测试（若可抽）**

把「比例选项标签 + 生成封面按钮禁用条件」抽成 `web/src/media.ts` 纯函数：

```ts
export const COVER_RATIOS = [
  { value: "wechat_cover", label: "公众号封面 900×383" },
  { value: "xhs_first", label: "小红书首图 1080×1440" },
  { value: "video_cover", label: "视频封面 1280×720" },
] as const;

export function coverButtonDisabled(imagegenConfigured: boolean, pending: boolean): boolean {
  return !imagegenConfigured || pending;
}
```

`web/src/media.test.ts`（或既有测试文件）追加断言：三档 label 与 value 对应、`coverButtonDisabled(true,false)===false`、`coverButtonDisabled(false,true)===true`。先跑 `npm test` 确认新断言失败。

- [ ] **Step 2: 实现三个页面**

- `Settings.tsx`：仿 LLM 提供商卡片结构——`useQuery(["imagegen"])` → `api<ImagegenStatus>("/settings/imagegen")`；`useMutation` PUT；表单默认值 `base_url="https://dashscope.aliyuncs.com"`、`model="wanx2.1-t2i-turbo"`；API Key 输入框 `type="password"`，保存成功后清空输入；`configured && model` 显示状态行「已配置 · {model}」。写操作按现有 Settings 页的 admin 门禁模式（非 admin 不渲染表单，只显示状态）。
- `ProjectDetail.tsx`：
  - 模式按钮数组加第三项；`submitMedia` 增加 cover-image 分支：body `{title, subtitle, style, ratio}`；cover-image 模式下必填校验 title。
  - 表单区按模式条件渲染：cover-image 显示 标题（input）/副标题（input，可空）/风格（input，默认「杂志简约」）/比例（select，COVER_RATIOS）。
  - `MediaPreview` 或产物卡片：`kind === "image"` 时渲染 `<img>`（src 走既有 `previewApiPath`），宽高按 `max-h-64` 约束。
- `Publish.tsx`：wechat 任务卡（`job.platform === "wechat" && canWrite` 的块内、生成草稿按钮旁）：
  - `const { data: imagegenStatus } = useQuery(["imagegen"], ...)`（`enabled: canWrite && job.platform === "wechat"` 或页面级一次查询）。
  - mutation `generateCover` → `api(`/publish/jobs/${job.id}/cover`, {method:"POST", body:{style:"杂志简约", ratio:"wechat_cover"}})`；本地 state `coverJob` 保存返回的 MediaJobOut；`useQuery` 轮询 `/projects/${coverJob.project_id}/media/jobs/${coverJob.id}`（`refetchInterval: 2000`，终态停）；状态行文案：queued→「封面排队中」running→「封面生成中…」succeeded→「封面已生成并挂到内容」failed→「封面生成失败：{error_code/error_message}」。
  - 按钮禁用用 `coverButtonDisabled(imagegenConfiged, mutation.isPending)`，disabled 时 `title` 提示配置入口。

- [ ] **Step 3: 验证**

Run: `cd web && npm test && npm run build`
Expected: PASS / 构建成功。手动 dev server 冒烟（若本会话 vite 已运行则直接页面验证）：设置页出现图像模型卡片；项目媒体页出现「AI 封面」模式；发布页 wechat 卡出现「生成封面」。

- [ ] **Step 4: Commit**

```bash
git add web/src/pages/Settings.tsx web/src/pages/ProjectDetail.tsx web/src/pages/Publish.tsx web/src/media.ts web/src/media.test.ts web/src/types.ts
git commit -m "feat(cover-image): 前端图像模型设置与生成封面入口"
```

---

### Task 8: 文档与全量验证

**Files:**
- Modify: `README.md`（功能清单加 AI 封面一条）、`docs/skills.md`（若无此文件则按现有技能文档落点，如 `docs/` 下技能清单文档；给 cover-image 补技能说明：输入/输出/比例/前置配置）、`docs/ops.md`（运维注意：图像模型在设置页配置，无新环境变量；失败错误码表 image_*）
- Test: 全量回归

- [ ] **Step 1: 文档**

- README 功能列表追加「AI 封面（DashScope 图像模型，三种比例 + 自动叠字 + 公众号封面素材自动上传）」。
- 技能文档：cover-image 输入 `{title, subtitle?, style, ratio}`、输出 `files[].path`、前置条件（设置页配置图像模型）、计费（media.images）。
- ops 文档：错误码表（image_not_configured / image_quota_exceeded / image_content_rejected / image_timeout / image_request_failed）与处置建议；明确「审核拒绝不自动重试，避免烧额度」。

- [ ] **Step 2: 全量验证**

Run:
```bash
cd backend && uv run pytest && uv run ruff check app
cd ../web && npm test && npm run build
```
Expected: 全绿。

- [ ] **Step 3: Commit & Push**

```bash
git add README.md docs/
git commit -m "docs: 批次5 AI 封面文档与错误码说明"
git push origin phase-3-saas-foundation
```

---

## 验收（真实 Key，控制者执行）

1. 设置页配置真实 DashScope Key → `GET /settings/imagegen` `configured:true`。
2. 项目媒体页用三种比例各生成一张封面：`succeeded`、产物图含叠字与角标、精确像素匹配比例。
3. 发布页 wechat 任务「生成封面」→ succeeded 后「生成公众号草稿」→ 请求体携带 `thumb_media_id`（来自自动素材上传）。
4. `GET /api/billing/usage` 当期 `media.images` ≥ 3。
5. 账单明细页可见「AI 封面生成」分项。
