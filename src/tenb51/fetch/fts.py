"""EDGAR full-text search (2001 onwards): find the 10-K/10-Qs whose main document mentions a phrase.

Before Item 408 (2023) only filings that mention Rule 10b5-1 give passages, so a backfill of
those years reads these few thousand filings a year instead of every 10-K and 10-Q.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from urllib.parse import urlencode

from tenb51.fetch.edgar import EdgarClient
from tenb51.fetch.index import IndexEntry

FTS = "https://efts.sec.gov/LATEST/search-index"
FORMS = "10-K,10-Q"  # listing the /A forms as well makes EDGAR return almost nothing
PRIMARY = {"10-K", "10-Q", "10-K/A", "10-Q/A", "10-KT", "10-QT", "10-KT/A", "10-QT/A"}
PAGE = 100
MAX_HITS = 10_000  # EDGAR serves no more than this for one query


class FtsCapped(RuntimeError):
    pass


def page(client: EdgarClient, phrase: str, start: date, end: date, offset: int = 0) -> dict:
    q = urlencode(
        {"q": phrase, "forms": FORMS, "dateRange": "custom", "startdt": start, "enddt": end, "from": offset}
    )
    return client.get_json(f"{FTS}?{q}").get("hits", {})


def hits(client: EdgarClient, phrase: str, start: date, end: date) -> list[dict]:
    first = page(client, phrase, start, end)
    total = first.get("total", {})
    if total.get("relation") not in (None, "eq") or int(total.get("value", 0)) > MAX_HITS:
        raise FtsCapped(f"{start}..{end}: {total}; use a shorter date range")
    out, offset = list(first.get("hits", [])), PAGE
    while offset < int(total.get("value", 0)):
        out += page(client, phrase, start, end, offset).get("hits", [])
        offset += PAGE
    return out


def primary_entries(client: EdgarClient, phrase: str, start: date, end: date) -> Iterator[IndexEntry]:
    """One entry per filing whose main document (not an exhibit) contains the phrase."""
    seen: set[str] = set()
    for h in hits(client, phrase, start, end):
        src = h.get("_source", {})
        acc = src.get("adsh") or h["_id"].split(":")[0]
        if src.get("file_type") not in PRIMARY or acc in seen:
            continue
        seen.add(acc)
        yield IndexEntry(
            int(src["ciks"][0]),
            (src.get("display_names") or [""])[0],
            src.get("form") or src["file_type"],
            date.fromisoformat(src["file_date"]),
            acc,
        )
