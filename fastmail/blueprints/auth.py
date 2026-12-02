from __future__ import annotations

import time
from urllib.parse import urlsplit

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user

from fastmail.extensions import db, limiter
from fastmail.models import Distribuidor, Usuario, now_local
from fastmail.services.audit import log_audit, parse_int
from fastmail.services.security import password_policy_error, session_auth_fingerprint

auth_bp = Blueprint("auth", __name__, url_prefix="/auth")


def _safe_next_url(target: str | None) -> str | None:
    if not target or target != target.strip() or "\\" in target:
        return None
    if any(ord(char) < 32 for char in target):
        return None

    try:
        parsed = urlsplit(target)
    except ValueError:
        return None
    if parsed.scheme or parsed.netloc or not parsed.path.startswith("/"):
        return None
    if target.startswith("//") or parsed.path.startswith("//"):
        return None
    return target


def _default_redirect_for_user(user: Usuario) -> str:
    if user.perfil and user.perfil.nome == "Atendimento SAC":
        return url_for("main.sac_index")
    if user.perfil and user.perfil.nome == "Conferente / Baixa":
        return url_for("operacao.listas")
    return url_for("main.dashboard")


@auth_bp.route("/login", methods=["GET", "POST"])
@limiter.limit(lambda: current_app.config["LOGIN_RATE_LIMIT"], methods=["POST"])
def login():
    if current_user.is_authenticated:
        return redirect(_default_redirect_for_user(current_user))

    if request.method == "POST":
        username = (request.form.get("username") or "").strip().upper()
        password = request.form.get("password") or ""
        user = Usuario.query.filter(db.func.upper(Usuario.username) == username).first()

        if not user or not user.check_password(password):
            flash("Usuário ou senha inválidos. Verifique suas credenciais.", "danger")
            return render_template("auth/login.html")

        if not user.ativo:
            flash("Este usuário está inativo. Contate o administrador.", "warning")
            return render_template("auth/login.html")

        csrf_token = session.get("csrf_token")
        session.clear()
        if csrf_token:
            session["csrf_token"] = csrf_token
        login_user(user)
        session.permanent = True
        now = time.time()
        session["_session_created_at"] = now
        session["_session_last_seen"] = now
        session["_session_auth_fingerprint"] = session_auth_fingerprint(user)
        user.last_login = now_local()
        if user.distribuidor_id:
            session["active_distribuidor_id"] = user.distribuidor_id
        log_audit("LOGIN", "Usuario", f"Login realizado por {user.username}", user.id)
        db.session.commit()
        flash(f"Bem-vindo(a) ao Fast Mail, {user.nome_completo}!", "success")
        next_url = _safe_next_url(request.args.get("next"))
        return redirect(next_url or _default_redirect_for_user(user))

    return render_template("auth/login.html")


@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    log_audit("LOGOUT", "Usuario", f"Logout de {current_user.username}", current_user.id, commit=True)
    logout_user()
    session.clear()
    flash("Sessão encerrada com segurança.", "info")
    return redirect(url_for("auth.login"))


@auth_bp.route("/alterar-senha", methods=["GET", "POST"])
@login_required
def change_password():
    if request.method == "POST":
        atual = request.form.get("senha_atual") or ""
        nova = request.form.get("nova_senha") or ""
        confirma = request.form.get("confirmar_senha") or ""

        if not current_user.check_password(atual):
            flash("A senha atual informada está incorreta.", "danger")
        elif (policy_error := password_policy_error(nova)) is not None:
            flash(policy_error, "warning")
        elif current_user.check_password(nova):
            flash("A nova senha deve ser diferente da senha atual.", "warning")
        elif nova != confirma:
            flash("A confirmação da nova senha não confere.", "warning")
        else:
            current_user.set_password(nova)
            log_audit("ALTERAR_SENHA", "Usuario", f"Senha alterada pelo usuário {current_user.username}", current_user.id)
            db.session.commit()
            logout_user()
            session.clear()
            flash("Senha atualizada. Entre novamente com a nova senha.", "success")
            return redirect(url_for("auth.login"))

    return render_template("auth/change_password.html")


@auth_bp.route("/trocar-escopo", methods=["POST"])
@login_required
def switch_scope():
    dist_id = parse_int(request.form.get("distribuidor_id"))
    dist = db.session.get(Distribuidor, dist_id) if dist_id else None
    if dist and dist.ativo:
        if not current_user.has_role("Administrador") and dist.id != current_user.distribuidor_id:
            abort(403)
        session["active_distribuidor_id"] = dist.id
        flash(f"Escopo ativo alterado para: {dist.nome}.", "info")
    return redirect(request.referrer or _default_redirect_for_user(current_user))
