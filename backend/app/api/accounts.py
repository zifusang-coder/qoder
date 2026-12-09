import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, Request, Response
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.errors import AppError
from app.models.publish import PlatformAccount, PublishJob
from app.models.user import User
from app.permissions import admin_access, editor_access
from app.publish.adapters import BROWSER_ADAPTER_PLATFORMS
from app.publish.base import Platform, PublishConfigError
from app.publish.credentials import merge_credential_patch
from app.publish.registry import (
    PLATFORM_ORDER,
    headline_capability,
    spec_for,
)
from app.security import decrypt_secret, encrypt_secret
from app.services.audit import record, record_best_effort
from app.services.bot_client import (
    bot_check_session,
    bot_login,
    bot_login_status,
)

router = APIRouter(prefix="/accounts", tags=["accounts"])

MAX_AUTHOR = 64
MAX_THUMB_MEDIA_ID = 200
MAX_SESSION_EXPIRES_AT = 32


def _clean_meta(platform: str, meta: dict) -> dict:
    spec = spec_for(platform)
    allowed = set(spec.meta_fields)
    cleaned: dict = {}
    for key, value in meta.items():
        if key not in allowed:
            raise ValueError(f"{spec.label}不支持 meta 字段：{key}")
        if key == "author":
            if not isinstance(value, str):
                raise ValueError("meta 字段 author 必须是字符串")
            author = value.strip()
            if len(author) > MAX_AUTHOR:
                raise ValueError(
                    f"meta 字段 author 长度不能超过 {MAX_AUTHOR}"
                )
            cleaned[key] = author
        elif key == "thumb_media_id":
            if not isinstance(value, str):
                raise ValueError("meta 字段 thumb_media_id 必须是字符串")
            thumb = value.strip()
            if not thumb:
                raise ValueError("公众号封面图 thumb_media_id 不能为空")
            if len(thumb) > MAX_THUMB_MEDIA_ID:
                raise ValueError(
                    "meta 字段 thumb_media_id 长度不能超过 "
                    f"{MAX_THUMB_MEDIA_ID}"
                )
            cleaned[key] = thumb
        elif key == "metrics_capability":
            if (
                not isinstance(value, str)
                or value not in ("", "available", "unavailable")
            ):
                raise ValueError(
                    "meta 字段 metrics_capability 只能为 available/unavailable/空"
                )
            cleaned[key] = value
        elif key == "publish_mode":
            if value not in ("", "draft", "freepublish"):
                raise ValueError("meta 字段 publish_mode 只能为 draft/freepublish/空")
            cleaned[key] = value
        elif key == "comment_capability":
            if value not in ("", "unknown", "available", "unavailable"):
                raise ValueError(
                    "meta 字段 comment_capability 只能为 unknown/available/unavailable/空"
                )
            cleaned[key] = value
        elif key == "browser_enabled":
            if not isinstance(value, bool):
                raise ValueError("meta 字段 browser_enabled 必须是布尔值")
            cleaned[key] = value
        elif key == "session_expires_at":
            if not isinstance(value, str):
                raise ValueError("meta 字段 session_expires_at 必须是字符串")
            expires = value.strip()
            if len(expires) > MAX_SESSION_EXPIRES_AT:
                raise ValueError(
                    "meta 字段 session_expires_at 长度不能超过 "
                    f"{MAX_SESSION_EXPIRES_AT}"
                )
            cleaned[key] = expires
        else:
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or value not in (0, 1)
            ):
                raise ValueError(f"meta 字段 {key} 只能为 0 或 1")
            cleaned[key] = value
    return cleaned


def _clean_credential(platform: str, credential: dict) -> dict:
    spec = spec_for(platform)
    declared = {field.key for field in spec.credential_fields}
    unknown = set(credential) - declared
    if unknown:
        raise ValueError(
            f"{spec.label}不支持的凭据字段：{', '.join(sorted(unknown))}"
        )
    cleaned: dict[str, str] = {}
    for field in spec.credential_fields:
        value = credential.get(field.key)
        if value is None:
            if field.required:
                raise ValueError(
                    f"{spec.label}凭据不完整，请填写 {field.label}"
                )
            continue
        if not isinstance(value, str):
            raise ValueError(  # noqa: TRY004
                f"{spec.label}凭据字段 {field.label} 必须是字符串"
            )
        value = value.strip()
        if field.required and not value:
            raise ValueError(f"{spec.label}凭据不完整，请填写 {field.label}")
        if value:
            cleaned[field.key] = value
    return cleaned


class AccountIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    platform: Platform
    name: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
    ]
    credential: dict = Field(default_factory=dict)
    meta: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_credentials_and_meta(self) -> "AccountIn":
        self.credential = _clean_credential(self.platform, self.credential)
        self.meta = _clean_meta(self.platform, self.meta)
        return self


class AccountUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: (
        Annotated[
            str,
            StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
        ]
        | None
    ) = None
    credential: dict | None = None
    meta: dict | None = None

    @model_validator(mode="after")
    def _validate_update(self) -> "AccountUpdate":
        if self.name is None and self.credential is None and self.meta is None:
            raise ValueError("至少需要提供一个要更新的字段")
        return self


class AccountOut(BaseModel):
    id: str
    platform: str
    name: str
    status: str
    credential_masked: str
    meta: dict
    capability: str
    capability_note: str


class CredentialFieldOut(BaseModel):
    key: str
    label: str
    secret: bool
    required: bool
    placeholder: str


class PlatformOut(BaseModel):
    key: str
    label: str
    capability: str
    content_capabilities: dict[str, str]
    credential_fields: list[CredentialFieldOut]
    meta_fields: list[str]
    note: str


def _masked_credential(account: PlatformAccount) -> str:
    try:
        creds = json.loads(decrypt_secret(account.credential_enc))
    except (InvalidToken, ValueError, TypeError, UnicodeError):
        return "{}"
    if not isinstance(creds, dict):
        return "{}"
    masked = {str(key): "****" for key in creds}
    return json.dumps(masked, ensure_ascii=False)


def _out(account: PlatformAccount) -> AccountOut:
    spec = spec_for(account.platform)
    stored_meta = account.meta if isinstance(account.meta, dict) else {}
    return AccountOut(
        id=str(account.id),
        platform=account.platform,
        name=account.name,
        status=account.status,
        credential_masked=_masked_credential(account),
        meta={
            key: value
            for key, value in stored_meta.items()
            if key in spec.meta_fields
        },
        capability=headline_capability(spec),
        capability_note=spec.note,
    )


