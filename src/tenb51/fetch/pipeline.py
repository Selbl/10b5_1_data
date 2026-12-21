"""Fetch stage: EDGAR -> DuckDB warehouse (filings, trades, plan_records, llm_queue)."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from tenb51.fetch import form4, index, passages, xbrl408
from tenb51.fetch.edgar import EdgarClient, filing_dir_url, insider_dataset_url
from tenb51.store import Store

log = logging.getLogger(__name__)


@dataclass
class Counts:
    filings: int = 0
    plan_records: int = 0
    queue: int = 0
    trades: int = 0
    skipped: int = 0
    errors: int = 0

    def __str__(self) -> str:
        return ", ".join(f"{k}={v}" for k, v in self.__dict__.items())


def process_periodic_document(filing, html: bytes) -> tuple:
    """Pure step, used by tests: one 10-K/10-Q primary document -> (filing, plan_records, queue)."""
    res = xbrl408.extract_item408(
        html, accession=filing.accession, cik=filing.cik, source_url=filing.source_url
    )
    found = passages.isolate(html, filing.form, filing.filed_date)
    if not found and res.text_block:
        text = res.text_block
        found = [passages.Passage(passages.Section.item408, text, -1, -1)]
    queue = passages.to_queue_items(
        found,
        accession=filing.accession,
        cik=filing.cik,
        form=filing.form,
        filed_date=filing.filed_date,
        has_xbrl_tags=res.has_tags,
        source_url=filing.source_url,
    )
    filing = filing.model_copy(
        update={
            "has_ecd_408_tags": res.has_tags,
            "has_item408_passage": any(q.section == "item408" for q in queue),
        }
    )
    return filing, res.records, queue


def ingest_periodic(
    client: EdgarClient,
    store: Store,
    start: date,
    end: date,
    *,
    daily: bool = False,
    forms: Iterable[str] = index.PERIODIC_FORMS,
    refresh: bool = False,
    limit: int | None = None,
) -> Counts:
    entries = index.discover(client, start, end, forms, daily=daily)
    c = ingest_entries(client, store, entries, refresh=refresh, limit=limit)
    store.set_state("periodic_last_end", end.isoformat())
    return c


def ingest_entries(
    client: EdgarClient,
    store: Store,
    entries: Iterable[index.IndexEntry],
    *,
    refresh: bool = False,
    limit: int | None = None,
) -> Counts:
    """Process the given 10-K/10-Q index entries (skipping ones already in the warehouse)."""
    c = Counts()
    entries = list(entries)
    if not refresh:
        entries = [e for e in entries if not store.has_accession("filings", e.accession)]
    if limit:
        entries = entries[:limit]
    log.info("%d new periodic filings to process", len(entries))
    for f in index.resolve_filings(client, entries):
        if not f.source_url:
            c.skipped += 1
            continue
        try:
            html = client.get_bytes(f.source_url)
            f2, recs, queue = process_periodic_document(f, html)
        except Exception as e:  # keep going; one bad filing must not stop a backfill
            log.warning("failed %s: %s", f.accession, e)
            c.errors += 1
            continue
        c.plan_records += store.upsert("plan_records", recs)
        c.queue += store.upsert("llm_queue", queue)
        c.filings += store.upsert("filings", [f2])
    return c


LOADED = "insider_dataset:"  # state key prefix: one key per bulk quarter loaded


def last_ended_quarter(today: date) -> tuple[int, int]:
    q = (today.month - 1) // 3  # 0 in January-March: the last quarter of the year before
    return (today.year, q) if q else (today.year - 1, 4)


def pending_insider_quarters(store: Store, today: date) -> list[tuple[int, int]]:
    """Ended quarters whose bulk data set has not been loaded yet.

    They run from the quarter of the warehouse's earliest Form 4 row (older quarters are a
    backfill, not catch-up) to the last quarter that has ended. The SEC posts each data set
    months after its quarter ends, so a quarter stays pending, run after run, until it is out.
    """
    first = store.con.execute("SELECT min(filed_date) FROM trades").fetchone()[0]
    if first is None:
        return []
    loaded = {k.removeprefix(LOADED) for k in store.state_keys(LOADED)}
    if last := store.get_state("insider_dataset_last"):  # warehouses from before per-quarter keys
        loaded.add(last)
    y, q = last_ended_quarter(today)
    return [
        (qy, qq)
        for qy, qq in index.quarters_between(first, date(y, 3 * q - 2, 1))
        if f"{qy}q{qq}" not in loaded
    ]


def ingest_insider_datasets(client: EdgarClient, store: Store, quarters: Iterable[tuple[int, int]]) -> Counts:
    c = Counts()
    for y, q in quarters:
        url = insider_dataset_url(y, q)
        try:
            data = client.get_bytes(url)
        except FileNotFoundError:
            log.warning("no insider data set yet for %dq%d", y, q)
            c.skipped += 1
            continue
        trades, queue = form4.parse_insider_dataset(data, source_url=url)
        # bulk rows replace any daily-index rows for the same accession (their row keys differ:
        # the data set numbers transactions its own way)
        store.delete_accessions("trades", {t.accession for t in trades})
        c.trades += store.upsert("trades", trades)
        c.queue += store.upsert("llm_queue", queue)
        store.set_state("insider_dataset_last", f"{y}q{q}")
        store.set_state(f"{LOADED}{y}q{q}", "loaded")
        log.info("%dq%d: %d trades, %d plan footnotes", y, q, len(trades), len(queue))
    return c


def _form4_xml_name(client: EdgarClient, cik: int, accession: str) -> str | None:
    listing = client.get_json(f"{filing_dir_url(cik, accession)}/index.json")
    items = listing.get("directory", {}).get("item", [])
    xmls = [i["name"] for i in items if i.get("name", "").lower().endswith(".xml")]
    return xmls[0] if xmls else None


def ingest_form4_recent(
    client: EdgarClient, store: Store, start: date, end: date, *, limit: int | None = None
) -> Counts:
    """Form 4s from the daily index, for the quarter the bulk data sets don't cover yet."""
    c = Counts()
    entries = index.discover(client, start, end, index.FORM4, daily=True)
    seen: set[str] = set()
    todo = []
    for e in entries:  # each Form 4 is listed under both issuer and owner CIK
        if e.accession in seen or store.has_accession("trades", e.accession):
            continue
        seen.add(e.accession)
        todo.append(e)
    for e in todo[:limit] if limit else todo:
        try:
            name = _form4_xml_name(client, e.cik, e.accession)
            if not name:
                c.skipped += 1
                continue
            url = f"{filing_dir_url(e.cik, e.accession)}/{name}"
            trades, queue = form4.parse_form4_xml(
                client.get_bytes(url), accession=e.accession, filed_date=e.filed_date, source_url=url
            )
        except Exception as ex:
            log.warning("failed %s: %s", e.accession, ex)
            c.errors += 1
            continue
        c.trades += store.upsert("trades", trades)
        c.queue += store.upsert("llm_queue", queue)
    store.set_state("form4_daily_last_end", end.isoformat())
    return c
