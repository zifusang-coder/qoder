import json

import httpx
import pytest
import respx
from httpx import Response

from app.errors import AppError
from app.services.wechat_comments import (
    CLOSE_URL,
    DELETE_URL,
    ELECT_URL,
    LIST_URL,
    OPEN_URL,
    REPLY_URL,
    UNELECT_URL,
    WechatCommentError,
    comment_action,
    comment_token,
    fetch_comments,
    map_comment_error,
    parse_comment,
    probe_comment_capability,
)
from app.services.wechat_metrics import TOKEN_URL


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient()


@respx.mock
async def test_fetch_comments_paginates_and_caps():
    route = respx.post(LIST_URL).mock(
        side_effect=[
            Response(
                200,
                json={
                    "total": 120,
                    "comment": [
                        {"user_comment_id": i, "content": f"c{i}", "comment_type": 1}
                        for i in range(50)
                    ],
                },
            ),
            Response(
                200,
                json={
                    "total": 120,
                    "comment": [
                        {"user_comment_id": i, "content": f"c{i}"}
                        for i in range(50, 100)
                    ],
                },
            ),
        ]
    )
    async with _client() as client:
        data = await fetch_comments(client, "T", "msg-1")
    assert len(data["items"]) == 100
    assert data["total"] == 120
    assert data["truncated"] is True
    assert route.call_count == 2
    payload = route.calls[0].request.content
    assert b'"msg_data_id":"msg-1"' in payload.replace(b" ", b"")
    assert b'"count":50' in payload.replace(b" ", b"")
    assert route.calls[0].request.url.params["access_token"] == "T"


@respx.mock
async def test_fetch_comments_returns_error():
    respx.post(LIST_URL).mock(
        return_value=Response(200, json={"errcode": 48001, "errmsg": "api"})
    )
    async with _client() as client:
        with pytest.raises(WechatCommentError) as exc:
            await fetch_comments(client, "T", "msg-1")
    assert exc.value.errcode == 48001
    assert "T" not in str(exc.value)


@respx.mock
async def test_fetch_comments_under_limit_not_truncated():
    route = respx.post(LIST_URL).mock(
        return_value=Response(
            200,
            json={
                "total": 3,
                "comment": [
                    {"user_comment_id": 1, "content": "a"},
                    {"user_comment_id": 2, "content": "b"},
                    {"user_comment_id": 3, "content": "c"},
                ],
            },
        )
    )
    async with _client() as client:
        data = await fetch_comments(client, "T", "msg-1")
    assert data == {
        "total": 3,
        "items": [
            {"user_comment_id": 1, "content": "a"},
            {"user_comment_id": 2, "content": "b"},
            {"user_comment_id": 3, "content": "c"},
        ],
        "truncated": False,
    }
    assert route.call_count == 1


@respx.mock
async def test_fetch_comments_empty_and_stops_on_exact_total():
    respx.post(LIST_URL).mock(
        return_value=Response(200, json={"total": 0, "comment": []})
    )
    async with _client() as client:
        data = await fetch_comments(client, "T", "msg-1")
    assert data == {"total": 0, "items": [], "truncated": False}


@respx.mock
async def test_fetch_comments_custom_limit_caps_items():
    respx.post(LIST_URL).mock(
        return_value=Response(
            200,
            json={
                "total": 10,
                "comment": [{"user_comment_id": i} for i in range(10)],
            },
        )
    )
    async with _client() as client:
        data = await fetch_comments(client, "T", "msg-1", limit=3)
    assert len(data["items"]) == 3
    assert data["truncated"] is True


@respx.mock
async def test_fetch_comments_http_error_is_wrapped():
    respx.post(LIST_URL).mock(side_effect=httpx.ConnectError("boom", request=None))
    async with _client() as client:
        with pytest.raises(WechatCommentError) as exc:
            await fetch_comments(client, "T", "msg-1")
    assert exc.value.errcode == 0
    assert "T" not in str(exc.value)
    assert "https://" not in str(exc.value)


@respx.mock
async def test_comment_action_reply_payload():
    route = respx.post(REPLY_URL).mock(return_value=Response(200, json={"errcode": 0}))
    async with _client() as client:
        await comment_action(
            client,
            "T",
            "reply",
            msg_data_id="msg-1",
            user_comment_id="7",
            content="谢谢",
        )
    body = route.calls[0].request.content.decode()
    assert '"user_comment_id":7' in body.replace(" ", "")
    assert '"content":"谢谢"' in body
    assert '"msg_data_id":"msg-1"' in body


@respx.mock
async def test_comment_action_reply_truncates_to_600():
    route = respx.post(REPLY_URL).mock(return_value=Response(200, json={"errcode": 0}))
    async with _client() as client:
        await comment_action(
            client,
            "T",
            "reply",
            msg_data_id="msg-1",
            user_comment_id=7,
            content="字" * 700,
        )
    payload = json.loads(route.calls[0].request.content)
    assert len(payload["content"]) == 600


async def test_comment_action_reply_empty_raises():
    async with _client() as client:
        with pytest.raises(AppError) as exc:
            await comment_action(
                client,
                "T",
                "reply",
                msg_data_id="msg-1",
                user_comment_id=7,
                content="   ",
            )
    assert exc.value.code == "comment_reply_empty"
    assert exc.value.status == 422


async def test_comment_action_unknown_action_raises_value_error():
    async with _client() as client:
        with pytest.raises(ValueError):
            await comment_action(client, "T", "nope", msg_data_id="msg-1")


@respx.mock
async def test_comment_action_delete():
    route = respx.post(DELETE_URL).mock(return_value=Response(200, json={"errcode": 0}))
    async with _client() as client:
        await comment_action(client, "T", "delete", msg_data_id="msg-1", user_comment_id=7)
    assert route.called


