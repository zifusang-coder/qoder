"""DashScope 图像模型配置加载与异步生图。

本模块只做常量、配置读取与生成流程，导入时不产生 DB/事件循环副作用。
"""

import asyncio
import io
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx
from cryptography.fernet import InvalidToken
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.errors import AppError
from app.models.settings import LLMProvider
from app.security import decrypt_secret

DEFAULT_IMAGE_BASE_URL = "https://dashscope.aliyuncs.com"
DEFAULT_IMAGE_MODEL = "wanx2.1-t2i-turbo"
RATIO_SIZES: dict[str, tuple[int, int]] = {
    "wechat_cover": (900, 383),
    "xhs_first": (1080, 1440),
    "video_cover": (1280, 720),
}

_SUBMIT_PATH = "/api/v1/services/aigc/text2image/image-synthesis"
_TASK_PATH = "/api/v1/tasks/{task_id}"
# DashScope wanx2.1 尺寸约束：两边均落在 [512, 1440]
_MIN_SIDE, _MAX_SIDE = 512, 1440
_MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024
_REQUEST_TIMEOUT = httpx.Timeout(30.0)
_ALLOWED_DOWNLOAD_SUFFIX = ".aliyuncs.com"

# 内容安全终态错误码（绝不重试）
_CONTENT_REJECTED_CODES = ("DataInspectionFailed", "IPInfringementSuspect")
# 配额类错误码（终态，429）
_QUOTA_CODE_MARKERS = ("Throttling", "AllocationQuota")

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ImagegenConfig:
    base_url: str
    api_key: str
    model: str


async def load_imagegen_config(
    session: AsyncSession, tenant_id: str
) -> ImagegenConfig | None:
    """读取租户的 DashScope 图像配置；未配置或密文解不开时返回 None。"""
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
    except (InvalidToken, TypeError, ValueError):
        # MASTER_KEY 轮换或密文损坏时按未配置处理，不向上抛错
        return None
    return ImagegenConfig(
        base_url=row.base_url or DEFAULT_IMAGE_BASE_URL,
        api_key=api_key,
        model=(row.tiers or {}).get("image") or DEFAULT_IMAGE_MODEL,
    )


def _clamp_side(value: int) -> int:
    return max(_MIN_SIDE, min(_MAX_SIDE, value))


def _request_size(size: tuple[int, int]) -> tuple[int, int]:
    """目标像素 → DashScope 请求尺寸：短边放大到 ≥512、长边压到 ≤1440。

    例：wechat_cover (900, 383) → 约 (1203, 512)；xhs_first/video_cover
    已在界内保持不变。最终仍以 Pillow 精确重采样回 `size`。
    """
    width, height = int(size[0]), int(size[1])
    if width <= 0 or height <= 0:
        raise AppError("image_request_failed", "图片尺寸无效", 400)
    lo, hi = min(width, height), max(width, height)
    scale = max(1.0, _MIN_SIDE / lo)
    if hi * scale > _MAX_SIDE:
        scale = _MAX_SIDE / hi
    return _clamp_side(round(width * scale)), _clamp_side(round(height * scale))


def _upstream_code(body: dict) -> str:
    """提取 DashScope 错误码（output.code 或顶层 code），仅用于错误映射与日志。"""
    output = body.get("output")
    if isinstance(output, dict):
        code = output.get("code")
        if code:
            return str(code)
    code = body.get("code")
    return str(code) if code else ""


def _quota_exceeded(message: str) -> AppError:
    return AppError("image_quota_exceeded", message, 429)


def _content_rejected(message: str) -> AppError:
    return AppError("image_content_rejected", message, 400)


def _request_failed(message: str, detail: dict | None = None) -> AppError:
    return AppError("image_request_failed", message, 502, detail=detail)


def _timeout(message: str = "图像生成超时") -> AppError:
    return AppError("image_timeout", message, 504)


def _map_upstream_code(code: str, *, default: AppError) -> AppError:
    """按 DashScope 错误码映射为终态 AppError；未识别回落到 default。"""
    if code in _CONTENT_REJECTED_CODES:
        return _content_rejected("图像生成内容审核未通过，请调整提示词")
    if any(marker in code for marker in _QUOTA_CODE_MARKERS):
        return _quota_exceeded("图像生成额度不足或被限流，请稍后重试")
    return default


