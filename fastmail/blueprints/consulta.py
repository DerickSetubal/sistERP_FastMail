from __future__ import annotations

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from fastmail.blueprints import role_required
from fastmail.extensions import db
from fastmail.models import AuditLog, Cliente, Entrega, EntregaEvento, Produto
from fastmail.services.audit import get_status_meta, log_audit, parse_date, parse_int

consulta_bp = Blueprint("consulta", __name__, url_prefix="/consulta")


@consulta_bp.route("/entregas")
@login_required
def entregas():
    cod_entrega = (request.args.get("cod_entrega") or "").strip()
    cod_barras = (request.args.get("cod_barras") or "").strip().upper()
    nome = (request.args.get("nome") or "").strip()
    chave = (request.args.get("chave") or "").strip().upper()
    escopo = request.args.get("escopo", "ativas")  # ativas | historico | todas
    cliente_id = parse_int(request.args.get("cliente_id"))
    status_cod = (request.args.get("status_codigo") or "").strip().upper()
    dt_ini = parse_date(request.args.get("dt_inicial"))
    dt_fim = parse_date(request.args.get("dt_final"))

    query = Entrega.query
    if escopo == "ativas":
        query = query.filter(Entrega.arquivada_historico.is_(False))
    elif escopo == "historico":
        query = query.filter(Entrega.arquivada_historico.is_(True))

    if cod_entrega:
        query = query.filter(Entrega.codigo_entrega.ilike(f"%{cod_entrega}%"))
    if cod_barras:
        query = query.filter(Entrega.codigo_barras.ilike(f"%{cod_barras}%"))
    if nome:
        query = query.filter(Entrega.destinatario_nome.ilike(f"%{nome}%"))
    if chave:
        query = query.filter(Entrega.chave.ilike(f"%{chave}%"))
    if cliente_id:
        query = query.filter(Entrega.cliente_id == cliente_id)
    if status_cod:
        query = query.filter(Entrega.status_codigo == status_cod)
    if dt_ini:
        query = query.filter(Entrega.data_movimento >= dt_ini)
    if dt_fim:
        query = query.filter(Entrega.data_movimento <= dt_fim)

    page = parse_int(request.args.get("page"), 1) or 1
    pagination = query.order_by(Entrega.id.desc()).paginate(page=page, per_page=25, error_out=False)

    # Se busca exata por código de barras retornar 1 resultado único, usuário pode ver ou clicar direto
    return render_template(
        "consulta/entregas.html",
        entregas=pagination.items,
        pagination=pagination,
        clientes=Cliente.query.filter_by(ativo=True).order_by(Cliente.nome.asc()).all(),
        filtro={
            "cod_entrega": cod_entrega,
            "cod_barras": cod_barras,
            "nome": nome,
            "chave": chave,
            "escopo": escopo,
            "cliente_id": cliente_id,
            "status_codigo": status_cod,
            "dt_inicial": request.args.get("dt_inicial", ""),
            "dt_final": request.args.get("dt_final", ""),
        },
    )


@consulta_bp.route("/entregas/<int:eid>")
@login_required
def entrega_detalhe(eid: int):
    ent = Entrega.query.get_or_404(eid)
    auditoria = (
        AuditLog.query.filter_by(entidade="Entrega", entidade_id=str(ent.id))
        .order_by(AuditLog.created_at.desc())
        .all()
    )
    return render_template("consulta/entrega_detalhe.html", entrega=ent, auditoria=auditoria)


