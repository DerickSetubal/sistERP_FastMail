from __future__ import annotations

from datetime import date

from flask import Blueprint, Response, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from fastmail.blueprints import next_numeric_code, role_required
from fastmail.extensions import db
from fastmail.models import (
    CicloVida,
    CicloVidaEtapa,
    Cliente,
    Destinatario,
    Distribuidor,
    Edicao,
    Entrega,
    EntregaEvento,
    Entregador,
    FaixaCep,
    FaixaCepItem,
    Insumo,
    InsumoMovimento,
    Lote,
    Modalidade,
    Produto,
    Transportadora,
)
from fastmail.services.audit import log_audit, parse_date, parse_float, parse_int
from fastmail.services.barcode import parse_bulk_codes
from fastmail.services.coverage import ALL_REGIOES, ALL_UFS, clean_cep, lookup_cep_coverage, regiao_from_uf
from fastmail.services.reports import rows_to_csv_bytes

cadastro_bp = Blueprint("cadastro", __name__, url_prefix="/cadastro")


# =====================================================================
# GUIA / RELACIONAMENTO CLIENTE -> PRODUTO -> EDIÇÃO -> FAIXA
# =====================================================================
@cadastro_bp.route("/estrutura-relacionamento")
@login_required
def estrutura_relacionamento():
    return render_template(
        "cadastro/estrutura.html",
        clientes_count=Cliente.query.filter_by(ativo=True).count(),
        produtos_count=Produto.query.filter_by(ativo=True).count(),
        edicoes_count=Edicao.query.filter_by(ativa=True).count(),
        faixas_count=FaixaCep.query.filter_by(ativo=True).count(),
    )


# =====================================================================
# CLIENTES
# =====================================================================
@cadastro_bp.route("/clientes")
@login_required
def clientes():
    codigo = (request.args.get("codigo") or "").strip()
    nome = (request.args.get("cliente") or "").strip()
    ativo_param = request.args.get("ativo", "1")

    query = Cliente.query
    if codigo:
        query = query.filter(Cliente.codigo.ilike(f"%{codigo}%"))
    if nome:
        query = query.filter(Cliente.nome.ilike(f"%{nome}%"))
    if ativo_param == "1":
        query = query.filter(Cliente.ativo.is_(True))
    elif ativo_param == "0":
        query = query.filter(Cliente.ativo.is_(False))

    itens = query.order_by(Cliente.nome.asc()).all()
    return render_template(
        "cadastro/clientes.html",
        clientes=itens,
        filtro={"codigo": codigo, "cliente": nome, "ativo": ativo_param},
    )


@cadastro_bp.route("/clientes/salvar", methods=["POST"])
@login_required
@role_required("Administrador", "Operador Logístico")
def cliente_salvar():
    cid = parse_int(request.form.get("id"))
    codigo = (request.form.get("codigo") or "").strip() or next_numeric_code(Cliente)
    nome = (request.form.get("nome") or "").strip()
    if not nome:
        flash("Informe o nome/razão social do cliente.", "warning")
        return redirect(url_for("cadastro.clientes"))

    dup = Cliente.query.filter(Cliente.codigo == codigo, Cliente.id != (cid or 0)).first()
    if dup:
        flash(f"Já existe outro cliente com o código {codigo}.", "danger")
        return redirect(url_for("cadastro.clientes"))

    if cid:
        cli = Cliente.query.get_or_404(cid)
        acao = "CLIENTE_EDITAR"
    else:
        cli = Cliente()
        db.session.add(cli)
        acao = "CLIENTE_CRIAR"

    cli.codigo = codigo
    cli.nome = nome
    cli.cnpj_cpf = (request.form.get("cnpj_cpf") or "").strip()
    cli.telefone = (request.form.get("telefone") or "").strip()
    cli.email = (request.form.get("email") or "").strip()
    cli.contato = (request.form.get("contato") or "").strip()
    cli.observacoes = (request.form.get("observacoes") or "").strip()
    cli.ativo = request.form.get("ativo") == "1"

    db.session.flush()
    log_audit(acao, "Cliente", f"Cliente {cli.codigo} - {cli.nome} salvo", cli.id)
    db.session.commit()
    flash(f"Cliente '{cli.nome}' salvo com sucesso!", "success")
    return redirect(url_for("cadastro.clientes"))


@cadastro_bp.route("/clientes/<int:cid>/excluir", methods=["POST"])
@login_required
@role_required("Administrador", "Operador Logístico")
def cliente_excluir(cid: int):
    cli = Cliente.query.get_or_404(cid)
    has_entregas = Entrega.query.filter_by(cliente_id=cli.id).first() is not None
    if has_entregas:
        cli.ativo = False
        log_audit("CLIENTE_INATIVAR", "Cliente", f"Cliente {cli.codigo} - {cli.nome} inativado (possui entregas)", cli.id)
        db.session.commit()
        flash(f"Cliente '{cli.nome}' possui entregas vinculadas e foi marcado como Inativo.", "info")
    else:
        nome = cli.nome
        db.session.delete(cli)
        log_audit("CLIENTE_EXCLUIR", "Cliente", f"Cliente {cli.codigo} - {nome} excluído", cid)
        db.session.commit()
        flash(f"Cliente '{nome}' excluído com sucesso.", "success")
    return redirect(url_for("cadastro.clientes"))


# =====================================================================
# PRODUTOS E EDIÇÕES
# =====================================================================
@cadastro_bp.route("/produtos")
@login_required
def produtos():
    cliente_f = request.args.get("cliente_id", "modelos")
    codigo = (request.args.get("codigo") or "").strip()
    nome = (request.args.get("produto") or "").strip()
    ativo_param = request.args.get("ativo", "1")

    query = Produto.query
    if cliente_f == "modelos":
        query = query.filter(Produto.cliente_id.is_(None))
    elif cliente_f != "todos" and cliente_f.isdigit():
        query = query.filter(Produto.cliente_id == int(cliente_f))

    if codigo:
        query = query.filter(Produto.codigo.ilike(f"%{codigo}%"))
    if nome:
        query = query.filter(Produto.nome.ilike(f"%{nome}%"))
    if ativo_param == "1":
        query = query.filter(Produto.ativo.is_(True))
    elif ativo_param == "0":
        query = query.filter(Produto.ativo.is_(False))

    itens = query.order_by(Produto.nome.asc()).all()
    return render_template(
        "cadastro/produtos.html",
        produtos=itens,
        clientes=Cliente.query.filter_by(ativo=True).order_by(Cliente.nome.asc()).all(),
        modalidades=Modalidade.query.filter_by(ativo=True).order_by(Modalidade.nome.asc()).all(),
        ciclos=CicloVida.query.filter_by(ativo=True).order_by(CicloVida.nome.asc()).all(),
        faixas=FaixaCep.query.filter_by(ativo=True).order_by(FaixaCep.nome.asc()).all(),
        filtro={"cliente_id": cliente_f, "codigo": codigo, "produto": nome, "ativo": ativo_param},
    )


@cadastro_bp.route("/produtos/salvar", methods=["POST"])
@login_required
@role_required("Administrador", "Operador Logístico")
def produto_salvar():
    pid = parse_int(request.form.get("id"))
    codigo = (request.form.get("codigo") or "").strip() or next_numeric_code(Produto)
    nome = (request.form.get("nome") or "").strip()
    if not nome:
        flash("Informe o nome do produto.", "warning")
        return redirect(url_for("cadastro.produtos"))

    dup = Produto.query.filter(Produto.codigo == codigo, Produto.id != (pid or 0)).first()
    if dup:
        flash(f"Já existe outro produto com o código {codigo}.", "danger")
        return redirect(url_for("cadastro.produtos"))

    if pid:
        prod = Produto.query.get_or_404(pid)
        acao = "PRODUTO_EDITAR"
    else:
        prod = Produto()
        db.session.add(prod)
        acao = "PRODUTO_CRIAR"

    prod.codigo = codigo
    prod.cliente_id = parse_int(request.form.get("cliente_id"))
    prod.nome = nome
    prod.modalidade_id = parse_int(request.form.get("modalidade_id"))
    prod.ciclo_vida_id = parse_int(request.form.get("ciclo_vida_id"))
    prod.faixa_id = parse_int(request.form.get("faixa_id"))
    prod.peso_padrao = parse_float(request.form.get("peso_padrao"), 0.2)
    prod.valor_unitario = parse_float(request.form.get("valor_unitario"), 0.0)
    prod.ativo = request.form.get("ativo") == "1"

    db.session.flush()
    if not prod.edicoes:
        db.session.add(
            Edicao(
                produto_id=prod.id,
                codigo=f"ED-{date.today().strftime('%Y%m')}",
                nome=f"Edição {date.today().strftime('%m/%Y')}",
                data_movimento=date.today(),
                ativa=True,
            )
        )

    log_audit(acao, "Produto", f"Produto {prod.codigo} - {prod.nome} salvo", prod.id)
    db.session.commit()
    flash(f"Produto '{prod.nome}' salvo com sucesso!", "success")
    return redirect(url_for("cadastro.produtos", cliente_id=str(prod.cliente_id) if prod.cliente_id else "modelos"))


@cadastro_bp.route("/produtos/<int:pid>/excluir", methods=["POST"])
@login_required
@role_required("Administrador", "Operador Logístico")
def produto_excluir(pid: int):
    prod = Produto.query.get_or_404(pid)
    if Entrega.query.filter_by(produto_id=prod.id).first():
        prod.ativo = False
        log_audit("PRODUTO_INATIVAR", "Produto", f"Produto {prod.codigo} - {prod.nome} inativado", prod.id, commit=True)
        flash(f"Produto '{prod.nome}' possui entregas e foi inativado.", "info")
    else:
        nome = prod.nome
        db.session.delete(prod)
        log_audit("PRODUTO_EXCLUIR", "Produto", f"Produto {prod.codigo} - {nome} excluído", pid, commit=True)
        flash(f"Produto '{nome}' excluído.", "success")
    return redirect(url_for("cadastro.produtos"))


@cadastro_bp.route("/produtos/<int:pid>/edicoes", methods=["GET", "POST"])
@login_required
def produto_edicoes(pid: int):
    prod = Produto.query.get_or_404(pid)
    if request.method == "POST":
        codigo = (request.form.get("codigo") or "").strip()
        nome = (request.form.get("nome") or "").strip()
        dt_mov = parse_date(request.form.get("data_movimento"), date.today()) or date.today()
        dt_vcto = parse_date(request.form.get("data_vencimento"))
        if not codigo or not nome:
            flash("Informe código e nome da edição.", "warning")
        else:
            ed = Edicao(
                produto_id=prod.id,
                codigo=codigo,
                nome=nome,
                data_movimento=dt_mov,
                data_vencimento=dt_vcto,
                ativa=request.form.get("ativa", "1") == "1",
            )
            db.session.add(ed)
            db.session.flush()
            log_audit("EDICAO_CRIAR", "Edicao", f"Edição {ed.codigo} vinculada ao produto {prod.nome}", ed.id)
            db.session.commit()
            flash(f"Edição '{ed.nome}' adicionada ao produto!", "success")
        return redirect(url_for("cadastro.produto_edicoes", pid=prod.id))

    return render_template("cadastro/produto_edicoes.html", produto=prod)


@cadastro_bp.route("/api/produtos-edicoes")
@login_required
def api_produtos_edicoes():
    cliente_id = parse_int(request.args.get("cliente_id"))
    produto_id = parse_int(request.args.get("produto_id"))

    prod_q = Produto.query.filter(Produto.ativo.is_(True))
    if cliente_id:
        prod_q = prod_q.filter((Produto.cliente_id == cliente_id) | (Produto.cliente_id.is_(None)))
    produtos_list = [
        {"id": p.id, "codigo": p.codigo, "nome": p.nome, "cliente_id": p.cliente_id, "faixa_id": p.faixa_id, "peso_padrao": p.peso_padrao}
        for p in prod_q.order_by(Produto.nome.asc()).all()
    ]

    ed_q = Edicao.query.filter(Edicao.ativa.is_(True))
    if produto_id:
        ed_q = ed_q.filter(Edicao.produto_id == produto_id)
    edicoes_list = [
        {"id": e.id, "codigo": e.codigo, "nome": e.nome, "produto_id": e.produto_id}
        for e in ed_q.order_by(Edicao.data_movimento.desc()).all()
    ]
    return jsonify({"produtos": produtos_list, "edicoes": edicoes_list})


