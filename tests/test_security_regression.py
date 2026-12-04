from __future__ import annotations

import base64
import logging
import re
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO

from sqlalchemy import func, select
from flask_login import login_required
from werkzeug.routing import IntegerConverter
from werkzeug.debug import DebuggedApplication

from config import TestConfig
from fastmail import create_app
from fastmail.extensions import db
from fastmail.models import (
    AuditLog,
    Distribuidor,
    Entrega,
    EntregaDigitalizacao,
    EntregaEvento,
    Lista,
    Perfil,
    Usuario,
    now_local,
)
from fastmail.services.mfa import (
    encrypt_totp_secret,
    generate_totp_code,
    generate_totp_secret,
)


ROLE_USERS = {
    "admin": ("ANA.SETUBAL", "Administrador"),
    "operador": ("OPERADOR.FSA", "Operador Logístico"),
    "consulta": ("SAC.FASTMAIL", "Atendimento SAC"),
    "conferente": ("REGRESSION.CONFERENTE", "Conferente / Baixa"),
}
AUTHENTICATED_ROLES = frozenset(ROLE_USERS)


def _create_initialized_app(instance_path=None, config_class=TestConfig):
    app = create_app(config_class)
    if instance_path is not None:
        app.instance_path = str(instance_path)
    result = app.test_cli_runner().invoke(args=["init-db"])
    assert result.exit_code == 0, result.output
    with app.app_context():
        admin = Usuario.query.filter_by(username="ANA.SETUBAL").one()
        app.test_admin_mfa_secret = generate_totp_secret()
        admin.mfa_secret_encrypted = encrypt_totp_secret(
            app.test_admin_mfa_secret
        )
        admin.mfa_enabled = True
        admin.mfa_enrolled_at = now_local()
        db.session.commit()
    return app


def _dispose_app(app):
    with app.app_context():
        db.session.remove()
        db.drop_all()


def _login(client, username, password="fastmail123"):
    response = client.post(
        "/auth/login",
        data={"username": username, "password": password},
    )
    if "/auth/mfa/verificar" in response.headers.get("Location", ""):
        with client.application.app_context():
            admin = Usuario.query.filter_by(username=username).one()
            admin.mfa_last_counter = None
            db.session.commit()
        response = client.post(
            "/auth/mfa/verificar",
            data={
                "code": generate_totp_code(
                    client.application.test_admin_mfa_secret
                )
            },
        )
    assert response.status_code == 302


def _expected_roles(endpoint, method):
    if endpoint.startswith("cadastro."):
        return {"admin", "operador"}
    if endpoint.startswith("operacao."):
        return {"admin", "operador", "conferente"}
    if endpoint.startswith("consulta."):
        if endpoint == "consulta.api_digitalizacao_upload":
            return None
        if method in {"GET", "HEAD", "OPTIONS"} or endpoint == "consulta.entregas":
            return {"admin", "operador", "consulta", "conferente"}
        return {"admin", "operador"}
    if endpoint.startswith("relatorios."):
        if endpoint == "relatorios.relatorio_sac":
            return {"admin", "operador", "consulta"}
        return {"admin", "operador"}
    if endpoint.startswith("seguranca."):
        return {"admin"}
    if endpoint == "main.dashboard":
        return {"admin", "operador"}
    if endpoint == "main.sac_index":
        return {"admin", "operador", "consulta"}
    if endpoint == "main.backup_export":
        return {"admin"}
    if endpoint == "auth.switch_scope":
        return {"admin", "operador", "conferente"}
    if endpoint in {"auth.logout", "auth.change_password"}:
        return AUTHENTICATED_ROLES
    return None


def _url_for_rule(app, rule, method):
    values = {
        name: 999999 if isinstance(converter, IntegerConverter) else "REGRESSION"
        for name, converter in rule._converters.items()
    }
    return app.url_map.bind("localhost").build(
        rule.endpoint, values, method=method
    )


