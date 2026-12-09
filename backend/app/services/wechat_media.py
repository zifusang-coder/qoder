"""公众号永久素材上传与正文图片回链替换。"""

import hashlib
import ipaddress
import re
from urllib.parse import urlparse

import httpx

from app.publish.base import PublishError

MATERIAL_URL = "https://api.weixin.qq.com/cgi-bin/material/add_material"
TIMEOUT = 30.0
MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 单张下载上限 10 MiB

# IP 字面量黑名单：环回/私网/保留/文档/共享地址段 + IPv6 对应段。
# 只查字面量与 localhost/.local，不做 DNS 解析（解析到内网不在本期范围）。
_BLOCKED_NETWORKS = [
    ipaddress.ip_network(net)
    for net in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "192.88.99.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "224.0.0.0/4",
        "240.0.0.0/4",
        "::/128",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
        "2001:db8::/32",
    )
]

# <img> 标签内任意位置、双/单引号的 src 都要命中（tempered dot 防回溯爆炸）
_IMG_SRC_RE = re.compile(
    r"""<img\b[^>]*?\bsrc\s*=\s*(?P<q>["'])(?P<src>(?:(?!(?P=q)).)*)(?P=q)""",
    re.IGNORECASE,
)


_NUMERIC_HOST_RE = re.compile(r"[0-9.]+")
_HEX_HOST_RE = re.compile(r"0x[0-9a-fA-F]+")
_HEX_COLON_HOST_RE = re.compile(r"[0-9a-fA-F:]+")
_HEX_PER_OCTET_RE = re.compile(r"0x[0-9a-fA-F]+(?:\.(?:0x[0-9a-fA-F]+|[0-9]+))*")


def _is_wechat_image_url(src: str) -> bool:
    """已经是微信图床的 URL（mmbiz.qpic.cn 或其子域）无需再次回源/上传。"""
    try:
        parsed = urlparse(src)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower().strip(".")
    return host == "mmbiz.qpic.cn" or host.endswith(".mmbiz.qpic.cn")


# 数字型 IP 字面量变体（127.1 / 2130706433 / 0x7f000001 / 127.000.000.001、
# 未加方括号的十六进制冒号串）：ipaddress 解析不了，但操作系统解析器
# 会把它们当 IP 处理（如映射到 127.0.0.1），一律按不安全字面量拒绝（fail closed）。


def _numeric_literal_host(host: str) -> bool:
    if (
        _NUMERIC_HOST_RE.fullmatch(host)
        or _HEX_HOST_RE.fullmatch(host)
        or _HEX_PER_OCTET_RE.fullmatch(host)
    ):
        return True
    return ":" in host and _HEX_COLON_HOST_RE.fullmatch(host) is not None


def _remote_source_blocked(src: str) -> bool:
    """非 http(s)、localhost/.local 或私网/保留 IP 字面量的远程源一律拒绝。"""
    try:
        parsed = urlparse(src)
    except ValueError:
        return True
    if parsed.scheme not in ("http", "https"):
        return True
    host = (parsed.hostname or "").lower().strip(".")
    if not host:
        return True
    if host in ("localhost", "local") or host.endswith((".localhost", ".local")):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        # 不是合法 IP 字面量：数字型编码变体视为不安全，其余视为 DNS 名称。
        return _numeric_literal_host(host)
    return any(ip in net for net in _BLOCKED_NETWORKS)


async def _download_remote_image(client: httpx.AsyncClient, src: str) -> bytes:
    """下载远程图片：限流体积上限并校验 Content-Type。"""
    request = client.build_request("GET", src, timeout=TIMEOUT)
    response = await client.send(request, stream=True)
    try:
        response.raise_for_status()
        length = response.headers.get("Content-Length")
        if length is not None and length.isdigit() and int(length) > MAX_IMAGE_BYTES:
            raise PublishError("公众号正文图片超过 10 MiB 上限")
        chunks: list[bytes] = []
        received = 0
        async for chunk in response.aiter_bytes():
            received += len(chunk)
            if received > MAX_IMAGE_BYTES:
                raise PublishError("公众号正文图片超过 10 MiB 上限")
            chunks.append(chunk)
        content_type = (response.headers.get("Content-Type") or "").strip().lower()
        if content_type and not content_type.startswith("image/"):
            raise PublishError("公众号正文图片响应不是图片类型")
        return b"".join(chunks)
    finally:
        await response.aclose()


