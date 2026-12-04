from __future__ import annotations

import json
import re
import time

import pytest

from config import TestConfig
from fastmail import create_app
from fastmail.extensions import db
from fastmail.models import AuditLog, Perfil, Usuario, now_local
from fastmail.services.mfa import (
    decrypt_totp_secret,
    encrypt_totp_secret,
    generate_totp_code,
    generate_totp_secret,
)


def _create_app(config_class=TestConfig):
    app = create_app(config_class)
    result = app.test_cli_runner().invoke(args=["init-db"])
    assert result.exit_code == 0, result.output
    return app


def _secret_from_setup(response) -> str:
    match = re.search(
        rb"Segredo Base32:</strong>\s*<code>([A-Z2-7]+)</code>",
        response.data,
    )
    assert match is not None
    return match.group(1).decode("ascii")


def _recovery_codes(response) -> list[str]:
    return [
        match.decode("ascii")
        for match in re.findall(rb"<li><code>([A-F0-9-]+)</code></li>", response.data)
    ]


def _enroll_admin(client) -> tuple[str, list[str]]:
    login_response = client.post(
        "/auth/login",
        data={"username": "ANA.SETUBAL", "password": "fastmail123"},
    )
    assert login_response.status_code == 302
    assert login_response.headers["Location"].endswith("/seguranca/mfa/ativar")

    setup_page = client.get("/seguranca/mfa/ativar")
    assert setup_page.status_code == 200
    secret = _secret_from_setup(setup_page)

    with client.application.app_context():
        admin = Usuario.query.filter_by(username="ANA.SETUBAL").one()
        assert secret not in admin.mfa_secret_encrypted
        assert decrypt_totp_secret(admin.mfa_secret_encrypted) == secret

    activation = client.post(
        "/seguranca/mfa/ativar",
        data={"code": generate_totp_code(secret)},
    )
    assert activation.status_code == 200
    codes = _recovery_codes(activation)
    assert len(codes) == 8
    return secret, codes


def _login_with_mfa(client, secret: str, code: str | None = None):
    login_response = client.post(
        "/auth/login",
        data={"username": "ANA.SETUBAL", "password": "fastmail123"},
    )
    assert login_response.status_code == 302
    assert login_response.headers["Location"].endswith("/auth/mfa/verificar")
    with client.session_transaction() as browser_session:
        assert "_user_id" not in browser_session
        assert "mfa_preauth_user_id" in browser_session
    return client.post(
        "/auth/mfa/verificar",
        data={"code": code or generate_totp_code(secret)},
    )


