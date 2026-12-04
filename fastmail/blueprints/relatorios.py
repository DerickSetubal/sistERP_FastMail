from __future__ import annotations

from collections import defaultdict
from datetime import date

from flask import Blueprint, Response, render_template, request
from flask_login import current_user, login_required

from fastmail.models import (
    Cliente,
    Distribuidor,
    Edicao,
    Entrega,
    Entregador,
    Lista,
    Lote,
    Produto,
    SacOcorrencia,
    Transportadora,
)
from fastmail.services.audit import parse_date, parse_float, parse_int
from fastmail.services.barcode import render_barcode_svg
from fastmail.services.coverage import ALL_REGIOES, ALL_UFS
from fastmail.services.reports import (
    build_entregadores_report,
    build_movimentos_report,
    build_performance_report,
    query_ars_avulsos,
    query_ars_ou_etiquetas,
    rows_to_csv_bytes,
    minimize_report_for_user,
    scope_query,
)

relatorios_bp = Blueprint("relatorios", __name__, url_prefix="/relatorios")


def _common_filters():
    if current_user.has_role("Administrador"):
        clientes = Cliente.query.filter_by(ativo=True)
        produtos = Produto.query.filter_by(ativo=True)
        edicoes = Edicao.query.filter_by(ativa=True)
        distribuidores = Distribuidor.query.filter_by(ativo=True)
        transportadoras = Transportadora.query.filter_by(ativo=True)
    else:
        scoped_entregas = scope_query(Entrega.query, Entrega)
        cliente_ids = (
            scoped_entregas.with_entities(Entrega.cliente_id)
            .filter(Entrega.cliente_id.is_not(None))
            .distinct()
            .statement
        )
        produto_ids = (
            scoped_entregas.with_entities(Entrega.produto_id)
            .filter(Entrega.produto_id.is_not(None))
            .distinct()
            .statement
        )
        if current_user.cliente_id:
            clientes = Cliente.query.filter(Cliente.id == current_user.cliente_id)
            produtos = Produto.query.filter(Produto.cliente_id == current_user.cliente_id)
        else:
            clientes = Cliente.query.filter(Cliente.id.in_(cliente_ids))
            produtos = Produto.query.filter(Produto.id.in_(produto_ids))
        edicoes = Edicao.query.filter(
            Edicao.ativa.is_(True),
            Edicao.produto_id.in_(
                produtos.filter(Produto.ativo.is_(True))
                .with_entities(Produto.id)
                .statement
            ),
        )
        distribuidor_ids = (
            scoped_entregas.with_entities(Entrega.distribuidor_id)
            .filter(Entrega.distribuidor_id.is_not(None))
            .distinct()
            .statement
        )
        transportadora_ids = (
            scoped_entregas.with_entities(Entrega.transportadora_id)
            .filter(Entrega.transportadora_id.is_not(None))
            .distinct()
            .statement
        )
        if current_user.distribuidor_id is not None:
            distribuidores = Distribuidor.query.filter(
                Distribuidor.id == current_user.distribuidor_id
            )
        else:
            distribuidores = Distribuidor.query.filter(
                Distribuidor.id.in_(distribuidor_ids)
            )
        transportadoras = Transportadora.query.filter(
            Transportadora.id.in_(transportadora_ids)
        )

    return {
        "clientes": clientes.filter_by(ativo=True).order_by(Cliente.nome.asc()).all(),
        "produtos": produtos.filter_by(ativo=True).order_by(Produto.nome.asc()).all(),
        "edicoes": edicoes.order_by(Edicao.data_movimento.desc()).all(),
        "distribuidores": distribuidores.order_by(Distribuidor.nome.asc()).all(),
        "entregadores": scope_query(
            Entregador.query.filter_by(ativo=True),
            Entregador,
        ).order_by(Entregador.nome.asc()).all(),
        "transportadoras": transportadoras.filter_by(ativo=True).order_by(Transportadora.nome.asc()).all(),
        "lotes": scope_query(
            Lote.query.order_by(Lote.created_at.desc()),
            Lote,
        ).all(),
        "listas_filtro": scope_query(
            Lista.query.order_by(Lista.created_at.desc()),
            Lista,
        ).all(),
        "ufs": ALL_UFS,
        "regioes": ALL_REGIOES,
    }


