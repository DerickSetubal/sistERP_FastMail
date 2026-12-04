from __future__ import annotations

import json
from datetime import date, datetime

from flask import Blueprint, Response, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import case, func, or_

from fastmail.extensions import db
from fastmail.models import (
    AuditLog,
    Cliente,
    Distribuidor,
    Edicao,
    Entrega,
    EntregaEvento,
    Produto,
    SacOcorrencia,
    now_local,
)
from fastmail.services.audit import log_audit, parse_int
from fastmail.services.reports import scope_query

main_bp = Blueprint("main", __name__)
SAC_MOTIVOS = {
    "Reagendamento de Entrega",
    "Confirmação de Endereço",
    "Atraso na Entrega",
    "Solicitação de Comprovante / AR",
    "Avaria / Extravio",
    "Outros",
}


@main_bp.route("/privacidade")
def privacy_notice():
    return render_template(
        "main/privacy.html",
        privacy_contact_email=current_app.config["PRIVACY_CONTACT_EMAIL"],
    )


@main_bp.route("/")
@login_required
def dashboard():
    today = date.today()
    month_start = today.replace(day=1)
    next_month_start = (
        date(today.year + 1, 1, 1)
        if today.month == 12
        else date(today.year, today.month + 1, 1)
    )
    due_date = func.coalesce(Entrega.data_vencimento, Edicao.data_vencimento)
    produtos_query = Produto.query.outerjoin(Cliente, Produto.cliente_id == Cliente.id).filter(
        Produto.ativo.is_(True),
        or_(Produto.nome.ilike("%VCT%"), Cliente.nome.ilike("%Vila Rica%")),
    )
    if not current_user.has_role("Administrador"):
        scoped_product_ids = (
            scope_query(Entrega.query, Entrega)
            .with_entities(Entrega.produto_id)
            .filter(Entrega.produto_id.is_not(None))
            .distinct()
            .statement
        )
        produtos_query = produtos_query.filter(Produto.id.in_(scoped_product_ids))
    produtos_vencimento = produtos_query.order_by(
        Cliente.nome.asc(), Produto.nome.asc()
    ).all()
    produtos_por_cliente = {}
    for produto in produtos_vencimento:
        cliente_nome = produto.cliente.nome if produto.cliente else "Sem cliente"
        produtos_por_cliente.setdefault(cliente_nome, []).append(produto)
    vencimento_id = parse_int(request.args.get("vencimento_id"))
    produto_selecionado = next(
        (produto for produto in produtos_vencimento if produto.id == vencimento_id),
        None,
    )
    if vencimento_id and not produto_selecionado:
        flash("O vencimento selecionado não foi encontrado.", "warning")
        return redirect(url_for("main.dashboard"))

    periodo_query = scope_query(Entrega.query, Entrega)
    scoped_delivery_ids = (
        scope_query(Entrega.query, Entrega).with_entities(Entrega.id).statement
    )
    agregados_query = db.session.query(
        func.coalesce(Entrega.cliente_id, Produto.cliente_id).label("cliente_id"),
        func.count(Entrega.id).label("total"),
        func.sum(case((Entrega.finalizado.is_(False), 1), else_=0)).label("pendentes"),
    ).outerjoin(Produto, Entrega.produto_id == Produto.id)
    if not current_user.has_role("Administrador"):
        agregados_query = agregados_query.filter(Entrega.id.in_(scoped_delivery_ids))

    periodo = (
        periodo_query.outerjoin(Edicao, Entrega.edicao_id == Edicao.id)
        .filter(
            Entrega.arquivada_historico.is_(False),
            due_date >= month_start,
            due_date < next_month_start,
        )
    )
    if produto_selecionado:
        periodo = periodo.filter(Entrega.produto_id == produto_selecionado.id)

    total_ativas = periodo.count()
    coletadas_hoje = periodo.filter(Entrega.data_coleta == today).count()
    entregues = periodo.filter(Entrega.status_codigo == "ENTREGUE").count()
    pendentes = periodo.filter(Entrega.finalizado.is_(False)).count()
    cliente_id_entrega = func.coalesce(Entrega.cliente_id, Produto.cliente_id)
    agregados_query = (
        agregados_query
        .outerjoin(Edicao, Entrega.edicao_id == Edicao.id)
        .filter(
            Entrega.arquivada_historico.is_(False),
            due_date >= month_start,
            due_date < next_month_start,
        )
    )
    if produto_selecionado:
        agregados_query = agregados_query.filter(Entrega.produto_id == produto_selecionado.id)
    agregados_cliente = (
        agregados_query
        .group_by(cliente_id_entrega)
        .subquery()
    )
    por_cliente_query = (
        db.session.query(
            Cliente.nome.label("cliente"),
            func.coalesce(agregados_cliente.c.total, 0).label("total"),
            func.coalesce(agregados_cliente.c.pendentes, 0).label("pendentes"),
        )
        .outerjoin(agregados_cliente, agregados_cliente.c.cliente_id == Cliente.id)
    )
    if not current_user.has_role("Administrador"):
        por_cliente_query = por_cliente_query.filter(
            agregados_cliente.c.cliente_id.is_not(None)
        )
    por_cliente = por_cliente_query.all()
    clientes = [
        {
            "nome": row.cliente,
            "total": int(row.total or 0),
            "pendentes": int(row.pendentes or 0),
        }
        for row in por_cliente
    ]
    sem_cliente = (
        periodo.outerjoin(Produto, Entrega.produto_id == Produto.id)
        .filter(Entrega.cliente_id.is_(None), Produto.cliente_id.is_(None))
    )
    sem_cliente_total = sem_cliente.count()
    if sem_cliente_total:
        clientes.append(
            {
                "nome": "Sem cliente",
                "total": sem_cliente_total,
                "pendentes": sem_cliente.filter(Entrega.finalizado.is_(False)).count(),
            }
        )

    entregas_por_cliente = sorted(clientes, key=lambda row: (-row["total"], row["nome"]))
    pendencias_por_cliente = sorted(
        clientes,
        key=lambda row: (-row["pendentes"], row["nome"]),
    )
    max_entregas = max((row["total"] for row in entregas_por_cliente), default=0)
    max_pendencias = max((row["pendentes"] for row in pendencias_por_cliente), default=0)
    for row in entregas_por_cliente:
        row["largura"] = round(row["total"] / max_entregas * 100, 1) if max_entregas else 0
    for row in pendencias_por_cliente:
        row["largura"] = round(row["pendentes"] / max_pendencias * 100, 1) if max_pendencias else 0

    return render_template(
        "main/dashboard.html",
        stats={
            "total_ativas": total_ativas,
            "coletadas_hoje": coletadas_hoje,
            "entregues": entregues,
            "pendentes": pendentes,
        },
        produtos_vencimento=produtos_vencimento,
        produtos_por_cliente=produtos_por_cliente,
        vencimento_id=vencimento_id,
        produto_selecionado=produto_selecionado,
        mes_label=today.strftime("%m/%Y"),
        entregas_por_cliente=entregas_por_cliente,
        pendencias_por_cliente=pendencias_por_cliente,
    )


