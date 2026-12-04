import os
from datetime import timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _environment_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise RuntimeError(f"{name} deve ser definido como true ou false.")


def _trusted_proxy_count() -> int:
    value = os.environ.get("TRUSTED_PROXY_COUNT", "0").strip()
    try:
        count = int(value)
    except ValueError as exc:
        raise RuntimeError("TRUSTED_PROXY_COUNT deve ser um inteiro não negativo.") from exc
    if count < 0:
        raise RuntimeError("TRUSTED_PROXY_COUNT deve ser um inteiro não negativo.")
    return count


def _positive_int(name: str, default: int) -> int:
    value = os.environ.get(name, str(default)).strip()
    try:
        parsed = int(value)
    except ValueError as exc:
        raise RuntimeError(f"{name} deve ser um inteiro positivo.") from exc
    if parsed < 1:
        raise RuntimeError(f"{name} deve ser um inteiro positivo.")
    return parsed


def _normalize_database_url(url: str | None) -> str:
    if not url:
        db_path = BASE_DIR / "instance" / "fastmail.db"
        return f"sqlite:///{db_path.as_posix()}"
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+psycopg://", 1)
    if url.startswith("postgresql://") and "+psycopg" not in url:
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


def validate_security_config(config) -> None:
    if config.get("TESTING"):
        if not config.get("SECRET_KEY"):
            raise RuntimeError("SECRET_KEY é obrigatório, inclusive nos testes.")
        return

    required = ("SECRET_KEY", "DIGITALIZACAO_API_KEY")
    missing = [
        name
        for name in required
        if not isinstance(config.get(name), str) or not config[name].strip()
    ]
    if missing:
        raise RuntimeError(
            "Variáveis obrigatórias ausentes: " + ", ".join(missing)
        )

    if config.get("APP_ENV") != "development":
        weak_values = {
            "secret",
            "changeme",
            "change-me",
            "fastmail-scan-key",
            "fastmail-erp-dev-secret-key-change-in-prod",
            "replace-with-a-unique-random-secret-of-at-least-32-characters",
            "replace-with-a-unique-random-api-key-of-at-least-32-characters",
        }
        for name in required:
            value = str(config[name]).strip()
            if len(value) < 32 or len(set(value)) < 8 or value.lower() in weak_values:
                raise RuntimeError(
                    f"{name} deve ter pelo menos 32 caracteres e não pode ser "
                    "um valor conhecido/fraco fora do ambiente de desenvolvimento."
                )
        mfa_key = config.get("MFA_ENCRYPTION_KEY")
        if mfa_key and (len(mfa_key) < 32 or len(set(mfa_key)) < 8):
            raise RuntimeError(
                "MFA_ENCRYPTION_KEY deve ter pelo menos 32 caracteres "
                "com diversidade suficiente fora do desenvolvimento."
            )
        if config.get("DEBUG"):
            raise RuntimeError("DEBUG não pode estar ativo fora do desenvolvimento.")


class Config:
    APP_ENV = os.environ.get(
        "APP_ENV", os.environ.get("FLASK_ENV", "development")
    ).strip().lower()
    DEBUG = _environment_bool("DEBUG", False)
    SESSION_COOKIE_SECURE = _environment_bool(
        "SESSION_COOKIE_SECURE", APP_ENV == "production"
    )
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    REMEMBER_COOKIE_SECURE = SESSION_COOKIE_SECURE
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SAMESITE = "Lax"
    TRUSTED_PROXY_COUNT = _trusted_proxy_count()
    ENABLE_HSTS = _environment_bool("ENABLE_HSTS", False)
    HSTS_MAX_AGE_SECONDS = 31536000
    MAX_SCAN_FILE_SIZE = 10 * 1024 * 1024
    MAX_CONTENT_LENGTH = 15 * 1024 * 1024
    SECRET_KEY = (os.environ.get("SECRET_KEY") or "").strip() or None
    SQLALCHEMY_DATABASE_URI = _normalize_database_url(os.environ.get("DATABASE_URL"))
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}
    APP_NAME = "Fast Mail"
    COMPANY_NAME = "Fast Mail"
    ITEMS_PER_PAGE = 25
    PERMANENT_SESSION_LIFETIME = timedelta(minutes=30)
    SESSION_IDLE_TIMEOUT_SECONDS = 30 * 60
    SESSION_ABSOLUTE_TIMEOUT_SECONDS = 12 * 60 * 60
    RATELIMIT_STORAGE_URI = os.environ.get("RATELIMIT_STORAGE_URI", "memory://")
    RATELIMIT_HEADERS_ENABLED = True
    RATELIMIT_ENABLED = True
    LOGIN_RATE_LIMIT = "10 per 15 minutes"
    MFA_VERIFY_RATE_LIMIT = os.environ.get(
        "MFA_VERIFY_RATE_LIMIT", "5 per minute"
    )
    MFA_PREAUTH_TIMEOUT_SECONDS = 300
    SCAN_API_RATE_LIMIT = "120 per minute"
    MFA_ENCRYPTION_KEY = (
        os.environ.get("MFA_ENCRYPTION_KEY") or ""
    ).strip() or None
    SEED_DEMO_DATA = os.environ.get("SEED_DEMO_DATA", "0") == "1"
    DIGITALIZACAO_API_KEY = (
        os.environ.get("SCAN_API_KEY")
        or os.environ.get("DIGITALIZACAO_API_KEY")
        or ""
    ).strip() or None
    INITIAL_ADMIN_PASSWORD = os.environ.get("INITIAL_ADMIN_PASSWORD")
    DEMO_USER_PASSWORD = os.environ.get("DEMO_USER_PASSWORD")
    PRIVACY_CONTACT_EMAIL = (os.environ.get("PRIVACY_CONTACT_EMAIL") or "").strip()
    ALERT_WEBHOOK_URL = (os.environ.get("ALERT_WEBHOOK_URL") or "").strip() or None
    ALERT_THRESHOLD = _positive_int("ALERT_THRESHOLD", 5)
    ALERT_WINDOW_SECONDS = _positive_int("ALERT_WINDOW_SECONDS", 60)
    ALERT_COOLDOWN_SECONDS = _positive_int("ALERT_COOLDOWN_SECONDS", 300)
    WTF_CSRF_ENABLED = True


class TestConfig(Config):
    TESTING = True
    APP_ENV = "testing"
    DEBUG = False
    SECRET_KEY = os.environ.get("TEST_SECRET_KEY", "test-only-secret-key")
    DIGITALIZACAO_API_KEY = os.environ.get(
        "TEST_DIGITALIZACAO_API_KEY", "test-only-digitalizacao-key"
    )
    INITIAL_ADMIN_PASSWORD = "fastmail123"
    DEMO_USER_PASSWORD = "fastmail123"
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    WTF_CSRF_ENABLED = False
    SEED_DEMO_DATA = True
    RATELIMIT_ENABLED = False
    SESSION_COOKIE_SECURE = False
    TRUSTED_PROXY_COUNT = 0
    ENABLE_HSTS = False
