from __future__ import annotations

import csv
import io
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from flask import has_request_context
from flask_login import current_user
from sqlalchemy import or_

from fastmail.models import (
    Cliente,
    Distribuidor,
    Edicao,
    Entrega,
    Entregador,
    Lista,
    ListaItem,
    Lote,
    Produto,
    SacOcorrencia,
)
from fastmail.services.audit import parse_date, parse_int
from fastmail.services.barcode import parse_bulk_codes


def scope_query(query, model):
    if (
        has_request_context()
        and current_user.is_authenticated
        and not current_user.has_role("Administrador")
    ):
        distributor_column = getattr(model, "distribuidor_id", None)
        client_column = getattr(model, "cliente_id", None)
        distributor_id = current_user.distribuidor_id
        client_id = current_user.cliente_id

        if distributor_column is not None:
            if distributor_id is not None:
                query = query.filter(distributor_column == distributor_id)
            elif client_id is None or client_column is None:
                return query.filter(False)

        if client_column is not None and client_id is not None:
            query = query.filter(client_column == client_id)
        elif distributor_column is None and client_id is None:
            return query.filter(False)

        if model is Lista and client_id is not None:
            scoped_delivery_ids = (
                scope_query(Entrega.query, Entrega)
                .with_entities(Entrega.id)
                .statement
            )
            has_scoped_item = ListaItem.query.filter(
                ListaItem.lista_id == Lista.id,
                ListaItem.entrega_id.in_(scoped_delivery_ids),
            ).exists()
            has_out_of_scope_item = ListaItem.query.filter(
                ListaItem.lista_id == Lista.id,
                ~ListaItem.entrega_id.in_(scoped_delivery_ids),
            ).exists()
            query = query.filter(has_scoped_item, ~has_out_of_scope_item)
        return query
    return query


def minimize_report_for_user(report: dict[str, Any]) -> dict[str, Any]:
    if not current_user.is_authenticated or current_user.has_role("Administrador"):
        return report

    personal_columns = {
        "Cliente",
        "Destinatário",
        "Cidade/UF",
        "Entregador",
        "Entregador/Transp.",
        "Criado por",
        "Responsável",
        "Motivo da Devolução",
        "Status / Motivo Pendência",
    }
    columns = [column for column in report["columns"] if column not in personal_columns]
    rows = [
        {key: value for key, value in row.items() if key not in personal_columns}
        for row in report["rows"]
    ]
    return {
        **report,
        "columns": columns,
        "rows": rows,
        "chart_labels": [str(row.get(columns[0], "")) for row in rows] if columns else [],
    }


def base_entrega_query(params: dict[str, Any]):
    query = scope_query(
        Entrega.query.filter(Entrega.arquivada_historico.is_(False)),
        Entrega,
    )

    cliente_id = parse_int(params.get("cliente_id"))
    produto_id = parse_int(params.get("produto_id"))
    edicao_id = parse_int(params.get("edicao_id"))
    distribuidor_id = parse_int(params.get("distribuidor_id"))
    entregador_id = parse_int(params.get("entregador_id"))
    dt_ini = parse_date(params.get("dt_inicial"))
    dt_fim = parse_date(params.get("dt_final"))

    if cliente_id:
        query = query.filter(Entrega.cliente_id == cliente_id)
    if produto_id:
        query = query.filter(Entrega.produto_id == produto_id)
    if edicao_id:
        query = query.filter(Entrega.edicao_id == edicao_id)
    if distribuidor_id:
        query = query.filter(Entrega.distribuidor_id == distribuidor_id)
    if entregador_id:
        query = query.filter(Entrega.entregador_id == entregador_id)
    if dt_ini:
        query = query.filter(Entrega.data_movimento >= dt_ini)
    if dt_fim:
        query = query.filter(Entrega.data_movimento <= dt_fim)
    return query