@pytest.mark.parametrize(
    ("action", "url"),
    [
        ("reply", REPLY_URL),
        ("elect", ELECT_URL),
        ("unelect", UNELECT_URL),
        ("delete", DELETE_URL),
        ("open", OPEN_URL),
        ("close", CLOSE_URL),
    ],
)
@respx.mock
async def test_comment_action_routes(action, url):
    route = respx.post(url).mock(return_value=Response(200, json={"errcode": 0}))
    async with _client() as client:
        await comment_action(
            client,
            "T",
            action,
            msg_data_id="msg-1",
            user_comment_id=7,
            content="谢谢",
        )
    assert route.called
    payload = json.loads(route.calls[0].request.content)
    assert payload["msg_data_id"] == "msg-1"
    assert payload["user_comment_id"] == 7


@respx.mock
async def test_comment_action_error_response_raises():
    respx.post(ELECT_URL).mock(
        return_value=Response(200, json={"errcode": 45009, "errmsg": "limit"})
    )
    async with _client() as client:
        with pytest.raises(WechatCommentError) as exc:
            await comment_action(
                client, "T", "elect", msg_data_id="msg-1", user_comment_id=7
            )
    assert exc.value.errcode == 45009


@respx.mock
async def test_probe_capability():
    respx.post(LIST_URL).mock(
        return_value=Response(200, json={"errcode": 48001, "errmsg": "no"})
    )
    async with _client() as client:
        assert await probe_comment_capability(client, "T", "msg-1") == "unavailable"
    respx.post(LIST_URL).mock(
        return_value=Response(200, json={"total": 0, "comment": []})
    )
    async with _client() as client:
        assert await probe_comment_capability(client, "T", "msg-1") == "available"


@respx.mock
async def test_probe_capability_raises_for_other_errors():
    respx.post(LIST_URL).mock(
        return_value=Response(200, json={"errcode": 45009, "errmsg": "limit"})
    )
    async with _client() as client:
        with pytest.raises(WechatCommentError) as exc:
            await probe_comment_capability(client, "T", "msg-1")
    assert exc.value.errcode == 45009


@respx.mock
async def test_comment_token_success():
    respx.post(TOKEN_URL).mock(
        return_value=Response(200, json={"access_token": "T0", "expires_in": 7200})
    )
    async with _client() as client:
        assert await comment_token(
            client, {"app_id": "a", "app_secret": "s"}
        ) == "T0"


@respx.mock
async def test_comment_token_wraps_metrics_error():
    respx.post(TOKEN_URL).mock(
        return_value=Response(200, json={"errcode": 40164, "errmsg": "ip"})
    )
    async with _client() as client:
        with pytest.raises(WechatCommentError) as exc:
            await comment_token(
                client, {"app_id": "a", "app_secret": "SUPERSECRET"}
            )
    assert exc.value.errcode == 40164
    assert "SUPERSECRET" not in str(exc.value)
    assert "https://" not in str(exc.value)


def test_parse_comment_maps_elected_and_reply():
    parsed = parse_comment(
        {
            "user_comment_id": 9,
            "content": "你好",
            "comment_type": 1,
            "create_time": 1700000000,
            "reply": {"content": "谢谢", "create_time": 1700000100},
        }
    )
    assert parsed["platform_comment_id"] == "9"
    assert parsed["content"] == "你好"
    assert parsed["is_elected"] is True
    assert parsed["reply_content"] == "谢谢"
    assert parsed["platform_created_at"].year == 2023
    assert parsed["reply_at"].year == 2023


def test_parse_comment_never_saves_openid():
    parsed = parse_comment(
        {
            "user_comment_id": 9,
            "openid": "OPENID-SECRET",
            "content": "你好",
            "nick_name": "小明",
        }
    )
    assert "openid" not in parsed
    assert "nickname" not in parsed
    assert "OPENID-SECRET" not in json.dumps(parsed, default=str)
    assert "小明" not in json.dumps(parsed, default=str)


def test_parse_comment_tolerates_missing_fields():
    parsed = parse_comment({})
    assert parsed == {
        "platform_comment_id": "",
        "content": "",
        "platform_created_at": None,
        "is_elected": False,
        "reply_content": "",
        "reply_at": None,
    }


def test_parse_comment_elected_flag_only_for_type_one():
    assert parse_comment({"user_comment_id": 1, "comment_type": 0})["is_elected"] is False


def test_map_comment_error_codes():
    assert map_comment_error(WechatCommentError("x", 48001)).code == "wechat_comment_unsupported"
    assert map_comment_error(WechatCommentError("x", 61023)).code == "wechat_comment_unsupported"
    assert map_comment_error(WechatCommentError("x", 40164)).code == "wechat_ip_not_allowed"
    assert map_comment_error(WechatCommentError("x", 45009)).code == "wechat_rate_limited"
    assert map_comment_error(WechatCommentError("x", 45047)).code == "wechat_rate_limited"
    assert map_comment_error(WechatCommentError("x", 0)).code == "wechat_comment_failed"


def test_map_comment_error_statuses():
    assert map_comment_error(WechatCommentError("x", 48001)).status == 409
    assert map_comment_error(WechatCommentError("x", 40164)).status == 409
    assert map_comment_error(WechatCommentError("x", 45009)).status == 429
    assert map_comment_error(WechatCommentError("x", 40013)).status == 502


def test_map_comment_error_does_not_leak_message():
    mapped = map_comment_error(WechatCommentError("boom https://x?token=T", 40013))
    assert "https://" not in mapped.message
    assert "token" not in mapped.message