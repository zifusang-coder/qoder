import uuid

from sqlalchemy import select

from app.models.base import DEFAULT_TENANT_ID
from app.models.wechat import WechatTheme


async def test_wechat_theme_tenant_isolation(db_session):
    other = str(uuid.uuid4())
    db_session.add(
        WechatTheme(
            tenant_id=DEFAULT_TENANT_ID,
            name="默认",
            tokens={"fontSize": "15px"},
            is_active=True,
        )
    )
    db_session.add(WechatTheme(tenant_id=other, name="默认", tokens={}, is_active=False))
    await db_session.commit()
    mine = (
        await db_session.execute(
            select(WechatTheme).where(WechatTheme.tenant_id == DEFAULT_TENANT_ID)
        )
    ).scalars().all()
    assert len(mine) == 1
    assert mine[0].tokens == {"fontSize": "15px"}
