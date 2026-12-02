from __future__ import annotations

from functools import wraps

from flask import abort, flash, redirect, request, session, url_for
from flask_login import current_user

from fastmail.extensions import db
from fastmail.models import Distribuidor, Entrega, EntregaDigitalizacao, Lista


def _record_is_in_user_scope() -> bool:
    if current_user.has_role("Administrador"):
        return True

    view_args = request.view_args or {}
    record = None
    if "eid" in view_args:
        record = db.session.get(Entrega, view_args["eid"])
    elif "lid" in view_args:
        record = db.session.get(Lista, view_args["lid"])
    elif "did" in view_args and request.endpoint in {
        "consulta.digitalizacao_arquivo",
        "consulta.digitalizacao_excluir",
    }:
        digitalizacao = db.session.get(EntregaDigitalizacao, view_args["did"])
        record = digitalizacao.entrega if digitalizacao else None

    if record is None:
        return True
    return record.distribuidor_id == current_user.distribuidor_id


def register_role_policy(app):
    @app.before_request
    def enforce_role_policy():
        endpoint = request.endpoint or ""
        if not current_user.is_authenticated or endpoint == "consulta.api_digitalizacao_upload":
            return None
        if not _record_is_in_user_scope():
            abort(403)

        roles = None
        if endpoint == "main.backup_export":
            roles = ("Administrador",)
        elif endpoint == "main.sac_index":
            roles = ("Administrador", "Operador Logístico", "Atendimento SAC")
        elif endpoint == "main.dashboard":
            roles = ("Administrador", "Operador Logístico")
        elif endpoint == "auth.switch_scope":
            roles = ("Administrador", "Operador Logístico", "Conferente / Baixa")
        elif endpoint.startswith("seguranca."):
            roles = ("Administrador",)
        elif endpoint.startswith("cadastro."):
            roles = ("Administrador", "Operador Logístico")
        elif endpoint.startswith("operacao."):
            roles = ("Administrador", "Operador Logístico", "Conferente / Baixa")
        elif endpoint.startswith("consulta."):
            if request.method in {"GET", "HEAD", "OPTIONS"}:
                roles = (
                    "Administrador",
                    "Operador Logístico",
                    "Atendimento SAC",
                    "Conferente / Baixa",
                )
            else:
                roles = ("Administrador", "Operador Logístico")
        elif endpoint == "relatorios.relatorio_sac":
            roles = ("Administrador", "Operador Logístico", "Atendimento SAC")
        elif endpoint.startswith("relatorios."):
            roles = ("Administrador", "Operador Logístico")

        if roles and not current_user.has_role(*roles):
            if endpoint == "main.backup_export":
                from fastmail.services.audit import log_audit

                log_audit(
                    "BACKUP_EXPORTAR_NEGADO",
                    "Sistema",
                    "Exportação completa negada por falta de permissão.",
                    detalhes={"resultado": "negado"},
                    commit=True,
                )
            abort(403)


def role_required(*roles: str):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not current_user.is_authenticated:
                return redirect(url_for("auth.login"))
            if roles and not current_user.has_role(*roles):
                flash("Você não possui permissão para acessar esta funcionalidade.", "danger")
                return abort(403)
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def get_active_distribuidor() -> Distribuidor | None:
    dist_id = session.get("active_distribuidor_id")
    if dist_id:
        dist = db.session.get(Distribuidor, dist_id)
        if dist and dist.ativo:
            return dist
    if current_user.is_authenticated and current_user.distribuidor:
        return current_user.distribuidor
    return Distribuidor.query.filter_by(ativo=True).order_by(Distribuidor.id.asc()).first()


def next_numeric_code(model_cls, field_name: str = "codigo", start: int = 1) -> str:
    rows = model_cls.query.all()
    max_val = start - 1
    for r in rows:
        raw = str(getattr(r, field_name, "") or "").strip()
        if raw.isdigit():
            max_val = max(max_val, int(raw))
    return str(max_val + 1)
