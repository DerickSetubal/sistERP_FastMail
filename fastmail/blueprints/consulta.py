from __future__ import annotations

import base64
import mimetypes
import uuid
from pathlib import Path

from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from werkzeug.utils import secure_filename

from fastmail.blueprints import role_required
from fastmail.extensions import db
from fastmail.models import AuditLog, Cliente, Entrega, EntregaDigitalizacao, EntregaEvento, ListaItem, Produto
from fastmail.services.audit import get_status_meta, log_audit, parse_date, parse_int

consulta_bp = Blueprint("consulta", __name__, url_prefix="/consulta")

ALLOWED_SCAN_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf"}


def _save_digitalizacao_bytes(ent: Entrega, filename: str, raw_bytes: bytes, mime_type: str, origem: str, usuario_nome: str) -> EntregaDigitalizacao:
    safe_name = secure_filename(filename) or f"ar_{ent.codigo_barras}.jpg"
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_SCAN_EXTS:
        ext = ".jpg"
        safe_name = f"{Path(safe_name).stem}{ext}"

    rel_path = Path("uploads") / "digitalizacoes" / f"{uuid.uuid4().hex}_{safe_name}"
    abs_path = Path(current_app.instance_path) / rel_path
    abs_path.parent.mkdir(parents=True, exist_ok=True)
    abs_path.write_bytes(raw_bytes)

    dig = EntregaDigitalizacao(
        entrega_id=ent.id,
        nome_arquivo=safe_name,
        caminho_relativo=rel_path.as_posix(),
        mime_type=mime_type or mimetypes.guess_type(safe_name)[0] or "image/jpeg",
        origem=origem,
        enviado_por=usuario_nome,
    )
    db.session.add(dig)
    return dig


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


@consulta_bp.route("/entregas/<int:eid>/imprimir-ar")
@login_required
def imprimir_ar(eid: int):
    ent = Entrega.query.get_or_404(eid)
    return render_template("consulta/imprimir_ar.html", entrega=ent)


@consulta_bp.route("/entregas/<int:eid>/digitalizacao", methods=["POST"])
@login_required
def entrega_upload_digitalizacao(eid: int):
    ent = Entrega.query.get_or_404(eid)
    file = request.files.get("imagem") or request.files.get("arquivo")
    if not file or not file.filename:
        flash("Selecione um arquivo de imagem ou PDF para enviar.", "warning")
        return redirect(url_for("consulta.entrega_detalhe", eid=ent.id, tab="tab-digitalizacao"))

    ext = Path(file.filename).suffix.lower()
    if ext not in ALLOWED_SCAN_EXTS:
        flash("Formato inválido. Envie PNG, JPG, GIF, WEBP ou PDF.", "danger")
        return redirect(url_for("consulta.entrega_detalhe", eid=ent.id, tab="tab-digitalizacao"))

    raw = file.read()
    dig = _save_digitalizacao_bytes(
        ent,
        file.filename,
        raw,
        file.mimetype or "image/jpeg",
        "MANUAL",
        current_user.username,
    )
    db.session.flush()
    log_audit("DIGITALIZACAO_ENVIAR", "Entrega", f"Imagem digitalizada '{dig.nome_arquivo}' enviada para {ent.codigo_barras}", ent.id)
    db.session.commit()
    flash(f"Imagem '{dig.nome_arquivo}' enviada para Digitalização!", "success")
    return redirect(url_for("consulta.entrega_detalhe", eid=ent.id, tab="tab-digitalizacao"))


@consulta_bp.route("/digitalizacoes/<int:did>/arquivo")
@login_required
def digitalizacao_arquivo(did: int):
    dig = EntregaDigitalizacao.query.get_or_404(did)
    abs_path = Path(current_app.instance_path) / dig.caminho_relativo
    if not abs_path.is_file():
        abort(404)
    return send_file(abs_path, mimetype=dig.mime_type, download_name=dig.nome_arquivo)


@consulta_bp.route("/digitalizacoes/<int:did>/excluir", methods=["POST"])
@login_required
def digitalizacao_excluir(did: int):
    dig = EntregaDigitalizacao.query.get_or_404(did)
    eid = dig.entrega_id
    abs_path = Path(current_app.instance_path) / dig.caminho_relativo
    if abs_path.is_file():
        abs_path.unlink(missing_ok=True)
    nome = dig.nome_arquivo
    db.session.delete(dig)
    log_audit("DIGITALIZACAO_EXCLUIR", "Entrega", f"Digitalização '{nome}' removida", eid)
    db.session.commit()
    flash(f"Digitalização '{nome}' removida.", "info")
    return redirect(url_for("consulta.entrega_detalhe", eid=eid, tab="tab-digitalizacao"))


