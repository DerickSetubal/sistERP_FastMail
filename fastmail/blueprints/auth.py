from __future__ import annotations

from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user

from fastmail.extensions import db
from fastmail.models import Distribuidor, Usuario, now_local
from fastmail.services.audit import log_audit, parse_int

auth_bp = Blueprint("auth", __name__, url_prefix="/auth")


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("main.dashboard"))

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

        login_user(user)
        user.last_login = now_local()
        if user.distribuidor_id:
            session["active_distribuidor_id"] = user.distribuidor_id
        log_audit("LOGIN", "Usuario", f"Login realizado por {user.username}", user.id)
        db.session.commit()
        flash(f"Bem-vindo(a) ao Fast Mail, {user.nome_completo}!", "success")
        next_url = request.args.get("next")
        return redirect(next_url or url_for("main.dashboard"))

    return render_template("auth/login.html")


@auth_bp.route("/logout", methods=["POST", "GET"])
@login_required
def logout():
    log_audit("LOGOUT", "Usuario", f"Logout de {current_user.username}", current_user.id, commit=True)
    logout_user()
    session.pop("active_distribuidor_id", None)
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
        elif len(nova) < 6:
            flash("A nova senha deve ter no mínimo 6 caracteres.", "warning")
        elif nova != confirma:
            flash("A confirmação da nova senha não confere.", "warning")
        else:
            current_user.set_password(nova)
            log_audit("ALTERAR_SENHA", "Usuario", f"Senha alterada pelo usuário {current_user.username}", current_user.id)
            db.session.commit()
            flash("Senha atualizada com sucesso!", "success")
            return redirect(url_for("main.dashboard"))

    return render_template("auth/change_password.html")


@auth_bp.route("/trocar-escopo", methods=["POST"])
@login_required
def switch_scope():
    dist_id = parse_int(request.form.get("distribuidor_id"))
    dist = Distribuidor.query.get(dist_id) if dist_id else None
    if dist and dist.ativo:
        session["active_distribuidor_id"] = dist.id
        flash(f"Escopo ativo alterado para: {dist.nome}.", "info")
    return redirect(request.referrer or url_for("main.dashboard"))
