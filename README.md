# 10b5-1 plans: an open research dataset

An open, versioned dataset of Rule 10b5-1 trading plans adopted and terminated by
officers and directors of US public companies, built only from public SEC EDGAR data:

- **Item 408(a) disclosures** in 10-K and 10-Q filings, read from the SEC's ECD Inline XBRL
  tags and, for every filing, from the text of the plan passage (Item 9B / Part II Item 5)
  by a local open-weight language model, with tag/LLM disagreements flagged for review.
- **Form 4 trades** from the SEC Insider Transactions Data Sets, including the Rule 10b5-1
  checkbox (`AFF10B5ONE`) and plan-related footnotes.

Tables carry CIKs, tickers and accession numbers, so researchers can merge their own
licensed data (CRSP, Compustat, etc.). No licensed data is redistributed here.

## Install

```bash
pip install -e ".[dev]"
export TENB51_USER_AGENT="Your Name you@university.edu"   # required by the SEC
```

## Pipeline

```bash
# 1. Form 4 trades from the quarterly SEC bulk data sets
10b5 fetch insider-datasets --from 2024q1 --to 2026q3

# 2. 10-K/10-Q: Item 408 XBRL tags + plan passages queued for the LLM
10b5 fetch filings --since 2024-01-01

# 3. Recent Form 4s not yet in a bulk data set
10b5 fetch form4-recent --since 2026-10-01

# 4. LLM extraction on the queue (local model by default), XBRL cross-check, then a release
10b5 extract --since 2024-01-01
10b5 review
10b5 release ...

10b5 status   # row counts
```

Everything is written to a DuckDB warehouse at `data/warehouse.duckdb`; raw EDGAR responses are
cached under `data/raw/`, so re-runs download only what is new. Requests are capped at 8 per
second by default (`TENB51_MAX_RPS`, max 10, per SEC fair-access rules).

Extraction, paid-model options and the validation harness are described in
[`docs/extract.md`](docs/extract.md).

The shared data contract for all stages is [`src/tenb51/schema.py`](src/tenb51/schema.py).

## Licenses

- **Code**: MIT, see [LICENSE](LICENSE).
- **Data** (released tables and derived files): [Creative Commons Attribution 4.0 International
  (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/). Please cite the dataset release
  (DOI on each GitHub release). The underlying SEC filings are public records.
