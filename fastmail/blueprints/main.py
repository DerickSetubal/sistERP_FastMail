from __future__ import annotations

import json
from datetime import date, datetime

from flask import Blueprint, Response, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from fastmail.extensions import db
from fastmail.models import (
    AuditLog,
    Cliente,
    Distribuidor,
    Entrega,
    EntregaEvento,
    Lista,
    Lote,
    Produto,
    SacOcorrencia,
    now_local,
)
from fastmail.services.audit import log_audit, parse_int

main_bp = Blueprint("main", __name__)


@main_bp.route("/")
@login_required
def dashboard():
    today = date.today()
    ativas = Entrega.query.filter(Entrega.arquivada_historico.is_(False))

    total_ativas = ativas.count()
    cadastradas_hoje = ativas.filter(Entrega.data_cadastro == today).count()
    coletadas_hoje = ativas.filter(Entrega.data_coleta == today).count()
    em_rota = ativas.filter(Entrega.status_codigo.in_(["COLETADA", "EM_ROTA", "POSTADA"])).count()
    entregues = ativas.filter(Entrega.status_codigo == "ENTREGUE").count()
    pendentes = ativas.filter(Entrega.status_codigo.in_(["PENDENTE", "CUSTODIA"])).count()
    devolvidas = ativas.filter(Entrega.status_codigo == "DEVOLVIDA").count()

    sac_abertos = SacOcorrencia.query.filter(SacOcorrencia.status != "RESOLVIDO").count()
    listas_abertas = Lista.query.filter(Lista.situacao == "ABERTA").count()
    lotes_abertos = Lote.query.filter(Lote.situacao != "FECHADO").count()

    ultimas_entregas = ativas.order_by(Entrega.updated_at.desc(), Entrega.id.desc()).limit(8).all()
    ultimos_eventos = EntregaEvento.query.order_by(EntregaEvento.created_at.desc(), EntregaEvento.id.desc()).limit(8).all()

    return render_template(
        "main/dashboard.html",
        stats={
            "total_ativas": total_ativas,
            "cadastradas_hoje": cadastradas_hoje,
            "coletadas_hoje": coletadas_hoje,
            "em_rota": em_rota,
            "entregues": entregues,
            "pendentes": pendentes,
            "devolvidas": devolvidas,
            "sac_abertos": sac_abertos,
            "listas_abertas": listas_abertas,
            "lotes_abertos": lotes_abertos,
            "clientes_ativos": Cliente.query.filter_by(ativo=True).count(),
            "produtos_ativos": Produto.query.filter_by(ativo=True).count(),
        },
        ultimas_entregas=ultimas_entregas,
        ultimos_eventos=ultimos_eventos,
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

            entrega = Entrega.query.filter(
                (Entrega.codigo_barras == codigo_busca)
                | (Entrega.codigo_entrega == codigo_busca)
                | (Entrega.chave == codigo_busca)
            ).first()

            if not entrega:
                flash(f"Entrega '{codigo_busca}' não encontrada para abertura de SAC.", "danger")
            elif not motivo:
                flash("Informe o motivo da ocorrência SAC.", "warning")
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

    status_f = (request.args.get("status") or "").strip()
    q = (request.args.get("q") or "").strip()

    query = SacOcorrencia.query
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
    prefill_codigo = request.args.get("codigo", "")
    return render_template(
        "main/sac.html",
        ocorrencias=ocorrencias,
        status_f=status_f,
        q=q,
        prefill_codigo=prefill_codigo,
    )


@main_bp.route("/backup-exportar")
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
    log_audit("BACKUP_EXPORTAR", "Sistema", "Exportação JSON completa realizada", commit=True)
    data = json.dumps(payload, ensure_ascii=False, indent=2)
    filename = f"fastmail_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    return Response(
        data,
        mimetype="application/json",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )
