from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime

from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from fastmail.blueprints import get_active_distribuidor, next_numeric_code
from fastmail.extensions import db
from fastmail.models import (
    Cliente,
    Distribuidor,
    Entrega,
    EntregaEvento,
    Entregador,
    FaixaCep,
    Lista,
    ListaItem,
    Lote,
    PrestacaoContas,
    Produto,
    Transportadora,
    now_local,
)
from fastmail.services.audit import get_status_meta, log_audit, parse_date, parse_float, parse_int
from fastmail.services.barcode import parse_bulk_codes
from fastmail.services.coverage import clean_cep, format_cep, lookup_cep_coverage
from fastmail.services.reports import scope_query

operacao_bp = Blueprint("operacao", __name__, url_prefix="/operacao")

LISTA_TIPOS = [
    ("REMESSA", "Remessa"),
    ("ENTREGA", "Entrega"),
    ("POSTAGEM", "Postagem"),
    ("DEVOLUCAO", "Devolução"),
    ("CUSTODIA", "Custódia"),
    ("TELEMARKETING", "Telemarketing"),
    ("ARS", "ARs"),
    ("AUTOMATICA", "Listas Automáticas"),
]

STATUS_LISTA_MAP = {
    "REMESSA": "EM_ROTA",
    "ENTREGA": "EM_ROTA",
    "POSTAGEM": "POSTADA",
    "DEVOLUCAO": "DEVOLVIDA",
    "CUSTODIA": "CUSTODIA",
    "TELEMARKETING": "PENDENTE",
    "ARS": "POSTADA",
    "AUTOMATICA": "EM_ROTA",
}


# =====================================================================
# COLETA INDIVIDUAL (OTIMIZADA PARA LEITOR DE CÓDIGO DE BARRAS)
# =====================================================================
@operacao_bp.route("/coleta")
@login_required
def coleta_individual():
    today = date.today()
    ativos = scope_query(
        Entrega.query.filter(Entrega.arquivada_historico.is_(False)),
        Entrega,
    )
    stats = {
        "coletadas_hoje": ativos.filter(Entrega.data_coleta == today).count(),
        "aguardando_coleta": ativos.filter(Entrega.status_codigo.in_(["ARQUIVO_LOGICO", "PRE_NOTA", "CADASTRADA"])).count(),
        "em_rota": ativos.filter(Entrega.status_codigo == "EM_ROTA").count(),
    }
    ultimas_coletas = (
        ativos.filter(Entrega.data_coleta.isnot(None))
        .order_by(Entrega.updated_at.desc(), Entrega.id.desc())
        .limit(12)
        .all()
    )
    active_dist = get_active_distribuidor()
    distribuidores = Distribuidor.query.filter_by(ativo=True)
    if not current_user.has_role("Administrador"):
        distribuidores = distribuidores.filter(
            Distribuidor.id == current_user.distribuidor_id
        )
    return render_template(
        "operacao/coleta.html",
        stats=stats,
        ultimas_coletas=ultimas_coletas,
        distribuidores=distribuidores.order_by(Distribuidor.nome.asc()).all(),
        entregadores=scope_query(
            Entregador.query.filter_by(ativo=True),
            Entregador,
        ).order_by(Entregador.nome.asc()).all(),
        clientes=Cliente.query.filter_by(ativo=True).order_by(Cliente.nome.asc()).all(),
        active_dist_id=active_dist.id if active_dist else None,
        hoje=today.isoformat(),
    )


@operacao_bp.route("/coleta/bipar", methods=["POST"])
@login_required
def coleta_bipar():
    payload = request.get_json(silent=True) or request.form
    codigo = (payload.get("codigo") or "").strip().upper()
    distribuidor_id = parse_int(payload.get("distribuidor_id"))
    entregador_id = parse_int(payload.get("entregador_id"))
    dt_coleta = parse_date(payload.get("data_coleta"), date.today()) or date.today()
    criar_prenota = str(payload.get("criar_prenota", "0")) in ("1", "true", "True")
    cliente_id = parse_int(payload.get("cliente_id"))

    if not codigo:
        return jsonify({"ok": False, "message": "Informe ou bipe um código de barras."}), 400

    if not current_user.has_role("Administrador"):
        distribuidor_id = current_user.distribuidor_id
        if entregador_id:
            entregador = db.session.get(Entregador, entregador_id)
            if not entregador or entregador.distribuidor_id != distribuidor_id:
                abort(403)

    entrega = scope_query(Entrega.query, Entrega).filter(
        (Entrega.codigo_barras == codigo)
        | (Entrega.codigo_entrega == codigo)
        | (Entrega.chave == codigo)
    ).first()

    created_new = False
    if not entrega:
        if not criar_prenota:
            return jsonify({
                "ok": False,
                "message": f"Código '{codigo}' não localizado. Ative 'Criar Pré Nota automática' se desejar registrar na hora.",
            }), 404
        cod_ent = next_numeric_code(Entrega, "codigo_entrega", 100001)
        entrega = Entrega(
            codigo_entrega=cod_ent,
            codigo_barras=codigo,
            identificacao=f"COL-{cod_ent}",
            pre_nota=True,
            cliente_id=cliente_id,
            distribuidor_id=distribuidor_id,
            entregador_id=entregador_id,
            destinatario_nome="Coleta Rápida (Pré Nota)",
            status_codigo="COLETADA",
            status_label="Coletada",
            data_movimento=dt_coleta,
            data_cadastro=date.today(),
            data_coleta=dt_coleta,
        )
        db.session.add(entrega)
        db.session.flush()
        created_new = True
    else:
        if entrega.finalizado:
            return jsonify({
                "ok": False,
                "message": f"Entrega {entrega.codigo_barras} já está finalizada como '{entrega.status_label}'.",
            }), 409
        already_today = entrega.status_codigo == "COLETADA" and entrega.data_coleta == dt_coleta
        if already_today:
            return jsonify({
                "ok": False,
                "message": f"Entrega {entrega.codigo_barras} já foi coletada hoje ({dt_coleta.strftime('%d/%m/%Y')}).",
            }), 409

        entrega.status_codigo = "COLETADA"
        entrega.status_label = "Coletada"
        entrega.data_coleta = dt_coleta
        if distribuidor_id:
            entrega.distribuidor_id = distribuidor_id
        if entregador_id:
            entrega.entregador_id = entregador_id

    db.session.add(
        EntregaEvento(
            entrega_id=entrega.id,
            status_codigo="COLETADA",
            status_label="Coletada",
            descricao="Coleta individual registrada via leitor" + (" (Pré Nota automática)" if created_new else ""),
            local=entrega.distribuidor.nome if entrega.distribuidor else "Fast Mail",
            usuario_nome=current_user.username,
        )
    )
    log_audit("COLETA_INDIVIDUAL", "Entrega", f"Coleta registrada: {entrega.codigo_barras}", entrega.id)
    db.session.commit()

    today = date.today()
    ativos = scope_query(
        Entrega.query.filter(Entrega.arquivada_historico.is_(False)),
        Entrega,
    )
    return jsonify({
        "ok": True,
        "message": f"Coleta registrada: {entrega.codigo_barras}" + (" (Pré Nota criada)" if created_new else ""),
        "entrega": {
            "id": entrega.id,
            "codigo_entrega": entrega.codigo_entrega,
            "codigo_barras": entrega.codigo_barras,
            "destinatario": entrega.destinatario_nome or "-",
            "cliente": entrega.cliente.nome if entrega.cliente else "-",
            "roteiro": entrega.roteiro or "-",
            "status_label": entrega.status_label,
        },
        "stats": {
            "coletadas_hoje": ativos.filter(Entrega.data_coleta == today).count(),
            "aguardando_coleta": ativos.filter(Entrega.status_codigo.in_(["ARQUIVO_LOGICO", "PRE_NOTA", "CADASTRADA"])).count(),
            "em_rota": ativos.filter(Entrega.status_codigo == "EM_ROTA").count(),
        },
    })