def _account_id(account_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(account_id)
    except (ValueError, TypeError):
        raise AppError("not_found", "账号不存在", 404) from None


async def _owned_account(
    session: AsyncSession, account_id: str, user: User
) -> PlatformAccount:
    account = (
        await session.execute(
            select(PlatformAccount).where(
                PlatformAccount.id == _account_id(account_id),
                PlatformAccount.tenant_id == user.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if account is None:
        raise AppError("not_found", "账号不存在", 404)
    return account


@router.get("/platforms", response_model=list[PlatformOut])
async def list_platforms(
    user: User = Depends(editor_access),  # noqa: B008
) -> list[PlatformOut]:
    return [
        PlatformOut(
            key=spec.key,
            label=spec.label,
            capability=headline_capability(spec),
            content_capabilities=dict(spec.content_capabilities),
            credential_fields=[
                CredentialFieldOut(
                    key=field.key,
                    label=field.label,
                    secret=field.secret,
                    required=field.required,
                    placeholder=field.placeholder,
                )
                for field in spec.credential_fields
            ],
            meta_fields=list(spec.meta_fields),
            note=spec.note,
        )
        for spec in (spec_for(key) for key in PLATFORM_ORDER)
    ]


@router.get("", response_model=list[AccountOut])
async def list_accounts(
    platform: str | None = None,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> list[AccountOut]:
    stmt = select(PlatformAccount).where(
        PlatformAccount.tenant_id == user.tenant_id,
        PlatformAccount.platform.in_(PLATFORM_ORDER),
    )
    if platform is not None:
        if platform not in PLATFORM_ORDER:
            raise AppError("not_found", "平台不存在", 404)
        stmt = stmt.where(PlatformAccount.platform == platform)
    rows = (
        await session.execute(
            stmt.order_by(
                PlatformAccount.created_at.desc(),
                PlatformAccount.id.desc(),
            )
        )
    ).scalars().all()
    order = {key: index for index, key in enumerate(PLATFORM_ORDER)}
    # 先按创建时间倒序，再按平台顺序稳定排序，前端可直接分组
    rows = sorted(rows, key=lambda account: order.get(account.platform, 99))
    return [_out(account) for account in rows]


@router.post("", response_model=AccountOut, status_code=201)
async def create_account(
    payload: AccountIn,
    request: Request,
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> AccountOut:
    account = PlatformAccount(
        tenant_id=user.tenant_id,
        platform=payload.platform,
        name=payload.name,
        credential_enc=encrypt_secret(
            json.dumps(payload.credential, ensure_ascii=False)
        ),
        status="active",
        meta=payload.meta,
    )
    session.add(account)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise AppError("account_exists", "该平台下已存在同名账号", 409) from None
    await record(
        session,
        tenant_id=user.tenant_id,
        action="account.create",
        actor=user,
        resource_type="account",
        resource_id=str(account.id),
        detail={"platform": account.platform},
        request=request,
    )
    await session.commit()
    await session.refresh(account)
    return _out(account)


@router.patch("/{account_id}", response_model=AccountOut)
async def update_account(
    account_id: str,
    payload: AccountUpdate,
    request: Request,
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> AccountOut:
    account = await _owned_account(session, account_id, user)
    if account.status != "active":
        raise AppError("account_revoked", "账号已停用，无法修改，请重新创建", 409)
    # 先完成全部校验再修改 ORM 对象，避免后续校验失败时留下脏对象
    name = payload.name
    credential_enc = None
    if payload.credential is not None:
        try:
            credential = _clean_credential(account.platform, payload.credential)
        except ValueError as exc:
            raise AppError("validation_error", str(exc), 422) from None
        credential_enc = encrypt_secret(
            json.dumps(credential, ensure_ascii=False)
        )
    meta = None
    if payload.meta is not None:
        try:
            cleaned_meta = _clean_meta(account.platform, payload.meta)
        except ValueError as exc:
            raise AppError("validation_error", str(exc), 422) from None
        # PATCH 只合并本次提交的键，未提交的 meta 必须保留
        stored = account.meta if isinstance(account.meta, dict) else {}
        meta = {
            **{
                key: value
                for key, value in stored.items()
                if key in spec_for(account.platform).meta_fields
            },
            **cleaned_meta,
        }
    if name is not None:
        account.name = name
    if credential_enc is not None:
        account.credential_enc = credential_enc
    if meta is not None:
        account.meta = meta
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise AppError("account_exists", "该平台下已存在同名账号", 409) from None
    await record(
        session,
        tenant_id=user.tenant_id,
        action="account.update",
        actor=user,
        resource_type="account",
        resource_id=str(account.id),
        request=request,
    )
    await session.commit()
    await session.refresh(account)
    return _out(account)


@router.delete("/{account_id}", status_code=204)
async def revoke_account(
    account_id: str,
    request: Request,
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> Response:
    account = await _owned_account(session, account_id, user)
    if account.status != "revoked":
        account.status = "revoked"
        # 停用即销毁密钥与 meta，撤销后的账号不再保留任何可用凭据
        account.credential_enc = encrypt_secret("{}")
        account.meta = {}
        await record(
            session,
            tenant_id=user.tenant_id,
            action="account.revoke",
            actor=user,
            resource_type="account",
            resource_id=str(account.id),
            request=request,
        )
        await session.commit()
    return Response(status_code=204)


@router.delete("/{account_id}/permanent", status_code=204)
async def purge_account(
    account_id: str,
    request: Request,
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> Response:
    account = await _owned_account(session, account_id, user)
    if account.status != "revoked":
        raise AppError("account_not_revoked", "请先停用账号再删除", 409)
    job_count = (
        await session.execute(
            select(func.count())
            .select_from(PublishJob)
            .where(PublishJob.account_id == account.id)
        )
    ).scalar_one()
    if job_count:
        raise AppError(
            "account_has_publish_history",
            "该账号存在发布记录，无法删除",
            409,
        )
    await record(
        session,
        tenant_id=user.tenant_id,
        action="account.delete",
        actor=user,
        resource_type="account",
        resource_id=str(account.id),
        detail={"platform": account.platform, "name": account.name},
        request=request,
    )
    await session.delete(account)
    await session.commit()
    return Response(status_code=204)


class MetricsTestOut(BaseModel):
    capability: str
    ok: bool


@router.post("/{account_id}/metrics-test", response_model=MetricsTestOut)
async def metrics_test(
    account_id: str,
    request: Request,
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> MetricsTestOut:
    """探测公众号数据接口可用性：权限拒绝标记停用，非权限失败不改写能力。"""
    account = await _owned_account(session, account_id, user)
    if account.platform != "wechat":
        raise AppError("metrics_test_unsupported", "仅公众号支持数据接口探测", 409)

    import httpx

    from app.publish.credentials import load_credential
    from app.services.wechat_metrics import (
        METRIC_DENIED_CODES,
        WechatMetricsError,
        fetch_article_summary,
        map_wechat_error,
        stable_access_token,
    )

    yesterday = datetime.now(UTC).date() - timedelta(days=1)
    iso = yesterday.isoformat()
    try:
        creds = load_credential(account, ("app_id", "app_secret"), label="公众号")
        async with httpx.AsyncClient() as client:
            token = await stable_access_token(client, creds)
            await fetch_article_summary(client, token, iso, iso)
    except WechatMetricsError as exc:
        if exc.errcode in METRIC_DENIED_CODES:
            ok, capability = False, "unavailable"
        else:
            raise map_wechat_error(exc) from None
    else:
        ok, capability = True, "available"
    # 先拷贝再改键再整体重赋值：直接在加载出的 dict 上改键，
    # committed_state 持同一对象，相等比较会判定“未变更”而不发 UPDATE
    meta = dict(account.meta) if isinstance(account.meta, dict) else {}
    meta["metrics_capability"] = capability
    account.meta = meta
    await session.commit()
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="account.metrics_test",
        actor=user,
        resource_type="account",
        resource_id=str(account.id),
        detail={"capability": capability},
        request=request,
    )
    return MetricsTestOut(capability=capability, ok=ok)


class BotLoginOut(BaseModel):
    session_id: str
    qr_png_base64: str


class BotLoginStatusOut(BaseModel):
    state: str
    account_id: str


class BotSessionOut(BaseModel):
    valid: bool
    checked_at: str


def _require_browser_platform(account: PlatformAccount) -> None:
    if account.platform not in BROWSER_ADAPTER_PLATFORMS:
        raise AppError(
            "bot_platform_unsupported", "该平台不支持扫码登录发布", 409
        )


@router.post("/{account_id}/bot-login", response_model=BotLoginOut)
async def start_bot_login(
    account_id: str,
    request: Request,
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> BotLoginOut:
    """代理 bot 扫码登录：返回二维码供前端展示，轮询由 poll 接口完成。"""
    account = await _owned_account(session, account_id, user)
    _require_browser_platform(account)
    payload = await bot_login(account.platform, str(account.id))
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="account.bot_login",
        actor=user,
        resource_type="account",
        resource_id=str(account.id),
        detail={"platform": account.platform, "state": "started"},
        request=request,
    )
    return BotLoginOut(**payload)


@router.get("/{account_id}/bot-login/{session_id}", response_model=BotLoginStatusOut)
async def poll_bot_login(
    account_id: str,
    session_id: str,
    request: Request,
    # confirmed 时会回写 bot_session 凭据：与直接写凭据同档，要求 admin
    user: User = Depends(admin_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> BotLoginStatusOut:
    """轮询扫码登录状态：confirmed 时回写 bot_session 凭据与 browser_enabled。"""
    account = await _owned_account(session, account_id, user)
    _require_browser_platform(account)
    status = await bot_login_status(account.platform, session_id)
    if status.get("state") == "confirmed":
        meta = dict(account.meta) if isinstance(account.meta, dict) else {}
        meta["browser_enabled"] = True
        account.meta = meta
        try:
            merge_credential_patch(account, {"bot_session": session_id})
        except PublishConfigError as exc:
            await session.rollback()
            raise AppError("account_misconfigured", str(exc), 409) from None
        await session.commit()
        await record_best_effort(
            session,
            tenant_id=user.tenant_id,
            action="account.bot_login",
            actor=user,
            resource_type="account",
            resource_id=str(account.id),
            detail={"platform": account.platform, "state": "confirmed"},
            request=request,
        )
    return BotLoginStatusOut(
        state=str(status.get("state") or ""),
        account_id=str(status.get("account_id") or ""),
    )


@router.get("/{account_id}/bot-session", response_model=BotSessionOut)
async def check_bot_session(
    account_id: str,
    request: Request,
    user: User = Depends(editor_access),  # noqa: B008
    session: AsyncSession = Depends(get_session),  # noqa: B008
) -> BotSessionOut:
    """查询 bot 会话有效性，并同步 browser_enabled 标记。"""
    account = await _owned_account(session, account_id, user)
    _require_browser_platform(account)
    payload = await bot_check_session(account.platform, str(account.id))
    valid = bool(payload.get("valid"))
    meta = dict(account.meta) if isinstance(account.meta, dict) else {}
    if meta.get("browser_enabled") != valid:
        meta["browser_enabled"] = valid
        account.meta = meta
        await session.commit()
    await record_best_effort(
        session,
        tenant_id=user.tenant_id,
        action="account.bot_session_check",
        actor=user,
        resource_type="account",
        resource_id=str(account.id),
        detail={"platform": account.platform, "valid": valid},
        request=request,
    )
    return BotSessionOut(
        valid=valid, checked_at=str(payload.get("checked_at") or "")
    )
