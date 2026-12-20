"""Pull a pre-2023 validation sample into the warehouse (2020-2022, before Item 408).

    python scripts/pre2023_sample.py filings --seed 2020
    python scripts/pre2023_sample.py form4 --quarter 2021q2

``filings`` takes two kinds of 10-K / 10-Q filings, so the sample has both plain
filings (most of which say nothing about insider plans) and filings that do
report a plan:

* random: a seeded random draw from the daily index on busy filing days;
* targeted: EDGAR full-text search hits for phrases insiders' plans were
  reported with ("adopted a Rule 10b5-1", "entered into a 10b5-1 trading plan"
  and so on), drawn from random date windows.

``form4`` loads one quarterly SEC insider data set; its plan footnotes go to the
queue like any other run. Every filing goes through the normal fetch pipeline
(passage isolation, keyword windows), so what is tested is what the backfill would do.
"""

from __future__ import annotations

import argparse
import logging
import random
from datetime import date, timedelta
from urllib.parse import urlencode

from tenb51.config import load_settings
from tenb51.fetch import index
from tenb51.fetch.edgar import EdgarClient
from tenb51.fetch.pipeline import ingest_insider_datasets, process_periodic_document
from tenb51.store import Store

log = logging.getLogger("pre2023")

# busy days: 10-K season (March), 10-Q seasons (early May, August, November)
BUSY_DAYS = [
    "2020-03-02", "2020-05-11", "2020-08-10", "2020-11-09",
    "2021-03-01", "2021-05-10", "2021-08-09", "2021-11-09",
    "2022-03-01", "2022-05-09", "2022-08-08", "2022-11-09",
]  # fmt: skip

PHRASES = [
    '"adopted a Rule 10b5-1"',
    '"adopted a trading plan"',
    '"entered into a Rule 10b5-1"',
    '"entered into a 10b5-1"',
    '"terminated his Rule 10b5-1"',
    '"terminated her Rule 10b5-1"',
    '"adopted a 10b5-1"',
]

# phrases used for insiders' own plans (most of PHRASES turn out to be company buybacks)
INSIDER_PHRASES = [
    '"adopted a pre-arranged stock trading plan"',
    '"entered into a pre-arranged"',
    '"pre-arranged trading plan"',
    '"10b5-1 sales plan"',
    '"entered into a stock trading plan"',
    '"adopted a stock trading plan"',
    '"Chief Executive Officer, entered into a"',
    '"Chief Financial Officer, adopted a"',
]

FTS = "https://efts.sec.gov/LATEST/search-index"


def fts_hits(client: EdgarClient, phrase: str, forms: str, start: date, end: date) -> list[dict]:
    q = urlencode(
        {
            "q": phrase,
            "forms": forms,
            "dateRange": "custom",
            "startdt": start.isoformat(),
            "enddt": end.isoformat(),
        }
    )
    data = client.get_json(f"{FTS}?{q}")
    return data.get("hits", {}).get("hits", [])


def targeted_entries(
    client: EdgarClient, rng: random.Random, n: int, phrases: list[str] = PHRASES
) -> list[index.IndexEntry]:
    out: dict[str, index.IndexEntry] = {}
    tries = 0
    while len(out) < n and tries < 200:
        tries += 1
        phrase = rng.choice(phrases)
        start = date(2020, 1, 1) + timedelta(days=rng.randrange(0, 3 * 365 - 30))
        end = min(start + timedelta(days=30), date(2022, 12, 31))
        hits = fts_hits(client, phrase, "10-K,10-Q", start, end)
        rng.shuffle(hits)
        for h in hits[:2]:
            src = h.get("_source", {})
            acc = h["_id"].split(":")[0]
            form = src.get("root_forms", [src.get("form")])[0] or src.get("form")
            if form not in ("10-K", "10-Q") or acc in out:
                continue
            out[acc] = index.IndexEntry(
                int(src["ciks"][0]), (src.get("display_names") or [""])[0], form,
                date.fromisoformat(src["file_date"]), acc,
            )  # fmt: skip
            break
    return list(out.values())[:n]


def random_entries(client: EdgarClient, rng: random.Random, per_day: int) -> list[index.IndexEntry]:
    out = []
    for d in BUSY_DAYS:
        day = date.fromisoformat(d)
        es = [e for e in index.discover(client, day, day, ("10-K", "10-Q"), daily=True)]
        es.sort(key=lambda e: e.accession)
        rng.shuffle(es)
        out += es[:per_day]
    return out


def ingest(client: EdgarClient, store: Store, entries: list[index.IndexEntry]) -> None:
    ok = err = 0
    for f in index.resolve_filings(client, entries):
        if not f.source_url:
            continue
        try:
            f2, recs, queue = process_periodic_document(f, client.get_bytes(f.source_url))
        except Exception as e:
            log.warning("failed %s: %s", f.accession, e)
            err += 1
            continue
        store.upsert("plan_records", recs)
        store.upsert("llm_queue", queue)
        store.upsert("filings", [f2])
        ok += 1
    log.info("ingested %d filings, %d errors", ok, err)


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("filings")
    f.add_argument("--seed", type=int, default=2020)
    f.add_argument("--per-day", type=int, default=25)
    f.add_argument("--targeted", type=int, default=60)
    f.add_argument("--insider-only", action="store_true", help="only targeted filings, insider phrases")
    g = sub.add_parser("form4")
    g.add_argument("--quarter", required=True, help="e.g. 2021q2")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    s = load_settings()
    client = EdgarClient(s.user_agent, s.raw_dir, max_rps=s.max_rps)
    store = Store(s.warehouse)
    if args.cmd == "filings":
        rng = random.Random(args.seed)
        if args.insider_only:
            ingest(client, store, targeted_entries(client, rng, args.targeted, INSIDER_PHRASES))
            return
        entries = random_entries(client, rng, args.per_day)
        log.info("%d random filings", len(entries))
        tgt = targeted_entries(client, rng, args.targeted)
        log.info("%d targeted filings", len(tgt))
        seen = {e.accession for e in entries}
        ingest(client, store, entries + [e for e in tgt if e.accession not in seen])
    else:
        y, q = args.quarter.lower().split("q")
        print(ingest_insider_datasets(client, store, [(int(y), int(q))]))


if __name__ == "__main__":
    main()