# =====================================================================
# DESTINATÁRIOS
# =====================================================================
@cadastro_bp.route("/destinatarios", methods=["GET", "POST"])
@login_required
def destinatarios():
    if request.method == "POST":
        did = parse_int(request.form.get("id"))
        nome = (request.form.get("nome") or "").strip()
        if not nome:
            flash("Informe o nome do destinatário.", "warning")
            return redirect(url_for("cadastro.destinatarios"))

        dest = Destinatario.query.get_or_404(did) if did else Destinatario()
        if not did:
            db.session.add(dest)

        dest.nome = nome
        dest.cpf_cnpj = (request.form.get("cpf_cnpj") or "").strip()
        dest.cep = clean_cep(request.form.get("cep"))
        dest.endereco = (request.form.get("endereco") or "").strip()
        dest.numero = (request.form.get("numero") or "").strip()
        dest.complemento = (request.form.get("complemento") or "").strip()
        dest.bairro = (request.form.get("bairro") or "").strip()
        dest.cidade = (request.form.get("cidade") or "").strip()
        dest.estado = (request.form.get("estado") or "BA").strip().upper()
        dest.telefone = (request.form.get("telefone") or "").strip()
        dest.email = (request.form.get("email") or "").strip()

        cov = lookup_cep_coverage(dest.cep)
        dest.roteiro = (request.form.get("roteiro") or "").strip() or (cov.roteiro if cov else "")
        dest.ativo = request.form.get("ativo", "1") == "1"

        db.session.flush()
        log_audit("DESTINATARIO_SALVAR", "Destinatario", f"Destinatário {dest.nome} salvo", dest.id)
        db.session.commit()
        flash(f"Destinatário '{dest.nome}' salvo!", "success")
        return redirect(url_for("cadastro.destinatarios"))

    q = (request.args.get("q") or "").strip()
    query = Destinatario.query
    if q:
        like = f"%{q}%"
        query = query.filter((Destinatario.nome.ilike(like)) | (Destinatario.cep.ilike(like)) | (Destinatario.cidade.ilike(like)))
    itens = query.order_by(Destinatario.nome.asc()).all()
    return render_template("cadastro/destinatarios.html", destinatarios=itens, q=q, ufs=ALL_UFS)


@cadastro_bp.route("/destinatarios/<int:did>/excluir", methods=["POST"])
@login_required
def destinatario_excluir(did: int):
    dest = Destinatario.query.get_or_404(did)
    nome = dest.nome
    db.session.delete(dest)
    log_audit("DESTINATARIO_EXCLUIR", "Destinatario", f"Destinatário {nome} excluído", did, commit=True)
    flash(f"Destinatário '{nome}' removido.", "success")
    return redirect(url_for("cadastro.destinatarios"))


# =====================================================================
# ENTREGAS (Completa, Somente Código, Insumos)
# =====================================================================
@cadastro_bp.route("/entregas")
@login_required
def entregas():
    q = (request.args.get("q") or "").strip()
    cliente_id = parse_int(request.args.get("cliente_id"))
    query = Entrega.query.filter(Entrega.arquivada_historico.is_(False))
    if cliente_id:
        query = query.filter(Entrega.cliente_id == cliente_id)
    if q:
        like = f"%{q}%"
        query = query.filter(
            (Entrega.codigo_entrega.ilike(like))
            | (Entrega.codigo_barras.ilike(like))
            | (Entrega.chave.ilike(like))
            | (Entrega.destinatario_nome.ilike(like))
        )
    itens = query.order_by(Entrega.id.desc()).limit(100).all()
    return render_template(
        "cadastro/entregas_lista.html",
        entregas=itens,
        clientes=Cliente.query.filter_by(ativo=True).order_by(Cliente.nome.asc()).all(),
        q=q,
        cliente_id=cliente_id,
    )


