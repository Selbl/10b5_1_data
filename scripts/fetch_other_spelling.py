"""Put the 10-K/10-Qs that write the rule only as "10b-5-1" into one batch, for the Mac to read.

The searches up to v2026.12.8 asked EDGAR for "10b5-1" alone. ``10b5 backfill fetch`` and ``10b5 eightk fetch``
now ask for both spellings; this brings in the older filings without searching all of 2001-2023 again.
Filings the warehouse has are left out. Filings from July 2023 on are found by form, not by phrase.

    python scripts/fetch_other_spelling.py            # needs TENB51_USER_AGENT
    10b5 batch drain --week 2001-2023-other-spelling  # free: the local model reads them
"""

import tempfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import duckdb

from tenb51 import batch
from tenb51.backfill import ITEM408_START, _quarters
from tenb51.cli import _client
from tenb51.config import load_settings
from tenb51.fetch import fts
from tenb51.fetch.pipeline import ingest_entries
from tenb51.store import Store

NAME = "2001-2023-other-spelling"


def main() -> None:
    start, end = date(2001, 1, 1), ITEM408_START - timedelta(days=1)
    client = _client()
    with duckdb.connect(str(load_settings().warehouse), read_only=True) as con:
        held = {a for (a,) in con.execute("SELECT accession FROM filings").fetchall()}
    entries = [
        e
        for a, b in _quarters(start, end)
        for e in fts.primary_entries(client, fts.OTHER_SPELLING, a, b)
        if e.accession not in held
    ]
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp) / "older.duckdb")
        c = ingest_entries(client, store, entries)
        rows = {
            "filings": store.read("filings"),
            "xbrl_plan_records": store.read("plan_records"),
            "trades": [],
            "queue": store.read("llm_queue"),
        }
        store.close()
    out = batch.BATCH_ROOT / NAME
    counts = {
        table: batch.write_gz(
            out / batch.FILES[table][0],
            sorted(found, key=lambda r: (r.accession, getattr(r, "passage_sha256", ""))),
        )
        for table, found in rows.items()
    }
    manifest = {
        "batch": NAME,
        "filed_from": start,
        "filed_to": end,
        "fetched_at": datetime.now(UTC).replace(microsecond=0),
        "queue_tagged": False,
        "counts": counts,
        "fetch_errors": {"periodic": c.errors, "form4": 0},
        "status": "queued" if counts["queue"] else "done",
        "results": {},
    }
    batch.write_manifest(out, manifest)
    print(f"{len(entries)} filings found, {counts}, {c}")


if __name__ == "__main__":
    main()
