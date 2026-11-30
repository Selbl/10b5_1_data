"""Lenient date parsing for EDGAR text, iXBRL display values and bulk data."""

from __future__ import annotations

import re
from datetime import date, datetime

_MONTH_WORDS = {
    w: i
    for i, names in enumerate(
        [
            ("january", "jan"),
            ("february", "feb"),
            ("march", "mar"),
            ("april", "apr"),
            ("may",),
            ("june", "jun"),
            ("july", "jul"),
            ("august", "aug"),
            ("september", "sep", "sept"),
            ("october", "oct"),
            ("november", "nov"),
            ("december", "dec"),
        ],
        start=1,
    )
    for w in names
}

_FORMATS = ("%Y-%m-%d", "%d-%b-%Y", "%m/%d/%Y", "%m/%d/%y", "%Y%m%d", "%m-%d-%Y")


def parse_date(text: str | None) -> date | None:
    if not text:
        return None
    s = re.sub(r"\s+", " ", text.strip().replace(" ", " ")).strip(" .,;")
    if not s:
        return None
    for fmt in _FORMATS:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    s2 = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", s.lower()).replace(",", " ")
    toks = s2.split()
    joined = " ".join(toks)
    # "march 5 2024" / "mar. 5 2024", also inside a tagged phrase like "On August 9, 2024"
    found = [
        _safe(int(m.group(3)), _MONTH_WORDS[m.group(1)], int(m.group(2)))
        for m in re.finditer(r"\b([a-z]+)\.? (\d{1,2}) (\d{4})\b", joined)
        if m.group(1) in _MONTH_WORDS
    ]
    # "5 march 2024"
    found += [
        _safe(int(m.group(3)), _MONTH_WORDS[m.group(2)], int(m.group(1)))
        for m in re.finditer(r"\b(\d{1,2}) ([a-z]+)\.? (\d{4})\b", joined)
        if m.group(2) in _MONTH_WORDS
    ]
    return found[0] if len(set(found)) == 1 else None  # two different dates: ambiguous


def _safe(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None