def build_performance_report(report_type: str, params: dict[str, Any]) -> dict[str, Any]:
    entregas = base_entrega_query(params).all()
    today = date.today()
    total = len(entregas)

    rows: list[dict[str, Any]] = []
    columns: list[str] = []
    title = ""

    if report_type == "situacao":
        title = "Performance — Situação das Entregas"
        columns = ["Situação", "Quantidade", "Percentual", "Finalizadas"]
        grouped: dict[str, list[Entrega]] = defaultdict(list)
        for e in entregas:
            grouped[e.status_label].append(e)
        for label, items in sorted(grouped.items(), key=lambda kv: -len(kv[1])):
            pct = (len(items) / total * 100) if total else 0.0
            fin = sum(1 for i in items if i.finalizado)
            rows.append({"Situação": label, "Quantidade": len(items), "Percentual": f"{pct:.1f}%", "Finalizadas": fin, "_val": len(items)})

    elif report_type == "prazo_pendencia":
        title = "Performance — Prazo de Pendência Detalhada"
        columns = ["Faixa de Atraso / Pendência", "Quantidade", "Percentual", "Clientes Impactados"]
        buckets = {"0 a 2 dias": [], "3 a 5 dias": [], "6 a 10 dias": [], "Acima de 10 dias": []}
        for e in entregas:
            if e.finalizado:
                continue
            ref = e.data_coleta or e.data_movimento or today
            dias = max(0, (today - ref).days)
            if dias <= 2:
                buckets["0 a 2 dias"].append(e)
            elif dias <= 5:
                buckets["3 a 5 dias"].append(e)
            elif dias <= 10:
                buckets["6 a 10 dias"].append(e)
            else:
                buckets["Acima de 10 dias"].append(e)
        pend_total = sum(len(v) for v in buckets.values())
        for faixa, items in buckets.items():
            pct = (len(items) / pend_total * 100) if pend_total else 0.0
            clientes_cnt = len({i.cliente_id for i in items if i.cliente_id})
            rows.append({
                "Faixa de Atraso / Pendência": faixa,
                "Quantidade": len(items),
                "Percentual": f"{pct:.1f}%",
                "Clientes Impactados": clientes_cnt,
                "_val": len(items),
            })

    elif report_type == "prazo_entrega":
        title = "Performance — Prazo de Entrega Detalhado"
        columns = ["Prazo Realizado", "Entregues", "Percentual", "Média de Dias"]
        buckets = {"No mesmo dia (D+0)": [], "1 a 2 dias (D+1/2)": [], "3 a 5 dias (D+3/5)": [], "Acima de 5 dias": []}
        for e in entregas:
            if e.status_codigo != "ENTREGUE":
                continue
            ini = e.data_coleta or e.data_movimento
            fim = e.data_baixa or e.data_movimento
            dias = max(0, (fim - ini).days)
            if dias == 0:
                buckets["No mesmo dia (D+0)"].append(dias)
            elif dias <= 2:
                buckets["1 a 2 dias (D+1/2)"].append(dias)
            elif dias <= 5:
                buckets["3 a 5 dias (D+3/5)"].append(dias)
            else:
                buckets["Acima de 5 dias"].append(dias)
        ent_total = sum(len(v) for v in buckets.values())
        for label, dias_list in buckets.items():
            cnt = len(dias_list)
            pct = (cnt / ent_total * 100) if ent_total else 0.0
            avg = (sum(dias_list) / cnt) if cnt else 0.0
            rows.append({
                "Prazo Realizado": label,
                "Entregues": cnt,
                "Percentual": f"{pct:.1f}%",
                "Média de Dias": f"{avg:.1f} d",
                "_val": cnt,
            })

    elif report_type == "regioes":
        title = "Performance — Regiões do Brasil"
        columns = ["Região", "Total", "Entregues", "Pendentes/Em Rota", "Devolvidas", "SLA (%)"]
        grouped = defaultdict(list)
        for e in entregas:
            grouped[e.regiao or "Não Informada"].append(e)
        for reg, items in sorted(grouped.items(), key=lambda kv: -len(kv[1])):
            ent = sum(1 for i in items if i.status_codigo == "ENTREGUE")
            dev = sum(1 for i in items if i.status_codigo == "DEVOLVIDA")
            pend = len(items) - ent - dev
            sla = (ent / len(items) * 100) if items else 0.0
            rows.append({
                "Região": reg,
                "Total": len(items),
                "Entregues": ent,
                "Pendentes/Em Rota": pend,
                "Devolvidas": dev,
                "SLA (%)": f"{sla:.1f}%",
                "_val": len(items),
            })

    elif report_type == "distribuidor":
        title = "Performance — Por Distribuidor"
        columns = ["Distribuidor", "Total", "Entregues", "Em Aberto", "Devolvidas", "Eficiência"]
        grouped = defaultdict(list)
        for e in entregas:
            nome = e.distribuidor.nome if e.distribuidor else "Sem Distribuidor"
            grouped[nome].append(e)
        for nome, items in sorted(grouped.items(), key=lambda kv: -len(kv[1])):
            ent = sum(1 for i in items if i.status_codigo == "ENTREGUE")
            dev = sum(1 for i in items if i.status_codigo == "DEVOLVIDA")
            aberto = len(items) - ent - dev
            ef = (ent / len(items) * 100) if items else 0.0
            rows.append({
                "Distribuidor": nome,
                "Total": len(items),
                "Entregues": ent,
                "Em Aberto": aberto,
                "Devolvidas": dev,
                "Eficiência": f"{ef:.1f}%",
                "_val": len(items),
            })

    elif report_type == "expedicao":
        title = "Performance — Expedição"
        columns = ["Transportadora / Canal", "Volumes", "Peso Total (kg)", "Entregues", "Em Trânsito"]
        grouped = defaultdict(list)
        for e in entregas:
            nome = e.transportadora.nome if e.transportadora else "Entrega Própria Fast Mail"
            grouped[nome].append(e)
        for nome, items in sorted(grouped.items(), key=lambda kv: -len(kv[1])):
            vols = sum(i.quantidade or 1 for i in items)
            peso = sum((i.peso or 0.0) for i in items)
            ent = sum(1 for i in items if i.status_codigo == "ENTREGUE")
            tr = len(items) - ent
            rows.append({
                "Transportadora / Canal": nome,
                "Volumes": vols,
                "Peso Total (kg)": f"{peso:.2f}",
                "Entregues": ent,
                "Em Trânsito": tr,
                "_val": vols,
            })

    return {
        "title": title,
        "columns": columns,
        "rows": rows,
        "total_registros": total,
        "chart_labels": [str(r[columns[0]]) for r in rows] if columns else [],
        "chart_values": [r.get("_val", 0) for r in rows] if columns else [],
    }


