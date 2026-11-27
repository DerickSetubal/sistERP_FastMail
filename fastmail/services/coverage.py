from __future__ import annotations

import re

from fastmail.models import FaixaCep, FaixaCepItem


UF_REGIAO: dict[str, str] = {
    "AC": "Norte", "AP": "Norte", "AM": "Norte", "PA": "Norte", "RO": "Norte", "RR": "Norte", "TO": "Norte",
    "AL": "Nordeste", "BA": "Nordeste", "CE": "Nordeste", "MA": "Nordeste", "PB": "Nordeste",
    "PE": "Nordeste", "PI": "Nordeste", "RN": "Nordeste", "SE": "Nordeste",
    "DF": "Centro-Oeste", "GO": "Centro-Oeste", "MT": "Centro-Oeste", "MS": "Centro-Oeste",
    "ES": "Sudeste", "MG": "Sudeste", "RJ": "Sudeste", "SP": "Sudeste",
    "PR": "Sul", "RS": "Sul", "SC": "Sul",
}

ALL_UFS = sorted(UF_REGIAO.keys())
ALL_REGIOES = ["Norte", "Nordeste", "Centro-Oeste", "Sudeste", "Sul"]


def clean_cep(cep: str | None) -> str:
    digits = re.sub(r"\D", "", cep or "")
    return digits.zfill(8)[:8] if digits else ""


def format_cep(cep: str | None) -> str:
    d = clean_cep(cep)
    if len(d) == 8:
        return f"{d[:5]}-{d[5:]}"
    return cep or ""


def regiao_from_uf(uf: str | None) -> str:
    return UF_REGIAO.get((uf or "").strip().upper(), "Nordeste")


def lookup_cep_coverage(cep: str | None, faixa_id: int | None = None) -> FaixaCepItem | None:
    digits = clean_cep(cep)
    if len(digits) != 8:
        return None

    query = FaixaCepItem.query.join(FaixaCep).filter(FaixaCep.ativo.is_(True))
    if faixa_id:
        query = query.filter(FaixaCepItem.faixa_id == faixa_id)

    item = (
        query.filter(FaixaCepItem.cep_inicial <= digits, FaixaCepItem.cep_final >= digits)
        .order_by(FaixaCepItem.cep_inicial.asc())
        .first()
    )
    return item
