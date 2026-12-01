"""generate_image 的 MockTransport 单测：不依赖真实 DashScope Key。"""

import io
import uuid
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from PIL import Image

from app.config import get_settings
from app.errors import AppError
from app.models.settings import LLMProvider
from app.security import encrypt_secret
from app.services.imagegen import generate_image

SUBMIT_PATH = "/api/v1/services/aigc/text2image/image-synthesis"
RESULT_URL = "https://dashscope-result-wlcb.oss-cn-wulanchabu.aliyuncs.com/1.png"


def _png_bytes(w: int, h: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (10, 120, 90)).save(buf, format="PNG")
    return buf.getvalue()


def _routes(states, *, submit_status=200, submit_body=None, fail_code=None):
    calls = {"submit": 0, "poll": 0, "download": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if SUBMIT_PATH in str(request.url.path):
            calls["submit"] += 1
            if submit_status >= 500 and calls["submit"] == 1:
                return httpx.Response(500)
            # 重试后的提交按成功响应（brief 草稿里 fallback 误用了 submit_status）
            status = submit_status if calls["submit"] == 1 else 200
            return httpx.Response(
                status,
                json=submit_body or {"output": {"task_id": "t1", "task_status": "PENDING"}},
            )
        if "/api/v1/tasks/" in str(request.url.path):
            calls["poll"] += 1
            status = states[min(calls["poll"] - 1, len(states) - 1)]
            body = {
                "output": {
                    "task_id": "t1",
                    "task_status": status,
                    "results": [{"url": RESULT_URL}],
                }
            }
            if fail_code:
                body["output"]["code"] = fail_code
            return httpx.Response(200, json=body)
        calls["download"] += 1
        return httpx.Response(200, content=_png_bytes(64, 40))

    return handler, calls


@pytest.fixture(autouse=True)
def _tmp_outputs(monkeypatch, tmp_path):
    # 产物落 tmp_path，避免污染仓库 outputs/ 目录
    monkeypatch.setattr(get_settings(), "outputs_dir", tmp_path)
    yield tmp_path


@pytest.fixture
def tenant_id() -> str:
    return str(uuid.uuid4())


@pytest_asyncio.fixture
async def configured_imagegen(db_session, tenant_id):
    db_session.add(
        LLMProvider(
            tenant_id=tenant_id,
            name="dashscope-image",
            kind="dashscope",
            base_url="",
            api_key_enc=encrypt_secret("sk-test"),
            tiers={"image": "wanx2.1-t2i-turbo"},
            is_default=False,
        )
    )
    await db_session.commit()


async def _no_backoff(_: float) -> None:
    return None


async def test_generate_image_success(db_session, tenant_id, configured_imagegen):
    handler, calls = _routes(["RUNNING", "SUCCEEDED"])
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await generate_image(
            "中国山水",
            size=(900, 383),
            session=db_session,
            tenant_id=tenant_id,
            client=client,
            poll_interval=0,
            backoff=_no_backoff,
        )
    assert result["width"] == 900 and result["height"] == 383
    p = Path(result["path"])
    assert p.exists()
    assert tenant_id in p.parts
    assert p.suffix == ".png"
    with Image.open(p) as saved:
        assert saved.size == (900, 383)
    assert calls == {"submit": 1, "poll": 2, "download": 1}


async def test_generate_image_content_rejected_no_retry(
    db_session, tenant_id, configured_imagegen
):
    handler, calls = _routes(["FAILED"], fail_code="DataInspectionFailed")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(AppError) as exc:
            await generate_image(
                "x",
                size=(900, 383),
                session=db_session,
                tenant_id=tenant_id,
                client=client,
                poll_interval=0,
                backoff=_no_backoff,
            )
    assert exc.value.code == "image_content_rejected"
    assert exc.value.status == 400
    assert calls["submit"] == 1  # 内容审核失败不重试


async def test_generate_image_quota_exceeded(db_session, tenant_id, configured_imagegen):
    def quota_handler(request):
        if SUBMIT_PATH in str(request.url.path):
            return httpx.Response(429, json={"code": "Throttling", "message": "quota"})
        return httpx.Response(200, json={"output": {"task_status": "PENDING"}})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(quota_handler)
    ) as client:
        with pytest.raises(AppError) as exc:
            await generate_image(
                "x",
                size=(900, 383),
                session=db_session,
                tenant_id=tenant_id,
                client=client,
                poll_interval=0,
                backoff=_no_backoff,
            )
    assert exc.value.code == "image_quota_exceeded"
    assert exc.value.status == 429


