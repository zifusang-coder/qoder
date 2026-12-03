from sqlalchemy import Boolean, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import JSONType, TenantScoped


class WechatTheme(TenantScoped):
    __tablename__ = "wechat_themes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_wechat_themes_tenant_name"),
    )

    name: Mapped[str] = mapped_column(String(50))
    tokens: Mapped[dict] = mapped_column(JSONType, default=dict)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
