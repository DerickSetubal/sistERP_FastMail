from __future__ import annotations

import hmac
import time
import uuid
from pathlib import Path

from flask import Flask, flash, g, jsonify, redirect, render_template, request, session, url_for
from flask_login import current_user, logout_user
from markupsafe import Markup, escape
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.middleware.proxy_fix import ProxyFix

from config import Config, validate_security_config
from fastmail.blueprints import get_active_distribuidor, register_role_policy
from fastmail.blueprints.auth import auth_bp
from fastmail.blueprints.cadastro import cadastro_bp
from fastmail.blueprints.consulta import consulta_bp
from fastmail.blueprints.main import main_bp
from fastmail.blueprints.operacao import operacao_bp
from fastmail.blueprints.relatorios import relatorios_bp
from fastmail.blueprints.seguranca import seguranca_bp
from fastmail.extensions import csrf, db, limiter, login_manager
from fastmail.models import Distribuidor, Usuario
from fastmail.seed import seed_database
from fastmail.services.audit import get_status_meta
from fastmail.services.barcode import render_barcode_svg
from fastmail.services.security import session_auth_fingerprint
from fastmail.security.logging import configure_sanitized_logging
from fastmail.security.alerts import init_alerts


def create_app(config_class: type[Config] = Config) -> Flask:
    app = Flask(__name__)
    app.config.from_object(config_class)
    validate_security_config(app.config)
    configure_sanitized_logging(app)
    security_alerts = init_alerts(app)

    @app.before_request
    def assign_request_id():
        g.request_id = uuid.uuid4().hex

    trusted_proxy_count = app.config["TRUSTED_PROXY_COUNT"]
    if trusted_proxy_count:
        app.wsgi_app = ProxyFix(
            app.wsgi_app,
            x_for=trusted_proxy_count,
            x_proto=trusted_proxy_count,
            x_host=trusted_proxy_count,
            x_port=trusted_proxy_count,
            x_prefix=trusted_proxy_count,
        )

    # Garante que a pasta instance exista para SQLite em desenvolvimento
    Path(app.instance_path).mkdir(parents=True, exist_ok=True)

    db.init_app(app)
    login_manager.init_app(app)
    limiter.init_app(app)

    @login_manager.user_loader
    def load_user(user_id: str):
        if user_id and user_id.isdigit():
            user = db.session.get(Usuario, int(user_id))
            if not user or not user.is_active:
                session.clear()
                return None
            fingerprint = session.get("_session_auth_fingerprint")
            if not fingerprint or not hmac.compare_digest(
                str(fingerprint), session_auth_fingerprint(user)
            ):
                session.clear()
                return None
            return user
        return None

    @app.before_request
    def enforce_session_lifetime():
        if not current_user.is_authenticated:
            return None

        now = time.time()
        created_at = session.get("_session_created_at")
        last_seen = session.get("_session_last_seen")
        idle_timeout = app.config["SESSION_IDLE_TIMEOUT_SECONDS"]
        absolute_timeout = app.config["SESSION_ABSOLUTE_TIMEOUT_SECONDS"]
        if (
            not isinstance(created_at, (int, float))
            or not isinstance(last_seen, (int, float))
            or now - last_seen >= idle_timeout
            or now - created_at >= absolute_timeout
        ):
            logout_user()
            session.clear()
            flash("Sua sessão expirou. Faça login novamente.", "warning")
            return redirect(url_for("auth.login"))

        session["_session_last_seen"] = now
        return None

    # Blueprints
    app.register_blueprint(auth_bp)
    app.register_blueprint(main_bp)
    app.register_blueprint(cadastro_bp)
    app.register_blueprint(operacao_bp)
    app.register_blueprint(consulta_bp)
    app.register_blueprint(relatorios_bp)
    app.register_blueprint(seguranca_bp)
    register_role_policy(app)

    @app.before_request
    def require_privileged_mfa_enrollment():
        if (
            current_user.is_authenticated
            and current_user.has_role("Administrador")
            and not current_user.mfa_enabled
            and request.endpoint
            not in {
                "auth.logout",
                "healthz",
                "seguranca.mfa_activate",
                "static",
            }
        ):
            return redirect(url_for("seguranca.mfa_activate"))

    csrf.init_app(app)

    @app.get("/healthz")
    def healthz():
        try:
            with db.engine.connect() as connection:
                connection.execute(text("SELECT 1"))
        except SQLAlchemyError:
            app.logger.warning("Health check failed")
            security_alerts.notify_throttled("database_unavailable")
            return jsonify({"status": "unavailable"}), 503
        return jsonify({"status": "ok"}), 200

    @app.after_request
    def alert_on_security_status(response):
        security_alerts.observe_status(response.status_code)
        return response

    @app.after_request
    def prevent_mfa_secret_caching(response):
        if request.endpoint in {"auth.mfa_verify", "seguranca.mfa_activate"}:
            response.headers["Cache-Control"] = "no-store"
            response.headers["Pragma"] = "no-cache"
        return response

    app.jinja_env.globals["get_status_meta"] = get_status_meta
    app.jinja_env.globals["render_barcode_svg"] = render_barcode_svg

    def icon_img(name: str, alt: str = "", size: int = 16) -> Markup:
        src = url_for("static", filename=f"img/icons/{name}.png")
        aria = ' aria-hidden="true"' if not alt else ""
        return Markup(
            f'<img src="{escape(src)}" alt="{escape(alt)}" width="{int(size)}" height="{int(size)}" '
            f'class="fm-icon" style="width:{int(size)}px;height:{int(size)}px;"{aria}>'
        )

    app.jinja_env.globals["icon_img"] = icon_img

    @app.context_processor
    def inject_globals():
        active_dist = get_active_distribuidor()
        distribuidores_nav = []
        if current_user.is_authenticated:
            distribuidores_query = Distribuidor.query.filter_by(ativo=True)
            if not current_user.has_role("Administrador"):
                if current_user.distribuidor_id is not None:
                    distribuidores_query = distribuidores_query.filter(
                        Distribuidor.id == current_user.distribuidor_id
                    )
                else:
                    distribuidores_query = distribuidores_query.filter(False)
            distribuidores_nav = distribuidores_query.order_by(
                Distribuidor.nome.asc()
            ).all()
        return {
            "active_distribuidor": active_dist,
            "distribuidores_nav": distribuidores_nav,
            "company_name": app.config.get("COMPANY_NAME", "Fast Mail"),
        }

    @app.errorhandler(403)
    def forbidden(e):
        if request.endpoint == "consulta.api_digitalizacao_upload":
            return jsonify({"ok": False, "error": "Acesso negado."}), 403
        return render_template("errors/403.html"), 403

    @app.errorhandler(404)
    def not_found(e):
        if request.endpoint == "consulta.api_digitalizacao_upload":
            return jsonify({"ok": False, "error": "Recurso não encontrado."}), 404
        return render_template("errors/404.html"), 404

    @app.errorhandler(400)
    def bad_request(e):
        if request.endpoint == "consulta.api_digitalizacao_upload":
            return jsonify({"ok": False, "error": "Requisição inválida."}), 400
        return render_template("errors/400.html"), 400

    @app.errorhandler(500)
    def internal_server_error(e):
        request_id = getattr(g, "request_id", "unavailable")
        if isinstance(getattr(e, "original_exception", None), SQLAlchemyError):
            security_alerts.notify_throttled("database_unavailable")
        app.logger.error("Request failed. status=500 request_id=%s", request_id)
        if request.endpoint == "consulta.api_digitalizacao_upload":
            return jsonify(
                {"ok": False, "error": "Erro interno.", "request_id": request_id}
            ), 500
        return render_template(
            "errors/500.html", request_id=request_id
        ), 500

    @app.errorhandler(429)
    def rate_limit_exceeded(error):
        response = error.get_response()
        retry_after = response.headers.get("Retry-After")
        if request.endpoint == "consulta.api_digitalizacao_upload":
            response = jsonify({"ok": False, "error": "rate_limited"})
        else:
            response = app.make_response(render_template("errors/429.html"))
        response.status_code = 429
        if retry_after:
            response.headers["Retry-After"] = retry_after
        return response

    @app.errorhandler(413)
    def request_entity_too_large(error):
        if request.endpoint == "consulta.api_digitalizacao_upload":
            return jsonify({"ok": False, "error": "file_too_large"}), 413
        return render_template("errors/413.html"), 413

    @app.after_request
    def apply_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault(
            "Referrer-Policy", "strict-origin-when-cross-origin"
        )
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; base-uri 'self'; frame-ancestors 'none'; "
            "object-src 'none'; form-action 'self'; "
            "script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; font-src 'self' data:; "
            "connect-src 'self'",
        )
        if app.config["ENABLE_HSTS"] and request.is_secure:
            response.headers["Strict-Transport-Security"] = (
                f"max-age={app.config['HSTS_MAX_AGE_SECONDS']}"
            )
        return response

    @app.cli.command("init-db")
    def init_db_cmd():
        """Aplica as migrations e inicializa o acesso administrativo."""
        from alembic import command
        from alembic.config import Config as AlembicConfig

        alembic_config = AlembicConfig(
            str(Path(__file__).resolve().parents[1] / "alembic.ini")
        )
        with db.engine.begin() as connection:
            alembic_config.attributes["connection"] = connection
            command.upgrade(alembic_config, "head")
        seed_database(
            include_demo=app.config.get("SEED_DEMO_DATA", False),
            initial_admin_password=app.config.get("INITIAL_ADMIN_PASSWORD"),
            demo_user_password=app.config.get("DEMO_USER_PASSWORD"),
            testing=app.config.get("TESTING", False),
        )
        print("Migrations aplicadas e banco inicializado.")

    return app