@cadastro_bp.route("/entregas/nova", methods=["GET", "POST"])
@login_required
def entrega_nova():
    if request.method == "POST":
        cliente_id = parse_int(request.form.get("cliente_id"))
        produto_id = parse_int(request.form.get("produto_id"))
        edicao_id = parse_int(request.form.get("edicao_id"))
        dt_mov = parse_date(request.form.get("data_movimento"), date.today()) or date.today()
        cod_barras = (request.form.get("codigo_barras") or "").strip().upper()
        dest_nome = (request.form.get("destinatario_nome") or "").strip()
        identificacao = (request.form.get("identificacao") or "").strip()

        if not cod_barras:
            cod_barras = f"FM{date.today().strftime('%y%m%d')}{next_numeric_code(Entrega, 'codigo_entrega', 100001)}"
        if Entrega.query.filter_by(codigo_barras=cod_barras).first():
            flash(f"O código de barras '{cod_barras}' já está cadastrado!", "danger")
            return redirect(url_for("cadastro.entrega_nova"))

        prod = Produto.query.get(produto_id) if produto_id else None
        cep_raw = clean_cep(request.form.get("cep"))
        cov = lookup_cep_coverage(cep_raw, prod.faixa_id if prod else None)
        estado = (request.form.get("estado") or (cov.estado if cov else "BA")).strip().upper()
        pre_nota = request.form.get("pre_nota") == "1"

        status_cod = "PRE_NOTA" if pre_nota else "CADASTRADA"
        status_lbl = "Pré Nota" if pre_nota else "Cadastrada"

        cod_ent = next_numeric_code(Entrega, "codigo_entrega", 100001)
        ent = Entrega(
            codigo_entrega=cod_ent,
            codigo_barras=cod_barras,
            identificacao=identificacao or f"ID-{cod_ent}",
            chave=(request.form.get("chave") or "").strip().upper(),
            pre_nota=pre_nota,
            cliente_id=cliente_id,
            produto_id=produto_id,
            edicao_id=edicao_id,
            distribuidor_id=cov.distribuidor_id if cov and cov.distribuidor_id else current_user.distribuidor_id,
            modalidade_id=prod.modalidade_id if prod else None,
            ciclo_vida_id=prod.ciclo_vida_id if prod else None,
            faixa_id=cov.faixa_id if cov else (prod.faixa_id if prod else None),
            destinatario_id=parse_int(request.form.get("destinatario_id")),
            destinatario_nome=dest_nome,
            cep=cep_raw,
            endereco=(request.form.get("endereco") or "").strip(),
            numero=(request.form.get("numero") or "").strip(),
            complemento=(request.form.get("complemento") or "").strip(),
            bairro=(request.form.get("bairro") or "").strip(),
            cidade=(request.form.get("cidade") or (cov.cidade if cov else "")).strip(),
            estado=estado,
            regiao=cov.regiao if cov else regiao_from_uf(estado),
            telefone=(request.form.get("telefone") or "").strip(),
            roteiro=(request.form.get("roteiro") or (cov.roteiro if cov else "R01")).strip().upper(),
            lote_id=parse_int(request.form.get("lote_id")),
            peso=parse_float(request.form.get("peso"), prod.peso_padrao if prod else 0.2),
            quantidade=parse_int(request.form.get("quantidade"), 1) or 1,
            nf_numero=(request.form.get("nf_numero") or "").strip(),
            nf_valor=parse_float(request.form.get("nf_valor"), 0.0),
            observacoes=(request.form.get("observacoes") or "").strip(),
            status_codigo=status_cod,
            status_label=status_lbl,
            data_movimento=dt_mov,
            data_cadastro=date.today(),
        )
        db.session.add(ent)
        db.session.flush()
        db.session.add(
            EntregaEvento(
                entrega_id=ent.id,
                status_codigo=status_cod,
                status_label=status_lbl,
                descricao="Entrega cadastrada manualmente via formulário completo",
                local=ent.cidade,
                usuario_nome=current_user.username,
            )
        )
        log_audit("ENTREGA_CRIAR", "Entrega", f"Entrega {ent.codigo_entrega} ({ent.codigo_barras}) cadastrada", ent.id)
        db.session.commit()
        flash(f"Entrega {ent.codigo_entrega} ({ent.codigo_barras}) cadastrada com sucesso!", "success")
        return redirect(url_for("consulta.entrega_detalhe", eid=ent.id))

    return render_template(
        "cadastro/entrega_form.html",
        clientes=Cliente.query.filter_by(ativo=True).order_by(Cliente.nome.asc()).all(),
        produtos=Produto.query.filter_by(ativo=True).order_by(Produto.nome.asc()).all(),
        edicoes=Edicao.query.filter_by(ativa=True).order_by(Edicao.data_movimento.desc()).all(),
        destinatarios=Destinatario.query.filter_by(ativo=True).order_by(Destinatario.nome.asc()).all(),
        lotes=Lote.query.order_by(Lote.created_at.desc()).all(),
        ufs=ALL_UFS,
        hoje=date.today().isoformat(),
    )


@cadastro_bp.route("/entregas/somente-codigo", methods=["GET", "POST"])
@login_required
def entrega_somente_codigo():
    resumo = None
    if request.method == "POST":
        cliente_id = parse_int(request.form.get("cliente_id"))
        produto_id = parse_int(request.form.get("produto_id"))
        edicao_id = parse_int(request.form.get("edicao_id"))
        dt_mov = parse_date(request.form.get("data_movimento"), date.today()) or date.today()
        pre_nota = request.form.get("pre_nota") == "1"
        raw_codes = request.form.get("codigos") or ""

        parsed = parse_bulk_codes(raw_codes)
        codes: list[str] = parsed["codes"]  # type: ignore[assignment]
        criados = 0
        existentes: list[str] = []
        prod = Produto.query.get(produto_id) if produto_id else None

        status_cod = "PRE_NOTA" if pre_nota else "CADASTRADA"
        status_lbl = "Pré Nota" if pre_nota else "Cadastrada"

        base_num = int(next_numeric_code(Entrega, "codigo_entrega", 100001))
        for code in codes:
            if Entrega.query.filter_by(codigo_barras=code).first():
                existentes.append(code)
                continue
            cod_ent = str(base_num)
            base_num += 1
            ent = Entrega(
                codigo_entrega=cod_ent,
                codigo_barras=code,
                identificacao=f"SC-{cod_ent}",
                pre_nota=pre_nota,
                cliente_id=cliente_id,
                produto_id=produto_id,
                edicao_id=edicao_id,
                distribuidor_id=current_user.distribuidor_id,
                modalidade_id=prod.modalidade_id if prod else None,
                ciclo_vida_id=prod.ciclo_vida_id if prod else None,
                faixa_id=prod.faixa_id if prod else None,
                destinatario_nome="A Completar (Somente Código)",
                status_codigo=status_cod,
                status_label=status_lbl,
                data_movimento=dt_mov,
                data_cadastro=date.today(),
            )
            db.session.add(ent)
            db.session.flush()
            db.session.add(
                EntregaEvento(
                    entrega_id=ent.id,
                    status_codigo=status_cod,
                    status_label=status_lbl,
                    descricao="Lançamento rápido Somente Código",
                    usuario_nome=current_user.username,
                )
            )
            criados += 1

        log_audit("ENTREGA_SOMENTE_CODIGO", "Entrega", f"Lançamento em lote Somente Código: {criados} criados", commit=False)
        db.session.commit()
        resumo = {
            "criados": criados,
            "existentes": existentes,
            "duplicates_removed": parsed["duplicates_removed"],
        }
        flash(f"{criados} entrega(s) registrada(s) no modo Somente Código!", "success")

    return render_template(
        "cadastro/entrega_somente_codigo.html",
        clientes=Cliente.query.filter_by(ativo=True).order_by(Cliente.nome.asc()).all(),
        produtos=Produto.query.filter_by(ativo=True).order_by(Produto.nome.asc()).all(),
        edicoes=Edicao.query.filter_by(ativa=True).order_by(Edicao.data_movimento.desc()).all(),
        hoje=date.today().isoformat(),
        resumo=resumo,
    )


