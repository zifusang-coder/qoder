import difflib
import hashlib
import hmac
import re
import uuid
from datetime import UTC, datetime
from urllib.parse import quote

import jwt
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.errors import AppError
from app.models.project import Content
from app.models.review import ContentComment, ReviewShare
from app.models.user import User

BODY_MAX = 2000
QUOTE_MAX = 300
CONTEXT_CHARS = 50
DIFF_MAX_BYTES = 200_000
FILE_URL_TTL = 900
SHARE_SCOPES = {"view", "comment"}
SHARE_EXPIRY_DAYS = {1, 7, 30}
CONTENT_STATUS_FLOW: dict[str, set[str]] = {
    "draft": {"in_review"},
    "in_review": {"approved"},
    "approved": {"in_review"},
}

_IMAGE_RE = re.compile(r"!\[[^\]]*\]\(\s*([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\s*\)")
_SKIP_PREFIXES = ("http://", "https://", "data:", "nm-asset:", "/api/")


def build_anchor(body: str, start: int, end: int) -> dict:
    if start < 0 or end <= start or end > len(body):
        raise AppError("invalid_anchor", "评论定位超出正文范围", 400)
    if end - start > QUOTE_MAX:
        raise AppError(
            "invalid_anchor", f"选中文本过长，最多 {QUOTE_MAX} 字", 400
        )
    return {
        "start": start,
        "end": end,
        "quote": body[start:end],
        "prefix": body[max(0, start - CONTEXT_CHARS) : start],
        "suffix": body[end : end + CONTEXT_CHARS],
    }


def locate_anchor(body: str, anchor: dict | None) -> dict:
    lost = {"start": None, "end": None, "status": "lost"}
    if not isinstance(anchor, dict):
        return lost
    quote_text = anchor.get("quote")
    if not isinstance(quote_text, str) or not quote_text:
        return lost

    start = anchor.get("start")
    end = anchor.get("end")
    if (
        isinstance(start, int)
        and isinstance(end, int)
        and 0 <= start < end <= len(body)
        and body[start:end] == quote_text
    ):
        return {"start": start, "end": end, "status": "exact"}

    center = start if isinstance(start, int) and start >= 0 else 0
    window_start = max(0, center - 200)
    window_end = min(len(body), center + len(quote_text) + 200)
    pos = body.find(quote_text, window_start, window_end)
    if pos != -1:
        return {"start": pos, "end": pos + len(quote_text), "status": "shifted"}

    first = body.find(quote_text)
    if first != -1 and body.find(quote_text, first + 1) == -1:
        return {"start": first, "end": first + len(quote_text), "status": "moved"}
    return lost


def line_diff(old: str, new: str) -> list[dict]:
    if len(old.encode("utf-8")) + len(new.encode("utf-8")) > DIFF_MAX_BYTES:
        raise AppError(
            "diff_too_large", "正文过大，请改用版本切换查看", 422
        )
    old_lines = old.splitlines()
    new_lines = new.splitlines()
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    segments: list[dict] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        segments.append(
            {
                "op": tag,
                "old_start": i1 + 1,
                "old_end": i2,
                "new_start": j1 + 1,
                "new_end": j2,
                "old_lines": old_lines[i1:i2],
                "new_lines": new_lines[j1:j2],
            }
        )
    return segments


def image_refs(body: str) -> list[str]:
    refs: list[str] = []
    for src in _IMAGE_RE.findall(body):
        if src.startswith(_SKIP_PREFIXES) or src in refs:
            continue
        refs.append(src)
    return refs


def _file_key() -> bytes:
    return hashlib.sha256(
        f"{get_settings().master_key}:review-file".encode()
    ).digest()


def sign_file_ref(jti: str, ref: str, exp: int) -> str:
    message = f"{jti}\n{ref}\n{exp}".encode()
    return hmac.new(_file_key(), message, hashlib.sha256).hexdigest()