# =====================================================================
# LISTA DE ENTREGUES (MOTORISTA / ENTREGADOR + A.Rs)
# =====================================================================
@operacao_bp.route("/listas", methods=["GET", "POST"])
@login_required
def listas():
    if request.method == "POST":
        entregador_id = parse_int(request.form.get("entregador_id"))
        if not entregador_id:
            flash("Selecione um Entregador (motorista) para criar a Lista de Entregues.", "warning")
            return redirect(url_for("operacao.listas"))

        entregador = db.session.get(Entregador, entregador_id)
        if not entregador:
            flash("Entregador selecionado não encontrado.", "danger")
            return redirect(url_for("operacao.listas"))
        if (
            not current_user.has_role("Administrador")
            and entregador.distribuidor_id != current_user.distribuidor_id
        ):
            abort(403)

        codigo = next_numeric_code(Lista, "codigo", start=1)
        while Lista.query.filter_by(codigo=codigo).first():
            codigo = str(int(codigo) + 1)

        lst = Lista(
            codigo=codigo,
            tipo="ENTREGA",
            distribuidor_id=entregador.distribuidor_id,
            entregador_id=entregador.id,
            situacao="ABERTA",
            observacao=(request.form.get("observacao") or "").strip(),
            criada_por=current_user.username,
        )
        db.session.add(lst)
        db.session.flush()
        log_audit("LISTA_CRIAR", "Lista", f"Lista de Entregues {lst.codigo} criada para {entregador.nome}", lst.id)
        db.session.commit()
        flash(f"Lista {lst.codigo} criada para {entregador.nome}! Agora informe os A.Rs abaixo.", "success")
        return redirect(url_for("operacao.lista_detalhe", lid=lst.id))

    entregador_f = parse_int(request.args.get("entregador_id"))
    situacao_f = (request.args.get("situacao") or "").strip().upper()

    query = scope_query(Lista.query, Lista)
    if entregador_f:
        query = query.filter(Lista.entregador_id == entregador_f)
    if situacao_f == "LIBERADA":
        query = query.filter(Lista.situacao.in_(["LIBERADA", "FECHADA"]))
    elif situacao_f:
        query = query.filter(Lista.situacao == situacao_f)

    return render_template(
        "operacao/listas.html",
        listas=query.order_by(Lista.created_at.desc(), Lista.id.desc()).all(),
        entregador_f=entregador_f,
        situacao_f=situacao_f,
        entregadores=scope_query(
            Entregador.query.filter_by(ativo=True),
            Entregador,
        ).order_by(Entregador.nome.asc()).all(),
    )


@operacao_bp.route("/listas/<int:lid>/status", methods=["POST"])
@login_required
def lista_toggle_status(lid: int):
    lst = Lista.query.get_or_404(lid)
    if lst.situacao == "ABERTA":
        lst.situacao = "LIBERADA"
        lst.fechada_at = now_local()
        log_audit("LISTA_LIBERAR", "Lista", f"Lista {lst.codigo} liberada com {len(lst.itens)} A.R(s)", lst.id)
        flash(f"Lista {lst.codigo} liberada! Os A.Rs desta lista já podem receber baixa.", "success")
    else:
        lst.situacao = "ABERTA"
        lst.fechada_at = None
        log_audit("LISTA_REABRIR", "Lista", f"Lista {lst.codigo} reaberta", lst.id)
        flash(f"Lista {lst.codigo} reaberta.", "info")
    db.session.commit()
    return redirect(request.referrer or url_for("operacao.listas"))


@operacao_bp.route("/listas/<int:lid>/trocar-motorista", methods=["POST"])
@login_required
def lista_trocar_motorista(lid: int):
    lst = Lista.query.get_or_404(lid)
    entregador_id = parse_int(request.form.get("entregador_id"))
    novo_entregador = db.session.get(Entregador, entregador_id) if entregador_id else None

    if not novo_entregador or not novo_entregador.ativo:
        flash("Selecione um motorista ativo cadastrado no sistema.", "warning")
        return redirect(url_for("operacao.listas"))
    if (
        not current_user.has_role("Administrador")
        and novo_entregador.distribuidor_id != current_user.distribuidor_id
    ):
        abort(403)

    entregador_anterior_id = lst.entregador_id
    motorista_anterior = lst.entregador.nome if lst.entregador else "Sem motorista"
    if entregador_anterior_id == novo_entregador.id:
        flash(f"A lista {lst.codigo} já está atribuída a {novo_entregador.nome}.", "info")
        return redirect(url_for("operacao.listas"))

    lst.entregador_id = novo_entregador.id
    lst.distribuidor_id = novo_entregador.distribuidor_id
    for item in lst.itens:
        item.entrega.entregador_id = novo_entregador.id
        item.entrega.distribuidor_id = novo_entregador.distribuidor_id

    log_audit(
        "LISTA_TROCAR_MOTORISTA",
        "Lista",
        f"Lista {lst.codigo}: motorista alterado de {motorista_anterior} para {novo_entregador.nome}",
        lst.id,
        detalhes={
            "entregador_anterior_id": entregador_anterior_id,
            "entregador_novo_id": novo_entregador.id,
        },
    )
    db.session.commit()
    flash(f"Motorista da lista {lst.codigo} alterado para {novo_entregador.nome}.", "success")
    return redirect(url_for("operacao.listas"))