@cadastro_bp.route("/entregas/insumos", methods=["GET", "POST"])
@login_required
def entrega_insumos():
    if request.method == "POST":
        insumo_id = parse_int(request.form.get("insumo_id"))
        cliente_id = parse_int(request.form.get("cliente_id"))
        distribuidor_id = parse_int(request.form.get("distribuidor_id")) or current_user.distribuidor_id
        qtd = parse_int(request.form.get("quantidade"), 1) or 1
        dest_nome = (request.form.get("destinatario_nome") or "").strip()
        cod_barras = (request.form.get("codigo_barras") or "").strip().upper()

        insumo = Insumo.query.get_or_404(insumo_id)
        if qtd <= 0:
            flash("A quantidade deve ser maior que zero.", "warning")
            return redirect(url_for("cadastro.entrega_insumos"))

        cod_ent = next_numeric_code(Entrega, "codigo_entrega", 100001)
        if not cod_barras:
            cod_barras = f"INS{date.today().strftime('%y%m%d')}{cod_ent}"

        ent = Entrega(
            codigo_entrega=cod_ent,
            codigo_barras=cod_barras,
            identificacao=f"INS-{insumo.codigo}",
            cliente_id=cliente_id,
            distribuidor_id=distribuidor_id,
            destinatario_nome=dest_nome or "Remessa de Insumo Operacional",
            cidade=(request.form.get("cidade") or "").strip(),
            estado=(request.form.get("estado") or "BA").strip().upper(),
            quantidade=qtd,
            eh_insumo=True,
            insumo_id=insumo.id,
            observacoes=(request.form.get("observacoes") or f"Insumo: {insumo.nome} ({qtd} {insumo.unidade})").strip(),
            status_codigo="CADASTRADA",
            status_label="Cadastrada",
            data_movimento=date.today(),
            data_cadastro=date.today(),
        )
        db.session.add(ent)
        insumo.estoque_atual = max(0, insumo.estoque_atual - qtd)
        db.session.add(
            InsumoMovimento(
                insumo_id=insumo.id,
                cliente_id=cliente_id,
                distribuidor_id=distribuidor_id,
                tipo="SAIDA",
                quantidade=qtd,
                observacao=f"Entrega de Insumo {cod_ent} ({cod_barras})",
                usuario_nome=current_user.username,
            )
        )
        db.session.flush()
        db.session.add(
            EntregaEvento(
                entrega_id=ent.id,
                status_codigo="CADASTRADA",
                status_label="Cadastrada",
                descricao=f"Entrega de Insumo: {qtd} {insumo.unidade} de {insumo.nome}",
                usuario_nome=current_user.username,
            )
        )
        log_audit("ENTREGA_INSUMO", "Entrega", f"Entrega de insumo {ent.codigo_entrega} ({qtd}x {insumo.nome})", ent.id)
        db.session.commit()
        flash(f"Entrega de Insumo {ent.codigo_entrega} registrada e estoque atualizado!", "success")
        return redirect(url_for("cadastro.entrega_insumos"))

    entregas_ins = Entrega.query.filter_by(eh_insumo=True).order_by(Entrega.id.desc()).limit(25).all()
    return render_template(
        "cadastro/entrega_insumos.html",
        insumos=Insumo.query.filter_by(ativo=True).order_by(Insumo.nome.asc()).all(),
        clientes=Cliente.query.filter_by(ativo=True).order_by(Cliente.nome.asc()).all(),
        distribuidores=Distribuidor.query.filter_by(ativo=True).order_by(Distribuidor.nome.asc()).all(),
        entregas_insumos=entregas_ins,
        ufs=ALL_UFS,
    )


# =====================================================================
# INSUMOS (CATÁLOGO E ESTOQUE)
# =====================================================================
@cadastro_bp.route("/insumos", methods=["GET", "POST"])
@login_required
def insumos():
    if request.method == "POST":
        action = request.form.get("action") or "save"
        if action == "movimento":
            iid = parse_int(request.form.get("insumo_id"))
            ins = Insumo.query.get_or_404(iid)
            tipo = request.form.get("tipo") or "ENTRADA"
            qtd = parse_int(request.form.get("quantidade"), 0) or 0
            if qtd > 0:
                if tipo == "ENTRADA":
                    ins.estoque_atual += qtd
                else:
                    ins.estoque_atual = max(0, ins.estoque_atual - qtd)
                db.session.add(
                    InsumoMovimento(
                        insumo_id=ins.id,
                        tipo=tipo,
                        quantidade=qtd,
                        observacao=(request.form.get("observacao") or "").strip(),
                        usuario_nome=current_user.username,
                    )
                )
                log_audit("INSUMO_MOVIMENTO", "Insumo", f"{tipo} de {qtd} {ins.unidade} em {ins.nome}", ins.id)
                db.session.commit()
                flash(f"Movimentação ({tipo}) registrada em '{ins.nome}'.", "success")
        else:
            iid = parse_int(request.form.get("id"))
            ins = Insumo.query.get_or_404(iid) if iid else Insumo()
            if not iid:
                db.session.add(ins)
            ins.codigo = (request.form.get("codigo") or "").strip() or f"INS-{next_numeric_code(Insumo)}"
            ins.nome = (request.form.get("nome") or "").strip()
            ins.unidade = (request.form.get("unidade") or "UN").strip().upper()
            if not iid:
                ins.estoque_atual = parse_int(request.form.get("estoque_atual"), 0) or 0
            ins.estoque_minimo = parse_int(request.form.get("estoque_minimo"), 10) or 10
            ins.ativo = request.form.get("ativo", "1") == "1"
            db.session.flush()
            log_audit("INSUMO_SALVAR", "Insumo", f"Insumo {ins.codigo} - {ins.nome} salvo", ins.id)
            db.session.commit()
            flash(f"Insumo '{ins.nome}' salvo!", "success")
        return redirect(url_for("cadastro.insumos"))

    return render_template(
        "cadastro/insumos.html",
        insumos=Insumo.query.order_by(Insumo.nome.asc()).all(),
        movimentos=InsumoMovimento.query.order_by(InsumoMovimento.created_at.desc()).limit(20).all(),
    )


