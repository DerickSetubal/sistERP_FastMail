from __future__ import annotations

import base64
import hmac
import mimetypes
import uuid
from pathlib import Path

from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from werkzeug.utils import secure_filename

from fastmail.blueprints import role_required
from fastmail.extensions import csrf, db, limiter
from fastmail.models import AuditLog, Entrega, EntregaDigitalizacao, EntregaEvento, ListaItem, Produto
from fastmail.services.audit import get_status_meta, log_audit, parse_int
from fastmail.services.reports import scope_query

consulta_bp = Blueprint("consulta", __name__, url_prefix="/consulta")

ALLOWED_SCAN_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf"}


class InvalidDigitalizacao(ValueError):
    pass


def _validate_scan(filename: str, raw_bytes: bytes) -> tuple[str, str]:
    if (
        not isinstance(filename, str)
        or not filename
        or "/" in filename
        or "\\" in filename
        or Path(filename).name != filename
    ):
        raise InvalidDigitalizacao("Nome de arquivo inválido.")

    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_SCAN_EXTS:
        raise InvalidDigitalizacao("Formato inválido. Envie PNG, JPG, GIF, WEBP ou PDF.")

    max_size = current_app.config["MAX_SCAN_FILE_SIZE"]
    if not raw_bytes:
        raise InvalidDigitalizacao("O arquivo está vazio.")
    if len(raw_bytes) > max_size:
        raise InvalidDigitalizacao("O arquivo excede o limite de 10 MiB.")

    signatures = {
        ".png": (raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"), "image/png"),
        ".jpg": (raw_bytes.startswith(b"\xff\xd8\xff"), "image/jpeg"),
        ".jpeg": (raw_bytes.startswith(b"\xff\xd8\xff"), "image/jpeg"),
        ".gif": (raw_bytes[:6] in {b"GIF87a", b"GIF89a"}, "image/gif"),
        ".pdf": (raw_bytes.startswith(b"%PDF-"), "application/pdf"),
        ".webp": (
            len(raw_bytes) >= 12
            and raw_bytes[:4] == b"RIFF"
            and raw_bytes[8:12] == b"WEBP",
            "image/webp",
        ),
    }
    valid, mime_type = signatures[ext]
    if not valid:
        raise InvalidDigitalizacao(
            "O conteúdo do arquivo não corresponde à extensão informada."
        )
    return ext, mime_type


def _digitalizacao_root() -> Path:
    instance_root = Path(current_app.instance_path).resolve()
    expected_root = instance_root / "uploads" / "digitalizacoes"
    resolved_root = expected_root.resolve()
    if resolved_root != expected_root:
        raise InvalidDigitalizacao(
            "Diretório de digitalizações fora do caminho autorizado."
        )
    return resolved_root


def _resolve_digitalizacao_path(relative_path: str) -> Path:
    instance_root = Path(current_app.instance_path).resolve()
    upload_root = _digitalizacao_root()
    candidate = (instance_root / relative_path).resolve()
    try:
        candidate.relative_to(upload_root)
    except ValueError as exc:
        raise InvalidDigitalizacao("Caminho de digitalização fora do diretório autorizado.") from exc
    if candidate == upload_root:
        raise InvalidDigitalizacao("Caminho de digitalização inválido.")
    return candidate


def _save_digitalizacao_bytes(
    ent: Entrega,
    filename: str,
    raw_bytes: bytes,
    origem: str,
    usuario_nome: str,
) -> EntregaDigitalizacao:
    ext, mime_type = _validate_scan(filename, raw_bytes)
    safe_stem = secure_filename(Path(filename).stem)[:160] or f"ar_{ent.codigo_barras}"
    safe_name = f"{safe_stem}{ext}"
    rel_path = Path("uploads") / "digitalizacoes" / f"{uuid.uuid4().hex}{ext}"
    abs_path = _resolve_digitalizacao_path(rel_path.as_posix())
    abs_path.parent.mkdir(parents=True, exist_ok=True)
    abs_path.write_bytes(raw_bytes)

    dig = EntregaDigitalizacao(
        entrega_id=ent.id,
        nome_arquivo=safe_name,
        caminho_relativo=rel_path.as_posix(),
        mime_type=mime_type,
        origem=origem,
        enviado_por=usuario_nome,
    )
    db.session.add(dig)
    return dig


@consulta_bp.route("/entregas", methods=["GET", "POST"])
@login_required
def entregas():
    filters = request.form if request.method == "POST" else {}
    cod_entrega = (filters.get("cod_entrega") or "").strip()
    cod_barras = (filters.get("cod_barras") or "").strip().upper()
    nome = (filters.get("nome") or "").strip()
    chave = (filters.get("chave") or "").strip().upper()
    if current_user.has_role("Atendimento SAC"):
        nome = ""
        chave = ""

    query = scope_query(Entrega.query, Entrega)
    if cod_barras:
        query = query.filter(Entrega.codigo_barras.ilike(f"%{cod_barras}%"))
    else:
        if cod_entrega:
            query = query.filter(Entrega.codigo_entrega.ilike(f"%{cod_entrega}%"))
        if nome:
            query = query.filter(Entrega.destinatario_nome.ilike(f"%{nome}%"))
        if chave:
            query = query.filter(Entrega.chave.ilike(f"%{chave}%"))

    page = parse_int(filters.get("page"), 1) or 1
    pagination = query.order_by(Entrega.id.desc()).paginate(page=page, per_page=25, error_out=False)

    # Se busca exata por código de barras retornar 1 resultado único, usuário pode ver ou clicar direto
    return render_template(
        "consulta/entregas.html",
        entregas=pagination.items,
        pagination=pagination,
        filtro={
            "cod_entrega": cod_entrega,
            "cod_barras": cod_barras,
            "nome": nome,
            "chave": chave,
        },
        show_recipient_details=current_user.has_role(
            "Administrador", "Operador Logístico", "Conferente / Baixa"
        ),
    )


@consulta_bp.route("/entregas/<int:eid>")
@login_required
def entrega_detalhe(eid: int):
    ent = scope_query(Entrega.query, Entrega).filter_by(id=eid).first_or_404()
    auditoria = (
        AuditLog.query.filter_by(entidade="Entrega", entidade_id=str(ent.id))
        .order_by(AuditLog.created_at.desc())
        .all()
    )
    return render_template(
        "consulta/entrega_detalhe.html",
        entrega=ent,
        auditoria=auditoria,
        show_delivery_address=current_user.has_role(
            "Administrador", "Operador Logístico", "Conferente / Baixa"
        ),
    )


@consulta_bp.route("/entregas/<int:eid>/imprimir-ar")
@login_required
def imprimir_ar(eid: int):
    if not current_user.has_role(
        "Administrador", "Operador Logístico", "Conferente / Baixa"
    ):
        abort(403)
    ent = scope_query(Entrega.query, Entrega).filter_by(id=eid).first_or_404()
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

    raw = file.stream.read(current_app.config["MAX_SCAN_FILE_SIZE"] + 1)
    try:
        dig = _save_digitalizacao_bytes(
            ent,
            file.filename,
            raw,
            "MANUAL",
            current_user.username,
        )
    except InvalidDigitalizacao as exc:
        flash(str(exc), "danger")
        return redirect(url_for("consulta.entrega_detalhe", eid=ent.id, tab="tab-digitalizacao"))
    db.session.flush()
    log_audit("DIGITALIZACAO_ENVIAR", "Entrega", f"Imagem digitalizada '{dig.nome_arquivo}' enviada para {ent.codigo_barras}", ent.id)
    db.session.commit()
    flash(f"Imagem '{dig.nome_arquivo}' enviada para Digitalização!", "success")
    return redirect(url_for("consulta.entrega_detalhe", eid=ent.id, tab="tab-digitalizacao"))


@consulta_bp.route("/digitalizacoes/<int:did>/arquivo")
@login_required
def digitalizacao_arquivo(did: int):
    dig = EntregaDigitalizacao.query.get_or_404(did)
    try:
        abs_path = _resolve_digitalizacao_path(dig.caminho_relativo)
    except InvalidDigitalizacao:
        abort(404)
    if not abs_path.is_file():
        abort(404)
    return send_file(abs_path, mimetype=dig.mime_type, download_name=dig.nome_arquivo)


@consulta_bp.route("/digitalizacoes/<int:did>/excluir", methods=["POST"])
@login_required
def digitalizacao_excluir(did: int):
    dig = EntregaDigitalizacao.query.get_or_404(did)
    eid = dig.entrega_id
    try:
        abs_path = _resolve_digitalizacao_path(dig.caminho_relativo)
    except InvalidDigitalizacao:
        abort(404)
    if abs_path.is_file():
        abs_path.unlink()
    nome = dig.nome_arquivo
    db.session.delete(dig)
    log_audit("DIGITALIZACAO_EXCLUIR", "Entrega", f"Digitalização '{nome}' removida", eid)
    db.session.commit()
    flash(f"Digitalização '{nome}' removida.", "info")
    return redirect(url_for("consulta.entrega_detalhe", eid=eid, tab="tab-digitalizacao"))


@consulta_bp.route("/api/digitalizacao", methods=["POST"])
@limiter.limit(lambda: current_app.config["SCAN_API_RATE_LIMIT"], methods=["POST"])
@csrf.exempt
def api_digitalizacao_upload():
    """Endpoint de integração para sistemas externos subirem A.Rs digitalizados diretamente."""
    api_key = request.headers.get("X-API-Key") or request.form.get("api_key") or ""
    expected_key = current_app.config.get("DIGITALIZACAO_API_KEY")
    if not expected_key or not api_key or not hmac.compare_digest(api_key, expected_key):
        return jsonify({"ok": False, "error": "Não autorizado. Envie uma X-API-Key válida."}), 401

    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify({"ok": False, "error": "Payload JSON inválido."}), 400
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
        raw = file.stream.read(current_app.config["MAX_SCAN_FILE_SIZE"] + 1)
        fname = file.filename
    else:
        b64_raw = payload.get("imagem_base64") or payload.get("arquivo_base64") or ""
        if not isinstance(b64_raw, str) or not b64_raw:
            return jsonify({"ok": False, "error": "Envie arquivo multipart ou imagem_base64 em JSON."}), 400
        mime = "image/jpeg"
        if "," in b64_raw and b64_raw.startswith("data:"):
            header, b64_raw = b64_raw.split(",", 1)
            if ";" in header:
                mime = header[5:].split(";", 1)[0]
        encoded_limit = ((current_app.config["MAX_SCAN_FILE_SIZE"] + 2) // 3) * 4
        if len(b64_raw) > encoded_limit:
            return jsonify({"ok": False, "error": "file_too_large"}), 413
        try:
            raw = base64.b64decode(b64_raw, validate=True)
        except (ValueError, TypeError):
            return jsonify({"ok": False, "error": "imagem_base64 inválida."}), 400
        extension = mimetypes.guess_extension(mime) if mime in {
            "image/png", "image/jpeg", "image/gif", "image/webp", "application/pdf"
        } else None
        fname = payload.get("nome_arquivo") or f"{ent.codigo_barras}{extension or '.jpg'}"

    try:
        dig = _save_digitalizacao_bytes(ent, fname, raw, "API_EXTERNA", usuario)
    except InvalidDigitalizacao as exc:
        status = 413 if len(raw) > current_app.config["MAX_SCAN_FILE_SIZE"] else 400
        return jsonify({"ok": False, "error": str(exc)}), status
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
