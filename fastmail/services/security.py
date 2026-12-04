from __future__ import annotations

import hashlib
import hmac
import json
import unicodedata
from typing import TYPE_CHECKING

from flask import current_app

if TYPE_CHECKING:
    from fastmail.models import Usuario


MIN_PASSWORD_LENGTH = 14
MAX_PASSWORD_LENGTH = 128
COMMON_PASSWORDS = frozenset(
    {
        "12345678901234",
        "admin12345678",
        "changeme12345",
        "correcthorsebatterystaple",
        "fastmail123",
        "iloveyou123456",
        "letmein123456",
        "password123456",
        "password12345678",
        "passwordpassword",
        "qwerty123456789",
        "welcome1234567",
    }
)


def password_policy_error(password: str) -> str | None:
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"A senha deve ter pelo menos {MIN_PASSWORD_LENGTH} caracteres."
    if len(password) > MAX_PASSWORD_LENGTH:
        return f"A senha deve ter no máximo {MAX_PASSWORD_LENGTH} caracteres."
    if password != password.strip():
        return "A senha não pode começar ou terminar com espaços."
    if len(set(password)) < 8:
        return "Use uma senha com pelo menos 8 caracteres diferentes."
    normalized = unicodedata.normalize("NFKC", password).casefold()
    if normalized in COMMON_PASSWORDS:
        return "Escolha uma senha que não seja comum ou conhecida."
    return None


def session_auth_fingerprint(user: Usuario) -> str:
    profile = user.perfil
    identity = json.dumps(
        [
            user.id,
            user.username,
            user.password_hash,
            user.ativo,
            user.perfil_id,
            user.distribuidor_id,
            user.cliente_id,
            profile.nome if profile else None,
            profile.permissoes if profile else None,
            user.mfa_enabled,
            user.auth_version,
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    secret_key = current_app.config.get("SECRET_KEY")
    if not isinstance(secret_key, str) or not secret_key:
        raise RuntimeError("SECRET_KEY é obrigatório para validar sessões.")
    return hmac.new(
        secret_key.encode("utf-8"),
        identity.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