@operacao_bp.route("/listas/<int:lid>/excluir", methods=["POST"])
@login_required
def lista_excluir(lid: int):
    lst = Lista.query.get_or_404(lid)
    cod = lst.codigo
    for e in scope_query(Entrega.query.filter_by(lista_atual_id=lst.id), Entrega).all():
        e.lista_atual_id = None
    db.session.delete(lst)
    log_audit("LISTA_EXCLUIR", "Lista", f"Lista {cod} excluída", lid)
    db.session.commit()
    flash(f"Lista {cod} excluída com registro na auditoria.", "info")
    return redirect(url_for("operacao.listas"))


@operacao_bp.route("/listas/<int:lid>/ler", methods=["POST"])
@login_required
def lista_ler_codigo(lid: int):
    lst = Lista.query.get_or_404(lid)
    if lst.situacao != "ABERTA":
        return jsonify({
            "ok": False,
            "added": [],
            "errors": [{"codigo": "-", "motivo": f"A lista {lst.codigo} está {lst.situacao}. Reabra para continuar lendo."}],
            "total_documentos": len(lst.itens),
        }), 409

    payload = request.get_json(silent=True) or request.form
    raw = payload.get("codigo") or ""

    parsed = parse_bulk_codes(raw)
    codes: list[str] = parsed["codes"]  # type: ignore[assignment]
    if not codes:
        return jsonify({
            "ok": False,
            "added": [],
            "errors": [{"codigo": "-", "motivo": "Informe ou bipe um código de barras."}],
            "total_documentos": len(lst.itens),
        }), 400

    target_status = STATUS_LISTA_MAP.get(lst.tipo, "EM_ROTA")
    st_lbl, _, st_fin = get_status_meta(target_status)

    added_items: list[dict[str, object]] = []
    errors: list[dict[str, str]] = []

    for code in codes:
        ent = scope_query(Entrega.query, Entrega).filter(
            (Entrega.codigo_barras == code)
            | (Entrega.codigo_entrega == code)
            | (Entrega.chave == code)
            | (Entrega.codigo_postagem_ar == code)
        ).first()

        if not ent:
            errors.append({
                "codigo": code,
                "motivo": f"A.R {code} não cadastrado. Realize o Cadastro de A.R antes de incluir em lista.",
            })
            continue

        exists = ListaItem.query.filter_by(lista_id=lst.id, entrega_id=ent.id).first()
        if exists:
            errors.append({"codigo": code, "motivo": f"A.R {code} já está incluído nesta lista."})
            continue

        item = ListaItem(
            lista_id=lst.id,
            entrega_id=ent.id,
            ordem=len(lst.itens) + len(added_items) + 1,
            adicionado_por=current_user.username,
        )
        db.session.add(item)
        db.session.flush()

        ent.lista_atual_id = lst.id
        if lst.entregador_id:
            ent.entregador_id = lst.entregador_id
        if lst.distribuidor_id:
            ent.distribuidor_id = lst.distribuidor_id
        if lst.transportadora_id:
            ent.transportadora_id = lst.transportadora_id
        if not ent.finalizado:
            ent.status_codigo = target_status
            ent.status_label = st_lbl
            ent.finalizado = st_fin

        db.session.add(
            EntregaEvento(
                entrega_id=ent.id,
                status_codigo=ent.status_codigo,
                status_label=ent.status_label,
                descricao=f"Leitura de documento na Lista {lst.codigo}" + (f" ({lst.entregador.nome})" if lst.entregador else ""),
                lista_id=lst.id,
                usuario_nome=current_user.username,
            )
        )
        added_items.append({
            "item_id": item.id,
            "entrega_id": ent.id,
            "codigo_barras": ent.codigo_barras,
            "codigo_postagem_ar": ent.codigo_postagem_ar or "-",
            "destinatario": ent.destinatario_nome or "-",
            "status_label": ent.status_label,
            "hora": now_local().strftime("%H:%M:%S"),
        })

    if added_items:
        log_audit("LISTA_LER_AR", "Lista", f"{len(added_items)} A.R(s) lido(s) na lista {lst.codigo}", lst.id)
    db.session.commit()

    return jsonify({
        "ok": len(added_items) > 0,
        "added": added_items,
        "errors": errors,
        "total_documentos": ListaItem.query.filter_by(lista_id=lst.id).count(),
    })


