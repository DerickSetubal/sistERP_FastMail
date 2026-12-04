from __future__ import annotations

import runpy
from types import SimpleNamespace
from pathlib import Path

from cryptography.fernet import Fernet

from scripts.preflight_prod import (
    run_preflight,
    validate_environment,
    validate_proxy_configuration,
)


def test_config_accepts_requested_environment_aliases(monkeypatch):
    monkeypatch.setenv("FLASK_ENV", "production")
    monkeypatch.setenv("SCAN_API_KEY", "scan-" + "A1b2C3d4E5f6G7h8" * 3)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("DIGITALIZACAO_API_KEY", raising=False)

    module = runpy.run_path(str(Path(__file__).resolve().parents[1] / "config.py"))

    assert module["Config"].APP_ENV == "production"
    assert module["Config"].DIGITALIZACAO_API_KEY == (
        "scan-" + "A1b2C3d4E5f6G7h8" * 3
    )


def _production_environment() -> dict[str, str]:
    database_password = "db-" + "A1b2C3d4E5f6G7h8" * 3
    redis_password = "redis-" + "Z9y8X7w6V5u4T3s2" * 3
    return {
        "FLASK_ENV": "production",
        "APP_ENV": "production",
        "DEBUG": "false",
        "SECRET_KEY": "secret-" + "a8B3cD5eF7gH9jK2" * 3,
        "DATABASE_URL": (
            f"postgresql+psycopg://fastmail:{database_password}@postgres:5432/fastmail"
            "?sslmode=require"
        ),
        "POSTGRES_PASSWORD": database_password,
        "SCAN_API_KEY": "scan-" + "A1b2C3d4E5f6G7h8" * 3,
        "BACKUP_ENCRYPTION_KEY": Fernet.generate_key().decode("ascii"),
        "MFA_ENCRYPTION_KEY": "mfa-" + "Z9y8X7w6V5u4T3s2" * 3,
        "TRUSTED_PROXY_COUNT": "1",
        "ENABLE_HSTS": "true",
        "SESSION_COOKIE_SECURE": "true",
        "REDIS_PASSWORD": redis_password,
        "RATELIMIT_STORAGE_URI": f"redis://:{redis_password}@redis:6379/0",
        "PRIVACY_CONTACT_EMAIL": "privacy@example.test",
        "ALERT_WEBHOOK_URL": "https://alerts.example.test/hook",
    }


def test_preflight_validates_environment_and_applied_alembic_revision():
    invoked = []

    def command_runner(command, **kwargs):
        invoked.append((command, kwargs))
        return SimpleNamespace(
            returncode=0,
            stdout="Current revision(s) for postgresql: 2a9d6c1f4b87",
            stderr="",
        )

    assert run_preflight(_production_environment(), command_runner) == []
    assert invoked[0][0][-2:] == ["alembic", "current"]
    assert invoked[0][1]["env"]["DATABASE_URL"].endswith("sslmode=require")


def test_preflight_requires_https_proxy_directives():
    configuration = (
        Path(__file__).resolve().parents[1]
        .joinpath("deploy", "nginx-fastmail.conf")
        .read_text(encoding="utf-8")
    )

    assert validate_proxy_configuration(configuration) == []
    assert any(
        "redirecionamento HTTP para HTTPS" in error
        for error in validate_proxy_configuration("listen 443 ssl;")
    )


def test_preflight_rejects_sqlite_debug_and_reused_or_weak_secrets():
    environment = _production_environment()
    environment["DATABASE_URL"] = "sqlite:///instance/fastmail.db"
    environment["DEBUG"] = "true"
    environment["MFA_ENCRYPTION_KEY"] = environment["SECRET_KEY"]
    environment["SCAN_API_KEY"] = "short"

    errors = validate_environment(environment)

    assert any("DEBUG" in error for error in errors)
    assert any("DATABASE_URL" in error for error in errors)
    assert any("forte" in error for error in errors)
    assert any("distint" in error for error in errors)


def test_preflight_rejects_missing_alembic_revision():
    def command_runner(command, **kwargs):
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    errors = run_preflight(_production_environment(), command_runner)

    assert errors == ["alembic current não informou uma revisão aplicada."]


def test_preflight_rejects_non_tls_database_and_unauthenticated_redis():
    environment = _production_environment()
    environment["DATABASE_URL"] = (
        "postgresql+psycopg://fastmail:password@postgres:5432/fastmail"
    )
    environment["RATELIMIT_STORAGE_URI"] = "redis://redis:6379/0"

    errors = validate_environment(environment)

    assert any("sslmode" in error for error in errors)
    assert any("RATELIMIT_STORAGE_URI" in error for error in errors)
    assert any("DATABASE_URL" in error and "forte" in error for error in errors)
