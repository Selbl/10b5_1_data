# Form 8-K

Before Item 408 (2023), some companies announced an insider's plan only in an 8-K: in the form
itself (usually Item 7.01 or 8.01) or in a press release attached to it (Exhibit 99). Interactive
Brokers, for example, reported its president's plan under Item 8.01 on
[October 28, 2014](https://www.sec.gov/Archives/edgar/data/1381197/000138119714000061/ibkr_8k-20141028.htm).

This is a routine of its own (`src/tenb51/eightk.py`, `10b5 eightk`). It never opens the DuckDB
warehouse, so it can run while the main backfill does.

```bash
10b5 eightk scope                      # count, sample and price (validation/8k/)
10b5 eightk fetch --from 2001-01-01    # EDGAR only, free; resumes by quarter
10b5 eightk price                      # price what was fetched; calls no model
10b5 eightk run --provider anthropic --max-usd 10 --yes   # paid
```

`scope` and `fetch` also run in GitHub Actions (Actions > Form 8-K > Run workflow), which keeps
them off the Mac altogether. A fetch run saves the quarters it finished after five hours at
most; run it again to go on.

| | Main backfill | Form 8-K |
|---|---|---|
| Data | `data/warehouse.duckdb` | `pipeline/8k/<YYYYqN>/` |
| Resume state | in the warehouse | `manifest.json` of each quarter |
| Answer cache, spending ledger | `data/cache/` | `data/8k/` |
| Model answers | in the warehouse | `pipeline/8k/results/` |
| EDGAR requests a second | 8 | 2 |

The SEC allows 10 requests a second per user, over all their machines, so the two together stay
within the limit. Once the main backfill has ended, `--rps 8` makes this one faster.

## New 8-Ks

The weekly GitHub run fetches the open quarter again and keeps what it has, so only new documents are
downloaded. On the Mac, `10b5 eightk read-new` gives the passages no model has answered to the free
local model and adds them to `pipeline/8k/results/ollama__qwen3.6-35b-a3b-q8_0/`. A release takes both
folders, Claude's first (docs/automation.md).

## What is read

EDGAR full-text search finds every 8-K document that mentions "10b5-1" or "10b-5-1". The form and its press
releases (Exhibit 99) are read; other exhibits (contracts, trading policies) are not. The text
within 1,500 characters of each mention becomes one passage in the LLM queue, with the same
prompt as 10-K/10-Q passages.

The model's answers are copied to `pipeline/8k/results/<provider>__<model>/`, next to the
passages, so they can be committed and checked first. A release leaves 8-K plans out unless it is
given a folder of checked answers:

```bash
10b5 release build --version v2026.12 --eightk pipeline/8k/results/anthropic__claude-haiku-5-5
```

Claude Haiku 5.5 read all of them on 2026-12-23 for $1.85, and its answers passed the check in
[validation/8k](../validation/8k/README.md), so releases use this folder.

Two kinds of answer are treated apart, judged by the sentence the model quoted
(`src/tenb51/release/eightk_source.py`). An undated plan someone only intends to adopt is in `plans`
with `intended_only` set. The company's own buyback credited to an officer is left out of `plans` and
stays in `extraction_records`. A plan announced
for a stated day, or a sentence that says both, is kept and marked `needs_review`.

The rest go through the same name matching and repeat rules as 10-K and 10-Q plans
([methodology.md](methodology.md), section 4).

## Size and price

Measured on 2026-12-22 (`validation/8k/`): 14,490 filings since 2001, with 9,316 forms and 7,717
press releases to read, about 17,300 passages. At 2 requests a second the fetch takes about two
and a half hours; with `--rps 8`, once the main backfill has ended, under an hour. Batch API, from 90% to no cache hits:

| Model | Forms only | Forms and press releases |
|---|---:|---:|
| Claude Haiku 5.5 | $1.06 to $1.87 | $1.75 to $3.24 |
| Claude Sonnet 5.5 | $20 to $37 | $33 to $65 |
| Claude Opus 5.5 | $41 to $103 | $67 to $182 |
| Claude Fable 5.2 | $80 to $205 | $130 to $363 |

The answer lengths are estimates, not measured on 8-Ks: 170 tokens a form (about half report a
plan) and 60 a press release.
