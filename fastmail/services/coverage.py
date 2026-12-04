from __future__ import annotations

import json
import re
import urllib.request

from fastmail.models import Destinatario, Entrega, FaixaCep, FaixaCepItem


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


def _http_get_json(url: str, timeout: float = 4.0) -> dict | None:
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "FastMail-ERP/1.0", "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    return None


def resolve_cep_details(cep: str | None, allow_external: bool = True) -> dict[str, object]:
    """Resolve endereço, bairro, cidade, UF e cobertura/roteiro a partir de um CEP de 8 dígitos."""
    digits = clean_cep(cep)
    if len(digits) != 8:
        return {"found": False}

    endereco = ""
    bairro = ""
    cidade = ""
    estado = ""
    formatted = format_cep(digits)

    # 1. Verifica histórico local (Entregas / Destinatários já cadastrados com este CEP)
    ent = (
        Entrega.query.filter(Entrega.cep.in_([digits, formatted]), Entrega.endereco != "")
        .order_by(Entrega.id.desc())
        .first()
    )
    if ent:
        endereco = ent.endereco or ""
        bairro = ent.bairro or ""
        cidade = ent.cidade or ""
        estado = ent.estado or ""
    else:
        dest = (
            Destinatario.query.filter(Destinatario.cep.in_([digits, formatted]), Destinatario.endereco != "")
            .order_by(Destinatario.id.desc())
            .first()
        )
        if dest:
            endereco = dest.endereco or ""
            bairro = dest.bairro or ""
            cidade = dest.cidade or ""
            estado = dest.estado or ""

    # 2. Consulta serviços públicos brasileiros (ViaCEP -> AwesomeAPI -> OpenCEP -> BrasilAPI)
    if allow_external and (not endereco or not bairro or not cidade):
        via = _http_get_json(f"https://viacep.com.br/ws/{digits}/json/")
        if via and not via.get("erro"):
            endereco = endereco or (via.get("logradouro") or "").strip()
            bairro = bairro or (via.get("bairro") or "").strip()
            cidade = cidade or (via.get("localidade") or "").strip()
            estado = estado or (via.get("uf") or "").strip().upper()

        if not endereco or not bairro or not cidade:
            aw = _http_get_json(f"https://cep.awesomeapi.com.br/json/{digits}")
            if aw and aw.get("city"):
                endereco = endereco or (aw.get("address") or "").strip()
                bairro = bairro or (aw.get("district") or "").strip()
                cidade = cidade or (aw.get("city") or "").strip()
                estado = estado or (aw.get("state") or "").strip().upper()

        if not endereco or not bairro or not cidade:
            oc = _http_get_json(f"https://opencep.com/v1/{digits}")
            if oc and oc.get("localidade"):
                endereco = endereco or (oc.get("logradouro") or "").strip()
                bairro = bairro or (oc.get("bairro") or "").strip()
                cidade = cidade or (oc.get("localidade") or "").strip()
                estado = estado or (oc.get("uf") or "").strip().upper()

        if not endereco or not bairro or not cidade:
            br = _http_get_json(f"https://brasilapi.com.br/api/cep/v2/{digits}")
            if br and not br.get("errors"):
                endereco = endereco or (br.get("street") or "").strip()
                bairro = bairro or (br.get("neighborhood") or "").strip()
                cidade = cidade or (br.get("city") or "").strip()
                estado = estado or (br.get("state") or "").strip().upper()

    # 3. Consulta cobertura interna (Faixas de CEP)
    cov = lookup_cep_coverage(digits)
    if cov:
        cidade = cidade or cov.cidade
        estado = estado or cov.estado

    found = bool(endereco or bairro or cidade or cov)
    if not found:
        return {"found": False}

    return {
        "found": True,
        "cep": format_cep(digits),
        "endereco": endereco,
        "bairro": bairro,
        "cidade": cidade,
        "estado": estado,
        "regiao": cov.regiao if cov else regiao_from_uf(estado),
        "roteiro": cov.roteiro if cov else "",
        "prazo_dias": cov.prazo_dias if cov else None,
        "faixa_nome": cov.faixa.nome if cov else None,
        "distribuidor": cov.distribuidor.nome if cov and cov.distribuidor else None,
    }
