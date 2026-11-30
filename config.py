import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _normalize_database_url(url: str | None) -> str:
    if not url:
        db_path = BASE_DIR / "instance" / "fastmail.db"
        return f"sqlite:///{db_path.as_posix()}"
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+psycopg://", 1)
    if url.startswith("postgresql://") and "+psycopg" not in url:
        return url.replace("postgresql://", "postgresql+psycopg://", 1)
    return url


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "fastmail-erp-dev-secret-key-change-in-prod")
    SQLALCHEMY_DATABASE_URI = _normalize_database_url(os.environ.get("DATABASE_URL"))
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}
    APP_NAME = "Fast Mail"
    COMPANY_NAME = "Fast Mail"
    ITEMS_PER_PAGE = 25
    SEED_DEMO_DATA = os.environ.get("SEED_DEMO_DATA", "0") == "1"
    DIGITALIZACAO_API_KEY = os.environ.get("DIGITALIZACAO_API_KEY", "fastmail-scan-key")


class TestConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    WTF_CSRF_ENABLED = False
    SEED_DEMO_DATA = True
