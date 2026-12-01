"""Environment-backed configuration; secrets are never hard-coded."""
from dataclasses import dataclass
import os
from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    audit_database_url: str = os.getenv("GUARDIAN_DATABASE_URL", "")
    source_readonly_database_url: str = os.getenv("TRADING_AII_READONLY_DATABASE_URL", "")
    timezone: str = os.getenv("GUARDIAN_TIMEZONE", "Asia/Dhaka")
    trace_payload_limit: int = int(os.getenv("GUARDIAN_TRACE_PAYLOAD_LIMIT", "12000"))
    log_level: str = os.getenv("GUARDIAN_LOG_LEVEL", "INFO")
    source_github_repo: str = os.getenv("TRADING_AII_GITHUB_REPO", "")
    source_github_ref: str = os.getenv("TRADING_AII_GITHUB_REF", "main")
    source_github_token: str = os.getenv("TRADING_AII_GITHUB_TOKEN", "")
    code_poll_seconds: int = int(os.getenv("GUARDIAN_CODE_POLL_SECONDS", "300"))
    source_github_python_paths: str = os.getenv("TRADING_AII_GITHUB_PYTHON_PATHS", "main.py")
    market_data_stale_seconds: int = int(os.getenv("GUARDIAN_MARKET_DATA_STALE_SECONDS", "300"))
    market_data_host: str = os.getenv("GUARDIAN_MARKET_DATA_HOST", "api.twelvedata.com")


settings = Settings()


def validate_settings(*, require_database: bool = True) -> None:
    if require_database and not settings.audit_database_url:
        raise RuntimeError("GUARDIAN_DATABASE_URL is required for persistent audit storage.")
    if settings.trace_payload_limit < 1000:
        raise ValueError("GUARDIAN_TRACE_PAYLOAD_LIMIT must be at least 1000 bytes.")
