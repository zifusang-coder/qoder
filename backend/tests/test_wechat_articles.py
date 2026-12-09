import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.config import DEFAULT_TENANT_ID
from app.models.project import Content, Project
from app.models.publish import PlatformAccount, PublishJob
from app.models.wechat import WechatArticle, WechatComment

OTHER_TENANT = "other-tenant-0001"


async def _account(db_session, *, tenant_id=DEFAULT_TENANT_ID, name="留言号"):
    row = PlatformAccount(
        tenant_id=tenant_id,
        platform="wechat",
        name=name,
        credential_enc="x",
        status="active",
        meta={},
    )
    db_session.add(row)
    await db_session.commit()
    return row


async def _job(db_session):
    project = Project(tenant_id=DEFAULT_TENANT_ID, title="项目")
    db_session.add(project)
    await db_session.flush()
    content = Content(
        tenant_id=DEFAULT_TENANT_ID, project_id=project.id, platform="wechat"
    )
    db_session.add(content)
    await db_session.flush()
    job = PublishJob(
        tenant_id=DEFAULT_TENANT_ID,
        content_id=content.id,
        content_version=1,
        platform="wechat",
        idempotency_key="wechat-article-job",
    )
    db_session.add(job)
    await db_session.commit()
    return job


async def test_article_defaults(db_session):
    account = await _account(db_session)
    article = WechatArticle(
        tenant_id=DEFAULT_TENANT_ID,
        account_id=account.id,
        title="标题",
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
    db_session.add_all(
        [
            WechatComment(
                tenant_id=DEFAULT_TENANT_ID,
                article_id=article.id,
                platform_comment_id="1",
            ),
            WechatComment(
                tenant_id=DEFAULT_TENANT_ID,
                article_id=article.id,
                platform_comment_id="1",
            ),
        ]
    )
    # 测试夹具是 SQLite（PRAGMA foreign_keys=ON），与 PG 一样以 IntegrityError
    # 报唯一约束冲突，仅断言异常类型，不比对方言相关错误文本。
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()
    rows = (await db_session.execute(select(WechatComment))).scalars().all()
    assert rows == []


async def test_article_unique_per_tenant_account_publish(db_session):
    account = await _account(db_session)
    values = {
        "tenant_id": DEFAULT_TENANT_ID,
        "account_id": account.id,
        "publish_id": "pub-1",
    }
    db_session.add(WechatArticle(**values))
    await db_session.commit()
    db_session.add(WechatArticle(**values))
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()
    rows = (await db_session.execute(select(WechatArticle))).scalars().all()
    assert [row.publish_id for row in rows] == ["pub-1"]


async def test_same_publish_id_allowed_across_tenants(db_session):
    local = await _account(db_session)
    foreign = await _account(db_session, tenant_id=OTHER_TENANT, name="外部留言号")
    db_session.add_all(
        [
            WechatArticle(
                tenant_id=DEFAULT_TENANT_ID,
                account_id=local.id,
                publish_id="pub-1",
            ),
            WechatArticle(
                tenant_id=OTHER_TENANT,
                account_id=foreign.id,
                publish_id="pub-1",
            ),
        ]
    )
    await db_session.commit()
    tenants = (
        (await db_session.execute(select(WechatArticle.tenant_id))).scalars().all()
    )
    assert sorted(tenants) == sorted([DEFAULT_TENANT_ID, OTHER_TENANT])


async def test_cascade_deletes_articles_and_comments(db_session):
    account = await _account(db_session)
    article = WechatArticle(tenant_id=DEFAULT_TENANT_ID, account_id=account.id)
    db_session.add(article)
    await db_session.commit()
    db_session.add(
        WechatComment(
            tenant_id=DEFAULT_TENANT_ID,
            article_id=article.id,
            platform_comment_id="1",
        )
    )
    await db_session.commit()

    # 删除文章 -> 评论级联删除
    await db_session.delete(article)
    await db_session.commit()
    assert (await db_session.execute(select(WechatComment))).scalars().all() == []

    # 删除账号 -> 文章级联删除
    db_session.add(WechatArticle(tenant_id=DEFAULT_TENANT_ID, account_id=account.id))
    await db_session.commit()
    await db_session.delete(account)
    await db_session.commit()
    assert (await db_session.execute(select(WechatArticle))).scalars().all() == []


async def test_job_delete_sets_article_job_id_null(db_session):
    account = await _account(db_session)
    job = await _job(db_session)
    article = WechatArticle(
        tenant_id=DEFAULT_TENANT_ID, account_id=account.id, job_id=job.id
    )
    db_session.add(article)
    await db_session.commit()
    article_id = article.id

    await db_session.delete(job)
    await db_session.commit()
    db_session.expire_all()
    refreshed = await db_session.get(WechatArticle, article_id)
    assert refreshed is not None
    assert refreshed.job_id is None
