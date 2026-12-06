import os
from dotenv import load_dotenv

load_dotenv()

# Repo root (this file lives at the repo root)
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_LOCAL_DB = os.path.join(_BASE_DIR, "db", "nexus360_local.sqlite3")


def _flag(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


class Config:
    SECRET_KEY = os.getenv("SECRET_KEY", "dev-secret")

    # If DATABASE_URL is not set (Supabase not configured yet),
    # fall back to a local SQLite file so the app still runs.
    DATABASE_URL = os.getenv("DATABASE_URL") or f"sqlite:///{_LOCAL_DB}"

    UPLOAD_DIR = os.getenv("UPLOAD_DIR", os.path.join(_BASE_DIR, "uploads"))
    SUPABASE_URL = os.getenv("SUPABASE_URL")
    SUPABASE_KEY = os.getenv("SUPABASE_KEY")
    MAX_CONTENT_LENGTH = 16 * 1024 * 1024  # 16MB uploads

    # Sessions
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _flag("SESSION_COOKIE_SECURE")   # set 1 behind HTTPS in production

    # API auth: JWT bearer tokens for user-context requests (HS256, stdlib implementation)
    JWT_SECRET = os.getenv("JWT_SECRET") or os.getenv("SECRET_KEY", "dev-secret")
    JWT_TTL_MINUTES = int(os.getenv("JWT_TTL_MINUTES", "60"))

    # Outbound channels (optional). When unset, email/SMS are recorded as "simulated".
    SMTP_HOST = os.getenv("SMTP_HOST")
    SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
    SMTP_USER = os.getenv("SMTP_USER")
    SMTP_PASSWORD = os.getenv("SMTP_PASSWORD")
    SMTP_FROM = os.getenv("SMTP_FROM", "nexus360@infratel.local")
    SMS_GATEWAY_URL = os.getenv("SMS_GATEWAY_URL")
    SMS_GATEWAY_TOKEN = os.getenv("SMS_GATEWAY_TOKEN")
    ERP_API_TOKEN = os.getenv("ERP_API_TOKEN")
    ESPF_API_TOKEN = os.getenv("ESPF_API_TOKEN")

    # Scheduled jobs run opportunistically on requests unless disabled (or run `flask jobs-run` from cron)
    AUTO_JOBS = _flag("AUTO_JOBS", "1")

    # Static files: never cache in dev
    SEND_FILE_MAX_AGE_DEFAULT = 0