@operacao_bp.route("/listas/<int:lid>", methods=["GET", "POST"])
@login_required
def lista_detalhe(lid: int):
    lst = Lista.query.get_or_404(lid)

    if request.method == "GET" and request.args.get("print") == "1":
        modo_impressao = (request.args.get("modo") or "resumo_detalhe").strip().lower()
        if modo_impressao not in ("resumo", "resumo_detalhe", "detalhe", "romaneio"):
            modo_impressao = "resumo_detalhe"
        itens_impressao = sorted(lst.itens, key=lambda item: (item.ordem or 0, item.id))
        itens_por_produto: dict[str, list[ListaItem]] = defaultdict(list)
        for item in itens_impressao:
            entrega = item.entrega
            produto = entrega.produto or (entrega.edicao.produto if entrega.edicao else None)
            itens_por_produto[produto.nome if produto else "Sem produto"].append(item)

        resumo_produtos = []
        for nome_produto, itens_produto in itens_por_produto.items():
            entregues = sum(item.entrega.status_codigo == "ENTREGUE" for item in itens_produto)
            devolvidos = sum(item.entrega.status_codigo == "DEVOLVIDA" for item in itens_produto)
            resumo_produtos.append(
                {
                    "produto": nome_produto,
                    "itens": len(itens_produto),
                    "entregues": entregues,
                    "devolvidos": devolvidos,
                    "nao_visitados": len(itens_produto) - entregues - devolvidos,
                }
            )

        origem = lst.distribuidor or lst.transportadora
        return render_template(
            "operacao/lista_impressao.html",
            lista=lst,
            itens=itens_impressao,
            resumo_produtos=resumo_produtos,
            origem=origem,
            impressa_em=now_local(),
            modo_impressao=modo_impressao,
        )

    if request.method == "POST":
        action = request.form.get("action") or "add_code"
        if action == "add_code":
            if lst.situacao != "ABERTA":
                flash(f"A lista {lst.codigo} está {lst.situacao}. Reabra antes de adicionar novos A.Rs.", "warning")
                return redirect(url_for("operacao.lista_detalhe", lid=lst.id))
            raw = request.form.get("codigo") or ""
            parsed = parse_bulk_codes(raw)
            codes: list[str] = parsed["codes"]  # type: ignore[assignment]
            added = 0
            not_found: list[str] = []
            target_status = STATUS_LISTA_MAP.get(lst.tipo, "EM_ROTA")
            st_lbl, st_var, st_fin = get_status_meta(target_status)

            for code in codes:
                ent = scope_query(Entrega.query, Entrega).filter(
                    (Entrega.codigo_barras == code)
                    | (Entrega.codigo_entrega == code)
                    | (Entrega.chave == code)
                    | (Entrega.codigo_postagem_ar == code)
                ).first()
                if not ent:
                    not_found.append(code)
                    continue

                exists = ListaItem.query.filter_by(lista_id=lst.id, entrega_id=ent.id).first()
                if not exists:
                    db.session.add(
                        ListaItem(
                            lista_id=lst.id,
                            entrega_id=ent.id,
                            ordem=len(lst.itens) + added + 1,
                            adicionado_por=current_user.username,
                        )
                    )
                    ent.lista_atual_id = lst.id
                    if lst.entregador_id:
                        ent.entregador_id = lst.entregador_id
                    if lst.distribuidor_id:
                        ent.distribuidor_id = lst.distribuidor_id
                    if lst.transportadora_id:
                        ent.transportadora_id = lst.transportadora_id
                    if not ent.finalizado:
                        ent.status_codigo = target_status
                        ent.status_label = st_lbl
                        ent.finalizado = st_fin
                    db.session.add(
                        EntregaEvento(
                            entrega_id=ent.id,
                            status_codigo=ent.status_codigo,
                            status_label=ent.status_label,
                            descricao=f"Incluído na Lista de Entregues {lst.codigo}" + (f" ({lst.entregador.nome})" if lst.entregador else ""),
                            lista_id=lst.id,
                            usuario_nome=current_user.username,
                        )
                    )
                    added += 1

            log_audit("LISTA_ADD_ITENS", "Lista", f"{added} A.R(s) adicionado(s) na lista {lst.codigo}", lst.id)
            db.session.commit()
            if added:
                flash(f"{added} A.R(s) adicionado(s) à lista {lst.codigo}!", "success")
            if not_found:
                flash(f"A.R(s) não cadastrado(s) não podem entrar na lista: {', '.join(not_found)}", "danger")
            return redirect(url_for("operacao.lista_detalhe", lid=lst.id))

        elif action == "remove_item":
            item_id = parse_int(request.form.get("item_id"))
            item = ListaItem.query.filter_by(id=item_id, lista_id=lst.id).first()
            if item:
                db.session.delete(item)
                log_audit("LISTA_REM_ITEM", "Lista", f"Item removido da lista {lst.codigo}", lst.id)
                db.session.commit()
                flash("A.R removido da lista.", "info")
            return redirect(url_for("operacao.lista_detalhe", lid=lst.id))

        elif action in ("fechar", "liberar"):
            lst.situacao = "LIBERADA"
            lst.fechada_at = now_local()
            log_audit("LISTA_LIBERAR", "Lista", f"Lista {lst.codigo} liberada com {len(lst.itens)} itens", lst.id)
            db.session.commit()
            flash(f"Lista {lst.codigo} liberada com sucesso!", "success")
            return redirect(url_for("operacao.lista_detalhe", lid=lst.id))

    elegiveis = (
        scope_query(
            Entrega.query.filter(
            Entrega.arquivada_historico.is_(False),
            Entrega.finalizado.is_(False),
            ),
            Entrega,
        )
        .order_by(Entrega.id.desc())
        .limit(20)
        .all()
    )
    return render_template("operacao/lista_detalhe.html", lista=lst, elegiveis=elegiveis)