@relatorios_bp.route("/")
@login_required
def index():
    return render_template("relatorios/index.html")


# =====================================================================
# 1. LISTAS
# =====================================================================
@relatorios_bp.route("/listas")
@login_required
def relatorio_listas():
    tipo = (request.args.get("tipo") or "").strip().upper()
    distribuidor_id = parse_int(request.args.get("distribuidor_id"))
    entregador_id = parse_int(request.args.get("entregador_id"))
    situacao = (request.args.get("situacao") or "").strip().upper()
    dt_ini = parse_date(request.args.get("dt_inicial"))
    dt_fim = parse_date(request.args.get("dt_final"))

    query = scope_query(Lista.query, Lista)
    if tipo:
        query = query.filter(Lista.tipo == tipo)
    if distribuidor_id:
        query = query.filter(Lista.distribuidor_id == distribuidor_id)
    if entregador_id:
        query = query.filter(Lista.entregador_id == entregador_id)
    if situacao:
        query = query.filter(Lista.situacao == situacao)
    if dt_ini:
        query = query.filter(Lista.created_at >= dt_ini)
    if dt_fim:
        from datetime import datetime, time
        query = query.filter(Lista.created_at <= datetime.combine(dt_fim, time.max))

    listas = query.order_by(Lista.created_at.desc()).all()

    cols = ["Código", "Tipo", "Distribuidor", "Entregador/Transp.", "Situação", "Qtd. Itens", "Criada em"]
    rows = [
        {
            "Código": l.codigo,
            "Tipo": l.tipo,
            "Distribuidor": l.distribuidor.nome if l.distribuidor else "-",
            "Entregador/Transp.": l.entregador.nome if l.entregador else (l.transportadora.nome if l.transportadora else "-"),
            "Situação": l.situacao,
            "Qtd. Itens": len(l.itens),
            "Criada em": l.created_at.strftime("%d/%m/%Y %H:%M"),
        }
        for l in listas
    ]
    if not current_user.has_role("Administrador"):
        cols.remove("Entregador/Transp.")
        rows = [
            {key: value for key, value in row.items() if key != "Entregador/Transp."}
            for row in rows
        ]
    if request.args.get("export") == "csv":
        return Response(
            rows_to_csv_bytes(cols, rows),
            mimetype="text/csv",
            headers={"Content-Disposition": "attachment; filename=relatorio_listas.csv"},
        )
    return render_template(
        "relatorios/listas.html",
        listas=listas,
        show_driver_names=current_user.has_role("Administrador"),
        **_common_filters(),
        params=request.args,
    )


# =====================================================================
# 2. PERFORMANCE (6 RELATÓRIOS)
# =====================================================================
PERFORMANCE_TYPES = {
    "situacao": "Situação das Entregas",
    "prazo_pendencia": "Prazo de Pendência Detalhada",
    "prazo_entrega": "Prazo de Entrega Detalhado",
    "regioes": "Regiões do Brasil",
    "distribuidor": "Distribuidor",
    "expedicao": "Expedição",
}


@relatorios_bp.route("/performance/<tipo>")
@login_required
def performance(tipo: str):
    if tipo not in PERFORMANCE_TYPES:
        tipo = "situacao"
    data = minimize_report_for_user(build_performance_report(tipo, request.args))
    if request.args.get("export") == "csv":
        return Response(
            rows_to_csv_bytes(data["columns"], data["rows"]),
            mimetype="text/csv",
            headers={"Content-Disposition": f"attachment; filename=performance_{tipo}.csv"},
        )
    return render_template(
        "relatorios/performance.html",
        tipo=tipo,
        tipos=PERFORMANCE_TYPES,
        report=data,
        params=request.args,
        **_common_filters(),
    )


# =====================================================================
# 3. ENTREGADORES (2 RELATÓRIOS)
# =====================================================================
@relatorios_bp.route("/entregadores/<tipo>")
@login_required
def entregadores(tipo: str):
    if tipo not in ("pendencias", "pendencias_cliente_produto"):
        tipo = "pendencias"
    data = minimize_report_for_user(build_entregadores_report(tipo, request.args))
    if request.args.get("export") == "csv":
        return Response(
            rows_to_csv_bytes(data["columns"], data["rows"]),
            mimetype="text/csv",
            headers={"Content-Disposition": f"attachment; filename=entregadores_{tipo}.csv"},
        )
    return render_template(
        "relatorios/entregadores.html",
        tipo=tipo,
        report=data,
        params=request.args,
        **_common_filters(),
    )


