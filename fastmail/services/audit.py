from __future__ import annotations

import json
import ipaddress
import re
from datetime import date, datetime
from typing import Any

from flask import has_request_context, request
from flask_login import current_user

from fastmail.extensions import db
from fastmail.models import AuditLog
from fastmail.security.logging import sanitize_sensitive_text


STATUS_DEFINITIONS: dict[str, tuple[str, str, bool]] = {
    # codigo: (label, badge_variant, finalizado)
    "ARQUIVO_LOGICO": ("Arquivo Lógico", "secondary", False),
    "PRE_NOTA": ("Pré Nota", "info", False),
    "CADASTRADA": ("Cadastrada", "primary", False),
    "COLETADA": ("Coletada", "indigo", False),
    "EM_ROTA": ("Em Rota", "warning", False),
    "POSTADA": ("Postada", "info", False),
    "ENTREGUE": ("Entregue", "success", True),
    "PENDENTE": ("Pendente", "orange", False),
    "DEVOLVIDA": ("Devolvida", "danger", True),
    "CUSTODIA": ("Custódia", "dark", False),
    "CANCELADA": ("Cancelada", "danger", True),
}


def get_status_meta(codigo: str) -> tuple[str, str, bool]:
    return STATUS_DEFINITIONS.get(codigo, (codigo.replace("_", " ").title(), "secondary", False))


def parse_date(value: str | None, default: date | None = None) -> date | None:
    if not value:
        return default
    value = value.strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return default


def parse_int(value: str | None, default: int | None = None) -> int | None:
    if value is None or str(value).strip() == "":
        return default
    try:
        return int(str(value).strip())
    except ValueError:
        return default


def parse_float(value: str | None, default: float = 0.0) -> float:
    if value is None or str(value).strip() == "":
        return default
    try:
        return float(str(value).strip().replace(",", "."))
    except ValueError:
        return default


def log_audit(
    acao: str,
    entidade: str,
    resumo: str,
    entidade_id: Any = "",
    detalhes: dict[str, Any] | None = None,
    commit: bool = False,
) -> AuditLog:
    usuario_id = None
    usuario_nome = "SISTEMA"
    ip_origem = ""

    if has_request_context():
        raw_ip = request.remote_addr or ""
        if raw_ip:
            try:
                address = ipaddress.ip_address(raw_ip)
                prefix = 24 if address.version == 4 else 64
                ip_origem = str(ipaddress.ip_network(f"{address}/{prefix}", strict=False))
            except ValueError:
                ip_origem = ""
        if current_user.is_authenticated:
            usuario_id = current_user.id
            usuario_nome = f"ID:{current_user.id}"

    safe_acao = re.sub(r"[^A-Za-z0-9_-]", "", sanitize_sensitive_text(acao))[:40]
    safe_entidade = re.sub(r"[^A-Za-z0-9_-]", "", sanitize_sensitive_text(entidade))[:60]
    safe_details = {}
    if detalhes and detalhes.get("resultado") in {"sucesso", "negado", "falha"}:
        safe_details["resultado"] = detalhes["resultado"]
    entry = AuditLog(
        usuario_id=usuario_id,
        usuario_nome=usuario_nome,
        acao=safe_acao or "EVENTO",
        entidade=safe_entidade or "Sistema",
        entidade_id=sanitize_sensitive_text(entidade_id)[:40] if entidade_id is not None else "",
        resumo=f"{safe_acao or 'EVENTO'} — {safe_entidade or 'Sistema'}"[:255],
        detalhes_json=json.dumps(safe_details, ensure_ascii=False) if safe_details else "",
        ip_origem=ip_origem,
    )
    db.session.add(entry)
    if commit:
        db.session.commit()
    return entry