def test_admin_is_confined_to_enrollment_and_totp_secret_is_encrypted(caplog):
    app = _create_app()
    try:
        client = app.test_client()
        login_response = client.post(
            "/auth/login",
            data={"username": "ANA.SETUBAL", "password": "fastmail123"},
        )
        assert login_response.status_code == 302
        assert login_response.headers["Location"].endswith("/seguranca/mfa/ativar")

        blocked = client.get("/seguranca/usuarios")
        assert blocked.status_code == 302
        assert blocked.headers["Location"].endswith("/seguranca/mfa/ativar")

        setup_page = client.get("/seguranca/mfa/ativar")
        secret = _secret_from_setup(setup_page)
        assert b"otpauth://totp/" in setup_page.data
        assert b"data:image/svg+xml;base64," in setup_page.data
        assert b"https://api.qrserver.com" not in setup_page.data
        assert setup_page.headers["Cache-Control"] == "no-store"
        invalid = client.post("/seguranca/mfa/ativar", data={"code": "invalid"})
        assert invalid.status_code == 200
        with app.app_context():
            admin = Usuario.query.filter_by(username="ANA.SETUBAL").one()
            assert not admin.mfa_enabled
            assert secret not in admin.mfa_secret_encrypted

        activation = client.post(
            "/seguranca/mfa/ativar",
            data={"code": generate_totp_code(secret)},
        )
        recovery_codes = _recovery_codes(activation)
        assert activation.status_code == 200
        assert len(recovery_codes) == 8
        assert activation.headers["Cache-Control"] == "no-store"
        assert all(code.encode() in activation.data for code in recovery_codes)
        assert client.get("/seguranca/mfa/ativar").headers["Location"].endswith("/")

        with app.app_context():
            admin = Usuario.query.filter_by(username="ANA.SETUBAL").one()
            assert admin.mfa_enabled
            assert admin.mfa_enrolled_at is not None
            stored_codes = admin.mfa_recovery_codes_hash
            assert all(code not in stored_codes for code in recovery_codes)
            audit_text = " ".join(
                f"{entry.acao} {entry.resumo} {entry.detalhes_json}"
                for entry in AuditLog.query.all()
            )
        assert secret not in caplog.text
        assert not any(code in caplog.text or code in audit_text for code in recovery_codes)
        assert secret not in audit_text
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def test_mfa_second_factor_blocks_bypass_and_accepts_totp_or_one_time_recovery():
    app = _create_app()
    try:
        client = app.test_client()
        secret, recovery_codes = _enroll_admin(client)
        client.post("/auth/logout")

        challenge = client.post(
            "/auth/login",
            data={"username": "ANA.SETUBAL", "password": "fastmail123"},
        )
        assert challenge.headers["Location"].endswith("/auth/mfa/verificar")
        with client.session_transaction() as browser_session:
            assert "_user_id" not in browser_session
        bypass = client.get("/", follow_redirects=False)
        assert bypass.status_code == 302
        assert "/auth/login" in bypass.headers["Location"]

        preauth_cookie = client.get_cookie("session")
        assert preauth_cookie is not None
        accepted = client.post(
            "/auth/mfa/verificar",
            data={"code": generate_totp_code(secret, timestamp=time.time() + 30)},
        )
        assert accepted.status_code == 302
        authenticated_cookie = client.get_cookie("session")
        assert authenticated_cookie is not None
        assert authenticated_cookie.value != preauth_cookie.value
        assert accepted.headers["Location"].endswith("/")
        assert client.get("/").status_code == 200

        client.post("/auth/logout")
        recovery_login = client.post(
            "/auth/login",
            data={"username": "ANA.SETUBAL", "password": "fastmail123"},
        )
        assert recovery_login.headers["Location"].endswith("/auth/mfa/verificar")
        used_code = recovery_codes[0]
        accepted_recovery = client.post(
            "/auth/mfa/verificar",
            data={"code": used_code},
        )
        assert accepted_recovery.status_code == 302
        with app.app_context():
            stored = json.loads(
                Usuario.query.filter_by(username="ANA.SETUBAL").one()
                .mfa_recovery_codes_hash
            )
            assert len(stored) == 7

        client.post("/auth/logout")
        reused_login = client.post(
            "/auth/login",
            data={"username": "ANA.SETUBAL", "password": "fastmail123"},
        )
        assert reused_login.headers["Location"].endswith("/auth/mfa/verificar")
        rejected_reuse = client.post(
            "/auth/mfa/verificar",
            data={"code": used_code},
        )
        assert rejected_reuse.status_code == 200
        with client.session_transaction() as browser_session:
            assert "_user_id" not in browser_session
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def test_mfa_verify_rate_limit_applies_per_ip():
    class RateLimitedMfaConfig(TestConfig):
        RATELIMIT_ENABLED = True
        RATELIMIT_STORAGE_URI = "memory://"
        MFA_VERIFY_RATE_LIMIT = "2 per minute"

    app = _create_app(RateLimitedMfaConfig)
    try:
        client, other_ip = app.test_client(), app.test_client()
        _, _ = _enroll_admin(client)
        with app.app_context():
            admin = Usuario.query.filter_by(username="ANA.SETUBAL").one()
            admin.mfa_last_counter = None
            db.session.commit()
        client.post("/auth/logout")

        for _ in range(2):
            _login_response = client.post(
                "/auth/login",
                data={"username": "ANA.SETUBAL", "password": "fastmail123"},
            )
            response = client.post("/auth/mfa/verificar", data={"code": "invalid"})
            assert response.status_code == 200
        limited = client.post("/auth/mfa/verificar", data={"code": "invalid"})
        assert limited.status_code == 429
        assert "Retry-After" in limited.headers

        other_ip.environ_base["REMOTE_ADDR"] = "203.0.113.21"
        other_ip.post(
            "/auth/login",
            data={"username": "ANA.SETUBAL", "password": "fastmail123"},
        )
        allowed = other_ip.post("/auth/mfa/verificar", data={"code": "invalid"})
        assert allowed.status_code == 200
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def test_admin_reset_invalidates_target_sessions_and_audits_without_secrets():
    app = _create_app()
    try:
        admin_client = app.test_client()
        admin_secret, _ = _enroll_admin(admin_client)
        with app.app_context():
            operator_profile = Perfil.query.filter_by(
                nome="Operador Logístico"
            ).one()
            target_secret = generate_totp_secret()
            target = Usuario(
                codigo="MFA-TARGET",
                username="MFA.TARGET",
                nome_completo="MFA Test Target",
                perfil_id=operator_profile.id,
                ativo=True,
                mfa_enabled=True,
                mfa_secret_encrypted=encrypt_totp_secret(target_secret),
                mfa_enrolled_at=now_local(),
            )
            target.set_password("target-password-for-mfa")
            db.session.add(target)
            db.session.commit()
            target_id = target.id

        target_client = app.test_client()
        target_login = target_client.post(
            "/auth/login",
            data={
                "username": "MFA.TARGET",
                "password": "target-password-for-mfa",
            },
        )
        assert target_login.headers["Location"].endswith("/auth/mfa/verificar")
        target_factor = target_client.post(
            "/auth/mfa/verificar",
            data={"code": generate_totp_code(target_secret)},
        )
        assert target_factor.status_code == 302
        assert target_client.get("/auth/alterar-senha").status_code == 200

        reset = admin_client.post(f"/seguranca/usuarios/{target_id}/mfa/reset")
        assert reset.status_code == 302
        after_reset = target_client.get("/auth/alterar-senha", follow_redirects=False)
        assert after_reset.status_code == 302
        assert "/auth/login" in after_reset.headers["Location"]

        with app.app_context():
            target = db.session.get(Usuario, target_id)
            assert not target.mfa_enabled
            assert target.mfa_secret_encrypted is None
            assert target.mfa_recovery_codes_hash is None
            audit = AuditLog.query.filter_by(acao="MFA_RESET").one()
            audit_text = f"{audit.resumo} {audit.detalhes_json}"
        assert target_secret not in audit_text
        assert target_secret not in admin_secret
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()


