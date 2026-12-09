import asyncio
import html
import re
from typing import TYPE_CHECKING, Any

import httpx
import markdown

from app.logging_setup import configure_http_logging
from app.models.publish import PlatformAccount
from app.publish.base import (
    PublishConfigError,
    PublishContent,
    PublishError,
    PublishResult,
)
from app.publish.credentials import load_credential

if TYPE_CHECKING:
    from app.storage import StorageBackend

# worker 直接导入适配器时也必须屏蔽 httpx 的完整 URL 日志
configure_http_logging()

TOKEN_URL = "https://api.weixin.qq.com/cgi-bin/stable_token"
DRAFT_URL = "https://api.weixin.qq.com/cgi-bin/draft/add"
FREEPUBLISH_SUBMIT_URL = "https://api.weixin.qq.com/cgi-bin/freepublish/submit"
FREEPUBLISH_GET_URL = "https://api.weixin.qq.com/cgi-bin/freepublish/get"
PUBLISH_POLL_ATTEMPTS = 5
PUBLISH_POLL_INTERVAL = 2.0
TIMEOUT = 15.0
MAX_TITLE = 64
MAX_DIGEST = 100


def _sanitized(name: str) -> str:
    return f"公众号接口请求失败（{name}）"


class WeChatMPAdapter:
    platform = "wechat"
    capability = "auto"

    async def _post(
        self,
        client: httpx.AsyncClient,
        url: str,
        *,
        payload: dict,
        params: dict | None = None,
    ) -> dict:
        try:
            response = await client.post(url, params=params, json=payload)
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPError as exc:
            # 只暴露异常类名，绝不回显 URL/请求体中的 token 或密钥
            raise PublishError(_sanitized(type(exc).__name__)) from None
        except ValueError:
            raise PublishError("公众号接口响应格式异常") from None
        if not isinstance(data, dict):
            raise PublishError("公众号接口响应格式异常")
        return data

    async def _token(
        self, client: httpx.AsyncClient, creds: dict[str, str]
    ) -> str:
        data = await self._post(
            client,
            TOKEN_URL,
            payload={
                "grant_type": "client_credential",
                "appid": creds["app_id"],
                "secret": creds["app_secret"],
                "force_refresh": False,
            },
        )
        token = data.get("access_token")
        if data.get("errcode") or not isinstance(token, str) or not token:
            errcode = data.get("errcode")
            errmsg = data.get("errmsg", "")
            raise PublishError(f"公众号 access_token 获取失败：{errcode} {errmsg}")
        return token

    @staticmethod
    def _meta_int(meta: dict, key: str) -> int:
        value = meta.get(key, 0)
        try:
            return int(value)
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _digest(content: str) -> str:
        text = re.sub(r"<[^>]+>", "", content)
        return html.unescape(text).strip()[:MAX_DIGEST]

    def _article_meta(self, account: PlatformAccount) -> dict:
        return account.meta if isinstance(account.meta, dict) else {}

    def _html_body(self, body: str) -> str:
        return markdown.markdown(body, extensions=["extra", "sane_lists"])

    async def create_draft(
        self,
        *,
        creds: dict[str, str],
        title: str,
        html_body: str,
        thumb_media_id: str,
        account: PlatformAccount | None = None,
    ) -> str:
        """上传指定 HTML 正文并创建公众号草稿，返回 media_id。"""
        meta = (
            self._article_meta(account)
            if account is not None
            else {}
        )
        author = meta.get("author", "")
        article: dict[str, Any] = {
            "title": title.strip()[:MAX_TITLE] or "未命名",
            "author": author if isinstance(author, str) else "",
            "digest": self._digest(html_body),
            "content": html_body,
            "thumb_media_id": thumb_media_id,
            "need_open_comment": self._meta_int(meta, "need_open_comment"),
            "only_fans_can_comment": self._meta_int(
                meta, "only_fans_can_comment"
            ),
        }
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            token = await self._token(client, creds)
            data = await self._post(
                client,
                DRAFT_URL,
                params={"access_token": token},
                payload={"articles": [article]},
            )
        errcode = data.get("errcode")
        if errcode:
            errmsg = data.get("errmsg", "")
            raise PublishError(f"公众号草稿创建失败：{errcode} {errmsg}")
        media_id = data.get("media_id")
        if not isinstance(media_id, str) or not media_id:
            raise PublishError("公众号草稿创建失败：缺少 media_id")
        return media_id

    async def submit_publish(
        self, client: httpx.AsyncClient, token: str, media_id: str
    ) -> str:
        """提交发布（群发）：返回 publish_id，错误只含 errcode/errmsg。"""
        data = await self._post(
            client,
            FREEPUBLISH_SUBMIT_URL,
            params={"access_token": token},
            payload={"media_id": media_id},
        )
        errcode = data.get("errcode")
        if errcode:
            raise PublishError(
                f"公众号发布提交失败：{errcode} {data.get('errmsg', '')}"
            )
        publish_id = data.get("publish_id")
        if publish_id is None:
            raise PublishError("公众号发布提交失败：缺少 publish_id")
        return str(publish_id)

    async def wait_publish(
        self, client: httpx.AsyncClient, token: str, publish_id: str
    ) -> dict:
        """轮询发布状态：publish_status==0 成功；1/2 继续等待，其余视为失败。"""
        for _ in range(PUBLISH_POLL_ATTEMPTS):
            data = await self._post(
                client,
                FREEPUBLISH_GET_URL,
                params={"access_token": token},
                payload={"publish_id": publish_id},
            )
            errcode = data.get("errcode")
            if errcode:
                raise PublishError(
                    f"公众号发布状态查询失败：{errcode} {data.get('errmsg', '')}"
                )
            status = int(data.get("publish_status") or 0)
            if status == 0:
                return data
            if status not in (1, 2):
                raise PublishError(
                    f"公众号发布失败（publish_status={status}），请到公众号后台核实"
                )
            await asyncio.sleep(PUBLISH_POLL_INTERVAL)
        raise PublishError("公众号发布状态确认超时，请到公众号后台核实")

    async def publish(
        self,
        *,
        account: PlatformAccount,
        content: PublishContent,
        storage: "StorageBackend",
    ) -> PublishResult:
        if content.kind != "article":
            raise PublishConfigError("公众号仅支持图文内容")
        creds = load_credential(
            account, ("app_id", "app_secret"), label="公众号"
        )
        html_body = self._html_body(content.body)
        meta = self._article_meta(account)
        thumb = meta.get("thumb_media_id")
        if not isinstance(thumb, str) or not thumb.strip():
            raise PublishConfigError(
                "公众号草稿需要封面图 thumb_media_id，请在账号设置中配置"
            )
        media_id = await self.create_draft(
            creds=creds,
            title=content.title,
            html_body=html_body,
            thumb_media_id=thumb.strip(),
            account=account,
        )
        # 默认只进草稿箱；账号显式开启 freepublish 才真正群发
        if meta.get("publish_mode") != "freepublish":
            return PublishResult(external_id=media_id)
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            token = await self._token(client, creds)
            publish_id = await self.submit_publish(client, token, media_id)
            detail = await self.wait_publish(client, token, publish_id)
        return PublishResult(
            external_id=publish_id,
            url=self._first_article_url(detail),
            raw={**detail, "publish_id": publish_id, "media_id": media_id},
        )

    @staticmethod
    def _first_article_url(detail: dict) -> str:
        article_detail = detail.get("article_detail")
        items = (
            article_detail.get("item")
            if isinstance(article_detail, dict)
            else None
        )
        if not isinstance(items, list) or not items:
            return ""
        first = items[0]
        if not isinstance(first, dict):
            return ""
        url = first.get("article_url")
        return url if isinstance(url, str) else ""