# =====================================================================
# OPERACIONAL: DISTRIBUIDORES, ENTREGADORES, FAIXAS DE CEP, TRANSPORTADORAS
# =====================================================================
@cadastro_bp.route("/distribuidores", methods=["GET", "POST"])
@login_required
def distribuidores():
    if request.method == "POST":
        did = parse_int(request.form.get("id"))
        dist = Distribuidor.query.get_or_404(did) if did else Distribuidor()
        if not did:
            db.session.add(dist)
        dist.codigo = (request.form.get("codigo") or "").strip() or next_numeric_code(Distribuidor)
        dist.nome = (request.form.get("nome") or "").strip()
        dist.telefone1 = (request.form.get("telefone1") or "").strip()
        dist.telefone2 = (request.form.get("telefone2") or "").strip()
        dist.cidade = (request.form.get("cidade") or "").strip()
        dist.estado = (request.form.get("estado") or "BA").strip().upper()
        dist.responsavel = (request.form.get("responsavel") or "").strip()
        dist.email = (request.form.get("email") or "").strip()
        dist.ativo = request.form.get("ativo", "1") == "1"
        db.session.flush()
        log_audit("DISTRIBUIDOR_SALVAR", "Distribuidor", f"Distribuidor {dist.codigo} - {dist.nome} salvo", dist.id)
        db.session.commit()
        flash(f"Distribuidor '{dist.nome}' salvo!", "success")
        return redirect(url_for("cadastro.distribuidores"))

    codigo = (request.args.get("codigo") or "").strip()
    nome = (request.args.get("distribuidor") or "").strip()
    ativo_param = request.args.get("ativo", "1")
    query = Distribuidor.query
    if codigo:
        query = query.filter(Distribuidor.codigo.ilike(f"%{codigo}%"))
    if nome:
        query = query.filter(Distribuidor.nome.ilike(f"%{nome}%"))
    if ativo_param == "1":
        query = query.filter(Distribuidor.ativo.is_(True))
    elif ativo_param == "0":
        query = query.filter(Distribuidor.ativo.is_(False))

    return render_template(
        "cadastro/distribuidores.html",
        distribuidores=query.order_by(Distribuidor.nome.asc()).all(),
        filtro={"codigo": codigo, "distribuidor": nome, "ativo": ativo_param},
        ufs=ALL_UFS,
    )


@cadastro_bp.route("/distribuidores/<int:did>/excluir", methods=["POST"])
@login_required
def distribuidor_excluir(did: int):
    dist = Distribuidor.query.get_or_404(did)
    dist.ativo = False
    log_audit("DISTRIBUIDOR_INATIVAR", "Distribuidor", f"Distribuidor {dist.nome} inativado", dist.id, commit=True)
    flash(f"Distribuidor '{dist.nome}' inativado.", "info")
    return redirect(url_for("cadastro.distribuidores"))


@cadastro_bp.route("/entregadores", methods=["GET", "POST"])
@login_required
def entregadores():
    if request.method == "POST":
        eid = parse_int(request.form.get("id"))
        dist_id = parse_int(request.form.get("distribuidor_id")) or current_user.distribuidor_id
        if not dist_id:
            flash("Cadastre e selecione um Distribuidor antes de cadastrar um entregador.", "warning")
            return redirect(url_for("cadastro.entregadores"))
        ent = Entregador.query.get_or_404(eid) if eid else Entregador()
        if not eid:
            db.session.add(ent)
        ent.codigo = (request.form.get("codigo") or "").strip() or next_numeric_code(Entregador, start=101)
        ent.distribuidor_id = dist_id
        ent.nome = (request.form.get("nome") or "").strip()
        ent.celular = (request.form.get("celular") or "").strip()
        ent.telefone = (request.form.get("telefone") or "").strip()
        ent.cpf = (request.form.get("cpf") or "").strip()
        ent.veiculo = (request.form.get("veiculo") or "").strip()
        ent.roteiro_padrao = (request.form.get("roteiro_padrao") or "").strip().upper()
        ent.ativo = request.form.get("ativo", "1") == "1"
        db.session.flush()
        log_audit("ENTREGADOR_SALVAR", "Entregador", f"Entregador {ent.codigo} - {ent.nome} salvo", ent.id)
        db.session.commit()
        flash(f"Entregador '{ent.nome}' salvo!", "success")
        return redirect(url_for("cadastro.entregadores"))

    distribuidor_id = parse_int(request.args.get("distribuidor_id"))
    nome = (request.args.get("entregador") or "").strip()
    ativo_param = request.args.get("ativo", "1")

    query = Entregador.query
    if distribuidor_id:
        query = query.filter(Entregador.distribuidor_id == distribuidor_id)
    if nome:
        query = query.filter(Entregador.nome.ilike(f"%{nome}%"))
    if ativo_param == "1":
        query = query.filter(Entregador.ativo.is_(True))
    elif ativo_param == "0":
        query = query.filter(Entregador.ativo.is_(False))

    return render_template(
        "cadastro/entregadores.html",
        entregadores=query.order_by(Entregador.nome.asc()).all(),
        distribuidores=Distribuidor.query.filter_by(ativo=True).order_by(Distribuidor.nome.asc()).all(),
        filtro={"distribuidor_id": distribuidor_id, "entregador": nome, "ativo": ativo_param},
    )


@cadastro_bp.route("/entregadores/<int:eid>/excluir", methods=["POST"])
@login_required
def entregador_excluir(eid: int):
    ent = Entregador.query.get_or_404(eid)
    ent.ativo = False
    log_audit("ENTREGADOR_INATIVAR", "Entregador", f"Entregador {ent.nome} inativado", ent.id, commit=True)
    flash(f"Entregador '{ent.nome}' inativado.", "info")
    return redirect(url_for("cadastro.entregadores"))