def test_mfa_enrollment_confirmation_requires_csrf():
    class CsrfMfaConfig(TestConfig):
        WTF_CSRF_ENABLED = True

    app = _create_app(CsrfMfaConfig)
    try:
        client = app.test_client()
        login_page = client.get("/auth/login")
        login_token = re.search(
            rb'name="csrf_token" value="([^"]+)"', login_page.data
        ).group(1).decode()
        login_response = client.post(
            "/auth/login",
            data={
                "username": "ANA.SETUBAL",
                "password": "fastmail123",
                "csrf_token": login_token,
            },
        )
        assert login_response.headers["Location"].endswith("/seguranca/mfa/ativar")
        setup_page = client.get("/seguranca/mfa/ativar")
        secret = _secret_from_setup(setup_page)
        activation_token = re.search(
            rb'name="csrf_token" value="([^"]+)"', setup_page.data
        ).group(1).decode()

        without_csrf = client.post(
            "/seguranca/mfa/ativar",
            data={"code": generate_totp_code(secret)},
        )
        assert without_csrf.status_code == 400
        with app.app_context():
            assert not Usuario.query.filter_by(username="ANA.SETUBAL").one().mfa_enabled

        accepted = client.post(
            "/seguranca/mfa/ativar",
            data={
                "code": generate_totp_code(secret),
                "csrf_token": activation_token,
            },
        )
        assert accepted.status_code == 200
        assert len(_recovery_codes(accepted)) == 8
    finally:
        with app.app_context():
            db.session.remove()
            db.drop_all()