def build_entregadores_report(report_type: str, params: dict[str, Any]) -> dict[str, Any]:
    query = scope_query(
        Entrega.query.filter(
            Entrega.arquivada_historico.is_(False),
            Entrega.finalizado.is_(False),
        ),
        Entrega,
    )

    distribuidor_id = parse_int(params.get("distribuidor_id"))
    entregador_id = parse_int(params.get("entregador_id"))
    cliente_id = parse_int(params.get("cliente_id"))
    produto_id = parse_int(params.get("produto_id"))

    if distribuidor_id:
        query = query.filter(Entrega.distribuidor_id == distribuidor_id)
    if entregador_id:
        query = query.filter(Entrega.entregador_id == entregador_id)
    if cliente_id:
        query = query.filter(Entrega.cliente_id == cliente_id)
    if produto_id:
        query = query.filter(Entrega.produto_id == produto_id)

    if report_type == "pendencias":
        dt_ini = parse_date(params.get("dt_inicial"))
        dt_fim = parse_date(params.get("dt_final"))
        if dt_ini:
            query = query.filter(Entrega.data_movimento >= dt_ini)
        if dt_fim:
            query = query.filter(Entrega.data_movimento <= dt_fim)
        title = "Entregadores — Pendências"
    else:
        col_ini = parse_date(params.get("coletado_ini"))
        col_fim = parse_date(params.get("coletado_fim"))
        vcto_ini = parse_date(params.get("vencimento_ini"))
        vcto_fim = parse_date(params.get("vencimento_fim"))
        if col_ini:
            query = query.filter(Entrega.data_coleta >= col_ini)
        if col_fim:
            query = query.filter(Entrega.data_coleta <= col_fim)
        if vcto_ini:
            query = query.filter(Entrega.data_vencimento >= vcto_ini)
        if vcto_fim:
            query = query.filter(Entrega.data_vencimento <= vcto_fim)
        title = "Entregadores — Pendências por Cliente / Produto"

    items = query.order_by(Entrega.data_movimento.desc(), Entrega.id.desc()).all()
    today = date.today()
    rows = []
    for e in items:
        ref = e.data_coleta or e.data_movimento or today
        dias = max(0, (today - ref).days)
        rows.append({
            "Cód. Entrega": e.codigo_entrega,
            "Cód. Barras": e.codigo_barras,
            "Distribuidor": e.distribuidor.nome if e.distribuidor else "-",
            "Entregador": e.entregador.nome if e.entregador else "Não atribuído",
            "Cliente": e.cliente.nome if e.cliente else "-",
            "Produto": e.produto.nome if e.produto else "-",
            "Destinatário": e.destinatario_nome or "-",
            "Roteiro": e.roteiro or "-",
            "Coleta": e.data_coleta.strftime("%d/%m/%Y") if e.data_coleta else "-",
            "Vencimento": e.data_vencimento.strftime("%d/%m/%Y") if e.data_vencimento else "-",
            "Situação": e.status_label,
            "Dias Pendente": dias,
            "_id": e.id,
        })

    columns = [
        "Cód. Entrega", "Cód. Barras", "Distribuidor", "Entregador",
        "Cliente", "Produto", "Destinatário", "Roteiro",
        "Coleta", "Vencimento", "Situação", "Dias Pendente",
    ]
    return {"title": title, "columns": columns, "rows": rows, "total_registros": len(rows)}


