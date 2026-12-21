# Backfill scope, measured 2026-12-20

Made by `scripts/backfill_scope.py` from EDGAR, with no model calls. See docs/backfill.md for the
method and the price table.

- `scope_fts.json`: 10-K/10-Q filings whose main document mentions "10b5-1", per quarter, 2001 to 2026
  (EDGAR full-text search; exhibits not counted).
- `scope_filings.json`: every 10-K/10-Q per quarter after Item 408 (2023 Q3 to 2026 Q4, full index).
- `scope_footnotes.json`: plan footnotes and distinct prompts in 11 sampled insider data sets.
- `scope_summary.json`: the passages, token sizes and price per Claude model that docs/backfill.md shows.