@operacao_bp.route("/listas/automaticas", methods=["GET", "POST"])
@login_required
def listas_automaticas():
    geradas: list[Lista] = []
    if request.method == "POST":
        agrupar_por = request.form.get("agrupar_por") or "roteiro"
        status_origem = request.form.get("status_origem") or "COLETADA"
        distribuidor_id = parse_int(request.form.get("distribuidor_id"))

        query = scope_query(
            Entrega.query.filter(
                Entrega.arquivada_historico.is_(False),
                Entrega.finalizado.is_(False),
                Entrega.status_codigo == status_origem,
            ),
            Entrega,
        )
        if distribuidor_id:
            query = query.filter(Entrega.distribuidor_id == distribuidor_id)

        entregas = query.all()
        if not entregas:
            flash("Nenhuma entrega elegível encontrada com os critérios informados.", "warning")
            return redirect(url_for("operacao.listas_automaticas"))

        groups: dict[str, list[Entrega]] = defaultdict(list)
        for e in entregas:
            if agrupar_por == "produto":
                key = e.produto.nome if e.produto else "Sem Produto"
            elif agrupar_por == "distribuidor":
                key = e.distribuidor.nome if e.distribuidor else "Sem Distribuidor"
            else:
                key = e.roteiro or "SEM-ROTEIRO"
            groups[key].append(e)

        seq = Lista.query.count() + 1
        for gkey, items in groups.items():
            codigo = f"LST-AUT-{date.today().strftime('%m%d')}-{seq:03d}"
            seq += 1
            lst = Lista(
                codigo=codigo,
                tipo="AUTOMATICA",
                distribuidor_id=items[0].distribuidor_id,
                situacao="ABERTA",
                observacao=f"Geração automática ({agrupar_por}: {gkey})",
                criada_por=current_user.username,
            )
            db.session.add(lst)
            db.session.flush()
            for idx, ent in enumerate(items, start=1):
                db.session.add(ListaItem(lista_id=lst.id, entrega_id=ent.id, ordem=idx, adicionado_por=current_user.username))
                ent.lista_atual_id = lst.id
                ent.status_codigo = "EM_ROTA"
                ent.status_label = "Em Rota"
                db.session.add(
                    EntregaEvento(
                        entrega_id=ent.id,
                        status_codigo="EM_ROTA",
                        status_label="Em Rota",
                        descricao=f"Agrupada na Lista Automática {lst.codigo} ({gkey})",
                        lista_id=lst.id,
                        usuario_nome=current_user.username,
                    )
                )
            geradas.append(lst)

        log_audit("LISTA_AUTOMATICA", "Lista", f"{len(geradas)} lista(s) automática(s) gerada(s) agrupadas por {agrupar_por}")
        db.session.commit()
        flash(f"{len(geradas)} lista(s) automática(s) gerada(s) com sucesso!", "success")

    return render_template(
        "operacao/listas_automaticas.html",
        distribuidores=Distribuidor.query.filter_by(ativo=True).order_by(Distribuidor.nome.asc()).all(),
        geradas=geradas,
    )


# =====================================================================
# BAIXA DE ENTREGAS, LOTES E PRESTAÇÃO DE CONTAS
# =====================================================================
def _executar_baixa_codigos(
    raw: str,
    novo_status: str,
    dt_baixa: date,
    recebedor: str,
    recebedor_doc: str,
    motivo: str,
    lote_id: int | None,
) -> dict[str, object]:
    """Processa a baixa de um ou mais códigos aplicando as regras de negócio."""
    st_lbl, _, st_fin = get_status_meta(novo_status)
    parsed = parse_bulk_codes(raw)
    codes: list[str] = parsed["codes"]  # type: ignore[assignment]

    baixadas = 0
    atualizadas: list[dict[str, object]] = []
    nao_encontradas: list[str] = []
    erros_baixa: list[dict[str, str]] = []

    for code in codes:
        ent = scope_query(Entrega.query, Entrega).filter(
            (Entrega.codigo_barras == code)
            | (Entrega.codigo_entrega == code)
            | (Entrega.chave == code)
            | (Entrega.codigo_postagem_ar == code)
        ).first()
        # Regra 1: A.R deve estar cadastrado
        if not ent:
            nao_encontradas.append(code)
            erros_baixa.append({
                "codigo": code,
                "motivo": "A.R não cadastrado no sistema. Cadastre o A.R antes de incluir em lista ou dar baixa.",
            })
            continue

        # Regra 2: A.R deve ter saído em alguma lista e essa lista deve ter sido liberada
        listas_vinculadas = [
            li.lista for li in ListaItem.query.filter_by(entrega_id=ent.id).all() if li.lista
        ]
        if ent.lista_atual and ent.lista_atual not in listas_vinculadas:
            listas_vinculadas.append(ent.lista_atual)

        if not listas_vinculadas:
            erros_baixa.append({
                "codigo": code,
                "motivo": "A.R não saiu em nenhuma lista. Inclua o A.R em uma Lista de Entregues e libere-a antes de dar baixa.",
            })
            continue

        if ent.lista_atual and ent.lista_atual.situacao not in ("LIBERADA", "FECHADA"):
            erros_baixa.append({
                "codigo": code,
                "motivo": f"A lista {ent.lista_atual.codigo} ainda não foi liberada (situação atual: {ent.lista_atual.situacao}).",
            })
            continue

        if not any(lst_ref.situacao in ("LIBERADA", "FECHADA") for lst_ref in listas_vinculadas):
            erros_baixa.append({
                "codigo": code,
                "motivo": "Nenhuma lista vinculada a este A.R foi liberada ainda.",
            })
            continue

        # Regra 3: Data da baixa não pode ser anterior à data de cadastro do A.R
        dt_cad = ent.data_cadastro or ent.created_at.date()
        if dt_baixa < dt_cad:
            erros_baixa.append({
                "codigo": code,
                "motivo": (
                    f"Data da baixa ({dt_baixa.strftime('%d/%m/%Y')}) não pode ser anterior "
                    f"à data de cadastro ({dt_cad.strftime('%d/%m/%Y')})."
                ),
            })
            continue

        ent.status_codigo = novo_status
        ent.status_label = st_lbl
        ent.finalizado = st_fin
        ent.data_baixa = dt_baixa if st_fin else None
        if recebedor:
            ent.recebedor_nome = recebedor
        if recebedor_doc:
            ent.recebedor_doc = recebedor_doc
        if motivo:
            ent.motivo_ocorrencia = motivo
        if lote_id:
            ent.lote_id = lote_id

        desc = f"Baixa operacional: {st_lbl}"
        if lote_id:
            lt_ref = db.session.get(Lote, lote_id)
            if lt_ref:
                desc += f" — Lote: {lt_ref.codigo}"
        if recebedor:
            desc += f" — Recebedor: {recebedor}"
        if motivo:
            desc += f" — Complemento: {motivo}"

        db.session.add(
            EntregaEvento(
                entrega_id=ent.id,
                status_codigo=novo_status,
                status_label=st_lbl,
                descricao=desc,
                lote_id=lote_id,
                usuario_nome=current_user.username,
            )
        )
        baixadas += 1
        atualizadas.append({
            "entrega_id": ent.id,
            "codigo_barras": ent.codigo_barras,
            "status_label": st_lbl,
        })

    log_audit("BAIXA_ENTREGAS", "Entrega", f"Baixa ({st_lbl}): {baixadas} atualizada(s), {len(erros_baixa)} bloqueada(s)")
    db.session.commit()
    return {
        "baixadas": baixadas,
        "atualizadas": atualizadas,
        "nao_encontradas": nao_encontradas,
        "erros": erros_baixa,
        "status": st_lbl,
    }