@cadastro_bp.route("/faixas-cep", methods=["GET", "POST"])
@login_required
def faixas_cep():
    if request.method == "POST":
        fid = parse_int(request.form.get("id"))
        fx = FaixaCep.query.get_or_404(fid) if fid else FaixaCep()
        if not fid:
            db.session.add(fx)
        fx.codigo = (request.form.get("codigo") or "").strip() or next_numeric_code(FaixaCep)
        fx.nome = (request.form.get("nome") or "").strip().upper()
        fx.descricao = (request.form.get("descricao") or "").strip()
        fx.ativo = request.form.get("ativo", "1") == "1"
        db.session.flush()
        log_audit("FAIXA_SALVAR", "FaixaCep", f"Faixa {fx.codigo} - {fx.nome} salva", fx.id)
        db.session.commit()
        flash(f"Faixa de CEP '{fx.nome}' salva!", "success")
        return redirect(url_for("cadastro.faixas_cep"))

    codigo = (request.args.get("codigo") or "").strip()
    nome = (request.args.get("faixa") or "").strip()
    query = FaixaCep.query
    if codigo:
        query = query.filter(FaixaCep.codigo.ilike(f"%{codigo}%"))
    if nome:
        query = query.filter(FaixaCep.nome.ilike(f"%{nome}%"))
    return render_template(
        "cadastro/faixas_cep.html",
        faixas=query.order_by(FaixaCep.nome.asc()).all(),
        filtro={"codigo": codigo, "faixa": nome},
    )


@cadastro_bp.route("/faixas-cep/<int:fid>/itens", methods=["GET", "POST"])
@login_required
def faixa_cep_itens(fid: int):
    fx = FaixaCep.query.get_or_404(fid)
    if request.method == "POST":
        c_ini = clean_cep(request.form.get("cep_inicial"))
        c_fim = clean_cep(request.form.get("cep_final"))
        roteiro = (request.form.get("roteiro") or "").strip().upper()
        uf = (request.form.get("estado") or "BA").strip().upper()
        if len(c_ini) != 8 or len(c_fim) != 8 or not roteiro:
            flash("Informe CEP Inicial (8 dígitos), CEP Final (8 dígitos) e Roteiro.", "warning")
        else:
            if c_ini > c_fim:
                c_ini, c_fim = c_fim, c_ini
            item = FaixaCepItem(
                faixa_id=fx.id,
                cep_inicial=c_ini,
                cep_final=c_fim,
                roteiro=roteiro,
                cidade=(request.form.get("cidade") or "").strip(),
                estado=uf,
                regiao=request.form.get("regiao") or regiao_from_uf(uf),
                prazo_dias=parse_int(request.form.get("prazo_dias"), 3) or 3,
                distribuidor_id=parse_int(request.form.get("distribuidor_id")),
            )
            db.session.add(item)
            log_audit("FAIXA_ITEM_ADD", "FaixaCepItem", f"Intervalo {c_ini}-{c_fim} ({roteiro}) na faixa {fx.nome}", fx.id)
            db.session.commit()
            flash("Intervalo de CEP adicionado à faixa!", "success")
        return redirect(url_for("cadastro.faixa_cep_itens", fid=fx.id))

    return render_template(
        "cadastro/faixa_cep_itens.html",
        faixa=fx,
        distribuidores=Distribuidor.query.filter_by(ativo=True).order_by(Distribuidor.nome.asc()).all(),
        ufs=ALL_UFS,
        regioes=ALL_REGIOES,
    )


@cadastro_bp.route("/faixas-cep/<int:fid>/itens/<int:iid>/excluir", methods=["POST"])
@login_required
def faixa_cep_item_excluir(fid: int, iid: int):
    item = FaixaCepItem.query.filter_by(id=iid, faixa_id=fid).first_or_404()
    db.session.delete(item)
    log_audit("FAIXA_ITEM_DEL", "FaixaCepItem", f"Intervalo {item.cep_inicial}-{item.cep_final} removido", fid, commit=True)
    flash("Intervalo removido.", "info")
    return redirect(url_for("cadastro.faixa_cep_itens", fid=fid))


@cadastro_bp.route("/faixas-cep/<int:fid>/exportar")
@login_required
def faixa_cep_exportar(fid: int):
    fx = FaixaCep.query.get_or_404(fid)
    cols = ["CEP Inicial", "CEP Final", "Roteiro", "Cidade", "UF", "Região", "Prazo (dias)", "Distribuidor"]
    rows = [
        {
            "CEP Inicial": i.cep_inicial,
            "CEP Final": i.cep_final,
            "Roteiro": i.roteiro,
            "Cidade": i.cidade,
            "UF": i.estado,
            "Região": i.regiao,
            "Prazo (dias)": i.prazo_dias,
            "Distribuidor": i.distribuidor.nome if i.distribuidor else "",
        }
        for i in fx.itens
    ]
    return Response(
        rows_to_csv_bytes(cols, rows),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename=faixa_{fx.codigo}_{fx.nome}.csv"},
    )


@cadastro_bp.route("/transportadoras", methods=["GET", "POST"])
@login_required
def transportadoras():
    if request.method == "POST":
        tid = parse_int(request.form.get("id"))
        tr = Transportadora.query.get_or_404(tid) if tid else Transportadora()
        if not tid:
            db.session.add(tr)
        tr.codigo = (request.form.get("codigo") or "").strip() or next_numeric_code(Transportadora)
        tr.nome = (request.form.get("nome") or "").strip()
        tr.cnpj = (request.form.get("cnpj") or "").strip()
        tr.telefone = (request.form.get("telefone") or "").strip()
        tr.contato = (request.form.get("contato") or "").strip()
        tr.email = (request.form.get("email") or "").strip()
        tr.ativo = request.form.get("ativo", "1") == "1"
        db.session.flush()
        log_audit("TRANSPORTADORA_SALVAR", "Transportadora", f"Transportadora {tr.codigo} - {tr.nome} salva", tr.id)
        db.session.commit()
        flash(f"Transportadora '{tr.nome}' salva!", "success")
        return redirect(url_for("cadastro.transportadoras"))

    codigo = (request.args.get("codigo") or "").strip()
    nome = (request.args.get("transportadora") or "").strip()
    ativo_param = request.args.get("ativo", "1")
    query = Transportadora.query
    if codigo:
        query = query.filter(Transportadora.codigo.ilike(f"%{codigo}%"))
    if nome:
        query = query.filter(Transportadora.nome.ilike(f"%{nome}%"))
    if ativo_param == "1":
        query = query.filter(Transportadora.ativo.is_(True))
    elif ativo_param == "0":
        query = query.filter(Transportadora.ativo.is_(False))
    return render_template(
        "cadastro/transportadoras.html",
        transportadoras=query.order_by(Transportadora.nome.asc()).all(),
        filtro={"codigo": codigo, "transportadora": nome, "ativo": ativo_param},
    )