def test_rbac_matrix_covers_every_protected_route_and_method_without_side_effects():
    app = _create_initialized_app()
    try:
        with app.app_context():
            profile = Perfil.query.filter_by(nome="Conferente / Baixa").one()
            distributor = Distribuidor.query.filter_by(codigo="1").one()
            user = Usuario(
                codigo="RBAC-CONFERENTE",
                username="REGRESSION.CONFERENTE",
                nome_completo="Regression Conferente",
                perfil_id=profile.id,
                distribuidor_id=distributor.id,
            )
            user.set_password("regression-conferente-password")
            db.session.add(user)
            db.session.commit()

        clients = {role: app.test_client() for role in ROLE_USERS}
        for role, (username, _profile) in ROLE_USERS.items():
            password = (
                "regression-conferente-password"
                if role == "conferente"
                else "fastmail123"
            )
            _login(clients[role], username, password)
        anonymous = app.test_client()

        with app.app_context():
            state_counts_before = {
                table.name: db.session.scalar(select(func.count()).select_from(table))
                for table in db.metadata.sorted_tables
                if table.name != AuditLog.__tablename__
            }

        calls = {}
        protected_prefixes = (
            "cadastro.",
            "operacao.",
            "consulta.",
            "relatorios.",
            "seguranca.",
        )
        additional_endpoints = {
            "main.dashboard",
            "main.sac_index",
            "main.backup_export",
            "auth.logout",
            "auth.change_password",
            "auth.switch_scope",
        }
        for endpoint in app.view_functions:
            if (
                endpoint.startswith(protected_prefixes)
                or endpoint in additional_endpoints
            ) and endpoint != "consulta.api_digitalizacao_upload":
                def probe(*args, _endpoint=endpoint, **kwargs):
                    calls[_endpoint] = calls.get(_endpoint, 0) + 1
                    return "", 204

                app.view_functions[endpoint] = login_required(probe)

        tested = set()
        tested_endpoints = set()
        expected_probe_calls = 0
        methods = {"GET", "POST", "PUT", "PATCH", "DELETE"}
        for rule in app.url_map.iter_rules():
            endpoint = rule.endpoint
            expected_prefix = endpoint.startswith(protected_prefixes)
            if endpoint.startswith(("main.", "auth.")) and endpoint in {
                "main.dashboard",
                "main.sac_index",
                "main.backup_export",
                "auth.logout",
                "auth.change_password",
                "auth.switch_scope",
            }:
                expected_prefix = True
            if not expected_prefix or endpoint == "consulta.api_digitalizacao_upload":
                continue

            for method in sorted(methods.intersection(rule.methods or set())):
                allowed_roles = _expected_roles(endpoint, method)
                assert allowed_roles is not None, (
                    f"Route missing an explicit RBAC expectation: "
                    f"{endpoint} {method} {rule.rule}"
                )
                tested.add((endpoint, rule.rule, method))
                tested_endpoints.add(endpoint)
                path = _url_for_rule(app, rule, method)
                for role, client in clients.items():
                    response = client.open(path, method=method)
                    expected_status = 204 if role in allowed_roles else 403
                    if role in allowed_roles:
                        expected_probe_calls += 1
                    assert response.status_code == expected_status, (
                        f"{role} on {method} {rule.rule}: "
                        f"expected {expected_status}, got {response.status_code}"
                    )

                response = anonymous.open(path, method=method)
                assert response.status_code == 302, (
                    f"Anonymous access to {method} {rule.rule} must require login."
                )

        assert tested, "No protected routes were included in the RBAC matrix."
        expected_endpoints = {
            endpoint
            for endpoint in app.view_functions
            if endpoint.startswith(protected_prefixes)
            and endpoint != "consulta.api_digitalizacao_upload"
        } | additional_endpoints
        assert expected_endpoints <= tested_endpoints
        assert sum(calls.values()) == expected_probe_calls
        with app.app_context():
            state_counts_after = {
                table.name: db.session.scalar(select(func.count()).select_from(table))
                for table in db.metadata.sorted_tables
                if table.name != AuditLog.__tablename__
            }
        assert state_counts_after == state_counts_before
    finally:
        _dispose_app(app)