def build_movimentos_report(report_type: str, params: dict[str, Any]) -> dict[str, Any]:
    entregas = base_entrega_query(params).all()
    today = date.today()

    if report_type == "por_data":
        title = "Movimentos Por Data"
        columns = ["Data Movimento", "Total", "Coletadas", "Entregues", "Pendentes", "Devolvidas"]
        grouped: dict[date, list[Entrega]] = defaultdict(list)
        for e in entregas:
            grouped[e.data_movimento].append(e)
        rows = []
        for dt_m, items in sorted(grouped.items()):
            ent = sum(1 for i in items if i.status_codigo == "ENTREGUE")
            col = sum(1 for i in items if i.data_coleta is not None)
            dev = sum(1 for i in items if i.status_codigo == "DEVOLVIDA")
            pend = len(items) - ent - dev
            rows.append({
                "Data Movimento": dt_m.strftime("%d/%m/%Y"),
                "Total": len(items),
                "Coletadas": col,
                "Entregues": ent,
                "Pendentes": pend,
                "Devolvidas": dev,
                "_val": len(items),
            })

    elif report_type == "por_produtos":
        title = "Movimentos Por Produtos"
        columns = ["Produto", "Cliente", "Total", "Entregues", "Em Aberto", "Devolvidas"]
        grouped_p: dict[str, list[Entrega]] = defaultdict(list)
        for e in entregas:
            key = e.produto.nome if e.produto else "Sem Produto"
            grouped_p[key].append(e)
        rows = []
        for prod, items in sorted(grouped_p.items(), key=lambda kv: -len(kv[1])):
            cli = items[0].cliente.nome if items[0].cliente else "Modelo/Diversos"
            ent = sum(1 for i in items if i.status_codigo == "ENTREGUE")
            dev = sum(1 for i in items if i.status_codigo == "DEVOLVIDA")
            ab = len(items) - ent - dev
            rows.append({
                "Produto": prod,
                "Cliente": cli,
                "Total": len(items),
                "Entregues": ent,
                "Em Aberto": ab,
                "Devolvidas": dev,
                "_val": len(items),
            })

    elif report_type == "situacao":
        title = "Movimentos — Situação de Entregas"
        columns = ["Situação", "Quantidade", "Percentual"]
        grouped_s: dict[str, int] = defaultdict(int)
        for e in entregas:
            grouped_s[e.status_label] += 1
        total = len(entregas)
        rows = [
            {
                "Situação": lbl,
                "Quantidade": cnt,
                "Percentual": f"{(cnt / total * 100) if total else 0:.1f}%",
                "_val": cnt,
            }
            for lbl, cnt in sorted(grouped_s.items(), key=lambda kv: -kv[1])
        ]

    elif report_type == "posicao_lotes":
        title = "Movimentos — Posição de Lotes"
        columns = ["Lote", "Tipo", "Situação Lote", "Total Itens", "Entregues", "Pendentes"]
        lotes = scope_query(
            Lote.query.order_by(Lote.created_at.desc()),
            Lote,
        ).all()
        rows = []
        for lt in lotes:
            its = scope_query(
                Entrega.query.filter_by(lote_id=lt.id),
                Entrega,
            ).all()
            ent = sum(1 for i in its if i.status_codigo == "ENTREGUE")
            pend = len(its) - ent
            rows.append({
                "Lote": lt.codigo,
                "Tipo": lt.tipo,
                "Situação Lote": lt.situacao,
                "Total Itens": len(its),
                "Entregues": ent,
                "Pendentes": pend,
                "_val": len(its),
            })

    elif report_type == "devolucoes":
        title = "Movimentos — Análise de Devoluções"
        columns = ["Motivo da Devolução", "Quantidade", "Percentual"]
        devs = [e for e in entregas if e.status_codigo == "DEVOLVIDA"]
        grouped_d: dict[str, int] = defaultdict(int)
        for e in devs:
            grouped_d[e.motivo_ocorrencia or "Não especificado"] += 1
        total_d = len(devs)
        rows = [
            {
                "Motivo da Devolução": m,
                "Quantidade": cnt,
                "Percentual": f"{(cnt / total_d * 100) if total_d else 0:.1f}%",
                "_val": cnt,
            }
            for m, cnt in sorted(grouped_d.items(), key=lambda kv: -kv[1])
        ]

    elif report_type == "pendencias":
        title = "Movimentos — Análise de Pendências"
        columns = ["Status / Motivo Pendência", "Quantidade", "Percentual"]
        pends = [e for e in entregas if not e.finalizado]
        grouped_pd: dict[str, int] = defaultdict(int)
        for e in pends:
            motivo = f"{e.status_label} ({e.motivo_ocorrencia})" if e.motivo_ocorrencia else e.status_label
            grouped_pd[motivo] += 1
        total_p = len(pends)
        rows = [
            {
                "Status / Motivo Pendência": m,
                "Quantidade": cnt,
                "Percentual": f"{(cnt / total_p * 100) if total_p else 0:.1f}%",
                "_val": cnt,
            }
            for m, cnt in sorted(grouped_pd.items(), key=lambda kv: -kv[1])
        ]

    elif report_type == "cadastradas_dia":
        ref_date = parse_date(params.get("dt_referencia"), today) or today
        title = f"Encomendas Cadastradas no Dia ({ref_date.strftime('%d/%m/%Y')})"
        items = scope_query(
            Entrega.query.filter(
                Entrega.data_cadastro == ref_date,
                Entrega.arquivada_historico.is_(False),
            ),
            Entrega,
        ).order_by(Entrega.id.desc()).all()
        columns = ["Cód. Entrega", "Cód. Barras", "Cliente", "Produto", "Destinatário", "Cidade/UF", "Situação"]
        rows = [
            {
                "Cód. Entrega": e.codigo_entrega,
                "Cód. Barras": e.codigo_barras,
                "Cliente": e.cliente.nome if e.cliente else "-",
                "Produto": e.produto.nome if e.produto else "-",
                "Destinatário": e.destinatario_nome or "-",
                "Cidade/UF": f"{e.cidade}/{e.estado}" if e.cidade else "-",
                "Situação": e.status_label,
                "_val": 1,
                "_id": e.id,
            }
            for e in items
        ]

    else:  # coletadas_dia
        ref_date = parse_date(params.get("dt_referencia"), today) or today
        title = f"Encomendas Coletadas no Dia ({ref_date.strftime('%d/%m/%Y')})"
        items = scope_query(
            Entrega.query.filter(
                Entrega.data_coleta == ref_date,
                Entrega.arquivada_historico.is_(False),
            ),
            Entrega,
        ).order_by(Entrega.id.desc()).all()
        columns = ["Cód. Entrega", "Cód. Barras", "Distribuidor", "Entregador", "Destinatário", "Roteiro", "Situação"]
        rows = [
            {
                "Cód. Entrega": e.codigo_entrega,
                "Cód. Barras": e.codigo_barras,
                "Distribuidor": e.distribuidor.nome if e.distribuidor else "-",
                "Entregador": e.entregador.nome if e.entregador else "-",
                "Destinatário": e.destinatario_nome or "-",
                "Roteiro": e.roteiro or "-",
                "Situação": e.status_label,
                "_val": 1,
                "_id": e.id,
            }
            for e in items
        ]

    has_chart = report_type in {
        "por_data", "por_produtos", "situacao", "posicao_lotes", "devolucoes", "pendencias"
    }

    return {
        "title": title,
        "columns": columns,
        "rows": rows,
        "has_chart": has_chart,
        "total_registros": len(rows),
        "chart_labels": [str(r[columns[0]]) for r in rows] if columns else [],
        "chart_values": [r.get("_val", 0) for r in rows] if columns else [],
    }


