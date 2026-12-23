# Reproduce this dataset

There are three levels, from no code to a full rebuild.

| Goal | What you need | Cost |
|---|---|---|
| Use the data | A release (Zenodo or GitHub) or the browse site | free |
| Check a row against its source | The release's `extraction_*` files, and EDGAR | free |
| Rebuild everything | Python 3.11+, an email address for the SEC, a local model or a Claude API key | free with the local model; for Claude, run `10b5 backfill price` |

## Check a row

Each release holds what the language model read and what it answered:

- `extraction_passages.parquet`: every passage queued for the model, with its text and EDGAR link.
- `extraction_runs.parquet`: one row per passage the model read, with the model, the prompt
  version and how many plans it returned. A passage with no row here was not sent (for example
  a Form 4 footnote that writes no date).
- `extraction_records.parquet`: every plan read, by the model (`extraction_method` `llm`) or from
  XBRL tags (`xbrl`), before reconciliation into `plans`.

They join on `passage_sha256`. For one filing, in DuckDB:

```sql
SELECT r.insider_name, r.action, r.plan_date, r.llm_model, p.source_url, p.passage_text
FROM 'extraction_records.parquet' r
JOIN 'extraction_passages.parquet' p USING (accession, passage_sha256)
WHERE r.accession = '0000000000-00-000000';   -- put an accession number here
```

## Rebuild

The commands below run on an ordinary computer. GitHub Actions is optional: it runs the same
commands on a schedule for this repository.

```bash
git clone https://github.com/Selbl/10b5_1_data && cd 10b5_1_data
git checkout v2026.12                                   # the tag of the release you want
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[anthropic]"
export TENB51_USER_AGENT="Your Name you@example.com"    # the SEC asks for a contact

# 1. Fetch 10-K, 10-Q and Form 4 (EDGAR, free, about a day; run it again if it stops)
10b5 backfill fetch --from 2001-01-01

# 2. Read the passages: with a local model (free, days), or with Claude (paid)
10b5 backfill run --provider ollama --yes
10b5 backfill price                                     # what Claude would cost
export ANTHROPIC_API_KEY=...
10b5 backfill run --provider anthropic --model claude-haiku-5-5 --max-usd 50 --yes

# 3. Build the tables
10b5 release build --version v2026.12 --eightk pipeline/8k/results/anthropic__claude-haiku-5-5 \
  --trusts pipeline/trusts/anthropic__claude-haiku-5-5.jsonl.gz
```

Form 8-K is a separate routine ([eightk.md](eightk.md)). Its passages are already in the
repository under `pipeline/8k/`, so its fetch can be skipped, and so are the model's answers, in
`pipeline/8k/results/`; `--eightk` above adds their plans to the tables. To have them read again:

```bash
10b5 eightk run --provider anthropic --max-usd 5 --yes
```

## What will not match exactly

- **The model's answers.** A paid model can answer the same passage differently on another day,
  and its provider will retire it one day. That is why each release ships the answers. A local
  open-weight model can be kept, and runs at temperature 0 with a fixed seed.
- **EDGAR.** Companies correct and add filings, the SEC reposts its bulk Form 4 files, and
  full-text search can miss a document from one day to the next.
- **Tickers.** They are the company's current ones on the day of the fetch.
- **Corrections.** `data/corrections/` changes over time; the tag of a release has the ones it used.
