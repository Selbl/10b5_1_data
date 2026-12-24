"""Discover filings from EDGAR master indexes and per-company submissions JSON."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import requests

from tenb51.fetch.edgar import (
    EdgarClient,
    daily_master_index_url,
    document_url,
    master_index_url,
    submissions_url,
)
from tenb51.schema import Filing

PERIODIC_FORMS = ("10-K", "10-K/A", "10-Q", "10-Q/A", "10-KT", "10-KT/A", "10-QT", "10-QT/A")
FORM4 = ("4", "4/A")

_ACC_RE = re.compile(r"(\d{10}-\d{2}-\d{6})")


@dataclass(frozen=True)
class IndexEntry:
    cik: int
    company_name: str
    form: str
    filed_date: date
    accession: str


def parse_master_index(text: str) -> Iterator[IndexEntry]:
    """Parse master.idx (pipe-delimited: CIK|Company Name|Form Type|Date Filed|Filename)."""
    started = False
    for line in text.splitlines():
        if not started:
            started = line.startswith("-----")
            continue
        parts = line.split("|")
        if len(parts) != 5 or not parts[0].strip().isdigit():
            continue
        cik, name, form, filed, filename = (p.strip() for p in parts)
        m = _ACC_RE.search(filename)
        if not m:
            continue
        filed_d = datetime.strptime(filed.replace("-", ""), "%Y%m%d").date()
        yield IndexEntry(int(cik), name, form, filed_d, m.group(1))


def quarters_between(start: date, end: date) -> Iterator[tuple[int, int]]:
    y, q = start.year, (start.month - 1) // 3 + 1
    while (y, q) <= (end.year, (end.month - 1) // 3 + 1):
        yield y, q
        y, q = (y + 1, 1) if q == 4 else (y, q + 1)


def _has_daily_index(client: EdgarClient, d: date) -> bool:
    """Whether EDGAR's own listing of the quarter has that day's index."""
    url = daily_master_index_url(d)
    listing = client.get_json(f"{url.rsplit('/', 1)[0]}/index.json", use_cache=False)
    return url.rsplit("/", 1)[1] in {f["name"] for f in listing["directory"]["item"]}


def discover(
    client: EdgarClient,
    start: date,
    end: date,
    forms: Iterable[str] = PERIODIC_FORMS,
    daily: bool = False,
) -> list[IndexEntry]:
    """Filings of the given forms filed in [start, end].

    Quarterly full-index files cover backfills; ``daily=True`` reads the
    daily indexes instead (cheaper for a nightly run of a few days).
    """
    wanted = set(forms)
    out: dict[str, IndexEntry] = {}
    if daily:
        d = start
        while d <= end:
            if d.weekday() < 5:
                try:
                    text = client.get_text(daily_master_index_url(d))
                except FileNotFoundError:  # holidays have no index
                    text = ""
                except requests.HTTPError:  # EDGAR answers 403, not 404, for most missing files
                    if _has_daily_index(client, d):
                        raise
                    text = ""
                for e in parse_master_index(text):
                    if e.form in wanted:
                        out[e.accession] = e
            d += timedelta(days=1)
    else:
        today = date.today()
        for y, q in quarters_between(start, end):
            url = master_index_url(y, q)
            current = (y, q) == (today.year, (today.month - 1) // 3 + 1)
            for e in parse_master_index(client.get_text(url, refresh=current)):
                if e.form in wanted and start <= e.filed_date <= end:
                    out[e.accession] = e
    return sorted(out.values(), key=lambda e: (e.filed_date, e.accession))


# ------------------------------------------------------------ submissions JSON


def _rows(block: dict) -> Iterator[dict]:
    keys = list(block)
    for i in range(len(block.get("accessionNumber", []))):
        yield {k: block[k][i] if i < len(block[k]) else None for k in keys}


def submission_rows(client: EdgarClient, cik: int) -> Iterator[dict]:
    """All filings in a company's submissions JSON, including the paged older files."""
    sub = client.get_json(submissions_url(cik), refresh=False)
    yield from _rows(sub.get("filings", {}).get("recent", {}))
    for f in sub.get("filings", {}).get("files", []):
        page = client.get_json(f"https://data.sec.gov/submissions/{f['name']}")
        yield from _rows(page)


def company_meta(client: EdgarClient, cik: int) -> dict:
    sub = client.get_json(submissions_url(cik))
    return {"name": sub.get("name"), "tickers": sub.get("tickers") or []}


def _d(s: str | None) -> date | None:
    return date.fromisoformat(s) if s else None


def filing_from_submission(
    cik: int, row: dict, company_name: str | None = None, ticker: str | None = None
) -> Filing:
    form = row["form"]
    primary = row.get("primaryDocument") or None
    return Filing(
        accession=row["accessionNumber"],
        cik=cik,
        company_name=company_name,
        ticker=ticker,
        form=form,
        filed_date=_d(row["filingDate"]),
        period_of_report=_d(row.get("reportDate") or None),
        is_amendment=form.endswith("/A"),
        primary_document=primary,
        source_url=document_url(cik, row["accessionNumber"], primary) if primary else None,
        is_inline_xbrl=bool(row["isInlineXBRL"]) if row.get("isInlineXBRL") is not None else None,
    )


def resolve_filings(client: EdgarClient, entries: Iterable[IndexEntry]) -> Iterator[Filing]:
    """Turn index entries into Filings with the primary document, one submissions call per company."""
    by_cik: dict[int, list[IndexEntry]] = {}
    for e in entries:
        by_cik.setdefault(e.cik, []).append(e)
    for cik, es in by_cik.items():
        wanted = {e.accession for e in es}
        try:
            meta = company_meta(client, cik)
        except FileNotFoundError:
            meta = {"name": es[0].company_name, "tickers": []}
        ticker = meta["tickers"][0] if meta["tickers"] else None
        seen = set()
        for row in submission_rows(client, cik):
            if row["accessionNumber"] in wanted:
                seen.add(row["accessionNumber"])
                yield filing_from_submission(cik, row, meta["name"] or es[0].company_name, ticker)
                if seen == wanted:
                    break
