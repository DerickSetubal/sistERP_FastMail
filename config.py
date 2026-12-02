import os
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
        if config.get("DEBUG"):
            raise RuntimeError("DEBUG não pode estar ativo fora do desenvolvimento.")


class Config:
    APP_ENV = os.environ.get("APP_ENV", "development").strip().lower()
    DEBUG = _environment_bool("DEBUG", False)
    SECRET_KEY = (os.environ.get("SECRET_KEY") or "").strip() or None
    SQLALCHEMY_DATABASE_URI = _normalize_database_url(os.environ.get("DATABASE_URL"))
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}
    APP_NAME = "Fast Mail"
    COMPANY_NAME = "Fast Mail"
    ITEMS_PER_PAGE = 25
    SEED_DEMO_DATA = os.environ.get("SEED_DEMO_DATA", "0") == "1"
    DIGITALIZACAO_API_KEY = (os.environ.get("DIGITALIZACAO_API_KEY") or "").strip() or None
    INITIAL_ADMIN_PASSWORD = os.environ.get("INITIAL_ADMIN_PASSWORD")
    DEMO_USER_PASSWORD = os.environ.get("DEMO_USER_PASSWORD")
    WTF_CSRF_ENABLED = True


class TestConfig(Config):
    TESTING = True
    APP_ENV = "testing"
    DEBUG = False
    SECRET_KEY = "test-only-secret-key"
    DIGITALIZACAO_API_KEY = "test-only-digitalizacao-key"
    INITIAL_ADMIN_PASSWORD = "fastmail123"
    DEMO_USER_PASSWORD = "fastmail123"
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    WTF_CSRF_ENABLED = False
    SEED_DEMO_DATA = True