# =====================================================================
# 4. MOVIMENTOS (8 RELATÓRIOS COM TABULAR + GRÁFICO UNIFICADO)
# =====================================================================
MOVIMENTOS_TYPES = {
    "por_data": "Movimentos Por Data",
    "por_produtos": "Movimentos Por Produtos",
    "situacao": "Situação de Entregas",
    "posicao_lotes": "Posição de Lotes",
    "devolucoes": "Análise de Devoluções",
    "pendencias": "Análise de Pendências",
    "cadastradas_dia": "Encomendas Cadastradas no dia",
    "coletadas_dia": "Encomendas Coletadas no dia",
}


@relatorios_bp.route("/movimentos/<tipo>")
@login_required
def movimentos(tipo: str):
    if tipo not in MOVIMENTOS_TYPES:
        tipo = "por_data"
    data = minimize_report_for_user(build_movimentos_report(tipo, request.args))
    if request.args.get("export") == "csv":
        return Response(
            rows_to_csv_bytes(data["columns"], data["rows"]),
            mimetype="text/csv",
            headers={"Content-Disposition": f"attachment; filename=movimentos_{tipo}.csv"},
        )
    return render_template(
        "relatorios/movimentos.html",
        tipo=tipo,
        tipos=MOVIMENTOS_TYPES,
        report=data,
        params=request.args,
        hoje=date.today().isoformat(),
        **_common_filters(),
    )