@consulta_bp.route("/entregas/<int:eid>/evento", methods=["POST"])
@login_required
def entrega_registrar_evento(eid: int):
    ent = Entrega.query.get_or_404(eid)
    novo_status = (request.form.get("status_codigo") or ent.status_codigo).strip().upper()
    descricao = (request.form.get("descricao") or "").strip()
    st_lbl, _, st_fin = get_status_meta(novo_status)

    anterior = ent.status_label
    ent.status_codigo = novo_status
    ent.status_label = st_lbl
    ent.finalizado = st_fin
    if descricao and novo_status in ("PENDENTE", "DEVOLVIDA", "CANCELADA"):
        ent.motivo_ocorrencia = descricao

    db.session.add(
        EntregaEvento(
            entrega_id=ent.id,
            status_codigo=novo_status,
            status_label=st_lbl,
            descricao=descricao or f"Atualização manual de '{anterior}' para '{st_lbl}'",
            local=ent.cidade,
            usuario_nome=current_user.username,
        )
    )
    log_audit(
        "ENTREGA_STATUS",
        "Entrega",
        f"Entrega {ent.codigo_barras}: '{anterior}' -> '{st_lbl}'",
        ent.id,
        detalhes={"antes": anterior, "depois": st_lbl, "obs": descricao},
    )
    db.session.commit()
    flash(f"Situação da entrega atualizada para '{st_lbl}'.", "success")
    return redirect(url_for("consulta.entrega_detalhe", eid=ent.id))


@consulta_bp.route("/entregas/<int:eid>/arquivar", methods=["POST"])
@login_required
def entrega_arquivar(eid: int):
    ent = Entrega.query.get_or_404(eid)
    ent.arquivada_historico = not ent.arquivada_historico
    acao = "ENTREGA_ARQUIVAR" if ent.arquivada_historico else "ENTREGA_RESTAURAR"
    msg = "movida para o Histórico/Backup" if ent.arquivada_historico else "restaurada para Ativas"
    log_audit(acao, "Entrega", f"Entrega {ent.codigo_barras} {msg}", ent.id, commit=True)
    flash(f"Entrega {ent.codigo_barras} {msg}.", "info")
    return redirect(url_for("consulta.entrega_detalhe", eid=ent.id))


@consulta_bp.route("/entregas/<int:eid>/cancelar", methods=["POST"])
@login_required
@role_required("Administrador", "Operador Logístico")
def entrega_cancelar(eid: int):
    ent = Entrega.query.get_or_404(eid)
    motivo = (request.form.get("motivo") or "").strip()
    modo = request.form.get("modo") or "cancelar"  # cancelar | excluir

    if not motivo:
        flash("É obrigatório informar o motivo para cancelar ou excluir uma entrega (trilha de auditoria).", "warning")
        return redirect(url_for("consulta.entrega_detalhe", eid=ent.id))

    if modo == "excluir" and current_user.has_role("Administrador"):
        cod = ent.codigo_barras
        log_audit(
            "ENTREGA_EXCLUIR",
            "Entrega",
            f"Exclusão definitiva da entrega {cod} — Motivo: {motivo}",
            ent.id,
            detalhes={"codigo_entrega": ent.codigo_entrega, "codigo_barras": cod, "motivo": motivo},
        )
        db.session.delete(ent)
        db.session.commit()
        flash(f"Entrega {cod} excluída definitivamente com registro em auditoria.", "success")
        return redirect(url_for("consulta.entregas"))

    ent.status_codigo = "CANCELADA"
    ent.status_label = "Cancelada"
    ent.finalizado = True
    ent.motivo_ocorrencia = motivo
    db.session.add(
        EntregaEvento(
            entrega_id=ent.id,
            status_codigo="CANCELADA",
            status_label="Cancelada",
            descricao=f"Cancelamento auditado: {motivo}",
            usuario_nome=current_user.username,
        )
    )
    log_audit(
        "ENTREGA_CANCELAR",
        "Entrega",
        f"Entrega {ent.codigo_barras} cancelada — Motivo: {motivo}",
        ent.id,
        detalhes={"motivo": motivo},
    )
    db.session.commit()
    flash(f"Entrega {ent.codigo_barras} cancelada e registrada na trilha de auditoria.", "success")
    return redirect(url_for("consulta.entrega_detalhe", eid=ent.id))