@main_bp.route("/sac", methods=["GET", "POST"])
@login_required
def sac_index():
    if request.method == "POST":
        action = request.form.get("action") or "create"

        if action == "create":
            codigo_busca = (request.form.get("codigo_busca") or "").strip().upper()
            motivo = (request.form.get("motivo") or "").strip()
            prioridade = (request.form.get("prioridade") or "MEDIA").strip()
            descricao = (request.form.get("descricao") or "").strip()

            entrega = scope_query(Entrega.query, Entrega).filter(
                (Entrega.codigo_barras == codigo_busca)
                | (Entrega.codigo_entrega == codigo_busca)
                | (Entrega.chave == codigo_busca)
            ).first()

            if not entrega:
                flash("Entrega não encontrada no seu escopo para abertura de SAC.", "danger")
            elif motivo not in SAC_MOTIVOS:
                flash("Selecione um motivo válido para a ocorrência SAC.", "warning")
            else:
                proto = f"SAC-{datetime.now().strftime('%Y%m%d%H%M%S')}"
                occ = SacOcorrencia(
                    protocolo=proto,
                    entrega_id=entrega.id,
                    cliente_id=entrega.cliente_id,
                    motivo=motivo,
                    prioridade=prioridade,
                    status="ABERTO",
                    descricao=descricao,
                    responsavel=current_user.username,
                    aberto_por=current_user.username,
                )
                db.session.add(occ)
                db.session.add(
                    EntregaEvento(
                        entrega_id=entrega.id,
                        status_codigo=entrega.status_codigo,
                        status_label=entrega.status_label,
                        descricao=f"Ocorrência SAC {proto} aberta: {motivo}",
                        usuario_nome=current_user.username,
                    )
                )
                log_audit("SAC_ABRIR", "SacOcorrencia", f"Protocolo {proto} aberto para entrega {entrega.codigo_barras}", proto)
                db.session.commit()
                flash(f"Protocolo SAC {proto} registrado com sucesso!", "success")
                return redirect(url_for("main.sac_index"))

        elif action == "update":
            occ_id = parse_int(request.form.get("occ_id"))
            occ = SacOcorrencia.query.get(occ_id) if occ_id else None
            if occ and not scope_query(
                Entrega.query, Entrega
            ).filter_by(id=occ.entrega_id).first():
                occ = None
            if occ:
                occ.status = request.form.get("status") or occ.status
                occ.tratativa = (request.form.get("tratativa") or "").strip()
                occ.responsavel = current_user.username
                if occ.status == "RESOLVIDO" and not occ.resolvido_at:
                    occ.resolvido_at = now_local()
                log_audit("SAC_ATUALIZAR", "SacOcorrencia", f"Protocolo {occ.protocolo} atualizado para {occ.status}", occ.id)
                db.session.commit()
                flash(f"Protocolo {occ.protocolo} atualizado!", "success")
                return redirect(url_for("main.sac_index"))

    filters = (
        request.form
        if request.method == "POST" and request.form.get("action") == "search"
        else {}
    )
    status_f = (filters.get("status") or "").strip()
    q = (filters.get("q") or "").strip()

    scoped_delivery_ids = scope_query(Entrega.query, Entrega).with_entities(Entrega.id)
    query = SacOcorrencia.query.filter(SacOcorrencia.entrega_id.in_(scoped_delivery_ids))
    if status_f:
        query = query.filter(SacOcorrencia.status == status_f)
    if q:
        like = f"%{q}%"
        query = query.join(Entrega).filter(
            (SacOcorrencia.protocolo.ilike(like))
            | (SacOcorrencia.motivo.ilike(like))
            | (Entrega.codigo_barras.ilike(like))
            | (Entrega.destinatario_nome.ilike(like))
        )

    ocorrencias = query.order_by(SacOcorrencia.created_at.desc()).all()
    return render_template(
        "main/sac.html",
        ocorrencias=ocorrencias,
        status_f=status_f,
        q=q,
        prefill_codigo="",
    )


