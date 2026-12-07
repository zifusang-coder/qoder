from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.exc import IntegrityError

from app.models.base import DEFAULT_TENANT_ID
from app.models.project import Content, ContentVersion, Project
from app.models.review import ContentComment, ReviewShare


async def _content(db_session) -> Content:
    project = Project(tenant_id=DEFAULT_TENANT_ID, title="审稿测试")
    db_session.add(project)
    await db_session.flush()
    content = Content(
        tenant_id=DEFAULT_TENANT_ID,
        project_id=project.id,
        platform="wechat",
        title="初稿",
        current_version=1,
        status="draft",
    )
    db_session.add(content)
    await db_session.flush()
    db_session.add(
        ContentVersion(
            tenant_id=DEFAULT_TENANT_ID,
            content_id=content.id,
            version=1,
            title="初稿",
            body="第一段正文",
        )
    )
    await db_session.commit()
    return content


async def test_comment_cascade_with_content(db_session):
    content = await _content(db_session)
    top = ContentComment(
        tenant_id=DEFAULT_TENANT_ID,
        content_id=content.id,
        version=1,
        body="这里需要补数据",
        anchor={"start": 0, "end": 3, "quote": "第一段", "prefix": "", "suffix": ""},
        author_name="Tester",
    )
    db_session.add(top)
    await db_session.flush()
    db_session.add(
        ContentComment(
            tenant_id=DEFAULT_TENANT_ID,
            content_id=content.id,
            version=1,
            parent_id=top.id,
            body="已补",
            author_name="编辑 B",
        )
    )
    await db_session.commit()

    await db_session.delete(content)
    await db_session.commit()
    remaining = (
        await db_session.execute(
            ContentComment.__table__.select().where(
                ContentComment.content_id == content.id
            )
        )
    ).all()
    assert remaining == []


async def test_review_share_jti_is_unique(db_session):
    content = await _content(db_session)
    expires = datetime.now(UTC) + timedelta(days=7)
    db_session.add(
        ReviewShare(
            tenant_id=DEFAULT_TENANT_ID,
            content_id=content.id,
            scope="view",
            token_jti="same-jti",
            expires_at=expires,
            created_by="u1",
        )
    )
    await db_session.commit()
    db_session.add(
        ReviewShare(
            tenant_id=DEFAULT_TENANT_ID,
            content_id=content.id,
            scope="comment",
            token_jti="same-jti",
            expires_at=expires,
            created_by="u2",
        )
    )
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()


async def test_tenant_columns_are_indexed(db_session):
    indexes = {
        index.name
        for table in (ContentComment.__table__, ReviewShare.__table__)
        for index in table.indexes
    }
    assert "ix_content_comments_tenant_id" in indexes
    assert "ix_content_comments_content_id" in indexes
    assert "ix_review_shares_tenant_id" in indexes
    assert "ix_review_shares_token_jti" in indexes
