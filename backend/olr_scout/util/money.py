"""ZAR parsing and formatting (South African English: R1,000)."""

from __future__ import annotations

import re

_NUM = re.compile(r"R?\s*([0-9][0-9 ,\u00a0\u202f]*(?:\.[0-9]{1,2})?)", re.I)


def parse_zar(text: str | None) -> int | None:
    """Return whole rand from text like 'R1,250.00', 'R 1 250', 'R3 200,00' or '450'. None if no amount."""
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return int(round(float(text)))
    m = _NUM.search(str(text).replace("&nbsp;", " "))
    if not m:
        return None
    raw = re.sub(r"[\s\u00a0\u202f]", " ", m.group(1)).strip(" ,")
    # "R3 200,00" (space thousands, comma cents — Pigeon Auction House): a comma followed by
    # exactly two digits at the end is the decimal mark. "R1,250" / "R1,250.00" keep the comma
    # as the thousands separator.
    if re.search(r",\d{2}$", raw) and "." not in raw:
        raw = raw[:-3].replace(",", "") + "." + raw[-2:]
    raw = raw.replace(",", "").replace(" ", "")
    try:
        return int(round(float(raw)))
    except ValueError:
        return None


def format_zar(amount: int | float | None) -> str:
    if amount is None:
        return "–"
    return f"R{int(round(amount)):,}"
