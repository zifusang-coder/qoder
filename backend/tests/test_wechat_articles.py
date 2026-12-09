import uuid  # noqa: F401  (brief 指定保留)

from sqlalchemy import select

from app.config import DEFAULT_TENANT_ID
from app.models.publish import PlatformAccount
from app.models.wechat import WechatArticle, WechatComment


async def _account(db_session):
    row = PlatformAccount(
        tenant_id=DEFAULT_TENANT_ID, platform="wechat", name="留言号",
        credential_enc="x", status="active", meta={},
    )
    db_session.add(row)
    await db_session.commit()
    return row


async def test_article_defaults(db_session):
    account = await _account(db_session)
    article = WechatArticle(
        tenant_id=DEFAULT_TENANT_ID, account_id=account.id, title="标题",
        article_url="https://mp.weixin.qq.com/s/x",
    )
    db_session.add(article)
    await db_session.commit()
    await db_session.refresh(article)
    assert article.comment_capability == "unknown"
    assert article.article_index == 0
    assert article.publish_id is None


async def test_comment_unique_per_article(db_session):
    account = await _account(db_session)
    article = WechatArticle(
        tenant_id=DEFAULT_TENANT_ID, account_id=account.id, title="标题"
    )
    db_session.add(article)
    await db_session.commit()
    db_session.add_all([
        WechatComment(tenant_id=DEFAULT_TENANT_ID, article_id=article.id, platform_comment_id="1"),
        WechatComment(tenant_id=DEFAULT_TENANT_ID, article_id=article.id, platform_comment_id="1"),
    ])
    try:
        await db_session.commit()
    except Exception:  # noqa: BLE001 - 任何提交异常都视为约束拒绝
        await db_session.rollback()
    else:
        raise AssertionError("重复 platform_comment_id 应被唯一约束拒绝")
    rows = (await db_session.execute(select(WechatComment))).scalars().all()
    assert rows == []