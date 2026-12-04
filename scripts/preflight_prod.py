from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable, Mapping
from urllib.parse import unquote, urlsplit

from cryptography.fernet import Fernet
from sqlalchemy.exc import ArgumentError
from sqlalchemy.engine import make_url


ROOT = Path(__file__).resolve().parents[1]
_SECRET_NAMES = (
    "SECRET_KEY",
    "SCAN_API_KEY",
    "BACKUP_ENCRYPTION_KEY",
    "MFA_ENCRYPTION_KEY",
)
_PLACEHOLDER_PREFIXES = ("replace_", "change_", "your_", "<")
_PROXY_REQUIREMENTS = {
    "redirecionamento HTTP para HTTPS": "return 301 https://",
    "listener TLS": "listen 443 ssl;",
    "TLS 1.2 e 1.3": "ssl_protocols TLSv1.2 TLSv1.3;",
    "limite de upload de 15 MB": "client_max_body_size 15M;",
    "header X-Forwarded-Proto": "proxy_set_header X-Forwarded-Proto $scheme;",
    "header X-Forwarded-For": "proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;",
    "header X-Real-IP": "proxy_set_header X-Real-IP $remote_addr;",
    "upstream WSGI local": "server 127.0.0.1:8000;",
}


def _secret_is_strong(value: str) -> bool:
    normalized = value.strip()
    return (
        len(normalized) >= 32
        and len(set(normalized)) >= 8
        and not normalized.lower().startswith(_PLACEHOLDER_PREFIXES)
    )


def validate_environment(environment: Mapping[str, str]) -> list[str]:
    errors = []

    if environment.get("FLASK_ENV", "").strip().lower() != "production":
        errors.append("FLASK_ENV deve ser production.")
    if environment.get("APP_ENV", "production").strip().lower() != "production":
        errors.append("APP_ENV deve ser production.")
    if environment.get("DEBUG", "").strip().lower() not in {"false", "0", "no", "off"}:
        errors.append("DEBUG deve estar desligado.")

    try:
        proxy_count = int(environment.get("TRUSTED_PROXY_COUNT", ""))
    except ValueError:
        proxy_count = 0
    if proxy_count < 1:
        errors.append("TRUSTED_PROXY_COUNT deve ser pelo menos 1 atrás do proxy HTTPS.")
    if environment.get("ENABLE_HSTS", "").strip().lower() not in {
        "true",
        "1",
        "yes",
        "on",
    }:
        errors.append("ENABLE_HSTS deve estar habilitado para produção HTTPS.")
    if environment.get("SESSION_COOKIE_SECURE", "").strip().lower() not in {
        "true",
        "1",
        "yes",
        "on",
    }:
        errors.append("SESSION_COOKIE_SECURE deve estar habilitado.")

    secret_values = []
    database_value = environment.get("DATABASE_URL", "")
    try:
        database_url = make_url(database_value)
    except (ArgumentError, TypeError, ValueError):
        database_url = None
    if (
        database_url is None
        or database_url.drivername
        not in {"postgres", "postgresql", "postgresql+psycopg"}
        or not database_url.host
        or not database_url.database
        or not database_url.username
        or not database_url.password
    ):
        errors.append("DATABASE_URL deve apontar para um PostgreSQL remoto válido.")
    elif str(database_url.query.get("sslmode", "")).lower() not in {
        "require",
        "verify-ca",
        "verify-full",
    }:
        errors.append("DATABASE_URL deve exigir TLS (sslmode=require ou validação superior).")
    if database_url is not None and database_url.password:
        database_password = database_url.password
        if not _secret_is_strong(database_password):
            errors.append("A senha de DATABASE_URL deve ser forte.")
        secret_values.append(database_password)
        if (
            environment.get("POSTGRES_PASSWORD")
            and environment["POSTGRES_PASSWORD"] != database_password
        ):
            errors.append("POSTGRES_PASSWORD deve corresponder à senha de DATABASE_URL.")

    for name in _SECRET_NAMES:
        value = environment.get(name, "")
        if not _secret_is_strong(value):
            errors.append(f"{name} deve ser um segredo forte de pelo menos 32 caracteres.")
        secret_values.append(value)

    backup_key = environment.get("BACKUP_ENCRYPTION_KEY", "")
    try:
        Fernet(backup_key.encode("ascii"))
    except (UnicodeEncodeError, ValueError):
        errors.append("BACKUP_ENCRYPTION_KEY deve ser uma chave Fernet válida.")

    storage_uri = environment.get("RATELIMIT_STORAGE_URI", "")
    try:
        parsed_storage = urlsplit(storage_uri)
        storage_port = parsed_storage.port
    except ValueError:
        parsed_storage = urlsplit("")
        storage_port = None
    if (
        parsed_storage.scheme not in {"redis", "rediss"}
        or not parsed_storage.hostname
        or not storage_port
        or not parsed_storage.password
    ):
        errors.append("RATELIMIT_STORAGE_URI deve apontar para Redis com host e porta.")
    if parsed_storage.password:
        redis_password = unquote(parsed_storage.password)
        if not _secret_is_strong(redis_password):
            errors.append("A senha de RATELIMIT_STORAGE_URI deve ser forte.")
        secret_values.append(redis_password)
        if (
            environment.get("REDIS_PASSWORD")
            and environment["REDIS_PASSWORD"] != redis_password
        ):
            errors.append("REDIS_PASSWORD deve corresponder à senha de RATELIMIT_STORAGE_URI.")
    present_secrets = [value for value in secret_values if value]
    if len(set(present_secrets)) != len(present_secrets):
        errors.append("As chaves de aplicação, banco, Redis e backup devem ser distintas.")

    privacy_email = environment.get("PRIVACY_CONTACT_EMAIL", "").strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", privacy_email):
        errors.append("PRIVACY_CONTACT_EMAIL deve conter um endereço válido.")

    try:
        alert_url = urlsplit(environment.get("ALERT_WEBHOOK_URL", ""))
        alert_is_https = alert_url.scheme == "https" and bool(alert_url.hostname)
    except ValueError:
        alert_is_https = False
    if not alert_is_https:
        errors.append("ALERT_WEBHOOK_URL deve usar HTTPS.")

    return errors