@operacao_bp.route("/baixa/bipar", methods=["POST"])
@login_required
def baixa_bipar():
    payload = request.get_json(silent=True) or request.form
    raw = payload.get("codigos") or payload.get("codigo") or ""
    novo_status = (payload.get("novo_status") or "ENTREGUE").strip().upper()
    if novo_status not in ("ENTREGUE", "DEVOLVIDA"):
        novo_status = "ENTREGUE"
    dt_baixa = parse_date(payload.get("data_baixa"), date.today()) or date.today()
    recebedor = (payload.get("recebedor_nome") or "").strip()
    recebedor_doc = (payload.get("recebedor_doc") or "").strip()
    motivo = (payload.get("motivo_ocorrencia") or "").strip()
    lote_id = parse_int(payload.get("lote_id"))
    lote_codigo = (payload.get("lote_codigo") or "").strip().upper()
    if not lote_id and lote_codigo:
        lt_match = scope_query(Lote.query, Lote).filter_by(codigo=lote_codigo).first()
        if lt_match:
            lote_id = lt_match.id

    res = _executar_baixa_codigos(raw, novo_status, dt_baixa, recebedor, recebedor_doc, motivo, lote_id)
    lote_itens = {
        str(lt.id): len(lt.entregas)
        for lt in scope_query(Lote.query.filter(Lote.tipo == "BAIXA"), Lote).all()
    }
    res["ok"] = bool(res["baixadas"])
    res["lote_itens"] = lote_itens
    return jsonify(res)


@operacao_bp.route("/baixa", methods=["GET", "POST"])
@login_required
def baixa():
    def _next_fast_lote_code() -> str:
        if not Lote.query.filter_by(codigo="FAST000547").first():
            return "FAST000547"
        num = 548
        while Lote.query.filter_by(codigo=f"FAST{num:06d}").first():
            num += 1
        return f"FAST{num:06d}"

    if not current_app.testing and Lote.query.filter_by(tipo="BAIXA").count() == 0:
        db.session.add(
            Lote(
                codigo="FAST000547",
                tipo="BAIXA",
                situacao="ABERTO",
                observacao="Lote padrão de baixa (Entregues e Devolvidos)",
                criado_por=current_user.username,
            )
        )
        db.session.commit()

    resultado = None
    selected_status = (request.args.get("status") or "ENTREGUE").strip().upper()
    selected_lote_id = parse_int(request.args.get("lote_id"))
    lendo_limite = parse_int(request.args.get("lendo_limite"), 100) or 100

    if request.method == "POST":
        action = (request.form.get("action") or "baixar").strip().lower()

        if action == "novo_lote":
            cod = (request.form.get("novo_lote_codigo") or "").strip().upper() or _next_fast_lote_code()
            if Lote.query.filter_by(codigo=cod).first():
                flash(f"Já existe um lote com o código {cod}.", "warning")
                return redirect(url_for("operacao.baixa"))
            lt = Lote(
                codigo=cod,
                tipo="BAIXA",
                situacao="ABERTO",
                observacao="Lote de baixa (Entregues e Devolvidos)",
                criado_por=current_user.username,
            )
            db.session.add(lt)
            db.session.flush()
            log_audit("LOTE_CRIAR", "Lote", f"Lote de baixa {lt.codigo} criado", lt.id)
            db.session.commit()
            flash(f"Lote {lt.codigo} criado e pronto para uso!", "success")
            return redirect(url_for("operacao.baixa", lote_id=lt.id))

        if action == "excluir_lote":
            lid = parse_int(request.form.get("lote_id"))
            lt = scope_query(Lote.query, Lote).filter_by(id=lid).first_or_404()
            if lt.entregas:
                flash(f"O lote {lt.codigo} possui {len(lt.entregas)} entrega(s) vinculada(s) e não pode ser excluído.", "warning")
                return redirect(url_for("operacao.baixa", lote_id=lt.id))
            cod = lt.codigo
            db.session.delete(lt)
            log_audit("LOTE_EXCLUIR", "Lote", f"Lote {cod} excluído", lid)
            db.session.commit()
            flash(f"Lote {cod} excluído.", "info")
            return redirect(url_for("operacao.baixa"))

        raw = request.form.get("codigos") or ""
        novo_status = (request.form.get("novo_status") or "ENTREGUE").strip().upper()
        if novo_status not in ("ENTREGUE", "DEVOLVIDA"):
            novo_status = "ENTREGUE"
        selected_status = novo_status
        dt_baixa = parse_date(request.form.get("data_baixa"), date.today()) or date.today()
        recebedor = (request.form.get("recebedor_nome") or "").strip()
        recebedor_doc = (request.form.get("recebedor_doc") or "").strip()
        motivo = (request.form.get("motivo_ocorrencia") or "").strip()
        lote_id = parse_int(request.form.get("lote_id"))
        lote_codigo = (request.form.get("lote_codigo") or "").strip().upper()
        lendo_limite = parse_int(request.form.get("lendo_limite"), 100) or 100

        if not lote_id and lote_codigo:
            lt_match = scope_query(Lote.query, Lote).filter_by(codigo=lote_codigo).first()
            if lt_match:
                lote_id = lt_match.id
        selected_lote_id = lote_id

        resultado = _executar_baixa_codigos(raw, novo_status, dt_baixa, recebedor, recebedor_doc, motivo, lote_id)
        baixadas = int(resultado["baixadas"])  # type: ignore[arg-type]
        erros_baixa: list[dict[str, str]] = resultado["erros"]  # type: ignore[assignment]
        st_lbl = str(resultado["status"])
        if baixadas and not erros_baixa:
            flash(f"{baixadas} entrega(s) atualizada(s) para '{st_lbl}'!", "success")
        elif baixadas and erros_baixa:
            flash(f"{baixadas} entrega(s) atualizada(s) para '{st_lbl}', mas {len(erros_baixa)} foi(ram) bloqueada(s) pelas regras de baixa.", "warning")
        elif erros_baixa:
            flash(f"Baixa não realizada ({len(erros_baixa)} ocorrência(s)): {erros_baixa[0]['codigo']} — {erros_baixa[0]['motivo']}", "danger")
        else:
            flash("Nenhum código informado para baixa.", "warning")

    lotes_baixa = (
        scope_query(Lote.query.filter(Lote.tipo == "BAIXA"), Lote)
        .order_by(Lote.created_at.desc(), Lote.id.desc())
        .all()
    )
    lotes_todos = scope_query(
        Lote.query.order_by(Lote.created_at.desc(), Lote.id.desc()),
        Lote,
    ).all()
    if not selected_lote_id:
        fast_lt = next((lt for lt in lotes_baixa if lt.codigo == "FAST000547"), None)
        if fast_lt:
            selected_lote_id = fast_lt.id
        elif lotes_baixa:
            selected_lote_id = lotes_baixa[0].id

    em_aberto = (
        scope_query(
            Entrega.query.filter(
                Entrega.arquivada_historico.is_(False),
                Entrega.finalizado.is_(False),
            ),
            Entrega,
        )
        .order_by(Entrega.updated_at.desc())
        .limit(15)
        .all()
    )
    return render_template(
        "operacao/baixa.html",
        lotes=lotes_todos,
        lotes_baixa=lotes_baixa,
        selected_lote_id=selected_lote_id,
        selected_status=selected_status,
        lendo_limite=lendo_limite,
        em_aberto=em_aberto,
        hoje=date.today().isoformat(),
        resultado=resultado,
    )


