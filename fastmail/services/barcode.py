from __future__ import annotations

import re
from markupsafe import Markup

# Code 39 patterns: 9 elements per character (bar, space, bar, space, ...) 'n'=narrow, 'w'=wide
_CODE39_TABLE: dict[str, str] = {
    "0": "nnnwwnwnn", "1": "wnnwnnnnw", "2": "nnwwnnnnw", "3": "wnwwnnnnn",
    "4": "nnnwwnnnw", "5": "wnnwwnnnn", "6": "nnwwwnnnn", "7": "nnnwnnwnw",
    "8": "wnnwnnwnn", "9": "nnwwnnwnn", "A": "wnnnnwnnw", "B": "nnwnnwnnw",
    "C": "wnwnnwnnn", "D": "nnnnwwnnw", "E": "wnnnwwnnn", "F": "nnwnwwnnn",
    "G": "nnnnnwwnw", "H": "wnnnnwwnn", "I": "nnwnnwwnn", "J": "nnnnwwwnn",
    "K": "wnnnnnnww", "L": "nnwnnnnww", "M": "wnwnnnnwn", "N": "nnnnwnnww",
    "O": "wnnnwnnwn", "P": "nnwnwnnwn", "Q": "nnnnnnwww", "R": "wnnnnnwwn",
    "S": "nnwnnnwwn", "T": "nnnnwnwwn", "U": "wwnnnnnnw", "V": "nwwnnnnnw",
    "W": "wwwnnnnnn", "X": "nwnnwnnnw", "Y": "wwnnwnnnn", "Z": "nwwnwnnnn",
    "-": "nwnnnnwnw", ".": "wwnnnnwnn", " ": "nwwnnnwnn", "$": "nwnwnwnnn",
    "/": "nwnwnnnwn", "+": "nwnnnwnwn", "%": "nnnwnwnwn", "*": "nwnnwnwnn",
}


def render_barcode_svg(code: str, height: int = 44, show_text: bool = True) -> Markup:
    """Gera um código de barras Code 39 em SVG vetorial puro (sem dependências externas)."""
    raw = (code or "").strip().upper()
    sanitized = "".join(ch if ch in _CODE39_TABLE and ch != "*" else "-" for ch in raw)
    if not sanitized:
        sanitized = "000000"

    encoded = f"*{sanitized}*"
    narrow = 2
    wide = 5
    gap = 2

    x = 6
    rects: list[str] = []
    for ch in encoded:
        pattern = _CODE39_TABLE[ch]
        for idx, elem in enumerate(pattern):
            w = wide if elem == "w" else narrow
            if idx % 2 == 0:
                rects.append(f'<rect x="{x}" y="2" width="{w}" height="{height}" fill="#111827" />')
            x += w
        x += gap

    total_w = x + 4
    total_h = height + (16 if show_text else 4)
    text_el = (
        f'<text x="{total_w / 2:.1f}" y="{height + 13}" text-anchor="middle" '
        f'font-family="monospace" font-size="11" fill="#111827">{sanitized}</text>'
        if show_text
        else ""
    )
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total_w} {total_h}" '
        f'width="100%" style="max-width:{total_w}px;height:auto;display:block;margin:0 auto;">'
        f'{"".join(rects)}{text_el}</svg>'
    )
    return Markup(svg)


def parse_bulk_codes(raw_text: str) -> dict[str, object]:
    """Normaliza múltiplos códigos/chaves separados por quebra de linha, vírgula ou ponto e vírgula,
    removendo espaços extras e duplicados preservando a ordem."""
    if not raw_text:
        return {"codes": [], "total_raw": 0, "duplicates_removed": 0}

    tokens = re.split(r"[\r\n,;]+", raw_text)
    cleaned: list[str] = []
    seen: set[str] = set()
    total_raw = 0
    duplicates_removed = 0

    for token in tokens:
        norm = token.strip().upper()
        if not norm:
            continue
        total_raw += 1
        if norm in seen:
            duplicates_removed += 1
            continue
        seen.add(norm)
        cleaned.append(norm)

    return {
        "codes": cleaned,
        "total_raw": total_raw,
        "duplicates_removed": duplicates_removed,
    }