async def test_generate_image_timeout(db_session, tenant_id, configured_imagegen):
    handler, calls = _routes(["RUNNING"])
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(AppError) as exc:
            await generate_image(
                "x",
                size=(900, 383),
                session=db_session,
                tenant_id=tenant_id,
                client=client,
                poll_interval=0,
                timeout=0.05,
                backoff=_no_backoff,
            )
    assert exc.value.code == "image_timeout"
    assert exc.value.status == 504
    assert calls["submit"] == 1


async def test_generate_image_retries_server_error(db_session, tenant_id, configured_imagegen):
    handler, calls = _routes(["SUCCEEDED"], submit_status=500)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await generate_image(
            "x",
            size=(1280, 720),
            session=db_session,
            tenant_id=tenant_id,
            client=client,
            poll_interval=0,
            backoff=_no_backoff,
        )
    assert calls["submit"] == 2  # 1 次 500 + 重试成功
    assert result["width"] == 1280


async def test_generate_image_retries_submit_timeout(
    db_session, tenant_id, configured_imagegen
):
    # 提交首次超时（TimeoutException 是 RequestError 子类）：应走重试循环而非终态 image_timeout
    calls = {"submit": 0, "poll": 0, "download": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if SUBMIT_PATH in str(request.url.path):
            calls["submit"] += 1
            if calls["submit"] == 1:
                raise httpx.ReadTimeout("提交请求超时")
            return httpx.Response(
                200, json={"output": {"task_id": "t1", "task_status": "PENDING"}}
            )
        if "/api/v1/tasks/" in str(request.url.path):
            calls["poll"] += 1
            return httpx.Response(
                200,
                json={
                    "output": {
                        "task_id": "t1",
                        "task_status": "SUCCEEDED",
                        "results": [{"url": RESULT_URL}],
                    }
                },
            )
        calls["download"] += 1
        return httpx.Response(200, content=_png_bytes(64, 40))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await generate_image(
            "中国山水",
            size=(900, 383),
            session=db_session,
            tenant_id=tenant_id,
            client=client,
            poll_interval=0,
            backoff=_no_backoff,
        )
    assert calls == {"submit": 2, "poll": 1, "download": 1}
    assert result["width"] == 900


async def test_generate_image_tolerates_transient_poll_error(
    db_session, tenant_id, configured_imagegen
):
    # 轮询中一次连接重置不应终止已消耗生成额度的任务
    calls = {"submit": 0, "poll": 0, "download": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if SUBMIT_PATH in str(request.url.path):
            calls["submit"] += 1
            return httpx.Response(
                200, json={"output": {"task_id": "t1", "task_status": "PENDING"}}
            )
        if "/api/v1/tasks/" in str(request.url.path):
            calls["poll"] += 1
            if calls["poll"] == 1:
                raise httpx.ConnectError("连接被重置")
            return httpx.Response(
                200,
                json={
                    "output": {
                        "task_id": "t1",
                        "task_status": "SUCCEEDED",
                        "results": [{"url": RESULT_URL}],
                    }
                },
            )
        calls["download"] += 1
        return httpx.Response(200, content=_png_bytes(64, 40))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await generate_image(
            "中国山水",
            size=(900, 383),
            session=db_session,
            tenant_id=tenant_id,
            client=client,
            poll_interval=0,
            backoff=_no_backoff,
        )
    assert calls == {"submit": 1, "poll": 2, "download": 1}
    assert result["width"] == 900


async def test_generate_image_not_configured(db_session, tenant_id):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(500))
    ) as client:
        with pytest.raises(AppError) as exc:
            await generate_image(
                "x",
                size=(900, 383),
                session=db_session,
                tenant_id=tenant_id,
                client=client,
                poll_interval=0,
                backoff=_no_backoff,
            )
    assert exc.value.code == "image_not_configured"
    assert exc.value.status == 400


async def test_generate_image_rejects_non_aliyuncs_download_url(
    db_session, tenant_id, configured_imagegen
):
    def evil_handler(request):
        if SUBMIT_PATH in str(request.url.path):
            return httpx.Response(
                200, json={"output": {"task_id": "t1", "task_status": "PENDING"}}
            )
        if "/api/v1/tasks/" in str(request.url.path):
            return httpx.Response(
                200,
                json={
                    "output": {
                        "task_status": "SUCCEEDED",
                        "results": [{"url": "https://evil.example.com/1.png"}],
                    }
                },
            )
        return httpx.Response(200, content=_png_bytes(64, 40))

    async with httpx.AsyncClient(transport=httpx.MockTransport(evil_handler)) as client:
        with pytest.raises(AppError) as exc:
            await generate_image(
                "x",
                size=(900, 383),
                session=db_session,
                tenant_id=tenant_id,
                client=client,
                poll_interval=0,
                backoff=_no_backoff,
            )
    assert exc.value.code == "image_request_failed"
    assert exc.value.status == 502
