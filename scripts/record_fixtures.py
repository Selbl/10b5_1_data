"""Record real EDGAR filings as test fixtures. Run on a machine that can reach sec.gov.

    TENB51_USER_AGENT="Name you@example.edu" python scripts/record_fixtures.py

Writes the gzipped primary document of each accession below to
tests/fixtures/recorded/<accession>_<document>.gz (real 10-Ks are 2-5 MB each).
"""

from __future__ import annotations

import gzip
from pathlib import Path

from tenb51.config import load_settings
from tenb51.fetch.edgar import EdgarClient
from tenb51.fetch.index import filing_from_submission, submission_rows

# (CIK, accession, why it is interesting)
CASES = [
    (
        1661053,
        "0001493152-24-043100",
        "untagged 10-Q with a text-only CMO plan adoption (tag check, Nov 2026)",
    ),
    (
        1224133,
        "0000950170-24-038807",
        "Marchex 10-K: CEO adoption tagged as both Rule and non-Rule 10b5-1; amount on an instant context",
    ),
    (1018840, "0001018840-24-000019", "Abercrombie & Fitch 10-K: one clean tagged CEO adoption"),
    (22701, "0000022701-24-000002", "SUNation 10-K: 'none' flags in the older ixt:booleanfalse format"),
    (1615165, "0000950170-24-038819", "Veritone 10-K: untagged, Item 9B is just 'None.'"),
]

OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "recorded"


def main() -> None:
    s = load_settings()
    client = EdgarClient(s.user_agent, s.raw_dir, max_rps=s.max_rps)
    OUT.mkdir(parents=True, exist_ok=True)
    for cik, acc, why in CASES:
        row = next((r for r in submission_rows(client, cik) if r["accessionNumber"] == acc), None)
        if row is None:
            print(f"not found: {acc}")
            continue
        f = filing_from_submission(cik, row)
        dest = OUT / f"{acc}_{f.primary_document}.gz"
        dest.write_bytes(gzip.compress(client.get_bytes(f.source_url), compresslevel=9, mtime=0))
        print(f"{dest.name}: {why}")


if __name__ == "__main__":
    main()
