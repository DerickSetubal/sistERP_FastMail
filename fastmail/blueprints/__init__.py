from __future__ import annotations

from functools import wraps

from flask import abort, flash, redirect, session, url_for
from flask_login import current_user

from fastmail.extensions import db
from fastmail.models import Distribuidor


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