def query_ars_ou_etiquetas(params: dict[str, Any], default_limit: int = 1000) -> list[Entrega]:
    query = scope_query(
        Entrega.query.filter(Entrega.arquivada_historico.is_(False)),
        Entrega,
    )

    cliente_id = parse_int(params.get("cliente_id"))
    produto_id = parse_int(params.get("produto_id"))
    edicao_id = parse_int(params.get("edicao_id"))
    lote_id = parse_int(params.get("lote_id"))
    lista_id = parse_int(params.get("lista_id"))

    dt_mov = parse_date(params.get("dt_movimento"))
    dt_cad = parse_date(params.get("dt_cadastro"))
    dt_col = parse_date(params.get("dt_coleta"))

    estado = (params.get("estado") or "").strip().upper()
    regiao = (params.get("regiao") or "").strip()
    finalizado = (params.get("finalizado") or "Aberto").strip()
    situacao = (params.get("situacao") or "Arquivo Lógico").strip()
    roteiro_ini = (params.get("roteiro_ini") or "").strip().upper()
    roteiro_fim = (params.get("roteiro_fim") or "").strip().upper()

    if cliente_id:
        query = query.filter(Entrega.cliente_id == cliente_id)
    if produto_id:
        query = query.filter(Entrega.produto_id == produto_id)
    if edicao_id:
        query = query.filter(Entrega.edicao_id == edicao_id)
    if lote_id:
        query = query.filter(Entrega.lote_id == lote_id)
    if lista_id:
        query = query.filter(Entrega.lista_atual_id == lista_id)
    if dt_mov:
        query = query.filter(Entrega.data_movimento == dt_mov)
    if dt_cad:
        query = query.filter(Entrega.data_cadastro == dt_cad)
    if dt_col:
        query = query.filter(Entrega.data_coleta == dt_col)
    if estado:
        query = query.filter(Entrega.estado == estado)
    if regiao:
        query = query.filter(Entrega.regiao == regiao)
    if finalizado == "Aberto":
        query = query.filter(Entrega.finalizado.is_(False))
    elif finalizado == "Finalizado":
        query = query.filter(Entrega.finalizado.is_(True))
    if situacao and situacao != "Todos":
        query = query.filter(Entrega.status_label == situacao)
    if roteiro_ini:
        query = query.filter(Entrega.roteiro >= roteiro_ini)
    if roteiro_fim:
        query = query.filter(Entrega.roteiro <= roteiro_fim)

    ordem = (params.get("ordem") or "Arquivo").strip()
    if ordem == "CEP":
        query = query.order_by(Entrega.cep.asc(), Entrega.id.asc())
    elif ordem == "Roteiro":
        query = query.order_by(Entrega.roteiro.asc(), Entrega.cep.asc())
    elif ordem == "Destinatário":
        query = query.order_by(Entrega.destinatario_nome.asc())
    else:
        query = query.order_by(Entrega.id.asc())

    qtd = parse_int(params.get("quantidade"), default_limit) or default_limit
    qtd = max(1, min(qtd, 10000))
    return query.limit(qtd).all()


