from __future__ import annotations

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required

from fastmail.blueprints import next_numeric_code, role_required
from fastmail.extensions import db
from fastmail.models import AuditLog, Cliente, Distribuidor, Perfil, Usuario, now_local
from fastmail.services.audit import log_audit, parse_int
from fastmail.services.mfa import (
    decrypt_totp_secret,
    encrypt_totp_secret,
    generate_recovery_codes,
    generate_totp_secret,
    local_qr_svg_base64,
    totp_uri,
    verify_totp_code,
)
from fastmail.services.security import password_policy_error, session_auth_fingerprint

seguranca_bp = Blueprint("seguranca", __name__, url_prefix="/seguranca")


@seguranca_bp.route("/mfa/ativar", methods=["GET", "POST"])
@login_required
@role_required("Administrador")
def mfa_activate():
    if current_user.mfa_enabled:
        return redirect(url_for("main.dashboard"))

    if not current_user.mfa_secret_encrypted:
        current_user.mfa_secret_encrypted = encrypt_totp_secret(
            generate_totp_secret()
        )
        db.session.commit()

    secret = decrypt_totp_secret(current_user.mfa_secret_encrypted)
    if request.method == "POST":
        counter = verify_totp_code(secret, (request.form.get("code") or "").strip())
        if counter is None:
            flash("Código inválido. Confirme o código no aplicativo autenticador.", "danger")
        else:
            recovery_codes, recovery_hashes = generate_recovery_codes()
            current_user.mfa_enabled = True
            current_user.mfa_recovery_codes_hash = recovery_hashes
            current_user.mfa_enrolled_at = now_local()
            current_user.mfa_last_counter = counter
            current_user.auth_version += 1
            log_audit(
                "MFA_ENROLL",
                "Usuario",
                "Autenticação multifator ativada",
                current_user.id,
            )
            db.session.commit()
            session["_session_auth_fingerprint"] = session_auth_fingerprint(
                current_user
            )
            return render_template(
                "seguranca/mfa_ativar.html",
                recovery_codes=recovery_codes,
            )

    uri = totp_uri(secret, current_user.username)
    return render_template(
        "seguranca/mfa_ativar.html",
        secret=secret,
        otpauth_uri=uri,
        qr_svg_base64=local_qr_svg_base64(uri),
        recovery_codes=None,
    )


@seguranca_bp.route("/usuarios/<int:uid>/mfa/reset", methods=["POST"])
@login_required
@role_required("Administrador")
def mfa_reset(uid: int):
    user = Usuario.query.get_or_404(uid)
    if user.id == current_user.id:
        abort(403)

    user.mfa_enabled = False
    user.mfa_secret_encrypted = None
    user.mfa_recovery_codes_hash = None
    user.mfa_enrolled_at = None
    user.mfa_last_counter = None
    user.auth_version += 1
    log_audit(
        "MFA_RESET",
        "Usuario",
        "Autenticação multifator reiniciada",
        user.id,
    )
    db.session.commit()
    flash("MFA reiniciado. O usuário deverá configurá-lo novamente.", "info")
    return redirect(url_for("seguranca.usuarios"))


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
