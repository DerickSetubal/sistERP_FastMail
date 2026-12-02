from __future__ import annotations

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from fastmail.blueprints import next_numeric_code, role_required
from fastmail.extensions import db
from fastmail.models import AuditLog, Cliente, Distribuidor, Perfil, Usuario
from fastmail.services.audit import log_audit, parse_int
from fastmail.services.security import password_policy_error

seguranca_bp = Blueprint("seguranca", __name__, url_prefix="/seguranca")


@seguranca_bp.route("/usuarios", methods=["GET", "POST"])
@login_required
@role_required("Administrador")
def usuarios():
    if request.method == "POST":
        uid = parse_int(request.form.get("id"))
        username = (request.form.get("username") or "").strip().upper()
        nome_completo = (request.form.get("nome_completo") or "").strip()
        senha = request.form.get("password") or ""

        if not username or not nome_completo:
            flash("Informe o usuário (login) e o nome completo.", "warning")
            return redirect(url_for("seguranca.usuarios"))

        dup = Usuario.query.filter(db.func.upper(Usuario.username) == username, Usuario.id != (uid or 0)).first()
        if dup:
            flash(f"Já existe um usuário com o login '{username}'.", "danger")
            return redirect(url_for("seguranca.usuarios"))

        if not uid and not senha:
            flash("Informe uma senha para o novo usuário.", "warning")
            return redirect(url_for("seguranca.usuarios"))
        if senha and (policy_error := password_policy_error(senha)) is not None:
            flash(policy_error, "warning")
            return redirect(url_for("seguranca.usuarios"))

        if uid:
            u = Usuario.query.get_or_404(uid)
            acao = "USUARIO_EDITAR"
        else:
            u = Usuario()
            u.codigo = (request.form.get("codigo") or "").strip() or next_numeric_code(Usuario)
            db.session.add(u)
            acao = "USUARIO_CRIAR"

        u.username = username
        u.nome_completo = nome_completo
        u.email = (request.form.get("email") or "").strip()
        u.perfil_id = parse_int(request.form.get("perfil_id")) or 1
        u.distribuidor_id = parse_int(request.form.get("distribuidor_id"))
        u.cliente_id = parse_int(request.form.get("cliente_id"))
        u.ativo = request.form.get("ativo") == "1"
        if senha:
            u.set_password(senha)

        db.session.flush()
        log_audit(acao, "Usuario", f"Usuário {u.codigo} - {u.username} salvo ({u.perfil.nome if u.perfil else ''})", u.id)
        db.session.commit()
        flash(f"Usuário '{u.username}' salvo com sucesso!", "success")
        return redirect(url_for("seguranca.usuarios"))

    distribuidor_id = parse_int(request.args.get("distribuidor_id"))
    cliente_id = parse_int(request.args.get("cliente_id"))
    usuario_q = (request.args.get("usuario") or "").strip()
    ativo_param = request.args.get("ativo", "1")

    query = Usuario.query
    if distribuidor_id:
        query = query.filter(Usuario.distribuidor_id == distribuidor_id)
    if cliente_id:
        query = query.filter(Usuario.cliente_id == cliente_id)
    if usuario_q:
        like = f"%{usuario_q}%"
        query = query.filter((Usuario.username.ilike(like)) | (Usuario.nome_completo.ilike(like)))
    if ativo_param == "1":
        query = query.filter(Usuario.ativo.is_(True))
    elif ativo_param == "0":
        query = query.filter(Usuario.ativo.is_(False))

    return render_template(
        "seguranca/usuarios.html",
        usuarios=query.order_by(Usuario.username.asc()).all(),
        distribuidores=Distribuidor.query.filter_by(ativo=True).order_by(Distribuidor.nome.asc()).all(),
        clientes=Cliente.query.filter_by(ativo=True).order_by(Cliente.nome.asc()).all(),
        perfis=Perfil.query.order_by(Perfil.nome.asc()).all(),
        filtro={
            "distribuidor_id": distribuidor_id,
            "cliente_id": cliente_id,
            "usuario": usuario_q,
            "ativo": ativo_param,
        },
    )


@seguranca_bp.route("/usuarios/<int:uid>/toggle", methods=["POST"])
@login_required
@role_required("Administrador")
def usuario_toggle(uid: int):
    u = Usuario.query.get_or_404(uid)
    if u.id == current_user.id:
        flash("Você não pode inativar o próprio usuário logado.", "warning")
        return redirect(url_for("seguranca.usuarios"))
    u.ativo = not u.ativo
    estado = "ativado" if u.ativo else "inativado"
    log_audit("USUARIO_STATUS", "Usuario", f"Usuário {u.username} {estado}", u.id, commit=True)
    flash(f"Usuário '{u.username}' {estado}.", "info")
    return redirect(url_for("seguranca.usuarios"))


@seguranca_bp.route("/perfis")
@login_required
@role_required("Administrador")
def perfis():
    return render_template("seguranca/perfis.html", perfis=Perfil.query.order_by(Perfil.id.asc()).all())


@seguranca_bp.route("/auditoria")
@login_required
@role_required("Administrador")
def auditoria():
    usuario = (request.args.get("usuario") or "").strip()
    entidade = (request.args.get("entidade") or "").strip()
    acao = (request.args.get("acao") or "").strip()

    query = AuditLog.query
    if usuario:
        query = query.filter(AuditLog.usuario_nome.ilike(f"%{usuario}%"))
    if entidade:
        query = query.filter(AuditLog.entidade == entidade)
    if acao:
        query = query.filter(AuditLog.acao.ilike(f"%{acao}%"))

    logs = query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(150).all()
    entidades = [r[0] for r in db.session.query(AuditLog.entidade).distinct().order_by(AuditLog.entidade.asc()).all()]
    return render_template(
        "seguranca/auditoria.html",
        logs=logs,
        entidades=entidades,
        filtro={"usuario": usuario, "entidade": entidade, "acao": acao},
    )