def query_ars_avulsos(raw_codes: str) -> dict[str, Any]:
    parsed = parse_bulk_codes(raw_codes)
    codes: list[str] = parsed["codes"]  # type: ignore[assignment]
    found: list[Entrega] = []
    not_found: list[str] = []

    if codes:
        matches = scope_query(
            Entrega.query.filter(
                (Entrega.codigo_barras.in_(codes))
                | (Entrega.chave.in_(codes))
                | (Entrega.codigo_entrega.in_(codes))
            ),
            Entrega,
        ).all()
        by_key: dict[str, Entrega] = {}
        for m in matches:
            for k in (m.codigo_barras, m.chave, m.codigo_entrega):
                if k:
                    by_key[k.upper()] = m
        seen_ids: set[int] = set()
        for c in codes:
            ent = by_key.get(c)
            if ent:
                if ent.id not in seen_ids:
                    found.append(ent)
                    seen_ids.add(ent.id)
            else:
                not_found.append(c)

    return {
        "entregas": found,
        "not_found": not_found,
        "total_raw": parsed["total_raw"],
        "total_unique": len(codes),
        "duplicates_removed": parsed["duplicates_removed"],
    }


def rows_to_csv_bytes(columns: list[str], rows: list[dict[str, Any]]) -> bytes:
    output = io.StringIO()
    writer = csv.writer(output, delimiter=";")
    writer.writerow(columns)
    for r in rows:
        writer.writerow([r.get(col, "") for col in columns])
    return ("\ufeff" + output.getvalue()).encode("utf-8")