def validate_proxy_configuration(configuration: str) -> list[str]:
    return [
        f"Configuração Nginx sem {requirement}."
        for requirement, directive in _PROXY_REQUIREMENTS.items()
        if directive not in configuration
    ]


def run_preflight(
    environment: Mapping[str, str] | None = None,
    command_runner: Callable = subprocess.run,
) -> list[str]:
    env = dict(os.environ if environment is None else environment)
    errors = validate_environment(env)
    if errors:
        return errors

    try:
        proxy_configuration = (
            ROOT / "deploy" / "nginx-fastmail.conf"
        ).read_text(encoding="utf-8")
    except OSError:
        return ["Não foi possível ler deploy/nginx-fastmail.conf."]
    proxy_errors = validate_proxy_configuration(proxy_configuration)
    if proxy_errors:
        return proxy_errors

    try:
        result = command_runner(
            [sys.executable, "-m", "alembic", "current"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ["Não foi possível executar alembic current."]

    output = f"{result.stdout}\n{result.stderr}".strip()
    if result.returncode != 0:
        return ["alembic current falhou; verifique conectividade e credenciais do PostgreSQL."]
    if not re.search(r"\b[0-9a-f]{8,}\b", output, re.IGNORECASE):
        return ["alembic current não informou uma revisão aplicada."]
    return []


def main() -> int:
    errors = run_preflight()
    if errors:
        for error in errors:
            print(f"ERRO: {error}", file=sys.stderr)
        return 1
    print("Preflight de produção aprovado; PostgreSQL conectado e revisão Alembic identificada.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