@main_bp.route("/backup-exportar", methods=["POST"])
@login_required
def backup_export():
    payload = {
        "exported_at": now_local().isoformat(),
        "exported_by": current_user.username,
        "clientes": [{"codigo": c.codigo, "nome": c.nome, "ativo": c.ativo} for c in Cliente.query.all()],
        "distribuidores": [{"codigo": d.codigo, "nome": d.nome, "cidade": d.cidade, "estado": d.estado} for d in Distribuidor.query.all()],
        "produtos": [{"codigo": p.codigo, "nome": p.nome, "cliente_id": p.cliente_id} for p in Produto.query.all()],
        "entregas": [
            {
                "codigo_entrega": e.codigo_entrega,
                "codigo_barras": e.codigo_barras,
                "chave": e.chave,
                "destinatario": e.destinatario_nome,
                "cep": e.cep,
                "cidade": e.cidade,
                "estado": e.estado,
                "status": e.status_label,
                "data_movimento": e.data_movimento.isoformat(),
                "arquivada_historico": e.arquivada_historico,
            }
            for e in Entrega.query.all()
        ],
    }
    data = json.dumps(payload, ensure_ascii=False, indent=2)
    log_audit(
        "BACKUP_EXPORTAR",
        "Sistema",
        "Exportação JSON completa autorizada.",
        detalhes={"resultado": "sucesso"},
        commit=True,
    )
    filename = f"fastmail_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    return Response(
        data,
        mimetype="application/json",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )
