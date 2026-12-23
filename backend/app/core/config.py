import os
import secrets
from pathlib import Path
from typing import List
from dotenv import load_dotenv

# Load .env file from backend directory or project root
backend_dir = Path(__file__).resolve().parent.parent.parent
env_path = backend_dir / ".env"
if env_path.exists():
    load_dotenv(dotenv_path=env_path)
else:
    root_env = backend_dir.parent / ".env"
    if root_env.exists():
        load_dotenv(dotenv_path=root_env)

def _parse_bool_env(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized in ("1", "true", "yes", "on"):
        return True
    if normalized in ("0", "false", "no", "off", ""):
        return False
    return False


def _parse_non_negative_int_env(name: str, default: int = 100) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    return max(0, value)


def _is_production_env(app_env: str) -> bool:
    return (app_env or "").strip().lower() in ("production", "prod")


def _resolve_secret_key(app_env: str) -> str:
    configured = os.getenv("SECRET_KEY", "").strip()
    if _is_production_env(app_env):
        if len(configured) < 32:
            raise RuntimeError("SECRET_KEY must be set to at least 32 characters in production.")
        return configured
    # Non-production: use configured secret or generate an ephemeral per-process secret (no static fallback).
    return configured or secrets.token_urlsafe(48)


def _resolve_sms_provider(app_env: str) -> str:
    provider = os.getenv("SMS_PROVIDER", "mock").strip().lower() or "mock"
    if _is_production_env(app_env) and provider == "mock":
        raise RuntimeError("SMS_PROVIDER='mock' is not allowed in production.")
    return provider


class Settings:
    APP_ENV: str = os.getenv("APP_ENV", "development").strip().lower() or "development"
    IS_PRODUCTION: bool = _is_production_env(APP_ENV)
    PROJECT_NAME: str = os.getenv("PROJECT_NAME", "LAX360 MEETINGS")
    API_V1_STR: str = os.getenv("API_V1_STR", "/api")
    SECRET_KEY: str = _resolve_secret_key(APP_ENV)
    ALGORITHM: str = os.getenv("ALGORITHM", "HS256")
    ACCESS_TOKEN_EXPIRE_MINUTES: int = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "60")) # 1 hour
    REFRESH_TOKEN_EXPIRE_DAYS: int = int(os.getenv("REFRESH_TOKEN_EXPIRE_DAYS", "30"))
    
    MONGODB_URI: str = os.getenv("MONGODB_URI", "")
    MONGODB_DB_NAME: str = os.getenv("MONGODB_DB_NAME", "confab_db")
    
    # Allowed CORS Origins
    _raw_cors = os.getenv(
        "CORS_ORIGINS",
        "https://chatbox-confab.vercel.app,http://localhost:5173,http://localhost:3000,http://127.0.0.1:5173,http://127.0.0.1:3000"
    )
    CORS_ORIGINS: List[str] = [
        origin.strip()
        for origin in _raw_cors.split(",")
        if origin.strip() and origin.strip() != "*"
    ]
    
    UPLOAD_DIR: str = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", os.getenv("UPLOAD_DIR", "uploads")))
    SMS_PROVIDER: str = _resolve_sms_provider(APP_ENV)
    DEMO_OTP: str = "" if IS_PRODUCTION else os.getenv("DEMO_OTP", "").strip()
    ALLOW_DEBUG_OTP: bool = False if IS_PRODUCTION else _parse_bool_env("ALLOW_DEBUG_OTP", default=False)
    OTP_MAX_ATTEMPTS: int = max(1, _parse_non_negative_int_env("OTP_MAX_ATTEMPTS", default=5))
    OTP_TTL_MINUTES: int = max(1, _parse_non_negative_int_env("OTP_TTL_MINUTES", default=10))
    STUN_SERVERS: str = os.getenv("STUN_SERVERS", "stun:stun.l.google.com:19302,stun:stun1.l.google.com:19302")
    MEETING_ALLOW_NOTIFY_ALL: bool = _parse_bool_env("MEETING_ALLOW_NOTIFY_ALL", default=False)
    MEETING_NOTIFY_FANOUT_LIMIT: int = _parse_non_negative_int_env("MEETING_NOTIFY_FANOUT_LIMIT", default=100)
    TRUSTED_PROXY_HEADERS: bool = _parse_bool_env("TRUSTED_PROXY_HEADERS", default=False)
    PLATFORM_ADMIN_BOOTSTRAP_TOKEN: str = os.getenv("PLATFORM_ADMIN_BOOTSTRAP_TOKEN", "").strip()

settings = Settings()
