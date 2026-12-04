from __future__ import annotations

import re
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from config import TestConfig, _environment_bool, _normalize_database_url
from fastmail import create_app
from fastmail.extensions import db
from fastmail.models import (
    AuditLog,
    Cliente,
    Distribuidor,
    Edicao,
    Entrega,
    EntregaDigitalizacao,
    EntregaEvento,
    Entregador,
    Lista,
    ListaItem,
    Lote,
    Perfil,
    Produto,
    SacOcorrencia,
    Usuario,
    now_local,
)
from fastmail.seed import seed_database
from fastmail.services.barcode import parse_bulk_codes, render_barcode_svg
from fastmail.services.coverage import clean_cep, lookup_cep_coverage
from fastmail.services.mfa import (
    decrypt_totp_secret,
    encrypt_totp_secret,
    generate_totp_code,
    generate_totp_secret,
)


def initialize_database(app):
    result = app.test_cli_runner().invoke(args=["init-db"])
    app.logger.disabled = False
    if result.exception:
        raise result.exception
    if result.exit_code != 0:
        raise AssertionError(result.output)


class FastMailAppTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app(TestConfig)
        initialize_database(self.app)
        with self.app.app_context():
            admin = Usuario.query.filter_by(username="ANA.SETUBAL").one()
            self.admin_mfa_secret = generate_totp_secret()
            admin.mfa_secret_encrypted = encrypt_totp_secret(self.admin_mfa_secret)
            admin.mfa_enabled = True
            admin.mfa_enrolled_at = now_local()
            db.session.commit()
        self.client = self.app.test_client()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()

    def login(self, username: str = "ANA.SETUBAL", password: str = "fastmail123"):
        return self.login_with_client(self.client, username, password)

    def login_with_client(
        self,
        client,
        username: str = "ANA.SETUBAL",
        password: str = "fastmail123",
        *,
        next_url: str | None = None,
        follow_redirects: bool = True,
    ):
        response = client.post(
            "/auth/login",
            data={"username": username, "password": password},
            query_string={"next": next_url} if next_url else None,
            follow_redirects=False,
        )
        if (
            response.status_code == 302
            and "/auth/mfa/verificar" in response.headers.get("Location", "")
        ):
            if username == "ANA.SETUBAL":
                with self.app.app_context():
                    admin = Usuario.query.filter_by(username="ANA.SETUBAL").one()
                    admin.mfa_last_counter = None
                    db.session.commit()
            response = client.post(
                "/auth/mfa/verificar",
                data={"code": generate_totp_code(self.admin_mfa_secret)},
                follow_redirects=follow_redirects,
            )
        elif follow_redirects and response.status_code == 302:
            response = client.get(
                response.headers["Location"], follow_redirects=True
            )
        return response

    def test_p2_database_urls_and_explicit_initial_migration(self):
        from sqlalchemy import create_engine

        self.assertEqual(
            _normalize_database_url("postgres://user:pass@db.example/fastmail"),
            "postgresql+psycopg://user:pass@db.example/fastmail",
        )
        self.assertEqual(
            _normalize_database_url("postgresql://user:pass@db.example/fastmail"),
            "postgresql+psycopg://user:pass@db.example/fastmail",
        )
        postgres_engine = create_engine(
            _normalize_database_url(
                "postgresql://user:pass@db.example/fastmail"
            )
        )
        try:
            self.assertEqual(postgres_engine.dialect.name, "postgresql")
        finally:
            postgres_engine.dispose()

        class FreshDatabaseConfig(TestConfig):
            SEED_DEMO_DATA = False

        app = create_app(FreshDatabaseConfig)
        try:
            with app.app_context():
                from sqlalchemy import inspect, text

                self.assertEqual(inspect(db.engine).get_table_names(), [])
            initialize_database(app)
            with app.app_context():
                tables = set(inspect(db.engine).get_table_names())
                self.assertIn("alembic_version", tables)
                self.assertIn("entregas", tables)
                self.assertIn("lote_recebido", {
                    column["name"] for column in inspect(db.engine).get_columns("entregas")
                })
                self.assertEqual(
                    db.session.execute(text("SELECT count(*) FROM usuarios")).scalar_one(),
                    1,
                )
        finally:
            with app.app_context():
                db.session.remove()
                db.drop_all()

    def test_p2_healthcheck_is_generic_and_never_logs_database_errors(self):
        import logging

        healthy = self.client.get("/healthz")
        self.assertEqual(healthy.status_code, 200)
        self.assertEqual(healthy.get_json(), {"status": "ok"})
        self.assertNotIn(self.app.config["SECRET_KEY"].encode(), healthy.data)
        self.assertNotIn(
            self.app.config["DIGITALIZACAO_API_KEY"].encode(), healthy.data
        )

        from sqlalchemy.exc import OperationalError

        with self.app.app_context():
            with patch.object(
                db.engine,
                "connect",
                side_effect=OperationalError(
                    "SELECT 1", {}, Exception("personal@example.test secret-value")
                ),
            ):
                with self.assertLogs(self.app.logger, level=logging.WARNING) as captured:
                    failed, status = self.app.view_functions["healthz"]()
        self.assertEqual(status, 503)
        self.assertEqual(failed.get_json(), {"status": "unavailable"})
        logged = "\n".join(captured.output)
        self.assertNotIn("personal@example.test", logged)
        self.assertNotIn("secret-value", logged)

    def test_p0_external_login_redirects_are_rejected(self):
        for target in (
            "https://evil.example/",
            "//evil.example/",
            "javascript:alert(1)",
            "/\\evil.com",
            "http://[",
        ):
            client = self.app.test_client()
            response = self.login_with_client(
                client,
                next_url=target,
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.headers["Location"], "/")

    def test_p0_debug_defaults_to_false(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertFalse(_environment_bool("DEBUG"))
        self.assertFalse(self.app.config["DEBUG"])

    def test_p1_cookie_flags_security_headers_and_proxy_defaults(self):
        response = self.client.get(
            "/auth/login", headers={"X-Forwarded-Proto": "https"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.app.config["SESSION_COOKIE_HTTPONLY"], True)
        self.assertEqual(self.app.config["SESSION_COOKIE_SAMESITE"], "Lax")
        self.assertEqual(self.app.config["REMEMBER_COOKIE_HTTPONLY"], True)
        self.assertEqual(self.app.config["REMEMBER_COOKIE_SAMESITE"], "Lax")
        self.assertEqual(self.app.config["TRUSTED_PROXY_COUNT"], 0)
        cookies = response.headers.getlist("Set-Cookie")
        session_cookie = next(cookie for cookie in cookies if cookie.startswith("session="))
        self.assertIn("HttpOnly", session_cookie)
        self.assertIn("SameSite=Lax", session_cookie)
        self.assertNotIn("Secure", session_cookie)
        self.assertIn("nosniff", response.headers["X-Content-Type-Options"])
        self.assertEqual(
            response.headers["Referrer-Policy"], "strict-origin-when-cross-origin"
        )
        csp = response.headers["Content-Security-Policy"]
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertIn("base-uri 'self'", csp)
        self.assertNotIn("Strict-Transport-Security", response.headers)

    def test_p1_trusted_https_enables_secure_cookie_and_opt_in_hsts(self):
        class TrustedHttpsTestConfig(TestConfig):
            SESSION_COOKIE_SECURE = True
            TRUSTED_PROXY_COUNT = 1
            ENABLE_HSTS = True

        app = create_app(TrustedHttpsTestConfig)
        try:
            client = app.test_client()
            http_response = client.get("/auth/login")
            self.assertNotIn("Strict-Transport-Security", http_response.headers)

            https_response = client.get(
                "/auth/login", headers={"X-Forwarded-Proto": "https"}
            )
            cookie = next(
                value
                for value in https_response.headers.getlist("Set-Cookie")
                if value.startswith("session=")
            )
            self.assertIn("Secure", cookie)
            self.assertIn(
                "max-age=31536000",
                https_response.headers["Strict-Transport-Security"],
            )
        finally:
            with app.app_context():
                db.session.remove()
                db.drop_all()

    def test_p1_scan_upload_validation_and_path_safety(self):
        import base64
        import io
        import tempfile
        import uuid

        with self.app.app_context():
            delivery = Entrega.query.first()
            barcode = delivery.codigo_barras
            delivery_id = delivery.id
            original_count = EntregaDigitalizacao.query.count()

        self.app.config["MAX_SCAN_FILE_SIZE"] = 32
        upload_root = Path(self.app.instance_path) / "uploads" / "digitalizacoes"

        def upload(filename: str, raw_bytes: bytes):
            return self.client.post(
                "/consulta/api/digitalizacao",
                headers={"X-API-Key": self.app.config["DIGITALIZACAO_API_KEY"]},
                json={
                    "codigo_barras": barcode,
                    "nome_arquivo": filename,
                    "imagem_base64": base64.b64encode(raw_bytes).decode("ascii"),
                },
            )

        oversized = upload("too-large.png", b"\x89PNG\r\n\x1a\n" + b"x" * 25)
        self.assertEqual(oversized.status_code, 413)

        forbidden_extension = upload("bad.exe", b"\x89PNG\r\n\x1a\n")
        self.assertEqual(forbidden_extension.status_code, 400)

        false_pdf = upload("fake.pdf", b"<html>not a PDF</html>")
        self.assertEqual(false_pdf.status_code, 400)

        outside_name = f"{uuid.uuid4().hex}.pdf"
        traversal = upload(f"../../{outside_name}", b"%PDF-1.7\n")
        self.assertEqual(traversal.status_code, 400)
        self.assertFalse((Path(self.app.instance_path).parent / outside_name).exists())

        self.login()
        manual_fake_pdf = self.client.post(
            f"/consulta/entregas/{delivery_id}/digitalizacao",
            data={"imagem": (io.BytesIO(b"<html>not a PDF</html>"), "fake.pdf")},
            content_type="multipart/form-data",
        )
        self.assertEqual(manual_fake_pdf.status_code, 302)

        valid = upload("valid.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
        self.assertEqual(valid.status_code, 201)
        with self.app.app_context():
            self.assertEqual(EntregaDigitalizacao.query.count(), original_count + 1)
            saved = EntregaDigitalizacao.query.order_by(EntregaDigitalizacao.id.desc()).first()
            saved_id = saved.id
            original_relative_path = saved.caminho_relativo
            saved_path = (Path(self.app.instance_path) / saved.caminho_relativo).resolve()
            self.assertEqual(saved.mime_type, "image/png")
            self.assertEqual(saved_path.parent, upload_root.resolve())
            self.assertRegex(saved_path.name, r"^[0-9a-f]{32}\.png$")

        with tempfile.TemporaryDirectory() as temp_dir:
            outside_file = Path(temp_dir) / "must-not-be-read-or-deleted.txt"
            outside_file.write_text("outside upload directory", encoding="utf-8")
            with self.app.app_context():
                saved = db.session.get(EntregaDigitalizacao, saved_id)
                saved.caminho_relativo = str(outside_file)
                db.session.commit()

            self.assertEqual(
                self.client.get(f"/consulta/digitalizacoes/{saved_id}/arquivo").status_code,
                404,
            )
            self.assertEqual(
                self.client.post(f"/consulta/digitalizacoes/{saved_id}/excluir").status_code,
                404,
            )
            self.assertTrue(outside_file.exists())

        with self.app.app_context():
            saved = db.session.get(EntregaDigitalizacao, saved_id)
            saved.caminho_relativo = original_relative_path
            db.session.commit()
        saved_path.unlink(missing_ok=True)

        max_request_length = self.app.config["MAX_CONTENT_LENGTH"]
        self.app.config["MAX_CONTENT_LENGTH"] = 128
        try:
            body_limit_response = self.client.post(
                "/consulta/api/digitalizacao",
                headers={"X-API-Key": self.app.config["DIGITALIZACAO_API_KEY"]},
                json={"codigo_barras": barcode, "padding": "x" * 512},
            )
            self.assertEqual(body_limit_response.status_code, 413)
        finally:
            self.app.config["MAX_CONTENT_LENGTH"] = max_request_length

    def test_p0_local_login_redirects_are_allowed(self):
        for target in ("/operacao", "/consulta?x=1"):
            client = self.app.test_client()
            response = self.login_with_client(
                client,
                next_url=target,
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.headers["Location"], target)

    def test_p0_user_without_role_is_denied_all_sensitive_areas(self):
        with self.app.app_context():
            no_role = Perfil(nome="Sem Permissões", descricao="Perfil sem acesso", permissoes="")
            db.session.add(no_role)
            db.session.flush()
            user = Usuario(
                codigo="NO-ROLE",
                username="SEM.PAPEL",
                nome_completo="Usuário sem papel",
                perfil_id=no_role.id,
                distribuidor_id=Distribuidor.query.filter_by(codigo="1").one().id,
            )
            user.set_password("sem-papel-password")
            db.session.add(user)
            db.session.commit()

        self.login("SEM.PAPEL", "sem-papel-password")
        for path in (
            "/cadastro/clientes",
            "/operacao/coleta",
            "/consulta/entregas",
            "/relatorios/",
            "/sac",
            "/seguranca/usuarios",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 403)

        response = self.client.post(
            "/cadastro/clientes/salvar",
            data={"codigo": "NO-ROLE-CLIENT", "nome": "Não deve ser criado"},
        )
        self.assertEqual(response.status_code, 403)
        with self.app.app_context():
            self.assertIsNone(Cliente.query.filter_by(codigo="NO-ROLE-CLIENT").first())

    def test_p0_distributor_scope_blocks_read_and_write_of_foreign_delivery(self):
        with self.app.app_context():
            foreign_distributor = Distribuidor.query.filter_by(codigo="2").one()
            delivery = Entrega(
                codigo_entrega="SCOPE-FOREIGN-AR",
                codigo_barras="SCOPE-FOREIGN-BARCODE",
                distribuidor_id=foreign_distributor.id,
                status_codigo="CADASTRADA",
                status_label="Cadastrada",
            )
            db.session.add(delivery)
            db.session.commit()
            delivery_id = delivery.id

        self.login("OPERADOR.FSA", "fastmail123")
        self.assertEqual(self.client.get("/consulta/entregas").status_code, 200)
        self.assertNotIn(b"SCOPE-FOREIGN-BARCODE", self.client.get("/consulta/entregas").data)
        report = self.client.get("/relatorios/entregadores/pendencias?export=csv")
        self.assertEqual(report.status_code, 200)
        self.assertNotIn(b"SCOPE-FOREIGN-BARCODE", report.data)
        self.assertEqual(self.client.get(f"/consulta/entregas/{delivery_id}").status_code, 403)
        self.assertEqual(
            self.client.post(f"/consulta/entregas/{delivery_id}/arquivar").status_code,
            403,
        )
        with self.app.app_context():
            delivery = db.session.get(Entrega, delivery_id)
            self.assertFalse(delivery.arquivada_historico)
            self.assertEqual(delivery.status_codigo, "CADASTRADA")

    def test_p2_client_scope_and_minimized_queries_and_exports(self):
        with self.app.app_context():
            distributor = Distribuidor.query.filter_by(codigo="1").one()
            client = Cliente(codigo="P2-SCOPE-CLIENT", nome="P2-PRIVATE-CLIENT")
            foreign_client = Cliente(
                codigo="P2-FOREIGN-CLIENT", nome="P2-FOREIGN-CLIENT-NAME"
            )
            db.session.add_all([client, foreign_client])
            db.session.flush()
            sac_profile = Perfil.query.filter_by(nome="Atendimento SAC").one()
            operator_profile = Perfil.query.filter_by(nome="Operador Logístico").one()
            sac_user = Usuario(
                codigo="P2-SCOPE-SAC",
                username="P2.SCOPE.SAC",
                nome_completo="P2 Scope SAC",
                perfil_id=sac_profile.id,
                distribuidor_id=distributor.id,
                cliente_id=client.id,
            )
            sac_user.set_password("p2-scope-password")
            operator_user = Usuario(
                codigo="P2-SCOPE-OP",
                username="P2.SCOPE.OP",
                nome_completo="P2 Scope Operator",
                perfil_id=operator_profile.id,
                distribuidor_id=distributor.id,
                cliente_id=client.id,
            )
            operator_user.set_password("p2-scope-password")
            in_scope = Entrega(
                codigo_entrega="P2-SCOPE-IN",
                codigo_barras="P2-SCOPE-IN-BARCODE",
                cliente_id=client.id,
                distribuidor_id=distributor.id,
                destinatario_nome="P2-PRIVATE-RECIPIENT",
                endereco="P2-PRIVATE-STREET",
                cep="98765-432",
                telefone="(11) 95555-1234",
                recebedor_nome="P2-PRIVATE-RECEIVER",
                recebedor_doc="P2-PRIVATE-DOCUMENT",
                status_codigo="PENDENTE",
                status_label="Pendente",
                finalizado=False,
            )
            out_of_scope = Entrega(
                codigo_entrega="P2-SCOPE-OUT",
                codigo_barras="P2-SCOPE-OUT-BARCODE",
                cliente_id=foreign_client.id,
                distribuidor_id=distributor.id,
                destinatario_nome="P2-FOREIGN-RECIPIENT",
                status_codigo="PENDENTE",
                status_label="Pendente",
                finalizado=False,
            )
            mixed_list = Lista(
                codigo="P2-MIXED-SCOPE-LIST",
                tipo="ENTREGA",
                distribuidor_id=distributor.id,
                situacao="ABERTA",
            )
            db.session.add_all([sac_user, operator_user, in_scope, out_of_scope])
            db.session.flush()
            db.session.add(mixed_list)
            db.session.flush()
            db.session.add_all(
                [
                    ListaItem(lista_id=mixed_list.id, entrega_id=in_scope.id),
                    ListaItem(lista_id=mixed_list.id, entrega_id=out_of_scope.id),
                ]
            )
            db.session.add_all(
                [
                    EntregaEvento(
                        entrega_id=in_scope.id,
                        status_codigo="PENDENTE",
                        status_label="Pendente",
                        descricao="P2-PRIVATE-EVENT-NAME",
                        usuario_nome="P2-PRIVATE-EMPLOYEE",
                    ),
                    SacOcorrencia(
                        protocolo="P2-SAC-IN",
                        entrega_id=in_scope.id,
                        cliente_id=client.id,
                        motivo="Atraso na Entrega",
                        descricao="P2-PRIVATE-SAC-DESCRIPTION",
                        prioridade="MEDIA",
                        status="ABERTO",
                    ),
                    SacOcorrencia(
                        protocolo="P2-SAC-OUT",
                        entrega_id=out_of_scope.id,
                        cliente_id=foreign_client.id,
                        motivo="Atraso na Entrega",
                        descricao="P2-FOREIGN-SAC-DESCRIPTION",
                        prioridade="MEDIA",
                        status="ABERTO",
                    ),
                ]
            )
            db.session.commit()
            in_scope_id = in_scope.id
            mixed_list_id = mixed_list.id

        self.login("P2.SCOPE.SAC", "p2-scope-password")
        query_response = self.client.post("/consulta/entregas", data={})
        self.assertEqual(query_response.status_code, 200)
        self.assertIn(b"P2-SCOPE-IN-BARCODE", query_response.data)
        self.assertNotIn(b"P2-SCOPE-OUT-BARCODE", query_response.data)
        self.assertNotIn(b"P2-PRIVATE-RECIPIENT", query_response.data)
        detail_response = self.client.get(f"/consulta/entregas/{in_scope_id}")
        self.assertEqual(detail_response.status_code, 200)
        for marker in (
            b"P2-PRIVATE-RECIPIENT",
            b"P2-PRIVATE-STREET",
            b"98765-432",
            b"95555-1234",
            b"P2-PRIVATE-RECEIVER",
            b"P2-PRIVATE-DOCUMENT",
            b"P2-PRIVATE-EVENT-NAME",
            b"P2-PRIVATE-EMPLOYEE",
        ):
            self.assertNotIn(marker, detail_response.data)
        sac_csv = self.client.get("/relatorios/sac?export=csv")
        self.assertEqual(sac_csv.status_code, 200)
        self.assertIn(b"P2-SAC-IN", sac_csv.data)
        self.assertNotIn(b"P2-SAC-OUT", sac_csv.data)
        self.assertNotIn(b"P2-PRIVATE-SAC-DESCRIPTION", sac_csv.data)
        self.assertNotIn(b"P2-SCOPE-IN-BARCODE", sac_csv.data)

        self.client.post("/auth/logout")
        self.login("P2.SCOPE.OP", "p2-scope-password")
        report_csv = self.client.get(
            "/relatorios/entregadores/pendencias?export=csv"
        )
        self.assertEqual(report_csv.status_code, 200)
        self.assertIn(b"P2-SCOPE-IN-BARCODE", report_csv.data)
        self.assertNotIn(b"P2-SCOPE-OUT-BARCODE", report_csv.data)
        for marker in (
            b"P2-PRIVATE-RECIPIENT",
            b"P2-PRIVATE-CLIENT",
            b"P2-PRIVATE-RECEIVER",
            b"P2-PRIVATE-DOCUMENT",
        ):
            self.assertNotIn(marker, report_csv.data)
        self.assertEqual(
            self.client.get(f"/operacao/listas/{mixed_list_id}").status_code,
            403,
        )
        self.assertNotIn(
            b"P2-MIXED-SCOPE-LIST", self.client.get("/relatorios/listas").data
        )

    def test_p2_privacy_notice_is_public_and_linked_from_login(self):
        self.app.config["PRIVACY_CONTACT_EMAIL"] = "privacy@example.test"
        response = self.client.get("/privacidade")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"privacy@example.test", response.data)
        self.assertIn(b"Dados tratados e finalidades", response.data)

        login_page = self.client.get("/auth/login")
        self.assertEqual(login_page.status_code, 200)
        self.assertIn(b'href="/privacidade"', login_page.data)
        self.assertIn(b"Aviso de Privacidade", login_page.data)
        self.login()
        authenticated_page = self.client.get("/")
        self.assertIn(b'href="/privacidade"', authenticated_page.data)

    def test_p2_error_responses_and_application_logs_do_not_expose_sensitive_data(self):
        import logging

        from fastmail.security.logging import SensitiveDataFilter

        self.app.config["PROPAGATE_EXCEPTIONS"] = False
        self.app.add_url_rule(
            "/p2-test-error",
            "p2_test_error",
            lambda: (_ for _ in ()).throw(
                RuntimeError(
                    "alice@example.test 123.456.789-09 98765-432 "
                    "(11) 95555-1234 AB1234567BR api_key=secret-token"
                )
            ),
        )
        with self.assertLogs(self.app.logger, level="ERROR") as captured:
            response = self.client.get("/p2-test-error?cep=98765-432")
        self.assertEqual(response.status_code, 500)
        self.assertNotIn(b"Traceback", response.data)
        self.assertNotIn(b"alice@example.test", response.data)
        self.assertNotIn(b"secret-token", response.data)
        logged = "\n".join(captured.output)
        for sensitive_value in (
            "alice@example.test",
            "123.456.789-09",
            "98765-432",
            "95555-1234",
            "AB1234567BR",
            "secret-token",
        ):
            self.assertNotIn(sensitive_value, logged)

        record = logging.LogRecord(
            "test",
            logging.ERROR,
            __file__,
            1,
            "recipient=%s Authorization: Bearer %s",
            ("alice@example.test", "secret-token"),
            None,
        )
        SensitiveDataFilter().filter(record)
        self.assertNotIn("alice@example.test", record.getMessage())
        self.assertNotIn("secret-token", record.getMessage())

    def test_p0_non_admin_roles_are_denied_sensitive_routes_and_backup_is_audited(self):
        self.login("SAC.FASTMAIL", "fastmail123")
        for path in ("/cadastro/clientes", "/operacao/coleta"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 403)
        self.app.config["WTF_CSRF_ENABLED"] = True
        self.assertEqual(self.client.post("/backup-exportar").status_code, 403)
        self.app.config["WTF_CSRF_ENABLED"] = False

        self.client.post("/auth/logout")
        self.login("OPERADOR.FSA", "fastmail123")
        self.assertEqual(self.client.post("/backup-exportar").status_code, 403)
        with self.app.app_context():
            other_distributor = Distribuidor.query.filter_by(codigo="2").first()
            other_distributor_id = other_distributor.id
        self.assertEqual(
            self.client.post(
                "/auth/trocar-escopo",
                data={"distribuidor_id": str(other_distributor_id)},
            ).status_code,
            403,
        )

        with self.app.app_context():
            denials = AuditLog.query.filter_by(acao="BACKUP_EXPORTAR_NEGADO").all()
            self.assertEqual(len(denials), 2)
            denied_users = {
                user.username: user.id
                for user in Usuario.query.filter(
                    Usuario.username.in_(("SAC.FASTMAIL", "OPERADOR.FSA"))
                )
            }
            for denial in denials:
                self.assertIn('"resultado": "negado"', denial.detalhes_json)
                self.assertIn(denial.usuario_id, denied_users.values())
                self.assertEqual(denial.usuario_nome, f"ID:{denial.usuario_id}")
                self.assertIsNotNone(denial.created_at)

        self.client.post("/auth/logout")
        self.login()
        backup = self.client.post("/backup-exportar")
        self.assertEqual(backup.status_code, 200)
        with self.app.app_context():
            success = AuditLog.query.filter_by(acao="BACKUP_EXPORTAR").first()
            self.assertIsNotNone(success)
            self.assertIn('"resultado": "sucesso"', success.detalhes_json)
            admin = Usuario.query.filter_by(username="ANA.SETUBAL").one()
            self.assertEqual(success.usuario_id, admin.id)
            self.assertEqual(success.usuario_nome, f"ID:{admin.id}")
            self.assertIsNotNone(success.created_at)
            self.assertNotIn("destinatario", success.detalhes_json.lower())
            self.assertNotIn("SCOPE-FOREIGN-BARCODE", success.detalhes_json)

    def test_p0_api_requires_configured_key_before_payload_validation(self):
        payloads = (
            {},
            {
                "codigo_barras": "P0-AUTH-ONLY-BARCODE",
                "nome_arquivo": "valid.jpg",
                "imagem_base64": "dGVzdA==",
            },
        )
        for payload in payloads:
            for headers in ({}, {"X-API-Key": ""}, {"X-API-Key": "wrong-key"}):
                with self.subTest(payload=bool(payload), headers=headers):
                    response = self.client.post(
                        "/consulta/api/digitalizacao",
                        headers=headers,
                        json=payload,
                    )
                    self.assertEqual(response.status_code, 401)
        self.assertEqual(
            self.client.post(
                "/consulta/api/digitalizacao",
                headers={"X-API-Key": "fastmail-scan-key"},
                json=payloads[1],
            ).status_code,
            401,
        )

        self.app.config["DIGITALIZACAO_API_KEY"] = None
        unconfigured_key = self.client.post(
            "/consulta/api/digitalizacao",
            headers={"X-API-Key": "test-only-digitalizacao-key"},
            json=payloads[1],
        )
        self.assertEqual(unconfigured_key.status_code, 401)
        with self.app.app_context():
            self.assertIsNone(
                Entrega.query.filter_by(codigo_barras="P0-AUTH-ONLY-BARCODE").first()
            )

    def test_p0_csrf_rejects_post_without_token(self):
        self.login()
        self.app.config["WTF_CSRF_ENABLED"] = True
        rejected_posts = (
            self.client.post(
                "/cadastro/clientes/salvar",
                data={"codigo": "CSRF-NO-TOKEN", "nome": "Não criar"},
            ),
            self.client.post("/auth/logout"),
            self.client.post("/backup-exportar"),
            self.client.post("/operacao/coleta/bipar", json={"codigo": "FM-TEST"}),
            self.client.post(
                "/operacao/coleta/bipar",
                headers={"X-CSRFToken": "invalid-token"},
                json={"codigo": "FM-TEST"},
            ),
            self.client.post(
                "/backup-exportar",
                headers={"X-CSRFToken": "invalid-token"},
            ),
        )
        self.assertTrue(all(response.status_code == 400 for response in rejected_posts))
        with self.app.app_context():
            self.assertIsNone(Cliente.query.filter_by(codigo="CSRF-NO-TOKEN").first())
            self.assertIsNone(AuditLog.query.filter_by(acao="BACKUP_EXPORTAR").first())
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_p0_csrf_token_allows_ajax_mutation(self):
        self.app.config["WTF_CSRF_ENABLED"] = True
        login_page = self.client.get("/auth/login")
        token_match = re.search(rb'name="csrf_token" value="([^"]+)"', login_page.data)
        self.assertIsNotNone(token_match)
        token = token_match.group(1).decode()

        login_response = self.client.post(
            "/auth/login",
            data={
                "username": "ANA.SETUBAL",
                "password": "fastmail123",
                "csrf_token": token,
            },
        )
        self.assertEqual(login_response.status_code, 302)
        challenge_page = self.client.get(login_response.headers["Location"])
        challenge_token_match = re.search(
            rb'name="csrf_token" value="([^"]+)"', challenge_page.data
        )
        self.assertIsNotNone(challenge_token_match)
        challenge_token = challenge_token_match.group(1).decode()
        with self.app.app_context():
            admin = Usuario.query.filter_by(username="ANA.SETUBAL").one()
            admin.mfa_last_counter = None
            db.session.commit()
        factor_response = self.client.post(
            "/auth/mfa/verificar",
            data={
                "code": generate_totp_code(self.admin_mfa_secret),
                "csrf_token": challenge_token,
            },
        )
        self.assertEqual(factor_response.status_code, 302)
        dashboard_page = self.client.get("/")
        fresh_token_match = re.search(
            rb'name="csrf_token" value="([^"]+)"', dashboard_page.data
        )
        self.assertIsNotNone(fresh_token_match)
        fresh_token = fresh_token_match.group(1).decode()

        ajax_response = self.client.post(
            "/operacao/coleta/bipar",
            headers={"X-CSRFToken": fresh_token},
            json={"codigo": "CSRF-UNKNOWN-CODE"},
        )
        self.assertEqual(ajax_response.status_code, 404)
        backup_response = self.client.post(
            "/backup-exportar",
            headers={"X-CSRFToken": fresh_token},
        )
        self.assertEqual(backup_response.status_code, 200)

    def test_p0_startup_rejects_missing_or_weak_production_secrets(self):
        class MissingSecretConfig(TestConfig):
            TESTING = False
            APP_ENV = "production"
            SECRET_KEY = None

        class WeakSecretConfig(TestConfig):
            TESTING = False
            APP_ENV = "production"
            SECRET_KEY = "too-short"
            DIGITALIZACAO_API_KEY = "d" * 40

        class ExampleSecretConfig(TestConfig):
            TESTING = False
            APP_ENV = "production"
            SECRET_KEY = "replace-with-a-unique-random-secret-of-at-least-32-characters"
            DIGITALIZACAO_API_KEY = "ApiKey0123456789_-" * 3

        class MissingApiKeyConfig(TestConfig):
            TESTING = False
            APP_ENV = "production"
            SECRET_KEY = "AbCdEf0123456789-_" * 3
            DIGITALIZACAO_API_KEY = None

        class WeakApiKeyConfig(TestConfig):
            TESTING = False
            APP_ENV = "production"
            SECRET_KEY = "AbCdEf0123456789-_" * 3
            DIGITALIZACAO_API_KEY = "too-short"

        class DebugProductionConfig(TestConfig):
            TESTING = False
            APP_ENV = "production"
            SECRET_KEY = "AbCdEf0123456789-_" * 3
            DIGITALIZACAO_API_KEY = "ApiKey0123456789_-" * 3
            DEBUG = True

        with self.assertRaisesRegex(RuntimeError, "SECRET_KEY"):
            create_app(MissingSecretConfig)
        with self.assertRaisesRegex(RuntimeError, "SECRET_KEY"):
            create_app(WeakSecretConfig)
        with self.assertRaisesRegex(RuntimeError, "SECRET_KEY"):
            create_app(ExampleSecretConfig)
        with self.assertRaisesRegex(RuntimeError, "DIGITALIZACAO_API_KEY"):
            create_app(MissingApiKeyConfig)
        with self.assertRaisesRegex(RuntimeError, "DIGITALIZACAO_API_KEY"):
            create_app(WeakApiKeyConfig)
        with self.assertRaisesRegex(RuntimeError, "DEBUG"):
            create_app(DebugProductionConfig)
        self.assertFalse(self.app.config["DEBUG"])
        self.assertEqual(self.client.get("/console").status_code, 404)

    def test_p0_empty_database_requires_initial_admin_password(self):
        def assert_initialization_fails(config_class, message):
            app = create_app(config_class)
            try:
                with self.assertRaisesRegex(RuntimeError, message):
                    initialize_database(app)
            finally:
                with app.app_context():
                    db.session.remove()
                    db.drop_all()

        class MissingInitialPasswordConfig(TestConfig):
            INITIAL_ADMIN_PASSWORD = None
            SEED_DEMO_DATA = False

        assert_initialization_fails(
            MissingInitialPasswordConfig, "INITIAL_ADMIN_PASSWORD"
        )

        class WeakInitialPasswordConfig(TestConfig):
            TESTING = False
            APP_ENV = "production"
            SECRET_KEY = "AbCdEf0123456789-_" * 3
            DIGITALIZACAO_API_KEY = "ApiKey0123456789_-" * 3
            INITIAL_ADMIN_PASSWORD = "fastmail123"
            SEED_DEMO_DATA = False

        assert_initialization_fails(
            WeakInitialPasswordConfig, "INITIAL_ADMIN_PASSWORD"
        )

        class MissingDemoPasswordConfig(TestConfig):
            DEMO_USER_PASSWORD = None

        assert_initialization_fails(MissingDemoPasswordConfig, "DEMO_USER_PASSWORD")

        class WeakDemoPasswordConfig(TestConfig):
            TESTING = False
            APP_ENV = "production"
            SECRET_KEY = "AbCdEf0123456789-_" * 3
            DIGITALIZACAO_API_KEY = "ApiKey0123456789_-" * 3
            INITIAL_ADMIN_PASSWORD = "StrongInitialAdmin!2026"
            DEMO_USER_PASSWORD = "fastmail123"

        assert_initialization_fails(WeakDemoPasswordConfig, "DEMO_USER_PASSWORD")

    def test_p0_default_seed_credential_does_not_authenticate(self):
        class StrongBootstrapConfig(TestConfig):
            INITIAL_ADMIN_PASSWORD = "PilotAdmin!W3akDefaultNotAccepted"
            SEED_DEMO_DATA = False

        app = create_app(StrongBootstrapConfig)
        initialize_database(app)
        client = app.test_client()
        try:
            response = client.post(
                "/auth/login",
                data={"username": "ANA.SETUBAL", "password": "fastmail123"},
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(client.get("/").status_code, 302)
            accepted = client.post(
                "/auth/login",
                data={
                    "username": "ANA.SETUBAL",
                    "password": "PilotAdmin!W3akDefaultNotAccepted",
                },
            )
            self.assertEqual(accepted.status_code, 302)
        finally:
            with app.app_context():
                db.session.remove()
                db.drop_all()

    def test_p0_legacy_seed_passwords_require_rotation_before_startup(self):
        strong_password = "LegacyRotation!2026-Strong"
        with self.app.app_context():
            with self.assertRaisesRegex(RuntimeError, "credencial administrativa legada"):
                seed_database(initial_admin_password=None, testing=False)

            seed_database(
                initial_admin_password=strong_password,
                testing=False,
            )
            admin = Usuario.query.filter_by(username="ANA.SETUBAL").one()
            demo_user = Usuario.query.filter_by(username="OPERADOR.FSA").one()
            self.assertTrue(admin.check_password(strong_password))
            self.assertFalse(admin.check_password("fastmail123"))
            self.assertFalse(demo_user.ativo)
            self.assertFalse(demo_user.check_password("fastmail123"))

        rejected = self.client.post(
            "/auth/login",
            data={"username": "ANA.SETUBAL", "password": "fastmail123"},
        )
        self.assertEqual(rejected.status_code, 200)

    def test_authenticated_sessions_expire_after_idle_and_absolute_limits(self):
        for expired_key in ("_session_last_seen", "_session_created_at"):
            with self.subTest(expired_key=expired_key):
                client = self.app.test_client()
                login_response = self.login_with_client(
                    client, follow_redirects=False
                )
                self.assertEqual(login_response.status_code, 302)
                with client.session_transaction() as browser_session:
                    self.assertTrue(browser_session.permanent)
                    timeout = (
                        self.app.config["SESSION_IDLE_TIMEOUT_SECONDS"]
                        if expired_key == "_session_last_seen"
                        else self.app.config["SESSION_ABSOLUTE_TIMEOUT_SECONDS"]
                    )
                    browser_session[expired_key] = time.time() - timeout - 1

                response = client.get("/", follow_redirects=False)
                self.assertEqual(response.status_code, 302)
                self.assertIn("/auth/login", response.headers["Location"])
                with client.session_transaction() as browser_session:
                    self.assertNotIn("_user_id", browser_session)

    def test_logout_clears_authenticated_session(self):
        client = self.app.test_client()
        login_response = self.login_with_client(
            client, follow_redirects=False
        )
        self.assertEqual(login_response.status_code, 302)
        with client.session_transaction() as browser_session:
            self.assertIn("_session_auth_fingerprint", browser_session)

        logout_response = client.post("/auth/logout", follow_redirects=False)
        self.assertEqual(logout_response.status_code, 302)
        with client.session_transaction() as browser_session:
            self.assertNotIn("_user_id", browser_session)
            self.assertNotIn("_session_auth_fingerprint", browser_session)
        self.assertEqual(client.get("/", follow_redirects=False).status_code, 302)

    def test_password_policy_is_applied_and_password_change_ends_session(self):
        self.login()
        for weak_password in (
            "short",
            "passwordpassword",
            " " + "A" * 20,
            "A" * 20,
            "A" * 129,
        ):
            with self.subTest(weak_password=weak_password):
                response = self.client.post(
                    "/auth/alterar-senha",
                    data={
                        "senha_atual": "fastmail123",
                        "nova_senha": weak_password,
                        "confirmar_senha": weak_password,
                    },
                )
                self.assertEqual(response.status_code, 200)
                self.assertNotIn(
                    f'value="{weak_password}"'.encode(), response.data
                )
                with self.app.app_context():
                    admin = Usuario.query.filter_by(username="ANA.SETUBAL").one()
                    self.assertTrue(admin.check_password("fastmail123"))

        new_password = "correct horse battery staple 2026"
        changed = self.client.post(
            "/auth/alterar-senha",
            data={
                "senha_atual": "fastmail123",
                "nova_senha": new_password,
                "confirmar_senha": new_password,
            },
            follow_redirects=False,
        )
        self.assertEqual(changed.status_code, 302)
        self.assertIn("/auth/login", changed.headers["Location"])
        self.assertEqual(self.client.get("/", follow_redirects=False).status_code, 302)
        self.assertEqual(self.login(password=new_password).status_code, 200)

    def test_admin_user_creation_uses_the_same_password_policy(self):
        self.login()
        with self.app.app_context():
            operator_profile_id = Perfil.query.filter_by(
                nome="Operador Logístico"
            ).one().id

        base_data = {
            "username": "P1.POLICY",
            "nome_completo": "Conta de teste de política",
            "perfil_id": str(operator_profile_id),
            "ativo": "1",
        }
        missing_password = self.client.post(
            "/seguranca/usuarios",
            data=base_data,
        )
        self.assertEqual(missing_password.status_code, 302)
        rejected = self.client.post(
            "/seguranca/usuarios",
            data={**base_data, "password": "passwordpassword"},
        )
        self.assertEqual(rejected.status_code, 302)
        with self.app.app_context():
            self.assertIsNone(Usuario.query.filter_by(username="P1.POLICY").first())

        accepted = self.client.post(
            "/seguranca/usuarios",
            data={**base_data, "password": "correct horse battery staple 2026"},
        )
        self.assertEqual(accepted.status_code, 302)
        with self.app.app_context():
            created = Usuario.query.filter_by(username="P1.POLICY").one()
            self.assertTrue(created.check_password("correct horse battery staple 2026"))

    def test_sessions_are_invalidated_after_password_privilege_or_status_change(self):
        cases = ("password", "privilege", "status")
        for mutation in cases:
            with self.subTest(mutation=mutation):
                client = self.app.test_client()
                logged_in = client.post(
                    "/auth/login",
                    data={"username": "OPERADOR.FSA", "password": "fastmail123"},
                )
                self.assertEqual(logged_in.status_code, 302)

                with self.app.app_context():
                    operator = Usuario.query.filter_by(username="OPERADOR.FSA").one()
                    if mutation == "password":
                        operator.set_password("updated password for test 2026")
                    elif mutation == "privilege":
                        operator.perfil_id = Perfil.query.filter_by(
                            nome="Conferente / Baixa"
                        ).one().id
                    else:
                        operator.ativo = False
                    db.session.commit()

                response = client.get("/", follow_redirects=False)
                self.assertEqual(response.status_code, 302)
                self.assertIn("/auth/login", response.headers["Location"])

                with self.app.app_context():
                    operator = Usuario.query.filter_by(username="OPERADOR.FSA").one()
                    if mutation == "password":
                        operator.set_password("fastmail123")
                    elif mutation == "privilege":
                        operator.perfil_id = Perfil.query.filter_by(
                            nome="Operador Logístico"
                        ).one().id
                    else:
                        operator.ativo = True
                    db.session.commit()

    def test_rate_limits_are_per_ip_and_return_retry_after(self):
        class RateLimitedConfig(TestConfig):
            RATELIMIT_ENABLED = True
            LOGIN_RATE_LIMIT = "3 per minute"
            SCAN_API_RATE_LIMIT = "2 per minute"

        app = create_app(RateLimitedConfig)
        initialize_database(app)
        try:
            login_client = app.test_client()
            login_client.environ_base["REMOTE_ADDR"] = "203.0.113.10"
            for _ in range(3):
                response = login_client.post(
                    "/auth/login",
                    data={"username": "ANA.SETUBAL", "password": "wrong"},
                )
                self.assertEqual(response.status_code, 200)
            limited_login = login_client.post(
                "/auth/login",
                data={"username": "ANA.SETUBAL", "password": "wrong"},
            )
            self.assertEqual(limited_login.status_code, 429)
            self.assertIn("Retry-After", limited_login.headers)
            self.assertIn(b"Muitas tentativas", limited_login.data)

            other_ip = app.test_client()
            other_ip.environ_base["REMOTE_ADDR"] = "203.0.113.11"
            allowed_login = other_ip.post(
                "/auth/login",
                data={"username": "ANA.SETUBAL", "password": "fastmail123"},
            )
            self.assertEqual(allowed_login.status_code, 302)

            api_client = app.test_client()
            api_client.environ_base["REMOTE_ADDR"] = "203.0.113.20"
            for _ in range(2):
                response = api_client.post(
                    "/consulta/api/digitalizacao",
                    headers={"X-API-Key": "wrong"},
                    json={},
                )
                self.assertEqual(response.status_code, 401)
            limited_api = api_client.post(
                "/consulta/api/digitalizacao",
                headers={"X-API-Key": "wrong"},
                json={},
            )
            self.assertEqual(limited_api.status_code, 429)
            self.assertEqual(limited_api.json, {"ok": False, "error": "rate_limited"})
            self.assertIn("Retry-After", limited_api.headers)
        finally:
            with app.app_context():
                db.session.remove()
                db.drop_all()

    def test_auth_login_and_dashboard(self):
        login_page = self.client.get("/auth/login")
        self.assertEqual(login_page.status_code, 200)
        self.assertIn(b'name="csrf_token"', login_page.data)
        self.assertNotIn(b"Acesso Inicial", login_page.data)
        self.assertNotIn(b"fastmail123", login_page.data)

        resp = self.client.get("/", follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/auth/login", resp.headers["Location"])

        resp = self.login()
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"ANA.SETUBAL", resp.data)
        self.assertIn(b"Painel Operacional", resp.data)
        self.assertIn(b'id="fmThemeToggle"', resp.data)
        self.assertIn(b"Entregas por cliente", resp.data)
        self.assertIn(b"Pend\xc3\xaancias por cliente", resp.data)
        dashboard_header = resp.data.split(b'<div class="dashboard-header">', 1)[1].split(
            b'<div class="dashboard-metrics">', 1
        )[0]
        self.assertIn(b'name="vencimento_id"', dashboard_header)
        for removed_action in [
            b"cadastro/entregas/nova",
            b"operacao/listas",
            b"consulta/entregas",
        ]:
            self.assertNotIn(removed_action, dashboard_header)
        self.assertNotIn(b"Como usar esta tela", resp.data)
        self.assertIn(b"logo_fastmail.jpg", resp.data)
        self.assertIn(b"img/icons/monitor.png", resp.data)
        for removed_label in [
            b"Entregas (Listagem)",
            b"Nova Entrega (Completa)",
            b"Entregas (Somente C",
            b"Entregas (Insumos)",
            b"Insumos (Estoque)",
            b"Faixas de CEP",
            b"Transportadoras",
            b"Atribui\xc3\xa7\xc3\xa3o de Postagem de AR",
            b"An\xc3\xa1lise de Cobertura (CEP)",
            b"Hist\xc3\xb3rico / Backup Integrado",
            b"Todas (Ativas + Hist\xc3\xb3rico)",
            b'title="Atendimento SAC"',
            b"Pendentes / Cust\xc3\xb3dia",
            b"Chamados SAC Abertos",
            b">Sac</a>",
            b">Destinat\xc3\xa1rios</a>",
            b"Coleta Individual (Leitor)",
            b"Coleta R\xc3\xa1pida",
        ]:
            self.assertNotIn(removed_label, resp.data)

    def test_dashboard_shows_registered_clients_and_product_client(self):
        self.login()
        with self.app.app_context():
            cliente_produto = Cliente(codigo="DASH-01", nome="Cliente Dashboard")
            cliente_sem_entregas = Cliente(codigo="DASH-02", nome="Cliente sem AR")
            db.session.add_all([cliente_produto, cliente_sem_entregas])
            db.session.flush()
            produto = Produto(codigo="DASH-P1", nome="Produto Dashboard", cliente_id=cliente_produto.id)
            db.session.add(produto)
            db.session.flush()
            db.session.add(
                Entrega(
                    codigo_entrega="DASH-AR-01",
                    codigo_barras="DASH-BR-01",
                    produto_id=produto.id,
                    status_codigo="CADASTRADA",
                    status_label="Cadastrada",
                    data_vencimento=date.today(),
                )
            )
            db.session.commit()

        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"<span>Cliente Dashboard</span><strong>1</strong>", resp.data)
        self.assertIn(b"<span>Cliente sem AR</span><strong>0</strong>", resp.data)

    def test_dashboard_filters_by_due_product_and_current_month(self):
        self.login()
        current_due = date.today().replace(day=15)
        previous_due = (current_due - timedelta(days=40)).replace(day=15)
        next_due = (current_due + timedelta(days=40)).replace(day=15)
        with self.app.app_context():
            Entrega.query.update({Entrega.arquivada_historico: True}, synchronize_session=False)
            cliente = Cliente(codigo="DASH-VCT", nome="Cliente Vencimento")
            db.session.add(cliente)
            db.session.flush()
            produto_vct10 = Produto(
                codigo="DASH-VCT10",
                nome="UNM CARTA COB PJ CP VCT 10",
                cliente_id=cliente.id,
            )
            produto_vct20 = Produto(
                codigo="DASH-VCT20",
                nome="UNM CARTA COB PJ CP VCT 20",
                cliente_id=cliente.id,
            )
            db.session.add_all([produto_vct10, produto_vct20])
            db.session.flush()

            edicoes = [
                (produto_vct10, current_due, "DASH-ED-CURRENT"),
                (produto_vct10, previous_due, "DASH-ED-PREVIOUS"),
                (produto_vct10, next_due, "DASH-ED-NEXT"),
                (produto_vct20, current_due, "DASH-ED-OTHER-PRODUCT"),
            ]
            for produto, vencimento, codigo in edicoes:
                edicao = Edicao(
                    produto_id=produto.id,
                    codigo=codigo,
                    nome=codigo,
                    data_movimento=vencimento,
                    data_vencimento=vencimento,
                    ativa=True,
                )
                db.session.add(edicao)
                db.session.flush()
                db.session.add(
                    Entrega(
                        codigo_entrega=f"{codigo}-AR",
                        codigo_barras=f"{codigo}-BR",
                        cliente_id=None,
                        produto_id=produto.id,
                        edicao_id=edicao.id,
                        data_movimento=vencimento,
                        data_vencimento=None,
                    )
                )
            db.session.commit()
            produto_vct10_id = produto_vct10.id

        selected = self.client.get(f"/?vencimento_id={produto_vct10_id}")
        self.assertEqual(selected.status_code, 200)
        self.assertIn(b"UNM CARTA COB PJ CP VCT 10", selected.data)
        self.assertIn(b"<span>A.R.s ativos no m\xc3\xaas</span><strong>1</strong>", selected.data)
        self.assertIn(b"<span>Cliente Vencimento</span><strong>1</strong>", selected.data)

        all_vencimentos = self.client.get("/")
        self.assertIn(b"<span>A.R.s ativos no m\xc3\xaas</span><strong>2</strong>", all_vencimentos.data)

    def test_dashboard_includes_vila_rica_products_and_filters_current_month(self):
        self.login()
        current_due = date.today().replace(day=15)
        previous_due = (current_due - timedelta(days=40)).replace(day=15)
        next_due = (current_due + timedelta(days=40)).replace(day=15)
        with self.app.app_context():
            Entrega.query.update({Entrega.arquivada_historico: True}, synchronize_session=False)
            produto = Produto.query.filter_by(codigo="VR-01").one()
            produto_id = produto.id
            for vencimento, codigo in [
                (current_due, "VR-DASH-CURRENT"),
                (previous_due, "VR-DASH-PREVIOUS"),
                (next_due, "VR-DASH-NEXT"),
            ]:
                edicao = Edicao(
                    produto_id=produto_id,
                    codigo=codigo,
                    nome=codigo,
                    data_movimento=vencimento,
                    data_vencimento=vencimento,
                    ativa=True,
                )
                db.session.add(edicao)
                db.session.flush()
                db.session.add(
                    Entrega(
                        codigo_entrega=f"{codigo}-AR",
                        codigo_barras=f"{codigo}-BR",
                        produto_id=produto_id,
                        edicao_id=edicao.id,
                        data_movimento=vencimento,
                    )
                )
            db.session.commit()

        response = self.client.get(f"/?vencimento_id={produto_id}")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"CD Atlantic Ville", response.data)
        self.assertIn(b"CD Rosangela Carvalho", response.data)
        self.assertIn(b"Vila Rica - Entrega urgente", response.data)
        self.assertIn(b"<span>A.R.s ativos no m\xc3\xaas</span><strong>1</strong>", response.data)
        self.assertIn(b"<span>Vila Rica Adm de Condominios</span><strong>1</strong>", response.data)

    def test_barcode_parser_and_svg(self):
        parsed = parse_bulk_codes("fm001\n FM002 , fm001; FM003\n\nfm002")
        self.assertEqual(parsed["codes"], ["FM001", "FM002", "FM003"])
        self.assertEqual(parsed["duplicates_removed"], 2)
        svg = str(render_barcode_svg("FM000100001BR"))
        self.assertIn("<svg", svg)
        self.assertIn("FM000100001BR", svg)

    def test_cep_coverage_lookup(self):
        with self.app.app_context():
            self.assertEqual(clean_cep("44001-120"), "44001120")
            cov = lookup_cep_coverage("44001-120")
            self.assertIsNotNone(cov)
            self.assertEqual(cov.roteiro, "FSA-01")
            self.assertIsNone(lookup_cep_coverage("99999-999"))

    def test_cadastros_routes_and_crud(self):
        self.login()
        # Listagem de cadastros
        for url in [
            "/cadastro/clientes",
            "/cadastro/produtos",
            "/cadastro/destinatarios",
            "/cadastro/entregas",
            "/cadastro/insumos",
            "/cadastro/distribuidores",
            "/cadastro/entregadores",
            "/cadastro/faixas-cep",
            "/cadastro/transportadoras",
            "/cadastro/modalidades",
            "/cadastro/ciclos-de-vida",
            "/cadastro/estrutura-relacionamento",
        ]:
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, f"Falha na rota {url}")

        # Criar cliente
        r = self.client.post(
            "/cadastro/clientes/salvar",
            data={"codigo": "999", "nome": "Cliente Teste Log", "ativo": "1"},
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Cliente Teste Log", r.data)

        # Criar entrega completa
        r = self.client.post(
            "/cadastro/entregas/nova",
            data={
                "codigo_barras": "FM999999999BR",
                "destinatario_nome": "Destinatario Teste",
                "cep": "44001-120",
                "endereco": "Rua Teste",
                "data_movimento": "2026-11-26",
            },
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"FM999999999BR", r.data)
        with self.app.app_context():
            ent_created = Entrega.query.filter_by(codigo_barras="FM999999999BR").first()
            self.assertIsNotNone(ent_created)
            self.assertEqual(ent_created.roteiro, "FSA-01")
        r_form_ar = self.client.get("/cadastro/ar")
        self.assertEqual(r_form_ar.status_code, 200)
        self.assertNotIn(b'name="roteiro"', r_form_ar.data)

        # Cadastro de A.R (/cadastro/ar) começa com Produto vazio até escolher o Cliente
        r_ar_get = self.client.get("/cadastro/ar")
        self.assertEqual(r_ar_get.status_code, 200)
        self.assertIn(b"Cadastro de A.R", r_ar_get.data)
        self.assertIn(b'name="lote_recebido"', r_ar_get.data)
        self.assertNotIn(b'name="lote_id"', r_ar_get.data)
        self.assertNotIn(b"UNM Carta Cob PF CP VCT 01", r_ar_get.data)
        self.assertNotIn(b"CD Diplomata", r_ar_get.data)

        r_empty_api = self.client.get("/cadastro/api/produtos-edicoes")
        self.assertEqual(r_empty_api.get_json()["produtos"], [])

        # API dinâmica Cliente -> Produtos de União Médica e Vila Rica
        with self.app.app_context():
            unm = Cliente.query.filter_by(codigo="70").first()
            vr = Cliente.query.filter_by(codigo="21").first()
            unm_id, vr_id = unm.id, vr.id

        r_unm_api = self.client.get(f"/cadastro/api/produtos-edicoes?cliente_id={unm_id}")
        unm_names = [p["nome"] for p in r_unm_api.get_json()["produtos"]]
        self.assertIn("UNM Carta Cob PF CP VCT 01", unm_names)
        self.assertIn("UNM Carta Cob PJ CP VCT 30", unm_names)

        r_vr_api = self.client.get(f"/cadastro/api/produtos-edicoes?cliente_id={vr_id}")
        self.assertEqual(r_vr_api.status_code, 200)
        vr_names = [p["nome"] for p in r_vr_api.get_json()["produtos"]]
        self.assertIn("CD Diplomata", vr_names)
        self.assertIn("Vila Rica - Entrega urgente", vr_names)

        r_ar = self.client.post(
            "/cadastro/ar",
            data={
                "identificacao": "0228170",
                "codigo_barras": "UN000001256698BR",
                "destinatario_nome": "DARCI DIAS DOS SANTOS",
                "cep": "44010-540",
                "endereco": "RUA GENERAL PEDRA",
                "numero": "36",
                "bairro": "CENTRO",
                "cidade": "FEIRA DE SANTANA",
                "estado": "BA",
                "telefone": "991983208",
                "lote_recebido": "24548",
                "data_movimento": "2026-11-30",
            },
            follow_redirects=True,
        )
        self.assertEqual(r_ar.status_code, 200)
        self.assertIn(b"UN000001256698BR", r_ar.data)
        self.assertIn(b"Imprimir A.R", r_ar.data)
        for legacy_marker in [
            b"Movimenta\xc3\xa7\xc3\xa3o do Documento",
            b"Digitaliza\xc3\xa7\xc3\xa3o",
            b"Mapa",
            b"Lan\xc3\xa7amentos",
            b"Situa\xc3\xa7\xc3\xa3o da Encomenda",
            b"Dt. Coleta Ponta:",
            b"Base Respons\xc3\xa1vel:",
            b"Procon?:",
        ]:
            self.assertIn(legacy_marker, r_ar.data)

        with self.app.app_context():
            ent_ar = Entrega.query.filter_by(codigo_barras="UN000001256698BR").first()
            self.assertIsNotNone(ent_ar)
            eid_ar = ent_ar.id
            self.assertEqual(ent_ar.lote_recebido, "24548")
            self.assertIsNone(ent_ar.lote_id)
        self.assertIn(b"<span class=\"legacy-lbl\">Lote:</span> <span class=\"legacy-val\">24548</span>", r_ar.data)
        self.assertIn(b"<span class=\"legacy-lbl\">Lote de Baixa:</span> <span class=\"legacy-val\"></span>", r_ar.data)

        r_imp = self.client.get(f"/consulta/entregas/{eid_ar}/imprimir-ar")
        self.assertEqual(r_imp.status_code, 200)
        self.assertIn(b"AVISO DE RECEBIMENTO - A.R.", r_imp.data)
        self.assertIn(b"DARCI DIAS DOS SANTOS", r_imp.data)

        # Lookup de CEP deve retornar endereco, bairro, cidade e estado
        r_cep = self.client.get("/cadastro/api/cep/44010540")
        self.assertEqual(r_cep.status_code, 200)
        cep_json = r_cep.get_json()
        self.assertTrue(cep_json["found"])
        self.assertEqual(cep_json["endereco"], "RUA GENERAL PEDRA")
        self.assertEqual(cep_json["bairro"], "CENTRO")
        self.assertEqual(cep_json["cidade"], "FEIRA DE SANTANA")
        self.assertEqual(cep_json["estado"], "BA")

        # Somente código
        r = self.client.post(
            "/cadastro/entregas/somente-codigo",
            data={
                "codigos": "FM888001BR\nFM888002BR\nFM888001BR",
                "pre_nota": "1",
                "data_movimento": "2026-11-26",
            },
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"2 entrega(s) criada(s)", r.data)

    def test_operacao_coleta_listas_baixa_lotes_cobertura(self):
        self.login()
        # Coleta individual JSON
        r = self.client.post(
            "/operacao/coleta/bipar",
            json={"codigo": "FM000100005BR"},
        )
        self.assertEqual(r.status_code, 200)
        payload = r.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["entrega"]["status_label"], "Coletada")

        # Lista de Entregues (motorista + ARs via Leitura de Documentos)
        r = self.client.post(
            "/operacao/listas",
            data={"entregador_id": "1"},
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Leitura de Documentos", r.data)

        with self.app.app_context():
            ultima_lista = Lista.query.order_by(Lista.id.desc()).first()
            lid = ultima_lista.id

        # Regra 1: A.R NÃO cadastrado não pode entrar em lista (mesmo enviando cadastrar_ao_ler=True)
        r_unreg = self.client.post(
            f"/operacao/listas/{lid}/ler",
            json={"codigo": "AR777000111BR", "cadastrar_ao_ler": True},
        )
        self.assertEqual(r_unreg.status_code, 200)
        data_unreg = r_unreg.get_json()
        self.assertFalse(data_unreg["ok"])
        self.assertEqual(data_unreg["total_documentos"], 0)
        self.assertEqual(len(data_unreg["errors"]), 1)
        self.assertIn("não cadastrado", data_unreg["errors"][0]["motivo"])

        # Cadastrar o A.R AR777000111BR primeiro -> agora pode entrar na lista
        r_cad_ar = self.client.post(
            "/cadastro/ar",
            data={
                "codigo_barras": "AR777000111BR",
                "destinatario_nome": "Destinatário Cadastrado",
                "cep": "44001-120",
                "data_movimento": "2026-11-30",
            },
            follow_redirects=True,
        )
        self.assertEqual(r_cad_ar.status_code, 200)

        r_ler = self.client.post(
            f"/operacao/listas/{lid}/ler",
            json={"codigo": "AR777000111BR"},
        )
        self.assertEqual(r_ler.status_code, 200)
        data_ler = r_ler.get_json()
        self.assertTrue(data_ler["ok"])
        self.assertEqual(data_ler["total_documentos"], 1)

        # Ler código duplicado retorna em errors
        r_dup = self.client.post(
            f"/operacao/listas/{lid}/ler",
            json={"codigo": "AR777000111BR"},
        )
        self.assertFalse(r_dup.get_json()["ok"])
        self.assertEqual(len(r_dup.get_json()["errors"]), 1)

        # Também adiciona FM000100005BR e FM000100008BR na lista lid (ainda ABERTA)
        r_ler_fms = self.client.post(
            f"/operacao/listas/{lid}/ler",
            json={"codigo": "FM000100005BR\nFM000100008BR"},
        )
        self.assertTrue(r_ler_fms.get_json()["ok"])

        r_print = self.client.get(f"/operacao/listas/{lid}?print=1")
        self.assertEqual(r_print.status_code, 200)
        self.assertIn(b"@page { size: A4 portrait", r_print.data)
        for report_label in [
            b"Lista de Entrega",
            b"Resumido",
            b"Detalhado",
            b"Entregues",
            b"Devolvidos",
            b"N\xc3\xa3o Visitados",
            b"Destinat\xc3\xa1rio Cadastrado",
            b"Entregador (Sa\xc3\xadda)",
            b"Entregador (Retorno)",
        ]:
            self.assertIn(report_label, r_print.data)
        self.assertNotIn(b"Leitura de Documentos", r_print.data)
        r_print_summary = self.client.get(f"/operacao/listas/{lid}?print=1&modo=resumo")
        self.assertIn(b"Resumido", r_print_summary.data)
        self.assertNotIn(b"Detalhado", r_print_summary.data)
        self.assertIn(b"Resumo + Detalhe", r_print_summary.data)

        with self.app.app_context():
            lista = db.session.get(Lista, lid)
            motorista_novo = Entregador.query.filter(Entregador.id != lista.entregador_id).first()
            motorista_novo_id = motorista_novo.id
            itens_ids = [item.entrega_id for item in lista.itens]
        r_trocar_motorista = self.client.post(
            f"/operacao/listas/{lid}/trocar-motorista",
            data={"entregador_id": str(motorista_novo_id)},
            follow_redirects=True,
        )
        self.assertEqual(r_trocar_motorista.status_code, 200)
        self.assertIn(b"Motorista da lista", r_trocar_motorista.data)
        with self.app.app_context():
            lista_atualizada = db.session.get(Lista, lid)
            self.assertEqual(lista_atualizada.entregador_id, motorista_novo_id)
            self.assertEqual(lista_atualizada.distribuidor_id, lista_atualizada.entregador.distribuidor_id)
            for entrega_id in itens_ids:
                entrega = db.session.get(Entrega, entrega_id)
                self.assertEqual(entrega.entregador_id, motorista_novo_id)
                self.assertEqual(entrega.distribuidor_id, lista_atualizada.distribuidor_id)

        # Link no nome do motorista na listagem
        r_list = self.client.get("/operacao/listas")
        self.assertIn(f'/operacao/listas/{lid}'.encode(), r_list.data)
        self.assertIn(b'Trocar motorista', r_list.data)

        # Listas automáticas
        r = self.client.post(
            "/operacao/listas/automaticas",
            data={"agrupar_por": "roteiro", "status_origem": "COLETADA"},
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"lista(s) autom", r.data)

        # Baixa de entrega (sem opções Pendente e Custódia, com select Complemento e Lotes de Baixa FAST000547)
        r_bx_get = self.client.get("/operacao/baixa")
        self.assertEqual(r_bx_get.status_code, 200)
        self.assertNotIn(b'value="PENDENTE"', r_bx_get.data)
        self.assertNotIn(b'value="CUSTODIA"', r_bx_get.data)
        self.assertNotIn(b'name="recebedor_nome"', r_bx_get.data)
        self.assertNotIn(b'name="recebedor_doc"', r_bx_get.data)
        self.assertIn(b">Complemento<", r_bx_get.data)
        self.assertIn(b"AREA DE RISCO", r_bx_get.data)
        self.assertIn(b"RECUSADO PELO PROPRIO", r_bx_get.data)
        self.assertIn(b"ROUBO", r_bx_get.data)
        self.assertIn(b"FAST000547", r_bx_get.data)
        self.assertIn(b"Lotes de Baixa", r_bx_get.data)
        self.assertIn(b"Novo Lote", r_bx_get.data)
        self.assertNotIn(b"For\xc3\xa7a Baixa Completa", r_bx_get.data)
        self.assertNotIn(b"For\xc3\xa7a Lote de Baixa", r_bx_get.data)
        self.assertNotIn(b"Confirmar Baixa", r_bx_get.data)
        self.assertNotIn(b'value="fechar_lote"', r_bx_get.data)
        self.assertNotIn(b"icons/lock.png", r_bx_get.data)

        with self.app.app_context():
            fast_lt = Lote.query.filter_by(codigo="FAST000547").first()
            self.assertIsNotNone(fast_lt)
            fast_lt_id = fast_lt.id

        # Regra 1 na baixa: A.R não cadastrado não pode receber baixa
        r_bx_unreg = self.client.post(
            "/operacao/baixa",
            data={
                "action": "baixar",
                "codigos": "NAOCAD999BR",
                "novo_status": "ENTREGUE",
                "lote_id": str(fast_lt_id),
            },
            follow_redirects=True,
        )
        self.assertIn(b"<strong>0</strong> atualiza", r_bx_unreg.data)
        self.assertIn(b"n\xc3\xa3o cadastrado", r_bx_unreg.data)

        # Regra 2 na baixa: A.R em lista ABERTA (não liberada) e A.R fora de lista NÃO podem receber baixa
        r_bx_unrel = self.client.post(
            "/operacao/baixa",
            data={
                "action": "baixar",
                "codigos": "FM000100005BR\nFM000100004BR",
                "novo_status": "ENTREGUE",
                "lote_id": str(fast_lt_id),
            },
            follow_redirects=True,
        )
        self.assertIn(b"<strong>0</strong> atualiza", r_bx_unrel.data)
        self.assertIn(b"ainda n\xc3\xa3o foi liberada", r_bx_unrel.data)

        # Agora LIBERA a lista lid
        r_lib = self.client.post(f"/operacao/listas/{lid}/status", follow_redirects=True)
        self.assertEqual(r_lib.status_code, 200)
        with self.app.app_context():
            lst_after = db.session.get(Lista, lid)
            self.assertEqual(lst_after.situacao, "LIBERADA")

        # Regra 3 na baixa: data_baixa anterior à data_cadastro NÃO pode dar baixa
        from datetime import date, timedelta
        ontem = (date.today() - timedelta(days=1)).isoformat()
        r_bx_dt = self.client.post(
            "/operacao/baixa",
            data={
                "action": "baixar",
                "codigos": "AR777000111BR",
                "novo_status": "ENTREGUE",
                "data_baixa": ontem,
                "lote_id": str(fast_lt_id),
            },
            follow_redirects=True,
        )
        self.assertIn(b"<strong>0</strong> atualiza", r_bx_dt.data)
        self.assertIn(b"anterior", r_bx_dt.data)

        # Baixa válida via bipar instantâneo (/operacao/baixa/bipar) como Entregue usando lote FAST000547
        r = self.client.post(
            "/operacao/baixa/bipar",
            json={
                "codigos": "FM000100005BR",
                "novo_status": "ENTREGUE",
                "lote_id": str(fast_lt_id),
                "recebedor_nome": "Porteiro Marcos",
            },
        )
        self.assertEqual(r.status_code, 200)
        bip_json = r.get_json()
        self.assertTrue(bip_json["ok"])
        self.assertEqual(bip_json["baixadas"], 1)

        # Baixa válida como Devolvida usando o mesmo lote FAST000547
        r_dev = self.client.post(
            "/operacao/baixa",
            data={
                "action": "baixar",
                "codigos": "FM000100008BR",
                "novo_status": "DEVOLVIDA",
                "lote_id": str(fast_lt_id),
                "motivo_ocorrencia": "AUSENTE",
            },
            follow_redirects=True,
        )
        self.assertEqual(r_dev.status_code, 200)
        self.assertIn(b"1 entrega(s) atualizada(s)", r_dev.data)

        with self.app.app_context():
            e_ent = Entrega.query.filter_by(codigo_barras="FM000100005BR").first()
            e_dev = Entrega.query.filter_by(codigo_barras="FM000100008BR").first()
            self.assertEqual(e_ent.lote_id, fast_lt_id)
            self.assertEqual(e_dev.lote_id, fast_lt_id)
            self.assertEqual(e_dev.status_codigo, "DEVOLVIDA")

        # Criar novo lote de baixa na própria tela
        r_nl = self.client.post(
            "/operacao/baixa",
            data={"action": "novo_lote"},
            follow_redirects=True,
        )
        self.assertEqual(r_nl.status_code, 200)
        self.assertIn(b"FAST000548", r_nl.data)

        # Análise de cobertura
        r = self.client.post(
            "/operacao/analise-cobertura",
            data={"ceps": "44001-120\n99999-000"},
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"FSA-01", r.data)
        self.assertIn(b"Sem Cobertura", r.data)

    def test_consulta_historico_e_cancelamento_auditado(self):
        self.login()
        # Busca no histórico integrado
        r = self.client.post(
            "/consulta/entregas",
            data={"cod_barras": "FM000100010BR", "nome": "nome-inexistente"},
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"FM000100010BR", r.data)
        for removed_filter in [
            b"Escopo (Hist\xc3\xb3rico Integrado)",
            b'name="cliente_id"',
            b'name="status_codigo"',
            b'name="dt_inicial"',
            b'name="dt_final"',
            b">Limpar<",
        ]:
            self.assertNotIn(removed_filter, r.data)
        self.assertIn(b'<form method="post" id="consultaEntregaForm"', r.data)
        self.assertIn(b"requestSubmit()", r.data)

        # Cancelamento auditado
        with self.app.app_context():
            ent = Entrega.query.filter_by(codigo_barras="FM000100008BR").first()
            eid = ent.id

        r = self.client.post(
            f"/consulta/entregas/{eid}/cancelar",
            data={"motivo": "Cancelamento teste unitario", "modo": "cancelar"},
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Cancelada", r.data)
        with self.app.app_context():
            log = AuditLog.query.filter_by(acao="ENTREGA_CANCELAR", entidade_id=str(eid)).first()
            self.assertIsNotNone(log)

        # Estorno de lançamento pelo X vermelho (reverte o cancelamento)
        with self.app.app_context():
            ev_cancel = EntregaEvento.query.filter_by(entrega_id=eid, status_codigo="CANCELADA").first()
            ev_cancel_id = ev_cancel.id
        r_est = self.client.post(
            f"/consulta/entregas/{eid}/lancamentos/{ev_cancel_id}/excluir",
            follow_redirects=True,
        )
        self.assertEqual(r_est.status_code, 200)
        with self.app.app_context():
            ent_after = db.session.get(Entrega, eid)
            self.assertEqual(ent_after.status_codigo, "ARQUIVO_LOGICO")

        # Upload externo de digitalização via API (sistema de scanner)
        import base64
        tiny_png = base64.b64encode(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR").decode()
        self.client.post("/auth/logout")
        r_api_dig = self.client.post(
            "/consulta/api/digitalizacao",
            headers={"X-API-Key": self.app.config["DIGITALIZACAO_API_KEY"]},
            json={
                "codigo_barras": "FM000100008BR",
                "nome_arquivo": "ar_escaneado.png",
                "imagem_base64": tiny_png,
            },
        )
        self.assertEqual(r_api_dig.status_code, 201)
        dig_json = r_api_dig.get_json()
        self.assertTrue(dig_json["ok"])
        self.login()
        r_dig_file = self.client.get(dig_json["arquivo_url"])
        self.assertEqual(r_dig_file.status_code, 200)
        r_dig_file.close()

    def test_relatorios_e_ars_etiquetas(self):
        self.login()
        urls = [
            "/relatorios/",
            "/relatorios/listas",
            "/relatorios/performance/situacao",
            "/relatorios/performance/prazo_pendencia",
            "/relatorios/performance/prazo_entrega",
            "/relatorios/performance/regioes",
            "/relatorios/performance/distribuidor",
            "/relatorios/performance/expedicao",
            "/relatorios/entregadores/pendencias",
            "/relatorios/entregadores/pendencias_cliente_produto",
            "/relatorios/movimentos/por_data",
            "/relatorios/movimentos/por_produtos",
            "/relatorios/movimentos/situacao",
            "/relatorios/movimentos/posicao_lotes",
            "/relatorios/movimentos/devolucoes",
            "/relatorios/movimentos/pendencias",
            "/relatorios/movimentos/cadastradas_dia",
            "/relatorios/movimentos/coletadas_dia",
            "/relatorios/sac",
            "/relatorios/outros/lotes_baixa",
            "/relatorios/outros/totalizacao_cidade",
            "/relatorios/ars-etiquetas/ars-movimento?visualizar=1&situacao=Todos&finalizado=Todos",
            "/relatorios/ars-etiquetas/etiquetas?visualizar=1&situacao=Todos&finalizado=Todos&imprimir_postagem=1",
        ]
        for url in urls:
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, f"Erro no relatório {url}")

        # ARs Avulsos
        r = self.client.post(
            "/relatorios/ars-etiquetas/ars-avulsos",
            data={"codigos": "FM000100001BR, CHV-UNIAO-002; FM000100001BR", "modelo_ar": "AR Padrão"},
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Duplicados removidos: <strong>1</strong>", r.data)
        self.assertIn(b"FM000100001BR", r.data)

        # Etiqueta Expedição
        r = self.client.post(
            "/relatorios/ars-etiquetas/etiqueta-expedicao",
            data={"codigo_barras": "FM000100004BR", "peso": "2.5", "volumes": "3"},
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Volume 1/3", r.data)
        self.assertIn(b"Volume 3/3", r.data)

    def test_seguranca_usuarios_e_restricao_acesso(self):
        self.login("ANA.SETUBAL", "fastmail123")
        r = self.client.get("/seguranca/usuarios")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"ANA.SETUBAL", r.data)

        r = self.client.get("/seguranca/auditoria")
        self.assertEqual(r.status_code, 200)

        # Troca para operador e valida 403 em /seguranca/usuarios
        self.client.post("/auth/logout")
        self.login("OPERADOR.FSA", "fastmail123")
        r = self.client.get("/seguranca/usuarios")
        self.assertEqual(r.status_code, 403)

    def test_sac_prestacao_insumos_postagem_e_exports(self):
        self.login("ANA.SETUBAL", "fastmail123")

        # SAC
        r = self.client.get("/sac")
        self.assertEqual(r.status_code, 200)
        r = self.client.post(
            "/sac",
            data={
                "action": "create",
                "codigo_busca": "FM000100001BR",
                "motivo": "Atraso na Entrega",
                "prioridade": "ALTA",
                "descricao": "Teste de abertura SAC",
            },
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"Protocolo SAC", r.data)

        # Entrega Insumo (verifica baixa de estoque)
        r = self.client.post(
            "/cadastro/entregas/insumos",
            data={"insumo_id": "1", "quantidade": "5", "distribuidor_id": "1", "destinatario_nome": "Unidade Teste"},
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"estoque atualizado", r.data)

        # Postagem AR
        r = self.client.post(
            "/operacao/postagem-ar",
            data={"codigo_entrega": "FM000100008BR", "codigo_postagem_ar": "AR999888777BR"},
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"AR999888777BR", r.data)

        # Prestação de contas
        r = self.client.post(
            "/operacao/prestacao-contas",
            data={"action": "create", "distribuidor_id": "1", "valor_por_entrega": "5.00"},
            follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"PC-", r.data)

        # Exportação CSV de Movimentos e Faixa de CEP
        r_csv = self.client.get("/relatorios/movimentos/por_data?export=csv")
        self.assertEqual(r_csv.status_code, 200)
        self.assertIn("text/csv", r_csv.content_type)

        r_fx = self.client.get("/cadastro/faixas-cep/1/exportar")
        self.assertEqual(r_fx.status_code, 200)
        self.assertIn(b"FSA-01", r_fx.data)


class EmptyConfig(TestConfig):
    SEED_DEMO_DATA = False


class EmptyDatabaseTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app(EmptyConfig)
        initialize_database(self.app)
        self.client = self.app.test_client()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()

    def test_empty_system_renders_cleanly(self):
        with self.app.app_context():
            self.assertEqual(Cliente.query.count(), 0)
            self.assertEqual(Entrega.query.count(), 0)
            self.assertEqual(Lista.query.count(), 0)
            self.assertEqual(Lote.query.count(), 0)
            self.assertEqual(Usuario.query.count(), 1)

        r = self.client.post(
            "/auth/login",
            data={"username": "ANA.SETUBAL", "password": "fastmail123"},
            follow_redirects=False,
        )
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers["Location"].endswith("/seguranca/mfa/ativar"))
        setup_page = self.client.get(r.headers["Location"])
        self.assertEqual(setup_page.status_code, 200)
        with self.app.app_context():
            admin = Usuario.query.filter_by(username="ANA.SETUBAL").one()
            secret = decrypt_totp_secret(admin.mfa_secret_encrypted)
        activation = self.client.post(
            "/seguranca/mfa/ativar",
            data={"code": generate_totp_code(secret)},
        )
        self.assertEqual(activation.status_code, 200)

        for url in [
            "/",
            "/cadastro/clientes",
            "/cadastro/produtos",
            "/cadastro/destinatarios",
            "/cadastro/entregas",
            "/cadastro/entregas/nova",
            "/cadastro/entregas/somente-codigo",
            "/cadastro/entregas/insumos",
            "/cadastro/insumos",
            "/cadastro/distribuidores",
            "/cadastro/entregadores",
            "/cadastro/faixas-cep",
            "/cadastro/transportadoras",
            "/cadastro/modalidades",
            "/cadastro/ciclos-de-vida",
            "/operacao/coleta",
            "/operacao/listas",
            "/operacao/baixa",
            "/operacao/lotes",
            "/operacao/prestacao-contas",
            "/operacao/postagem-ar",
            "/operacao/analise-cobertura",
            "/consulta/entregas",
            "/relatorios/",
            "/relatorios/performance/situacao",
            "/relatorios/movimentos/por_data",
            "/relatorios/ars-etiquetas/ars-movimento?visualizar=1",
            "/relatorios/ars-etiquetas/etiquetas?visualizar=1",
            "/sac",
            "/seguranca/usuarios",
            "/seguranca/auditoria",
        ]:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, f"Erro em base vazia na rota {url}")


class BackupRestoreTestCase(unittest.TestCase):
    def setUp(self):
        import tempfile

        from cryptography.fernet import Fernet

        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.key = Fernet.generate_key().decode("ascii")
        self.database = self.root / "source.sqlite"
        import sqlite3

        connection = sqlite3.connect(self.database)
        try:
            connection.execute("CREATE TABLE records (value TEXT NOT NULL)")
            connection.execute(
                "INSERT INTO records (value) VALUES (?)",
                ("private-recipient@example.test",),
            )
            connection.commit()
        finally:
            connection.close()
        self.uploads = self.root / "authorized-uploads"
        (self.uploads / "digitalizacoes").mkdir(parents=True)
        (self.uploads / "digitalizacoes" / "sample.txt").write_text(
            "authorized upload bytes", encoding="utf-8"
        )

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_backup_encrypts_and_restores_database_and_authorized_uploads(self):
        import io
        import json
        import os
        from contextlib import redirect_stdout

        from scripts.backup_restore import create_backup, main, restore_backup

        artifact = self.root / "backup.fmb"
        database_url = "sqlite:///" + self.database.as_posix()
        result = create_backup(database_url, artifact, self.key, self.uploads)
        encrypted = artifact.read_bytes()
        self.assertTrue(encrypted.startswith(b"FASTMAIL-BACKUP-V1\n"))
        self.assertNotIn(b"private-recipient@example.test", encrypted)
        self.assertNotIn(self.key.encode("ascii"), encrypted)
        self.assertNotIn("private-recipient@example.test", str(result))

        target = self.root / "isolated-restore"
        restored = restore_backup(artifact, target, self.key)
        self.assertEqual(restored["database_kind"], "sqlite")
        self.assertTrue(restored["database_restored"])
        self.assertGreaterEqual(restored["backup_age_seconds"], 0)
        import sqlite3

        connection = sqlite3.connect(target / "database.sqlite")
        try:
            row = connection.execute("SELECT value FROM records").fetchone()
        finally:
            connection.close()
        self.assertEqual(row[0], "private-recipient@example.test")
        self.assertEqual(
            (target / "uploads" / "digitalizacoes" / "sample.txt").read_text(
                encoding="utf-8"
            ),
            "authorized upload bytes",
        )
        self.assertNotIn("private-recipient@example.test", str(restored))

        cli_artifact = self.root / "cli-backup.fmb"
        cli_target = self.root / "cli-restore"
        output = io.StringIO()
        with patch.dict(
            os.environ,
            {
                "BACKUP_ENCRYPTION_KEY": self.key,
                "DATABASE_URL": database_url,
            },
        ):
            with redirect_stdout(output):
                self.assertEqual(
                    main(
                        [
                            "backup",
                            "--output",
                            str(cli_artifact),
                            "--uploads-dir",
                            str(self.uploads),
                        ]
                    ),
                    0,
                )
                self.assertEqual(
                    main(
                        [
                            "restore",
                            "--artifact",
                            str(cli_artifact),
                            "--target",
                            str(cli_target),
                        ]
                    ),
                    0,
                )
        self.assertNotIn("private-recipient@example.test", output.getvalue())
        self.assertNotIn(self.key, output.getvalue())
        self.assertTrue(json.loads(output.getvalue().splitlines()[0])["artifact_bytes"])
        self.assertTrue(json.loads(output.getvalue().splitlines()[1])["database_restored"])

    def test_restore_rejects_bad_key_path_traversal_and_nonempty_target(self):
        import io
        import json
        import zipfile

        from contextlib import redirect_stderr
        from cryptography.fernet import Fernet
        from scripts.backup_restore import (
            BackupError,
            main,
            restore_backup,
        )

        artifact = self.root / "backup.fmb"
        database_url = "sqlite:///" + self.database.as_posix()
        from scripts.backup_restore import create_backup

        create_backup(database_url, artifact, self.key)
        target = self.root / "bad-key-target"
        with self.assertRaisesRegex(BackupError, "Chave incorreta"):
            restore_backup(artifact, target, Fernet.generate_key().decode("ascii"))
        self.assertFalse(target.exists())

        malicious_archive = io.BytesIO()
        metadata = {
            "created_at": "2026-12-03T00:00:00+00:00",
            "database": "database.sqlite",
            "database_fingerprint": None,
            "database_kind": "sqlite",
            "format": 1,
        }
        with zipfile.ZipFile(malicious_archive, "w") as bundle:
            bundle.writestr("metadata.json", json.dumps(metadata))
            bundle.writestr("database.sqlite", b"SQLite snapshot")
            bundle.writestr("uploads/../../escape.txt", b"outside")
        malicious_path = self.root / "malicious.fmb"
        malicious_path.write_bytes(
            b"FASTMAIL-BACKUP-V1\n"
            + Fernet(self.key.encode("ascii")).encrypt(malicious_archive.getvalue())
        )
        escape = self.root / "escape.txt"
        malicious_target = self.root / "malicious-target"
        with self.assertRaisesRegex(BackupError, "caminhos"):
            restore_backup(malicious_path, malicious_target, self.key)
        self.assertFalse(escape.exists())
        self.assertFalse(malicious_target.exists())

        nonempty_target = self.root / "not-empty"
        nonempty_target.mkdir()
        sentinel = nonempty_target / "keep.txt"
        sentinel.write_text("unchanged", encoding="utf-8")
        with self.assertRaisesRegex(BackupError, "pasta nova"):
            restore_backup(artifact, nonempty_target, self.key)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "unchanged")

        captured = io.StringIO()
        with patch.dict("os.environ", {"BACKUP_ENCRYPTION_KEY": "wrong-key"}):
            with redirect_stderr(captured):
                exit_code = main(
                    [
                        "restore",
                        "--artifact",
                        str(artifact),
                        "--target",
                        str(self.root / "cli-target"),
                    ]
                )
        self.assertEqual(exit_code, 1)
        self.assertNotIn(self.key, captured.getvalue())
        self.assertNotIn("private-recipient@example.test", captured.getvalue())


if __name__ == "__main__":
    unittest.main()
