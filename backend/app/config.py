from pathlib import Path
from typing import List

from pydantic_settings import BaseSettings, SettingsConfigDict


BACKEND_DIR = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    app_name: str = "Workorder Agent MVP"
    mysql_host: str = "127.0.0.1"
    mysql_port: int = 3308
    mysql_database: str = "workorder"
    mysql_user: str = "workorder"
    mysql_password: str = "workorder"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_summary_model: str = ""
    resume_intent_model: str = ""
    model_context_max_chars: int = 6000
    summary_trigger_chars: int = 3500
    summary_target_chars: int = 800
    summary_recent_raw_messages: int = 2
    max_tool_calls: int = 8
    max_step_retries: int = 3
    max_resume_attempts: int = 3
    run_state_ttl_seconds: int = 86400

    embedding_base_url: str = ""
    embedding_api_key: str = ""
    embedding_model: str = ""
    qdrant_url: str = ""
    qdrant_collection: str = "workorder_history"

    redis_url: str = ""
    celery_broker_url: str = ""
    review_task_ttl_seconds: int = 86400

    model_config = SettingsConfigDict(
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def allowed_origins(self) -> List[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]

    @property
    def mysql_dsn(self) -> str:
        return "mysql://{}@{}:{}/{}".format(
            self.mysql_user,
            self.mysql_host,
            self.mysql_port,
            self.mysql_database,
        )

    @property
    def qdrant_enabled(self) -> bool:
        return bool(
            self.qdrant_url
            and self.embedding_base_url
            and self.embedding_model
        )

    @property
    def llm_enabled(self) -> bool:
        return bool(
            self.llm_base_url
            and self.llm_api_key
            and self.llm_model
        )

    @property
    def summary_model(self) -> str:
        return self.llm_summary_model or self.llm_model

    @property
    def resume_model(self) -> str:
        return self.resume_intent_model or self.summary_model

    @property
    def celery_broker(self) -> str:
        return (
            self.celery_broker_url
            or self.redis_url
            or "redis://127.0.0.1:6381/0"
        )


settings = Settings()

