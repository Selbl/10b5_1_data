"""EDGAR full-text search (2001 onwards): find the 10-K/10-Qs whose main document mentions a phrase.

Before Item 408 (2023) only filings that mention Rule 10b5-1 give passages, so a backfill of
those years reads these few thousand filings a year instead of every 10-K and 10-Q.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from datetime import date, timedelta
from urllib.parse import urlencode

from tenb51.fetch.edgar import EdgarClient
from tenb51.fetch.index import IndexEntry

FTS = "https://efts.sec.gov/LATEST/search-index"
FORMS = "10-K,10-Q"  # listing the /A forms as well makes EDGAR return almost nothing
PRIMARY = {"10-K", "10-Q", "10-K/A", "10-Q/A", "10-KT", "10-QT", "10-KT/A", "10-QT/A"}
# Some companies write the rule "10b-5-1". EDGAR reads "10b-5(1)", "10b(5)-1" and "10b 5-1" as that too.
OTHER_SPELLING = '"10b-5-1"'
PHRASE = f'"10b5-1" OR {OTHER_SPELLING}'
PAGE = 100
MAX_HITS = 10_000  # EDGAR serves no more than this for one query


class FtsCapped(RuntimeError):
    pass


class FtsError(RuntimeError):
    """EDGAR's search answered with an error instead of hits."""


ATTEMPTS = 4


def page(client: EdgarClient, phrase: str, start: date, end: date, offset: int = 0) -> dict:
    """One page of hits. EDGAR's search sometimes answers HTTP 200 with an error body
    ({"errorType": "ConnectionError", ...}) and no hits. Read as zero hits and cached, that
    emptied 2003 Q4 and dropped a page of 2004 Q3, so such an answer is fetched again (the
    cached copy too), and after ATTEMPTS it stops the run rather than count as none."""
    q = urlencode(
        {"q": phrase, "forms": FORMS, "dateRange": "custom", "startdt": start, "enddt": end, "from": offset}
    )
    url = f"{FTS}?{q}"
    body: dict = {}
    for attempt in range(ATTEMPTS):
        body = json.loads(client.get_bytes(url, refresh=attempt > 0))
        if isinstance(body.get("hits"), dict) and "total" in body["hits"]:
            return body["hits"]
        if attempt < ATTEMPTS - 1 and not getattr(client, "offline", False):
            time.sleep(2**attempt)
    raise FtsError(f"{start}..{end} from {offset}: EDGAR search answered {str(body)[:200]}")


def hits(client: EdgarClient, phrase: str, start: date, end: date) -> list[dict]:
    try:
        first = page(client, phrase, start, end)
    except FtsError:
        # some date ranges fail on EDGAR's side every time (2003 Q4 does) while each half
        # answers: split the range until it does
        if start >= end:
            raise
        mid = start + (end - start) // 2
        return hits(client, phrase, start, mid) + hits(client, phrase, mid + timedelta(days=1), end)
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
