import os
from datetime import timedelta
from typing import ClassVar

from dotenv import load_dotenv

load_dotenv()


def _as_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _normalize_database_url(url: str | None) -> str:
    if not url:
        return "sqlite:///buildcompare_dev.db"
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+psycopg://", 1)
    if url.startswith("postgresql://") and "+psycopg" not in url:
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


def _database_uri() -> str:
    database_url = os.getenv("DATABASE_URL")
    database_uri = _normalize_database_url(database_url)
    if _as_bool(os.getenv("RENDER")) and not database_uri.startswith(
        "postgresql+psycopg://"
    ):
        raise RuntimeError(
            "Render deployments must configure DATABASE_URL for PostgreSQL."
        )
    return database_uri


class Config:
    SECRET_KEY = os.getenv("SECRET_KEY")
    ADMIN_SETUP_KEY = os.getenv("ADMIN_SETUP_KEY", "")
    ALLOW_DEMO_SEEDING = _as_bool(os.getenv("ALLOW_DEMO_SEEDING"), False)
    SQLALCHEMY_DATABASE_URI = _database_uri()
    SQLALCHEMY_ENGINE_OPTIONS: ClassVar[dict[str, bool]] = {
        "pool_pre_ping": True
    }
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Session & Cookie Security
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _as_bool(
        os.getenv("SESSION_COOKIE_SECURE"),
        default=_as_bool(os.getenv("RENDER")),
    )
    REMEMBER_COOKIE_DURATION = timedelta(days=30)
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SAMESITE = "Lax"
    REMEMBER_COOKIE_SECURE = _as_bool(
        os.getenv("REMEMBER_COOKIE_SECURE"),
        default=SESSION_COOKIE_SECURE,
    )
    REMEMBER_COOKIE_REFRESH_EACH_REQUEST = False
    SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
    SUPABASE_SERVICE_ROLE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
    SUPABASE_STORAGE_BUCKET = os.getenv(
        "SUPABASE_STORAGE_BUCKET",
        "product-images",
    ).strip()
    SUPABASE_STORAGE_TIMEOUT_SECONDS = int(
        os.getenv("SUPABASE_STORAGE_TIMEOUT_SECONDS", "15")
    )
    TRUSTED_PROXY_COUNT = int(os.getenv("TRUSTED_PROXY_COUNT", "0"))
    PERMANENT_SESSION_LIFETIME = int(
        os.getenv("PERMANENT_SESSION_LIFETIME", str(60 * 60 * 12))
    )

    # Rate Limiter Settings
    RATELIMIT_STORAGE_URI = os.getenv("RATELIMIT_STORAGE_URI", "memory://")
    RATELIMIT_HEADERS_ENABLED = True
    SOCKETIO_MESSAGE_QUEUE = os.getenv("SOCKETIO_MESSAGE_QUEUE") or os.getenv(
        "REDIS_URL"
    )
    MAPBOX_ACCESS_TOKEN = os.getenv("MAPBOX_ACCESS_TOKEN", "").strip()
    MAPBOX_PUBLIC_TOKEN = os.getenv("MAPBOX_PUBLIC_TOKEN", "").strip()
    PAYMONGO_MODE = os.getenv("PAYMONGO_MODE", "test").strip().lower()
    PAYMONGO_SECRET_KEY = os.getenv("PAYMONGO_SECRET_KEY", "").strip()
    PAYMONGO_PUBLIC_KEY = os.getenv("PAYMONGO_PUBLIC_KEY", "").strip()
    PAYMONGO_TEST_WEBHOOK_SECRET = os.getenv(
        "PAYMONGO_TEST_WEBHOOK_SECRET",
        "",
    ).strip()
    PAYMONGO_LIVE_WEBHOOK_SECRET = os.getenv(
        "PAYMONGO_LIVE_WEBHOOK_SECRET",
        "",
    ).strip()
    PAYMONGO_PAYMENT_METHOD_TYPES = os.getenv(
        "PAYMONGO_PAYMENT_METHOD_TYPES",
        "card,gcash,paymaya,qrph",
    ).strip()
    PAYMONGO_RETURN_BASE_URL = os.getenv(
        "PAYMONGO_RETURN_BASE_URL",
        "",
    ).strip().rstrip("/")
    PAYMONGO_REQUEST_TIMEOUT_SECONDS = int(
        os.getenv("PAYMONGO_REQUEST_TIMEOUT_SECONDS", "15")
    )

    # Auth Route Rate Limits
    AUTH_LOGIN_LIMIT = os.getenv("AUTH_LOGIN_LIMIT", "10 per minute; 50 per hour")
    AUTH_REGISTER_LIMIT = os.getenv("AUTH_REGISTER_LIMIT", "5 per minute; 20 per hour")
    AUTH_ADMIN_SETUP_LIMIT = os.getenv(
        "AUTH_ADMIN_SETUP_LIMIT", "5 per minute; 15 per hour"
    )
    AUTH_FORGOT_LIMIT = os.getenv("AUTH_FORGOT_LIMIT", "5 per minute; 15 per hour")
    AUTH_RESET_LIMIT = os.getenv("AUTH_RESET_LIMIT", "10 per minute")

    # Upload & Email Timeouts
    MAX_PERMIT_SIZE_BYTES = int(
        os.getenv("MAX_PERMIT_SIZE_BYTES", str(5 * 1024 * 1024))
    )
    MAX_CONTENT_LENGTH = int(
        os.getenv("MAX_CONTENT_LENGTH", str(MAX_PERMIT_SIZE_BYTES + 1024 * 1024))
    )
    BREVO_TIMEOUT_SECONDS = int(os.getenv("BREVO_TIMEOUT_SECONDS", "8"))
    SMTP_TIMEOUT_SECONDS = int(os.getenv("SMTP_TIMEOUT_SECONDS", "10"))


class TestConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"