# =====================================================================
# 5. SAC
# =====================================================================
@relatorios_bp.route("/sac")
@login_required
def relatorio_sac():
    status_f = (request.args.get("status") or "").strip()
    cliente_id = parse_int(request.args.get("cliente_id"))
    dt_ini = parse_date(request.args.get("dt_inicial"))
    dt_fim = parse_date(request.args.get("dt_final"))

    scoped_delivery_ids = (
        scope_query(Entrega.query, Entrega).with_entities(Entrega.id).statement
    )
    query = SacOcorrencia.query.filter(
        SacOcorrencia.entrega_id.in_(scoped_delivery_ids)
    )
    if status_f:
        query = query.filter(SacOcorrencia.status == status_f)
    if cliente_id:
        query = query.filter(SacOcorrencia.cliente_id == cliente_id)
    if dt_ini:
        query = query.filter(SacOcorrencia.created_at >= dt_ini)
    if dt_fim:
        from datetime import datetime, time
        query = query.filter(SacOcorrencia.created_at <= datetime.combine(dt_fim, time.max))

    ocorrencias = query.order_by(SacOcorrencia.created_at.desc()).all()

    show_sac_private_fields = current_user.has_role("Administrador")
    if show_sac_private_fields:
        cols = ["Protocolo", "Cód. Barras", "Cliente", "Motivo", "Prioridade", "Status", "Abertura", "Responsável"]
        rows = [
            {
                "Protocolo": o.protocolo,
                "Cód. Barras": o.entrega.codigo_barras if o.entrega else "-",
                "Cliente": o.cliente.nome if o.cliente else "-",
                "Motivo": o.motivo,
                "Prioridade": o.prioridade,
                "Status": o.status,
                "Abertura": o.created_at.strftime("%d/%m/%Y %H:%M"),
                "Responsável": o.responsavel,
            }
            for o in ocorrencias
        ]
    else:
        cols = ["Protocolo", "Motivo", "Prioridade", "Status", "Abertura"]
        rows = [
            {
                "Protocolo": o.protocolo,
                "Motivo": o.motivo,
                "Prioridade": o.prioridade,
                "Status": o.status,
                "Abertura": o.created_at.strftime("%d/%m/%Y %H:%M"),
            }
            for o in ocorrencias
        ]

    if request.args.get("export") == "csv":
        return Response(rows_to_csv_bytes(cols, rows), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=relatorio_sac.csv"})

    return render_template(
        "relatorios/sac.html",
        ocorrencias=ocorrencias,
        show_sac_private_fields=show_sac_private_fields,
        params=request.args,
        **_common_filters(),
    )


# =====================================================================
# 6. OUTROS: LOTES DE BAIXA & TOTALIZAÇÃO POR CIDADE
# =====================================================================
@relatorios_bp.route("/outros/<tipo>")
@login_required
def outros(tipo: str):
    if tipo == "lotes_baixa":
        title = "Outros — Lotes de Baixa"
        lotes = scope_query(
            Lote.query.filter(Lote.tipo == "BAIXA"),
            Lote,
        ).order_by(Lote.created_at.desc()).all()
        cols = ["Código do Lote", "Cliente", "Distribuidor", "Situação", "Qtd. Entregas", "Entregues", "Criado por", "Criado em"]
        rows = []
        for lt in lotes:
            scoped_entregas = scope_query(
                Entrega.query.filter_by(lote_id=lt.id),
                Entrega,
            ).all()
            ent = sum(1 for e in scoped_entregas if e.status_codigo == "ENTREGUE")
            rows.append({
                "Código do Lote": lt.codigo,
                "Cliente": lt.cliente.nome if lt.cliente else "-",
                "Distribuidor": lt.distribuidor.nome if lt.distribuidor else "-",
                "Situação": lt.situacao,
                "Qtd. Entregas": len(scoped_entregas),
                "Entregues": ent,
                "Criado por": lt.criado_por,
                "Criado em": lt.created_at.strftime("%d/%m/%Y %H:%M"),
            })
    else:
        tipo = "totalizacao_cidade"
        title = "Outros — Totalização por Cidade"
        entregas = scope_query(
            Entrega.query.filter(Entrega.arquivada_historico.is_(False)),
            Entrega,
        ).all()
        grouped: dict[tuple[str, str], list[Entrega]] = defaultdict(list)
        for e in entregas:
            grouped[(e.cidade or "Não Informada", e.estado or "-")].append(e)
        cols = ["Cidade", "UF", "Região", "Total", "Entregues", "Em Aberto", "Devolvidas"]
        rows = []
        for (cid, uf), items in sorted(grouped.items(), key=lambda kv: -len(kv[1])):
            ent = sum(1 for i in items if i.status_codigo == "ENTREGUE")
            dev = sum(1 for i in items if i.status_codigo == "DEVOLVIDA")
            rows.append({
                "Cidade": cid,
                "UF": uf,
                "Região": items[0].regiao or "-",
                "Total": len(items),
                "Entregues": ent,
                "Em Aberto": len(items) - ent - dev,
                "Devolvidas": dev,
            })

    if request.args.get("export") == "csv":
        data = minimize_report_for_user({"columns": cols, "rows": rows})
        return Response(
            rows_to_csv_bytes(data["columns"], data["rows"]),
            mimetype="text/csv",
            headers={"Content-Disposition": f"attachment; filename=outros_{tipo}.csv"},
        )

    data = minimize_report_for_user({"columns": cols, "rows": rows})
    return render_template(
        "relatorios/outros.html",
        tipo=tipo,
        title=title,
        columns=data["columns"],
        rows=data["rows"],
    )


# =====================================================================
# 7. AR'S E ETIQUETAS (4 TELAS COMPLETAS)
# =====================================================================
@relatorios_bp.route("/ars-etiquetas/ars-movimento")
@login_required
def ars_movimento():
    visualizar = request.args.get("visualizar") == "1"
    proto_ini = parse_int(request.args.get("protocolo_inicial"), 1) or 1
    modelo = request.args.get("modelo_ar") or "AR Padrão"
    itens = []
    if visualizar:
        entregas = query_ars_ou_etiquetas(request.args, default_limit=1000)
        for idx, e in enumerate(entregas):
            itens.append({
                "protocolo": proto_ini + idx,
                "entrega": e,
                "barcode_svg": render_barcode_svg(e.codigo_barras, height=34),
            })

    return render_template(
        "relatorios/ars_movimento.html",
        visualizar=visualizar,
        itens=itens,
        modelo=modelo,
        params=request.args,
        **_common_filters(),
    )


@relatorios_bp.route("/ars-etiquetas/ars-avulsos", methods=["GET", "POST"])
@login_required
def ars_avulsos():
    raw_codes = ""
    modelo = "AR Padrão"
    resultado = None
    itens = []

    if request.method == "POST":
        raw_codes = request.form.get("codigos") or ""
        modelo = request.form.get("modelo_ar") or "AR Padrão"
        resultado = query_ars_avulsos(raw_codes)
        for idx, e in enumerate(resultado["entregas"], start=1):
            itens.append({
                "protocolo": idx,
                "entrega": e,
                "barcode_svg": render_barcode_svg(e.codigo_barras, height=34),
            })

    return render_template(
        "relatorios/ars_avulsos.html",
        raw_codes=raw_codes,
        modelo=modelo,
        resultado=resultado,
        itens=itens,
    )


@relatorios_bp.route("/ars-etiquetas/etiquetas")
@login_required
def etiquetas():
    visualizar = request.args.get("visualizar") == "1"
    proto_ini = parse_int(request.args.get("protocolo_inicial"), 1) or 1
    modelo = request.args.get("modelo_etiqueta") or "Etiqueta Padrão 3 Colunas"
    imprimir_postagem = (
        request.args.get("imprimir_postagem", "1") == "1"
        if not visualizar
        else request.args.get("imprimir_postagem") == "1"
    )
    observacao = (request.args.get("observacao") or "").strip()

    itens = []
    if visualizar:
        entregas = query_ars_ou_etiquetas(request.args, default_limit=5000)
        for idx, e in enumerate(entregas):
            itens.append({
                "protocolo": proto_ini + idx,
                "entrega": e,
                "barcode_svg": render_barcode_svg(e.codigo_barras, height=36),
            })

    return render_template(
        "relatorios/etiquetas.html",
        visualizar=visualizar,
        itens=itens,
        modelo=modelo,
        imprimir_postagem=imprimir_postagem,
        observacao=observacao,
        params=request.args,
        **_common_filters(),
    )


@relatorios_bp.route("/ars-etiquetas/etiqueta-expedicao", methods=["GET", "POST"])
@login_required
def etiqueta_expedicao():
    etiquetas_geradas = []
    form_data = {
        "codigo_barras": request.form.get("codigo_barras", ""),
        "peso": request.form.get("peso", "1.0"),
        "volumes": request.form.get("volumes", "1"),
        "distribuidor_id": request.form.get("distribuidor_id", ""),
        "transportadora_id": request.form.get("transportadora_id", ""),
    }

    if request.method == "POST":
        cod = (form_data["codigo_barras"] or "").strip().upper()
        peso = parse_float(form_data["peso"], 1.0)
        volumes = max(1, min(parse_int(form_data["volumes"], 1) or 1, 200))
        dist_id = parse_int(form_data["distribuidor_id"])
        transp_id = parse_int(form_data["transportadora_id"])

        entrega = scope_query(Entrega.query, Entrega).filter(
            (Entrega.codigo_barras == cod)
            | (Entrega.codigo_entrega == cod)
            | (Entrega.chave == cod)
        ).first() if cod else None

        if not current_user.has_role("Administrador"):
            dist_id = current_user.distribuidor_id
        dist = Distribuidor.query.get(dist_id) if dist_id else (entrega.distribuidor if entrega else None)
        transp = Transportadora.query.get(transp_id) if transp_id else (entrega.transportadora if entrega else None)
        cod_base = cod or (entrega.codigo_barras if entrega else f"EXP{date.today().strftime('%y%m%d')}01")

        for vol in range(1, volumes + 1):
            cod_vol = cod_base if volumes == 1 else f"{cod_base}-V{vol:02d}"
            etiquetas_geradas.append({
                "volume": f"{vol}/{volumes}",
                "codigo": cod_vol,
                "peso": f"{peso:.2f} kg",
                "distribuidor": dist.nome if dist else "Fast Mail",
                "transportadora": transp.nome if transp else "Entrega Própria",
                "destinatario": entrega.destinatario_nome if entrega else "Expedição / Carga Consolidada",
                "cidade_uf": f"{entrega.cidade}/{entrega.estado}" if entrega and entrega.cidade else (f"{dist.cidade}/{dist.estado}" if dist else "BA"),
                "barcode_svg": render_barcode_svg(cod_vol, height=44),
            })

    return render_template(
        "relatorios/etiqueta_expedicao.html",
        etiquetas=etiquetas_geradas,
        form_data=form_data,
        **_common_filters(),
    )