@cadastro_bp.route("/transportadoras/<int:tid>/excluir", methods=["POST"])
@login_required
def transportadora_excluir(tid: int):
    tr = Transportadora.query.get_or_404(tid)
    tr.ativo = False
    log_audit("TRANSPORTADORA_INATIVAR", "Transportadora", f"Transportadora {tr.nome} inativada", tr.id, commit=True)
    flash(f"Transportadora '{tr.nome}' inativada.", "info")
    return redirect(url_for("cadastro.transportadoras"))


# =====================================================================
# OUTROS CADASTROS: MODALIDADES & CICLO DE VIDA / STATUS
# =====================================================================
@cadastro_bp.route("/modalidades", methods=["GET", "POST"])
@login_required
def modalidades():
    if request.method == "POST":
        mid = parse_int(request.form.get("id"))
        mod = Modalidade.query.get_or_404(mid) if mid else Modalidade()
        if not mid:
            db.session.add(mod)
        mod.codigo = (request.form.get("codigo") or "").strip() or next_numeric_code(Modalidade)
        mod.nome = (request.form.get("nome") or "").strip()
        mod.descricao = (request.form.get("descricao") or "").strip()
        mod.ativo = request.form.get("ativo", "1") == "1"
        db.session.flush()
        log_audit("MODALIDADE_SALVAR", "Modalidade", f"Modalidade {mod.codigo} - {mod.nome} salva", mod.id)
        db.session.commit()
        flash(f"Modalidade '{mod.nome}' salva!", "success")
        return redirect(url_for("cadastro.modalidades"))

    nome = (request.args.get("modalidade") or "").strip()
    ativo_param = request.args.get("ativo", "1")
    query = Modalidade.query
    if nome:
        query = query.filter(Modalidade.nome.ilike(f"%{nome}%"))
    if ativo_param == "1":
        query = query.filter(Modalidade.ativo.is_(True))
    elif ativo_param == "0":
        query = query.filter(Modalidade.ativo.is_(False))
    return render_template(
        "cadastro/modalidades.html",
        modalidades=query.order_by(Modalidade.nome.asc()).all(),
        filtro={"modalidade": nome, "ativo": ativo_param},
    )


@cadastro_bp.route("/ciclos-de-vida", methods=["GET", "POST"])
@login_required
def ciclos_vida():
    if request.method == "POST":
        cid = parse_int(request.form.get("id"))
        cv = CicloVida.query.get_or_404(cid) if cid else CicloVida()
        if not cid:
            db.session.add(cv)
        cv.codigo = (request.form.get("codigo") or "").strip() or next_numeric_code(CicloVida)
        cv.nome = (request.form.get("nome") or "").strip()
        cv.descricao = (request.form.get("descricao") or "").strip()
        cv.ativo = request.form.get("ativo", "1") == "1"
        db.session.flush()
        log_audit("CICLO_VIDA_SALVAR", "CicloVida", f"Ciclo {cv.codigo} - {cv.nome} salvo", cv.id)
        db.session.commit()
        flash(f"Ciclo de Vida '{cv.nome}' salvo!", "success")
        return redirect(url_for("cadastro.ciclos_vida"))

    codigo = (request.args.get("codigo") or "").strip()
    nome = (request.args.get("ciclo") or "").strip()
    query = CicloVida.query
    if codigo:
        query = query.filter(CicloVida.codigo.ilike(f"%{codigo}%"))
    if nome:
        query = query.filter(CicloVida.nome.ilike(f"%{nome}%"))
    return render_template(
        "cadastro/ciclos_vida.html",
        ciclos=query.order_by(CicloVida.nome.asc()).all(),
        filtro={"codigo": codigo, "ciclo": nome},
    )


@cadastro_bp.route("/ciclos-de-vida/<int:cid>/etapas", methods=["GET", "POST"])
@login_required
def ciclo_vida_etapas(cid: int):
    cv = CicloVida.query.get_or_404(cid)
    if request.method == "POST":
        etapa = CicloVidaEtapa(
            ciclo_vida_id=cv.id,
            ordem=parse_int(request.form.get("ordem"), len(cv.etapas) + 1) or 1,
            codigo_status=(request.form.get("codigo_status") or "").strip().upper(),
            nome=(request.form.get("nome") or "").strip(),
            cor=(request.form.get("cor") or "secondary").strip(),
            eh_inicial=request.form.get("eh_inicial") == "1",
            eh_final_entrega=request.form.get("eh_final_entrega") == "1",
            eh_pendencia=request.form.get("eh_pendencia") == "1",
            eh_devolucao=request.form.get("eh_devolucao") == "1",
        )
        db.session.add(etapa)
        log_audit("CICLO_ETAPA_ADD", "CicloVidaEtapa", f"Etapa {etapa.nome} adicionada ao ciclo {cv.nome}", cv.id)
        db.session.commit()
        flash("Etapa de status adicionada ao ciclo!", "success")
        return redirect(url_for("cadastro.ciclo_vida_etapas", cid=cv.id))
    return render_template("cadastro/ciclo_vida_etapas.html", ciclo=cv)


@cadastro_bp.route("/api/cep/<cep>")
@login_required
def api_cep_lookup(cep: str):
    item = lookup_cep_coverage(cep)
    if not item:
        return jsonify({"found": False})
    return jsonify({
        "found": True,
        "roteiro": item.roteiro,
        "cidade": item.cidade,
        "estado": item.estado,
        "regiao": item.regiao,
        "prazo_dias": item.prazo_dias,
        "faixa_nome": item.faixa.nome,
        "distribuidor": item.distribuidor.nome if item.distribuidor else None,
    })