def test_foreign_scope_denies_delivery_list_and_scan_actions_without_mutation(tmp_path):
    app = _create_initialized_app(tmp_path / "instance")
    try:
        upload_root = tmp_path / "instance" / "uploads" / "digitalizacoes"
        upload_root.mkdir(parents=True)
        scan_file = upload_root / "foreign.pdf"
        scan_file.write_bytes(b"%PDF-1.7\n")

        with app.app_context():
            own_distributor = Distribuidor.query.filter_by(codigo="1").one()
            foreign_distributor = Distribuidor.query.filter_by(codigo="2").one()
            own_delivery = Entrega(
                codigo_entrega="RBAC-OWN",
                codigo_barras="RBAC-OWN-BARCODE",
                distribuidor_id=own_distributor.id,
                status_codigo="CADASTRADA",
                status_label="Cadastrada",
            )
            foreign_delivery = Entrega(
                codigo_entrega="RBAC-FOREIGN",
                codigo_barras="RBAC-FOREIGN-BARCODE",
                distribuidor_id=foreign_distributor.id,
                status_codigo="CADASTRADA",
                status_label="Cadastrada",
            )
            foreign_list = Lista(
                codigo="RBAC-FOREIGN-LIST",
                tipo="ENTREGA",
                distribuidor_id=foreign_distributor.id,
                situacao="ABERTA",
            )
            db.session.add_all([own_delivery, foreign_delivery, foreign_list])
            db.session.flush()
            foreign_scan = EntregaDigitalizacao(
                entrega_id=foreign_delivery.id,
                nome_arquivo="foreign.pdf",
                caminho_relativo="uploads/digitalizacoes/foreign.pdf",
                mime_type="application/pdf",
                origem="TEST",
            )
            db.session.add(foreign_scan)
            db.session.commit()
            own_id = own_delivery.id
            foreign_id = foreign_delivery.id
            foreign_list_id = foreign_list.id
            foreign_scan_id = foreign_scan.id

        client = app.test_client()
        _login(client, "OPERADOR.FSA")
        assert client.get(f"/consulta/entregas/{own_id}").status_code == 200
        assert client.get(f"/consulta/entregas/{foreign_id}").status_code == 403
        assert client.post(f"/consulta/entregas/{foreign_id}/arquivar").status_code == 403
        assert client.get(f"/operacao/listas/{foreign_list_id}").status_code == 403
        assert client.get(
            f"/consulta/digitalizacoes/{foreign_scan_id}/arquivo"
        ).status_code == 403
        assert client.post(
            f"/consulta/digitalizacoes/{foreign_scan_id}/excluir"
        ).status_code == 403
        assert b"RBAC-FOREIGN-BARCODE" not in client.get(
            "/relatorios/entregadores/pendencias?export=csv"
        ).data

        with app.app_context():
            delivery = db.session.get(Entrega, foreign_id)
            assert delivery.arquivada_historico is False
            assert delivery.status_codigo == "CADASTRADA"
            assert db.session.get(EntregaDigitalizacao, foreign_scan_id) is not None
            assert db.session.scalar(
                db.select(EntregaEvento).where(
                    EntregaEvento.entrega_id == foreign_id
                )
            ) is None
            assert scan_file.exists()
    finally:
        _dispose_app(app)


def test_scan_api_requires_auth_before_payload_validation_and_accepts_only_valid_key(
    tmp_path,
):
    app = _create_initialized_app(tmp_path / "instance")
    try:
        client = app.test_client()
        with app.app_context():
            delivery = Entrega.query.first()
            barcode = delivery.codigo_barras
            original_count = EntregaDigitalizacao.query.count()

        valid_payload = {
            "codigo_barras": barcode,
            "nome_arquivo": "regression.jpg",
            "imagem_base64": base64.b64encode(b"\xff\xd8\xfftest").decode("ascii"),
        }
        for payload in ({}, valid_payload):
            response = client.post("/consulta/api/digitalizacao", json=payload)
            assert response.status_code == 401
            assert response.status_code != 400

        for key in ("incorrect-regression-key", "fastmail-scan-key"):
            response = client.post(
                "/consulta/api/digitalizacao",
                headers={"X-API-Key": key},
                json=valid_payload,
            )
            assert response.status_code == 401

        secret = app.config["DIGITALIZACAO_API_KEY"]
        response = client.post(
            "/consulta/api/digitalizacao",
            headers={"X-API-Key": secret},
            json=valid_payload,
        )
        assert response.status_code == 201
        assert secret.encode() not in response.data
        with app.app_context():
            assert EntregaDigitalizacao.query.count() == original_count + 1
            assert EntregaDigitalizacao.query.filter_by(
                nome_arquivo="regression.jpg"
            ).count() == 1
    finally:
        _dispose_app(app)


def test_production_app_has_no_debugger_console_or_sensitive_boot_logs(caplog):
    secret_key = "prod-regression-secret-key-0123456789-ABC"
    api_key = "prod-regression-api-key-0123456789-XYZ"

    class ProductionConfig(TestConfig):
        TESTING = False
        APP_ENV = "production"
        DEBUG = False
        SECRET_KEY = secret_key
        DIGITALIZACAO_API_KEY = api_key

    stdout = StringIO()
    stderr = StringIO()
    with caplog.at_level(logging.DEBUG):
        with redirect_stdout(stdout), redirect_stderr(stderr):
            app = create_app(ProductionConfig)
            response = app.test_client().get("/console")

    assert app.debug is False
    assert app.config["DEBUG"] is False
    assert not isinstance(app.wsgi_app, DebuggedApplication)
    assert response.status_code == 404
    output = "\n".join((stdout.getvalue(), stderr.getvalue(), caplog.text))
    for sensitive_value in (secret_key, api_key, "Debugger PIN", "PIN:"):
        assert sensitive_value not in output


