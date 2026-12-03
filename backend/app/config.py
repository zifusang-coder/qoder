from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_TENANT_ID = "00000000-0000-0000-0000-000000000001"

_DEV_DEFAULTS = {
    "jwt_secret": {"dev-only-change-me", "change-me-to-32-plus-random-chars"},
    "master_key": {"dev-only-master-key-change-me", "change-me-to-a-long-random-passphrase"},
    "admin_password": {"admin12345"},
}

BACKEND_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT_DIR / ".env", extra="ignore")

    app_name: str = "云AI新媒体运营系统"
    env: str = "dev"
    database_url: str = "postgresql+asyncpg://app:app@localhost:5432/newmedia"
    redis_url: str = "redis://localhost:6379/0"
    jwt_secret: str = "dev-only-change-me"
    jwt_expire_minutes: int = 720
    master_key: str = "dev-only-master-key-change-me"
    admin_email: str = "admin@local"
    admin_password: str = "admin12345"
    skills_dir: Path = ROOT_DIR / "skills"
    outputs_dir: Path = ROOT_DIR / "outputs"
    backup_status_path: Path = Path("/backups/last-status.json")
    backup_max_age_hours: int = 26
    backup_check_enabled: bool = False
    storage_backend: Literal["local", "s3"] = "local"
    storage_s3_endpoint: str = ""
    storage_s3_bucket: str = ""
    storage_s3_region: str = ""
    storage_s3_access_key: str = ""
    storage_s3_secret_key: str = ""
    storage_s3_prefix: str = ""
    storage_s3_use_ssl: bool = True
    storage_s3_path_style: bool = True
    embedding_model: str = ""
    cors_origins: str = "http://localhost:5173"
    login_rate_limit_email: int = 5
    login_rate_limit_ip: int = 20
    login_rate_limit_window_seconds: int = 300
    audit_retention_days: int = 180
    metrics_token: str = ""
    alert_webhook_url: str = ""
    agent_max_steps_default: int = 12
    agent_max_steps_ceiling: int = 30
    agent_max_tool_calls: int = 20
    agent_max_seconds: int = 300
    agent_token_budget_default: int = 60000
    agent_daily_token_quota: int = 500000
    agent_approval_ttl_hours: int = 24
    agent_run_stale_seconds: int = 300
    # 团队（第 3 层）预算与编排上限
    agent_team_max_turns: int = 12
    agent_team_rework_limit: int = 2
    agent_team_blackboard_inject: int = 12
    agent_team_max_tokens: int = 120000
    agent_team_max_tool_calls: int = 40
    agent_team_max_seconds: int = 900
    agent_team_token_ceiling: int = 200000
    agent_team_seconds_ceiling: int = 1800
    workflow_max_parallel_nodes: int = 3
    workflow_time_slice_seconds: int = 480
    workflow_max_seconds: int = 3600
    workflow_approval_ttl_hours: int = 24
    workflow_max_active_runs_per_user: int = 2
    workflow_run_stale_seconds: int = 300
    # 热榜抓取 Cookie（可选）：微博/知乎主端点需要登录态时注入请求头
    trends_weibo_cookie: str = ""
    trends_zhihu_cookie: str = ""
    # 可选聚合热榜源（如 RSSHub）：配置 URL 后启用，token 以 Bearer 头携带
    trends_aggregator_url: str = ""
    trends_aggregator_token: str = ""
    # 发布机器人（publisher-bot）服务：api/worker 经 BOT_URL 调用，BOT_TOKEN 为 Bearer 令牌
    bot_url: str = "http://127.0.0.1:8090"
    bot_token: str = ""

    @model_validator(mode="after")
    def _reject_dev_secrets_outside_dev(self) -> "Settings":
        if self.env == "dev":
            return self
        insecure = [
            name for name, defaults in _DEV_DEFAULTS.items() if getattr(self, name) in defaults
        ]
        if insecure:
            raise ValueError(f"非 dev 环境必须覆盖默认密钥: {', '.join(insecure)}")
        return self

    @model_validator(mode="after")
    def _require_s3_bucket(self) -> "Settings":
        if self.storage_backend == "s3" and not self.storage_s3_bucket.strip():
            raise ValueError("storage_backend=s3 时必须配置 STORAGE_S3_BUCKET")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