def verify_file_ref(
    jti: str, ref: str, exp: int, sig: str, *, now: datetime | None = None
) -> bool:
    current = now or datetime.now(UTC)
    if exp <= int(current.timestamp()):
        return False
    return hmac.compare_digest(
        sign_file_ref(jti, ref, exp).encode(), (sig or "").encode()
    )


def build_file_url(
    *,
    token: str,
    jti: str,
    ref: str,
    ttl: int = FILE_URL_TTL,
    now: datetime | None = None,
) -> str:
    current = now or datetime.now(UTC)
    exp = int(current.timestamp()) + ttl
    sig = sign_file_ref(jti, ref, exp)
    return (
        f"/api/public/review/{token}/files"
        f"?ref={quote(ref, safe='')}&exp={exp}&sig={sig}"
    )


def build_share_token(
    *,
    jti: str,
    content_id: str,
    tenant_id: str,
    scope: str,
    expires_at: datetime,
    now: datetime | None = None,
) -> str:
    current = now or datetime.now(UTC)
    payload = {
        "typ": "review_share",
        "jti": jti,
        "cid": content_id,
        "tid": tenant_id,
        "scope": scope,
        "iat": current,
        "exp": expires_at,
    }
    return jwt.encode(payload, get_settings().jwt_secret, algorithm="HS256")


def decode_share_token(token: str) -> dict:
    try:
        payload = jwt.decode(
            token,
            get_settings().jwt_secret,
            algorithms=["HS256"],
            options={"require": ["typ", "jti", "cid", "tid", "scope", "iat", "exp"]},
        )
    except jwt.ExpiredSignatureError:
        raise AppError("review_share_expired", "审稿链接已过期", 410) from None
    except jwt.PyJWTError:
        raise AppError("review_share_not_found", "审稿链接无效", 404) from None
    if payload.get("typ") != "review_share":
        raise AppError("review_share_not_found", "审稿链接无效", 404)
    if payload.get("scope") not in SHARE_SCOPES:
        raise AppError("review_share_not_found", "审稿链接无效", 404)
    return payload


async def load_share(
    session: AsyncSession, token: str
) -> tuple[ReviewShare, dict]:
    payload = decode_share_token(token)
    share = (
        await session.execute(
            select(ReviewShare).where(ReviewShare.token_jti == payload["jti"])
        )
    ).scalar_one_or_none()
    if (
        share is None
        or share.tenant_id != payload["tid"]
        or str(share.content_id) != payload["cid"]
    ):
        raise AppError("review_share_not_found", "审稿链接无效", 404)
    now = datetime.now(UTC)
    if share.revoked_at is not None or share.expires_at <= now:
        raise AppError("review_share_expired", "审稿链接已失效", 410)
    return share, payload


async def touch_share(session: AsyncSession, share: ReviewShare) -> None:
    share.last_used_at = datetime.now(UTC)
    share.use_count = (share.use_count or 0) + 1
    await session.commit()


async def load_owned_content(
    session: AsyncSession, content_id: str, user: User
) -> Content:
    try:
        parsed = uuid.UUID(content_id)
    except (ValueError, TypeError):
        raise AppError("content_not_found", "内容不存在", 404) from None
    content = (
        await session.execute(
            select(Content).where(
                Content.id == parsed, Content.tenant_id == user.tenant_id
            )
        )
    ).scalar_one_or_none()
    if content is None:
        raise AppError("content_not_found", "内容不存在", 404)
    return content


async def unresolved_counts(
    session: AsyncSession, tenant_id: str, content_ids: list[uuid.UUID]
) -> dict[uuid.UUID, int]:
    if not content_ids:
        return {}
    rows = await session.execute(
        select(ContentComment.content_id, func.count())
        .where(
            ContentComment.tenant_id == tenant_id,
            ContentComment.content_id.in_(content_ids),
            ContentComment.parent_id.is_(None),
            ContentComment.resolved_at.is_(None),
        )
        .group_by(ContentComment.content_id)
    )
    return {content_id: int(count) for content_id, count in rows}