@operacao_bp.route("/lotes", methods=["GET", "POST"])
@login_required
def lotes():
    if request.method == "POST":
        action = request.form.get("action") or "create"
        if action == "create":
            tipo = (request.form.get("tipo") or "MOVIMENTO").strip().upper()
            cliente_id = parse_int(request.form.get("cliente_id"))
            distribuidor_id = parse_int(request.form.get("distribuidor_id"))
            obs = (request.form.get("observacao") or "").strip()
            seq = Lote.query.count() + 1
            cod = f"LT-{date.today().strftime('%Y%m%d')}-{seq:02d}"
            while Lote.query.filter_by(codigo=cod).first():
                seq += 1
                cod = f"LT-{date.today().strftime('%Y%m%d')}-{seq:02d}"
            lt = Lote(
                codigo=cod,
                tipo=tipo,
                cliente_id=cliente_id,
                distribuidor_id=distribuidor_id,
                situacao="ABERTO",
                observacao=obs,
                criado_por=current_user.username,
            )
            db.session.add(lt)
            db.session.flush()

            raw_codes = request.form.get("codigos") or ""
            if raw_codes.strip():
                codes: list[str] = parse_bulk_codes(raw_codes)["codes"]  # type: ignore[assignment]
                vinc = 0
                for c in codes:
                    ent = scope_query(Entrega.query, Entrega).filter(
                        (Entrega.codigo_barras == c) | (Entrega.codigo_entrega == c) | (Entrega.chave == c)
                    ).first()
                    if ent:
                        ent.lote_id = lt.id
                        vinc += 1
                if vinc:
                    lt.situacao = "PROCESSADO"

            log_audit("LOTE_CRIAR", "Lote", f"Lote {lt.codigo} ({lt.tipo}) criado", lt.id)
            db.session.commit()
            flash(f"Lote {lt.codigo} criado!", "success")
            return redirect(url_for("operacao.lotes"))

        elif action == "processar":
            lid = parse_int(request.form.get("lote_id"))
            lt = scope_query(Lote.query, Lote).filter_by(id=lid).first_or_404()
            raw_codes = request.form.get("codigos") or ""
            codes = parse_bulk_codes(raw_codes)["codes"]  # type: ignore[assignment]
            count = 0
            for c in codes:
                ent = scope_query(Entrega.query, Entrega).filter(
                    (Entrega.codigo_barras == c) | (Entrega.codigo_entrega == c) | (Entrega.chave == c)
                ).first()
                if ent:
                    ent.lote_id = lt.id
                    count += 1
            lt.situacao = "PROCESSADO"
            log_audit("LOTE_PROCESSAR", "Lote", f"Lote {lt.codigo} processado com {count} códigos", lt.id)
            db.session.commit()
            flash(f"{count} entrega(s) vinculada(s) ao lote {lt.codigo}.", "success")
            return redirect(url_for("operacao.lotes"))

        elif action == "fechar":
            lid = parse_int(request.form.get("lote_id"))
            lt = scope_query(Lote.query, Lote).filter_by(id=lid).first_or_404()
            lt.situacao = "FECHADO"
            lt.fechado_at = now_local()
            log_audit("LOTE_FECHAR", "Lote", f"Lote {lt.codigo} fechado", lt.id)
            db.session.commit()
            flash(f"Lote {lt.codigo} fechado!", "info")
            return redirect(url_for("operacao.lotes"))

    return render_template(
        "operacao/lotes.html",
        lotes=scope_query(
            Lote.query.order_by(Lote.created_at.desc()),
            Lote,
        ).all(),
        clientes=Cliente.query.filter_by(ativo=True).order_by(Cliente.nome.asc()).all(),
        distribuidores=Distribuidor.query.filter_by(ativo=True).order_by(Distribuidor.nome.asc()).all(),
    )