def test_csrf_tokens_cookie_flags_and_security_headers(tmp_path):
    class CsrfSecurityConfig(TestConfig):
        WTF_CSRF_ENABLED = True
        SESSION_COOKIE_SECURE = True
        TRUSTED_PROXY_COUNT = 1
        ENABLE_HSTS = True

    app = _create_initialized_app(
        tmp_path / "instance",
        config_class=CsrfSecurityConfig,
    )
    try:
        client = app.test_client()
        login_page = client.get(
            "/auth/login",
            base_url="https://localhost",
            headers={
                "X-Forwarded-Proto": "https",
                "Referer": "https://localhost/auth/login",
            },
        )
        match = re.search(rb'name="csrf_token" value="([^"]+)"', login_page.data)
        assert match is not None
        token = match.group(1).decode()

        cookie = next(
            value
            for value in login_page.headers.getlist("Set-Cookie")
            if value.startswith("session=")
        )
        assert "Secure" in cookie
        assert "HttpOnly" in cookie
        assert "SameSite=Lax" in cookie
        assert "max-age=31536000" in login_page.headers[
            "Strict-Transport-Security"
        ]
        assert "nosniff" in login_page.headers["X-Content-Type-Options"]
        assert login_page.headers["Referrer-Policy"] == (
            "strict-origin-when-cross-origin"
        )
        assert "frame-ancestors 'none'" in login_page.headers[
            "Content-Security-Policy"
        ]

        login_response = client.post(
            "/auth/login",
            base_url="https://localhost",
            headers={
                "X-Forwarded-Proto": "https",
                "Referer": "https://localhost/auth/login",
            },
            data={
                "username": "ANA.SETUBAL",
                "password": "fastmail123",
                "csrf_token": token,
            },
        )
        assert login_response.status_code == 302
        challenge_page = client.get(
            login_response.headers["Location"],
            base_url="https://localhost",
            headers={
                "X-Forwarded-Proto": "https",
                "Referer": "https://localhost/auth/mfa/verificar",
            },
        )
        challenge_match = re.search(
            rb'name="csrf_token" value="([^"]+)"', challenge_page.data
        )
        assert challenge_match is not None
        with app.app_context():
            admin = Usuario.query.filter_by(username="ANA.SETUBAL").one()
            admin.mfa_last_counter = None
            db.session.commit()
        factor_response = client.post(
            "/auth/mfa/verificar",
            base_url="https://localhost",
            headers={
                "X-Forwarded-Proto": "https",
                "Referer": "https://localhost/auth/mfa/verificar",
            },
            data={
                "code": generate_totp_code(app.test_admin_mfa_secret),
                "csrf_token": challenge_match.group(1).decode(),
            },
        )
        assert factor_response.status_code == 302
        dashboard_page = client.get(
            "/",
            base_url="https://localhost",
            headers={"X-Forwarded-Proto": "https"},
        )
        fresh_token_match = re.search(
            rb'name="csrf_token" value="([^"]+)"', dashboard_page.data
        )
        assert fresh_token_match is not None
        fresh_token = fresh_token_match.group(1).decode()

        with app.app_context():
            event_count = EntregaEvento.query.count()
        rejected = client.post(
            "/operacao/coleta/bipar",
            base_url="https://localhost",
            headers={"Referer": "https://localhost/operacao/coleta"},
            json={"codigo": "CSRF-REGRESSION-UNKNOWN"},
        )
        invalid = client.post(
            "/operacao/coleta/bipar",
            base_url="https://localhost",
            headers={
                "X-CSRFToken": "invalid-regression-token",
                "Referer": "https://localhost/operacao/coleta",
            },
            json={"codigo": "CSRF-REGRESSION-UNKNOWN"},
        )
        assert rejected.status_code == 400
        assert invalid.status_code == 400

        accepted = client.post(
            "/operacao/coleta/bipar",
            base_url="https://localhost",
            headers={
                "X-CSRFToken": fresh_token,
                "X-Forwarded-Proto": "https",
                "Referer": "https://localhost/operacao/coleta",
            },
            json={"codigo": "CSRF-REGRESSION-UNKNOWN"},
        )
        assert accepted.status_code == 404
        with app.app_context():
            assert EntregaEvento.query.count() == event_count
    finally:
        _dispose_app(app)