@consulta_bp.route("/api/digitalizacao", methods=["POST"])
def api_digitalizacao_upload():
    """Endpoint de integração para sistemas externos subirem A.Rs digitalizados diretamente."""
    api_key = request.headers.get("X-API-Key") or request.form.get("api_key") or ""
    expected_key = current_app.config.get("DIGITALIZACAO_API_KEY", "")
    is_auth = current_user.is_authenticated or (expected_key and api_key == expected_key)
    if not is_auth:
        return jsonify({"ok": False, "error": "Não autorizado. Envie X-API-Key válida ou autentique-se."}), 401

    payload = request.get_json(silent=True) or {}
    codigo = (
        request.form.get("codigo")
        or request.form.get("codigo_barras")
        or request.form.get("codigo_entrega")
        or request.form.get("chave")
        or payload.get("codigo")
        or payload.get("codigo_barras")
        or payload.get("codigo_entrega")
        or payload.get("chave")
        or ""
    ).strip().upper()

    if not codigo:
        return jsonify({"ok": False, "error": "Informe codigo / codigo_barras / codigo_entrega / chave."}), 400

    ent = Entrega.query.filter(
        (Entrega.codigo_barras == codigo)
        | (Entrega.codigo_entrega == codigo)
        | (Entrega.chave == codigo)
        | (Entrega.codigo_postagem_ar == codigo)
    ).first()
    if not ent:
        return jsonify({"ok": False, "error": f"Entrega '{codigo}' não encontrada."}), 404

    file = request.files.get("arquivo") or request.files.get("imagem")
    usuario = current_user.username if current_user.is_authenticated else "SISTEMA_SCAN"

    if file and file.filename:
        raw = file.read()
        fname = file.filename
        mime = file.mimetype or "image/jpeg"
    else:
        b64_raw = payload.get("imagem_base64") or payload.get("arquivo_base64") or ""
        if not b64_raw:
            return jsonify({"ok": False, "error": "Envie arquivo multipart ou imagem_base64 em JSON."}), 400
        mime = "image/jpeg"
        if "," in b64_raw and b64_raw.startswith("data:"):
            header, b64_raw = b64_raw.split(",", 1)
            if ";" in header:
                mime = header[5:].split(";", 1)[0]
        try:
            raw = base64.b64decode(b64_raw)
        except Exception:
            return jsonify({"ok": False, "error": "imagem_base64 inválida."}), 400
        fname = payload.get("nome_arquivo") or f"{ent.codigo_barras}.jpg"

    dig = _save_digitalizacao_bytes(ent, fname, raw, mime, "API_EXTERNA", usuario)
    db.session.flush()
    log_audit("DIGITALIZACAO_API", "Entrega", f"Digitalização '{dig.nome_arquivo}' recebida via API externa para {ent.codigo_barras}", ent.id)
    db.session.commit()
    return jsonify({
        "ok": True,
        "digitalizacao_id": dig.id,
        "entrega_id": ent.id,
        "codigo_barras": ent.codigo_barras,
        "arquivo_url": url_for("consulta.digitalizacao_arquivo", did=dig.id),
    }), 201


@consulta_bp.route("/entregas/<int:eid>/lancamentos/<int:ev_id>/excluir", methods=["POST"])
@login_required
def entrega_excluir_lancamento(eid: int, ev_id: int):
    ent = Entrega.query.get_or_404(eid)
    ev = EntregaEvento.query.filter_by(id=ev_id, entrega_id=ent.id).first_or_404()

    ev_label = ev.status_label
    ev_lista_id = ev.lista_id

    if ev_lista_id:
        ListaItem.query.filter_by(lista_id=ev_lista_id, entrega_id=ent.id).delete()
        if ent.lista_atual_id == ev_lista_id:
            ent.lista_atual_id = None

    db.session.delete(ev)
    db.session.flush()

    # Recalcula situação e vínculos com base no último lançamento restante
    if ent.lista_atual_id is None:
        ultimo_item = (
            ListaItem.query.filter_by(entrega_id=ent.id)
            .order_by(ListaItem.adicionado_em.desc(), ListaItem.id.desc())
            .first()
        )
        if ultimo_item:
            ent.lista_atual_id = ultimo_item.lista_id

    ultimo_ev = (
        EntregaEvento.query.filter_by(entrega_id=ent.id)
        .order_by(EntregaEvento.created_at.desc(), EntregaEvento.id.desc())
        .first()
    )
    if ultimo_ev:
        st_lbl, _, st_fin = get_status_meta(ultimo_ev.status_codigo)
        ent.status_codigo = ultimo_ev.status_codigo
        ent.status_label = ultimo_ev.status_label or st_lbl
        ent.finalizado = st_fin
    else:
        ent.status_codigo = "CADASTRADA"
        ent.status_label = "Cadastrada"
        ent.finalizado = False

    if not ent.finalizado:
        ent.data_baixa = None
        ent.motivo_ocorrencia = ""
        ent.recebedor_nome = ""
        ent.recebedor_doc = ""

    log_audit(
        "LANCAMENTO_EXCLUIR",
        "Entrega",
        f"Lançamento #{ev_id} ({ev_label}) removido da entrega {ent.codigo_barras}; situação atual: {ent.status_label}",
        ent.id,
    )
    db.session.commit()
    flash(f"Lançamento '{ev_label}' removido! Situação atualizada para '{ent.status_label}'.", "info")
    return redirect(url_for("consulta.entrega_detalhe", eid=ent.id, tab="tab-lancamentos"))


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
