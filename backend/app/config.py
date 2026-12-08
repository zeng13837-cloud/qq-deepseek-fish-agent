"""应用配置加载与密钥脱敏模块（遵守代码铁律 #6：密钥仅存环境变量，展示必脱敏）。"""

from __future__ import annotations

import secrets
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import Field, PrivateAttr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app import __version__

_PLACEHOLDER_PREFIX = "CHANGE_ME_"


def _default_project_root() -> Path:
    """定位 dafeiyu 项目根目录（兼容本地源码运行与容器 /app/backend 运行）。"""
    return Path(__file__).resolve().parents[2]


def mask_secret(value: str | None) -> str:
    """对敏感凭据做不可逆掩码脱敏展示，例如 sk-****9a2f。"""
    if not value:
        return ""
    if len(value) <= 6:
        return "****"
    if len(value) <= 10:
        return f"{value[:2]}****{value[-2:]}"
    return f"{value[:3]}****{value[-4:]}"


def is_placeholder_or_empty(value: str | None) -> bool:
    """判断密钥或密码是否为空或仍为模板占位值。"""
    if not value or not value.strip():
        return True
    return value.strip().startswith(_PLACEHOLDER_PREFIX)


class Settings(BaseSettings):
    """系统全局配置（全部从环境变量或 deploy/.env 加载）。"""

    model_config = SettingsConfigDict(
        env_file=str(_default_project_root() / "deploy" / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_version: str = Field(default=__version__)
    tz: str = Field(default="Asia/Shanghai")
    log_level: str = Field(default="INFO")

    # 目录配置：容器内由 docker-compose 注入 /app/data 与 /app/docs；本地默认指向 dafeiyu/{data,docs}
    dafeiyu_data_dir: Path | None = Field(default=None, validation_alias="DAFEIYU_DATA_DIR")
    dafeiyu_docs_dir: Path | None = Field(default=None, validation_alias="DAFEIYU_DOCS_DIR")
    dafeiyu_db_dir: Path | None = Field(default=None, validation_alias="DAFEIYU_DB_DIR")

    # Web 后台单管理员鉴权
    web_admin_username: str = Field(default="admin", validation_alias="WEB_ADMIN_USERNAME")
    web_admin_password: str = Field(default="", validation_alias="WEB_ADMIN_PASSWORD")
    jwt_secret_key: str = Field(default="", validation_alias="JWT_SECRET_KEY")
    jwt_expire_minutes: int = Field(default=1440, validation_alias="JWT_EXPIRE_MINUTES")

    # QQ 协议与主人身份锚定
    bot_qq_account: str = Field(default="", validation_alias="BOT_QQ_ACCOUNT")
    master_qq_id: str = Field(default="", validation_alias="MASTER_QQ_ID")
    target_group_id: str = Field(default="", validation_alias="TARGET_GROUP_ID")
    target_group_ids: str = Field(default="", validation_alias="TARGET_GROUP_IDS")
    onebot_ws_token: str = Field(default="", validation_alias="ONEBOT_WS_TOKEN")
    vpn_guard_enabled: bool = Field(default=True, validation_alias="VPN_GUARD_ENABLED")
    dafeiyu_docker_bin: str = Field(default="", validation_alias="DAFEIYU_DOCKER_BIN")

    # P1 可选双路线语音 ASR 配置（V2.0 增量环境变量）
    cloud_asr_api_key: str = Field(default="", validation_alias="CLOUD_ASR_API_KEY")
    cloud_asr_base_url: str = Field(default="", validation_alias="CLOUD_ASR_BASE_URL")
    local_asr_base_url: str = Field(
        default="http://host.docker.internal:9000", validation_alias="LOCAL_ASR_BASE_URL"
    )

    # 采集防爆盘、断点补拉与运维护栏配置
    max_attachment_mb: int = Field(default=50, validation_alias="MAX_ATTACHMENT_MB")
    backup_retain_count: int = Field(default=30, validation_alias="BACKUP_RETAIN_COUNT")
    onebot_heartbeat_timeout_sec: int = Field(
        default=90, validation_alias="ONEBOT_HEARTBEAT_TIMEOUT_SEC"
    )
    onebot_rate_limit_min_interval_ms: int = Field(
        default=500, validation_alias="ONEBOT_RATE_LIMIT_MIN_INTERVAL_MS"
    )
    backfill_gap_warn_minutes: int = Field(
        default=10, validation_alias="BACKFILL_GAP_WARN_MINUTES"
    )
    backfill_max_batches: int = Field(default=10, validation_alias="BACKFILL_MAX_BATCHES")
    enable_scheduler: bool = Field(default=True, validation_alias="ENABLE_SCHEDULER")
    http_proxy: str = Field(default="", validation_alias="HTTP_PROXY")

    # 模型 API Keys（严禁入库或明文日志）
    siliconflow_api_key: str = Field(default="", validation_alias="SILICONFLOW_API_KEY")
    deepseek_api_key: str = Field(default="", validation_alias="DEEPSEEK_API_KEY")
    zhipu_api_key: str = Field(default="", validation_alias="ZHIPU_API_KEY")
    backup_llm_api_key: str = Field(default="", validation_alias="BACKUP_LLM_API_KEY")
    ollama_api_key: str = Field(default="ollama", validation_alias="OLLAMA_API_KEY")

    # FinOps 三道保险丝与 Failover 默认配置
    finops_default_amount_limit_cny: float = Field(
        default=1.00, validation_alias="FINOPS_DEFAULT_AMOUNT_LIMIT_CNY"
    )
    finops_default_token_limit: int = Field(
        default=500000, validation_alias="FINOPS_DEFAULT_TOKEN_LIMIT"
    )
    finops_per_call_token_cap: int = Field(
        default=32000, validation_alias="FINOPS_PER_CALL_TOKEN_CAP"
    )
    finops_max_failover_hops: int = Field(
        default=2, validation_alias="FINOPS_MAX_FAILOVER_HOPS"
    )
    finops_max_retries_per_provider: int = Field(
        default=1, validation_alias="FINOPS_MAX_RETRIES_PER_PROVIDER"
    )
    finops_retry_backoff_sec: float = Field(
        default=0.5, validation_alias="FINOPS_RETRY_BACKOFF_SEC"
    )

    # 飞书双空间同步（V1 可选，未启用零阻塞）
    feishu_enabled: bool = Field(default=False, validation_alias="FEISHU_ENABLED")
    feishu_app_id: str = Field(default="", validation_alias="FEISHU_APP_ID")
    feishu_app_secret: str = Field(default="", validation_alias="FEISHU_APP_SECRET")
    feishu_public_space_id: str = Field(default="", validation_alias="FEISHU_PUBLIC_SPACE_ID")
    feishu_private_space_id: str = Field(default="", validation_alias="FEISHU_PRIVATE_SPACE_ID")
    feishu_max_attachment_mb: int = Field(
        default=20, ge=1, le=50, validation_alias="FEISHU_MAX_ATTACHMENT_MB"
    )

    # 协议掉线备用告警通道
    alert_feishu_webhook_url: str = Field(default="", validation_alias="ALERT_FEISHU_WEBHOOK_URL")
    alert_smtp_host: str = Field(default="", validation_alias="ALERT_SMTP_HOST")
    alert_smtp_user: str = Field(default="", validation_alias="ALERT_SMTP_USER")
    alert_smtp_password: str = Field(default="", validation_alias="ALERT_SMTP_PASSWORD")
    alert_to_email: str = Field(default="", validation_alias="ALERT_TO_EMAIL")

    _runtime_ephemeral_jwt_secret: str = PrivateAttr(default="")

    def model_post_init(self, context: Any, /) -> None:
        if is_placeholder_or_empty(self.jwt_secret_key):
            self._runtime_ephemeral_jwt_secret = secrets.token_hex(32)

    @property
    def data_dir(self) -> Path:
        return self.dafeiyu_data_dir or (_default_project_root() / "data")

    @property
    def docs_dir(self) -> Path:
        return self.dafeiyu_docs_dir or (_default_project_root() / "docs")

    @property
    def db_dir(self) -> Path:
        return self.dafeiyu_db_dir or (self.data_dir / "db")

    @property
    def core_db_path(self) -> Path:
        return self.db_dir / "core.db"

    @property
    def public_vec_db_path(self) -> Path:
        return self.db_dir / "kb_public_vec.db"

    @property
    def private_vec_db_path(self) -> Path:
        return self.db_dir / "kb_private_vec.db"

    @property
    def schema_sql_path(self) -> Path:
        return self.docs_dir / "schema.sql"

    @property
    def max_attachment_bytes(self) -> int:
        return max(1, int(self.max_attachment_mb)) * 1024 * 1024

    @property
    def raw_attachments_dir(self) -> Path:
        return self.data_dir / "raw_attachments"

    @property
    def markdown_vault_dir(self) -> Path:
        return self.data_dir / "markdown_vault"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def effective_jwt_secret(self) -> str:
        """返回生效 JWT 签名密钥；未配真实密钥时退化为当前进程随机密钥。"""
        if not is_placeholder_or_empty(self.jwt_secret_key):
            return self.jwt_secret_key
        return self._runtime_ephemeral_jwt_secret

    @property
    def jwt_secret_is_ephemeral(self) -> bool:
        return is_placeholder_or_empty(self.jwt_secret_key)

    def resolved_target_group_ids(self) -> list[str]:
        """合并 TARGET_GROUP_ID 与 TARGET_GROUP_IDS 为去重有序白名单。"""
        groups: list[str] = []
        for raw in (self.target_group_id, self.target_group_ids):
            for part in str(raw or "").split(","):
                gid = part.strip()
                if gid and gid not in groups:
                    groups.append(gid)
        return groups

    def masked_summary(self) -> dict[str, Any]:
        """返回面向 Web 前端的安全脱敏配置摘要。"""
        return {
            "tz": self.tz,
            "log_level": self.log_level,
            "data_dir": str(self.data_dir),
            "docs_dir": str(self.docs_dir),
            "db_dir": str(self.db_dir),
            "web_admin_username": self.web_admin_username,
            "web_admin_password_configured": not is_placeholder_or_empty(self.web_admin_password),
            "jwt_secret_configured": not self.jwt_secret_is_ephemeral,
            "bot_qq_account": mask_secret(self.bot_qq_account),
            "master_qq_id": mask_secret(self.master_qq_id),
            "target_group_id": mask_secret(self.target_group_id),
            "target_group_count": len(self.resolved_target_group_ids()),
            "onebot_ws_token": mask_secret(self.onebot_ws_token),
            "vpn_guard_enabled": self.vpn_guard_enabled,
            "providers": {
                "siliconflow": mask_secret(self.siliconflow_api_key),
                "deepseek": mask_secret(self.deepseek_api_key),
                "zhipu": mask_secret(self.zhipu_api_key),
                "backup_llm": mask_secret(self.backup_llm_api_key),
                "ollama": mask_secret(self.ollama_api_key),
            },
            "feishu": {
                "enabled": self.feishu_enabled,
                "app_id": mask_secret(self.feishu_app_id),
                "app_secret": mask_secret(self.feishu_app_secret),
                "public_space_id": mask_secret(self.feishu_public_space_id),
                "private_space_id": mask_secret(self.feishu_private_space_id),
                "max_attachment_mb": self.feishu_max_attachment_mb,
            },
            "alerts": {
                "feishu_webhook_configured": bool(self.alert_feishu_webhook_url),
                "smtp_host": self.alert_smtp_host,
                "smtp_password": mask_secret(self.alert_smtp_password),
            },
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """获取缓存的全局配置实例。"""
    return Settings()