@operacao_bp.route("/prestacao-contas", methods=["GET", "POST"])
@login_required
def prestacao_contas():
    if request.method == "POST":
        action = request.form.get("action") or "create"
        if action == "create":
            dist_id = parse_int(request.form.get("distribuidor_id")) or current_user.distribuidor_id
            if not dist_id:
                flash("Cadastre e selecione um Distribuidor antes de gerar a prestação de contas.", "warning")
                return redirect(url_for("operacao.prestacao_contas"))
            entregador_id = parse_int(request.form.get("entregador_id"))
            dt_ini = parse_date(request.form.get("periodo_inicio"), date.today()) or date.today()
            dt_fim = parse_date(request.form.get("periodo_fim"), date.today()) or date.today()
            taxa_repasse = parse_float(request.form.get("valor_por_entrega"), 4.25)

            q = scope_query(Entrega.query, Entrega).filter(
                Entrega.distribuidor_id == dist_id,
                Entrega.data_movimento >= dt_ini,
                Entrega.data_movimento <= dt_fim,
            )
            if entregador_id:
                q = q.filter(Entrega.entregador_id == entregador_id)
            items = q.all()

            tot = len(items)
            entregues = sum(1 for i in items if i.status_codigo == "ENTREGUE")
            devolvidas = sum(1 for i in items if i.status_codigo == "DEVOLVIDA")
            pendentes = tot - entregues - devolvidas
            val_bruto = sum((i.produto.valor_unitario if i.produto else 8.5) for i in items)
            val_repasse = entregues * taxa_repasse

            seq = PrestacaoContas.query.count() + 1
            pc = PrestacaoContas(
                codigo=f"PC-{date.today().strftime('%Y%m')}-{seq:02d}",
                distribuidor_id=dist_id,
                entregador_id=entregador_id,
                periodo_inicio=dt_ini,
                periodo_fim=dt_fim,
                total_entregas=tot,
                total_entregues=entregues,
                total_pendentes=pendentes,
                total_devolvidas=devolvidas,
                valor_bruto=round(val_bruto, 2),
                valor_repasse=round(val_repasse, 2),
                situacao="ABERTA",
                observacao=(request.form.get("observacao") or "").strip(),
                criado_por=current_user.username,
            )
            db.session.add(pc)
            db.session.flush()
            log_audit("PRESTACAO_CRIAR", "PrestacaoContas", f"Prestação {pc.codigo} gerada ({entregues}/{tot} entregues)", pc.id)
            db.session.commit()
            flash(f"Prestação de Contas {pc.codigo} gerada!", "success")
            return redirect(url_for("operacao.prestacao_contas"))

        elif action == "aprovar":
            pc_id = parse_int(request.form.get("pc_id"))
            pc = scope_query(
                PrestacaoContas.query,
                PrestacaoContas,
            ).filter_by(id=pc_id).first_or_404()
            pc.situacao = "APROVADA"
            log_audit("PRESTACAO_APROVAR", "PrestacaoContas", f"Prestação {pc.codigo} aprovada", pc.id)
            db.session.commit()
            flash(f"Prestação {pc.codigo} aprovada!", "success")
            return redirect(url_for("operacao.prestacao_contas"))

    return render_template(
        "operacao/prestacao_contas.html",
        prestacoes=scope_query(
            PrestacaoContas.query.order_by(PrestacaoContas.created_at.desc()),
            PrestacaoContas,
        ).all(),
        distribuidores=Distribuidor.query.filter_by(ativo=True).order_by(Distribuidor.nome.asc()).all(),
        entregadores=Entregador.query.filter_by(ativo=True).order_by(Entregador.nome.asc()).all(),
        hoje=date.today().isoformat(),
    )


# =====================================================================
# OUTRAS OPERAÇÕES: POSTAGEM DE AR & ANÁLISE DE COBERTURA
# =====================================================================
@operacao_bp.route("/postagem-ar", methods=["GET", "POST"])
@login_required
def postagem_ar():
    if request.method == "POST":
        codigo_entrega = (request.form.get("codigo_entrega") or "").strip().upper()
        codigo_ar = (request.form.get("codigo_postagem_ar") or "").strip().upper()
        dt_post = parse_date(request.form.get("data_postagem"), date.today()) or date.today()

        ent = scope_query(Entrega.query, Entrega).filter(
            (Entrega.codigo_barras == codigo_entrega)
            | (Entrega.codigo_entrega == codigo_entrega)
            | (Entrega.chave == codigo_entrega)
        ).first()
        if not ent:
            flash(f"Entrega '{codigo_entrega}' não encontrada.", "danger")
        elif not codigo_ar:
            flash("Informe o código de postagem/AR.", "warning")
        else:
            ent.codigo_postagem_ar = codigo_ar
            ent.data_postagem_ar = dt_post
            if not ent.finalizado:
                ent.status_codigo = "POSTADA"
                ent.status_label = "Postada"
            db.session.add(
                EntregaEvento(
                    entrega_id=ent.id,
                    status_codigo=ent.status_codigo,
                    status_label=ent.status_label,
                    descricao=f"Atribuição de Postagem de AR: {codigo_ar}",
                    usuario_nome=current_user.username,
                )
            )
            log_audit("POSTAGEM_AR", "Entrega", f"AR {codigo_ar} atribuído à entrega {ent.codigo_barras}", ent.id)
            db.session.commit()
            flash(f"Postagem AR '{codigo_ar}' vinculada à entrega {ent.codigo_barras}!", "success")
            return redirect(url_for("operacao.postagem_ar"))

    recentes = scope_query(
        Entrega.query.filter(Entrega.codigo_postagem_ar != ""),
        Entrega,
    ).order_by(Entrega.updated_at.desc()).limit(20).all()
    return render_template("operacao/postagem_ar.html", recentes=recentes, hoje=date.today().isoformat())


@operacao_bp.route("/analise-cobertura", methods=["GET", "POST"])
@login_required
def analise_cobertura():
    faixa_id = parse_int(request.form.get("faixa_id") or request.args.get("faixa_id"))
    raw_ceps = request.form.get("ceps") or request.args.get("cep") or ""
    resultados: list[dict[str, object]] = []

    if raw_ceps.strip():
        tokens = parse_bulk_codes(raw_ceps)["codes"]  # type: ignore[assignment]
        for tk in tokens:
            digits = clean_cep(tk)
            cov = lookup_cep_coverage(digits, faixa_id)
            resultados.append({
                "cep_informado": format_cep(digits) or tk,
                "coberto": cov is not None,
                "faixa": cov.faixa.nome if cov else "-",
                "roteiro": cov.roteiro if cov else "Sem Cobertura",
                "cidade_uf": f"{cov.cidade}/{cov.estado}" if cov else "-",
                "regiao": cov.regiao if cov else "-",
                "prazo": f"{cov.prazo_dias} dia(s)" if cov else "-",
                "distribuidor": cov.distribuidor.nome if cov and cov.distribuidor else "-",
            })

    return render_template(
        "operacao/analise_cobertura.html",
        faixas=FaixaCep.query.filter_by(ativo=True).order_by(FaixaCep.nome.asc()).all(),
        faixa_id=faixa_id,
        raw_ceps=raw_ceps,
        resultados=resultados,
    )
