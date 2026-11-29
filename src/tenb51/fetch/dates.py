"""Lenient date parsing for EDGAR text, iXBRL display values and bulk data."""

from __future__ import annotations

import re
from datetime import date, datetime

_MONTHS = {
    m: i
    for i, m in enumerate(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1
    )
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
    # "march 5 2024" / "mar. 5 2024"
    m = re.fullmatch(r"([a-z]+)\.? (\d{1,2}) (\d{4})", " ".join(toks))
    if m and m.group(1)[:3] in _MONTHS:
        return _safe(int(m.group(3)), _MONTHS[m.group(1)[:3]], int(m.group(2)))
    # "5 march 2024"
    m = re.fullmatch(r"(\d{1,2}) ([a-z]+)\.? (\d{4})", " ".join(toks))
    if m and m.group(2)[:3] in _MONTHS:
        return _safe(int(m.group(3)), _MONTHS[m.group(2)[:3]], int(m.group(1)))
    return None


def _safe(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None
