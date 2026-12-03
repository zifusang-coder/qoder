"""受令牌保护的业务路由汇总：挂载鉴权依赖并聚合子路由。"""

from fastapi import APIRouter, Depends

from bot.auth import require_token
from bot.routes import publish, sessions

router = APIRouter(dependencies=[Depends(require_token)])
router.include_router(sessions.router)
router.include_router(publish.router)