async def _submit_task(
    client: httpx.AsyncClient,
    *,
    config: ImagegenConfig,
    prompt: str,
    req_size: tuple[int, int],
    negative_prompt: str | None,
    retries: int,
    backoff: Callable[[float], Awaitable[None]],
) -> str:
    """提交生图任务并返回 task_id；5xx/网络错误重试，其余错误终态。"""
    url = f"{config.base_url.rstrip('/')}{_SUBMIT_PATH}"
    headers = {
        "Authorization": f"Bearer {config.api_key}",
        "X-DashScope-Async": "enable",
    }
    payload: dict = {
        "model": config.model,
        "input": {"prompt": prompt},
        "parameters": {
            "size": f"{req_size[0]}*{req_size[1]}",
            "n": 1,
            "watermark": False,
        },
    }
    if negative_prompt:
        payload["input"]["negative_prompt"] = negative_prompt

    for attempt in range(retries + 1):
        try:
            response = await client.post(url, headers=headers, json=payload)
        except httpx.RequestError as exc:
            # 超时（TimeoutException 是 RequestError 子类）与网络错误同样走重试；
            # image_timeout 仅保留给轮询预算耗尽的场景
            if attempt < retries:
                await backoff(0.5 * (2**attempt))
                continue
            raise _request_failed("图像服务暂时不可用") from exc

        if response.status_code == 429:
            raise _quota_exceeded("图像生成额度不足或被限流，请稍后重试")
        try:
            body = response.json()
        except ValueError:
            body = {}
        code = _upstream_code(body) if isinstance(body, dict) else ""
        if response.status_code >= 500:
            if attempt < retries:
                await backoff(0.5 * (2**attempt))
                continue
            raise _map_upstream_code(
                code, default=_request_failed("图像服务返回错误")
            )
        if not response.is_success:
            # 其余 4xx 终态，不重试
            raise _map_upstream_code(
                code, default=_request_failed("图像生成请求被拒绝")
            )

        if not isinstance(body, dict):
            raise _request_failed("图像服务返回格式异常")
        output = body.get("output")
        task_id = str((output or {}).get("task_id") or "") if isinstance(output, dict) else ""
        if not task_id:
            raise _map_upstream_code(
                code, default=_request_failed("图像服务未返回任务 ID")
            )
        logger.info(
            "imagegen task submitted model=%s size=%s*%s request_id=%s",
            config.model,
            req_size[0],
            req_size[1],
            body.get("request_id"),
        )
        return task_id

    raise _request_failed("图像生成请求失败")


async def _poll_task(
    client: httpx.AsyncClient,
    *,
    config: ImagegenConfig,
    task_id: str,
    poll_interval: float,
    timeout: float,
) -> str:
    """轮询任务直至终态，返回结果图片 URL；超时抛 image_timeout。"""
    url = f"{config.base_url.rstrip('/')}{_TASK_PATH.format(task_id=task_id)}"
    headers = {"Authorization": f"Bearer {config.api_key}"}
    deadline = time.monotonic() + timeout

    while True:
        try:
            response = await client.get(url, headers=headers)
        except httpx.RequestError as exc:
            # 轮询期间的单次请求超时/网络抖动是瞬态：任务已消耗一次生成额度，
            # 继续轮询直至整体 deadline；只有预算耗尽才判 image_timeout
            logger.warning(
                "imagegen poll transient error task_id=%s error=%s", task_id, exc
            )
            if time.monotonic() >= deadline:
                raise _timeout() from exc
            if poll_interval > 0:
                await asyncio.sleep(poll_interval)
            else:
                await asyncio.sleep(0)
            continue
        try:
            body = response.json()
        except ValueError as exc:
            raise _request_failed("图像服务返回格式异常") from exc
        if not isinstance(body, dict):
            raise _request_failed("图像服务返回格式异常")
        output = body.get("output")
        output = output if isinstance(output, dict) else {}
        status = str(output.get("task_status") or "")
        code = str(output.get("code") or body.get("code") or "")
        logger.info(
            "imagegen task polled model=%s task_status=%s request_id=%s",
            config.model,
            status,
            body.get("request_id"),
        )

        if status == "SUCCEEDED":
            results = output.get("results")
            url_value = ""
            if isinstance(results, list) and results and isinstance(results[0], dict):
                url_value = str(results[0].get("url") or "")
            if not url_value:
                raise _request_failed("图像生成成功但缺少结果地址")
            return url_value
        if status == "FAILED":
            raise _map_upstream_code(
                code, default=_request_failed("图像生成任务失败")
            )
        if status in ("CANCELED", "UNKNOWN"):
            raise _request_failed(f"图像生成任务异常终止（{status}）")

        if time.monotonic() >= deadline:
            raise _timeout()
        if poll_interval > 0:
            await asyncio.sleep(poll_interval)
        else:
            await asyncio.sleep(0)


