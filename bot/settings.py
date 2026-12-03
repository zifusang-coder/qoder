"""publisher-bot 配置：从环境读取令牌与目录，默认值指向仓库根。"""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parent.parent


class BotSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT_DIR / ".env", extra="ignore")

    # Bearer 令牌：为空表示机器人未启用，非 /health 接口一律 503
    bot_token: str = ""
    # 浏览器持久化用户目录（登录态 cookie 等存放于其中）
    browser_profiles_dir: Path = ROOT_DIR / "browser-profiles"
    outputs_dir: Path = ROOT_DIR / "outputs"


@lru_cache
def get_settings() -> BotSettings:
    return BotSettings()