def _check(data: dict) -> dict:
    errcode = data.get("errcode")
    if errcode:
        raise PublishError(f"公众号素材上传失败：{errcode} {str(data.get('errmsg', ''))[:100]}")
    media_id = data.get("media_id")
    url = data.get("url")
    if not isinstance(media_id, str) or not media_id or not isinstance(url, str) or not url:
        raise PublishError("公众号素材上传失败：缺少 media_id 或 url")
    return {"media_id": media_id, "url": url}


async def upload_image(
    client: httpx.AsyncClient,
    token: str,
    *,
    filename: str,
    data: bytes,
    mime: str = "image/png",
) -> dict:
    files = {"media": (filename, data, mime)}
    try:
        response = await client.post(
            MATERIAL_URL,
            params={"access_token": token, "type": "image"},
            files=files,
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        payload = response.json()
    except httpx.HTTPError as exc:
        raise PublishError(f"公众号素材上传失败（{type(exc).__name__}）") from None
    except ValueError:
        raise PublishError("公众号素材上传响应格式异常") from None
    if not isinstance(payload, dict):
        raise PublishError("公众号素材上传响应格式异常")
    return _check(payload)


async def replace_body_images(
    client: httpx.AsyncClient,
    token: str,
    storage,
    project_id: str,
    html: str,
    *,
    asset_bytes: dict[str, bytes] | None = None,
) -> tuple[str, list[str]]:
    """把正文 img src 换成公众号图床 URL；失败保留原图并列入未替换。"""
    prepared = asset_bytes or {}
    sources = [m.group("src") for m in _IMG_SRC_RE.finditer(html)]
    failed: list[str] = []
    cache: dict[str, str] = {}  # sha256 -> wechat url
    mapping: dict[str, str] = {}  # 原 src -> 新 url
    for src in dict.fromkeys(sources):  # 去重保序
        if src.startswith(("data:", "#")):
            continue
        if _is_wechat_image_url(src):
            # 已是微信图床：不下载、不重传，也不计入 unreplaced
            continue
        try:
            if src in prepared:
                data = prepared[src]
            elif src.startswith(("http://", "https://")):
                if _remote_source_blocked(src):
                    failed.append(src)
                    continue
                data = await _download_remote_image(client, src)
            elif src.startswith("nm-asset:"):
                # 预加载键为小写规范 UUID，正文里的大小写可能不同
                data = prepared.get(f"nm-asset:{src[len('nm-asset:'):].lower()}")
                if data is None:
                    # 缺失（已删除/越权）时不回退项目存储
                    failed.append(src)
                    continue
            else:
                data = storage.read_bytes(project_id, src)
        except Exception:  # noqa: BLE001 - 单图失败不阻断整体
            failed.append(src)
            continue
        digest = hashlib.sha256(data).hexdigest()
        if digest in cache:
            mapping[src] = cache[digest]
            continue
        try:
            result = await upload_image(
                client, token, filename=f"{digest[:16]}.png", data=data
            )
        except PublishError:
            failed.append(src)
            continue
        cache[digest] = result["url"]
        mapping[src] = result["url"]

    def _swap_src(match: re.Match) -> str:
        new_url = mapping.get(match.group("src"))
        if new_url is None:
            return match.group(0)
        quote = match.group("q")
        old = f"{quote}{match.group('src')}{quote}"
        new = f"{quote}{new_url}{quote}"
        return match.group(0).replace(old, new, 1)

    return _IMG_SRC_RE.sub(_swap_src, html), failed