async def _download_image(
    client: httpx.AsyncClient, url: str
) -> bytes:
    """流式下载结果图，限制 20MB；仅允许 https 且 host 以 .aliyuncs.com 结尾。"""
    parsed = httpx.URL(url)
    host = (parsed.host or "").lower().strip(".")
    if parsed.scheme != "https" or not host.endswith(_ALLOWED_DOWNLOAD_SUFFIX):
        raise _request_failed("图片下载地址不被允许")
    try:
        async with client.stream(
            "GET", url, follow_redirects=False, timeout=_REQUEST_TIMEOUT
        ) as response:
            if response.status_code != 200:
                raise _request_failed("图片下载失败")
            chunks: list[bytes] = []
            total = 0
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > _MAX_DOWNLOAD_BYTES:
                    raise _request_failed("图片超出 20MB 上限")
                chunks.append(chunk)
    except httpx.TimeoutException as exc:
        raise _timeout("图片下载超时") from exc
    except httpx.RequestError as exc:
        raise _request_failed("图片下载失败") from exc
    data = b"".join(chunks)
    if not data:
        raise _request_failed("图片下载内容为空")
    return data


def _save_png(data: bytes, size: tuple[int, int], tenant_id: str) -> str:
    """校验图片并精确重采样到目标尺寸，PNG 落盘后返回绝对路径。"""
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            resized = image.resize((int(size[0]), int(size[1])), Image.LANCZOS)
            path = (
                get_settings().outputs_dir
                / "imagegen"
                / tenant_id
                / f"{uuid.uuid4().hex}.png"
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            resized.save(path, format="PNG")
    except AppError:
        raise
    except Exception as exc:  # 解码/写盘异常统一归一化为 image_request_failed
        raise _request_failed("图片内容无效") from exc
    logger.info(
        "imagegen saved width=%d height=%d", int(size[0]), int(size[1])
    )
    return str(path)


async def generate_image(
    prompt: str,
    *,
    size: tuple[int, int],
    negative_prompt: str | None = None,
    session: AsyncSession,
    tenant_id: str,
    client: httpx.AsyncClient | None = None,
    poll_interval: float = 2.0,
    timeout: float = 180.0,
    retries: int = 2,
    backoff: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict:
    """DashScope 异步生图：提交任务 → 轮询 → 下载 → 精确重采样落盘。

    返回 ``{"path": 绝对路径, "width": size[0], "height": size[1]}``。
    ``size`` 为最终像素；请求侧先换算到 DashScope 允许的 [512,1440] 界内。
    """
    config = await load_imagegen_config(session, tenant_id)
    if config is None:
        raise AppError("image_not_configured", "图像模型未配置", 400)

    req_size = _request_size(size)
    owns_client = client is None
    client = client or httpx.AsyncClient(timeout=_REQUEST_TIMEOUT)
    try:
        task_id = await _submit_task(
            client,
            config=config,
            prompt=prompt,
            req_size=req_size,
            negative_prompt=negative_prompt,
            retries=retries,
            backoff=backoff,
        )
        image_url = await _poll_task(
            client,
            config=config,
            task_id=task_id,
            poll_interval=poll_interval,
            timeout=timeout,
        )
        data = await _download_image(client, image_url)
    finally:
        if owns_client:
            await client.aclose()

    path = _save_png(data, size, tenant_id)
    return {"path": path, "width": int(size[0]), "height": int(size[1])}
