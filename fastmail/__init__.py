from __future__ import annotations

from pathlib import Path

from flask import Flask, render_template, url_for
from markupsafe import Markup, escape
from sqlalchemy import inspect, text

from config import Config, validate_security_config
from fastmail.blueprints import get_active_distribuidor, register_role_policy
from fastmail.blueprints.auth import auth_bp
from fastmail.blueprints.cadastro import cadastro_bp
from fastmail.blueprints.consulta import consulta_bp
from fastmail.blueprints.main import main_bp
from fastmail.blueprints.operacao import operacao_bp
from fastmail.blueprints.relatorios import relatorios_bp
from fastmail.blueprints.seguranca import seguranca_bp
from fastmail.extensions import csrf, db, login_manager
from fastmail.models import Distribuidor, Usuario
from fastmail.seed import seed_database
from fastmail.services.audit import get_status_meta
from fastmail.services.barcode import render_barcode_svg


def create_app(config_class: type[Config] = Config) -> Flask:
    app = Flask(__name__)
    app.config.from_object(config_class)
    validate_security_config(app.config)

    # Garante que a pasta instance exista para SQLite em desenvolvimento
    Path(app.instance_path).mkdir(parents=True, exist_ok=True)

    db.init_app(app)
    login_manager.init_app(app)

    @login_manager.user_loader
    def load_user(user_id: str):
        if user_id and user_id.isdigit():
            return db.session.get(Usuario, int(user_id))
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
    csrf.init_app(app)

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
        distribuidores_nav = Distribuidor.query.filter_by(ativo=True).order_by(Distribuidor.nome.asc()).all()
        return {
            "active_distribuidor": active_dist,
            "distribuidores_nav": distribuidores_nav,
            "company_name": app.config.get("COMPANY_NAME", "Fast Mail"),
        }

    @app.errorhandler(403)
    def forbidden(e):
        return render_template("errors/403.html"), 403

    @app.errorhandler(404)
    def not_found(e):
        return render_template("errors/404.html"), 404

    with app.app_context():
        db.create_all()
        entrega_columns = {column["name"] for column in inspect(db.engine).get_columns("entregas")}
        if "lote_recebido" not in entrega_columns:
            with db.engine.begin() as connection:
                connection.execute(
                    text(
                        "ALTER TABLE entregas "
                        "ADD COLUMN lote_recebido VARCHAR(60) NOT NULL DEFAULT ''"
                    )
                )
        seed_database(
            include_demo=app.config.get("SEED_DEMO_DATA", False),
            initial_admin_password=app.config.get("INITIAL_ADMIN_PASSWORD"),
            demo_user_password=app.config.get("DEMO_USER_PASSWORD"),
            testing=app.config.get("TESTING", False),
        )

    @app.cli.command("init-db")
    def init_db_cmd():
        """Cria todas as tabelas e inicializa acesso administrativo."""
        db.create_all()
        seed_database(
            include_demo=app.config.get("SEED_DEMO_DATA", False),
            initial_admin_password=app.config.get("INITIAL_ADMIN_PASSWORD"),
            demo_user_password=app.config.get("DEMO_USER_PASSWORD"),
            testing=app.config.get("TESTING", False),
        )
        print("Banco de dados inicializado com sucesso.")

    return app
