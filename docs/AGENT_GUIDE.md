# Guide for AI Agents Working with This Dataset

## Data Structure & Navigation

### Where the data lives

| Location | What it is | When to use it |
|---|---|---|
| `data/warehouse.duckdb` | Raw DuckDB warehouse (~1.1GB). Contains intermediate pipeline tables (`plan_records`, `trades`, `filings`, etc.) | Development, debugging the pipeline |
| `dist/releases/v*/` | Final released parquet/CSV files ready for analysis | Research, analysis, plotting |

**⚠️ Key gotcha:** The warehouse has `plan_records` (~265K rows) and empty `plans`/`plan_trade_links`. The actual plan IDs and trade links only exist in the release parquet files under `dist/releases/v*/`. A release build (`10b5 release build`) reconciles XBRL vs LLM, assigns `plan_id`, and links trades to plans.

### Quick access pattern

```python
import duckdb
con = duckdb.connect()

# Use the latest release folder
release = 'dist/releases/v2026.12.4/'  # or iterate to find latest

# Read any parquet directly with DuckDB
plans_df = con.execute(f"SELECT * FROM '{release}plans.parquet'").fetchdf()
```

### Release tables (the ones that matter)

| Table | Rows | Purpose |
|---|---|---|
| `plans.parquet` | ~31K | One row per plan event (adopt/terminate/modify). Has `plan_id`, `action_date`, `insider_name`, etc. |
| `plan_trade_links.parquet` | ~267K | Links each Form 4 trade to a plan. Columns: `plan_id`, `trade_id`, `link_method`, `link_confidence` |
| `trades.parquet` | ~11.4M | All Form 4 trades with any sign of a 10b5-1 plan |
| `other_trades.parquet` | Large, optional | All other Form 4 trades (no plan signal) |

### Key columns to know

**plans:**
- `action_date` — when the plan was adopted/terminated (can be NULL for older plans)
- `action` — `'adopt'`, `'terminate'`, or `'modify'`
- `plan_id` — unique identifier across events
- `possible_repeat_of` — non-NULL if this might duplicate another filing's disclosure
- `needs_review` — flag for XBRL/LLM disagreements

**plan_trade_links:**
- `link_method` — `'footnote_date'` (confidence 1.0) or `'checkbox_window'` (confidence 0.8)
- `link_confidence` — 1.0 for footnote-matched, 0.8 for checkbox-only links

## Regulatory Change: February 27, 2023

The SEC amended Rule 10b5-1 effective **Feb 27, 2023**. Key changes relevant to this data:
- 90-day cooling-off period before trading can begin (officers/directors)
- Certification requirements for plan adoption
- Good-faith requirement
- New checkbox `aff10b5one` appears on Form 4s filed from April 2023

When comparing "before" vs "after" periods, use `'2023-02-27'` as the cutoff date.

## Analysis Patterns

### Trades per plan (distribution)

```sql
-- Count linked trades per plan, split by regulatory period
SELECT
    p.action_date < '2023-02-27' AS is_before,
    COUNT(l.trade_id) AS n_trades
FROM 'plans.parquet' p
LEFT JOIN 'plan_trade_links.parquet' l ON p.plan_id = l.plan_id
WHERE p.action = 'adopt' AND p.action_date IS NOT NULL
GROUP BY 1, p.plan_id
HAVING n_trades > 0;
```

### Safe plan-trade joins (recommended)

```sql
-- Use only high-confidence footnote-linked trades
SELECT * FROM 'plan_trade_links.parquet' l
JOIN 'trades.parquet' t ON l.trade_id = t.trade_id
WHERE l.link_method = 'footnote_date' AND l.link_confidence = 1;
```

### Filtering plans (standard approach from README)

```sql
-- Clean adoption set: dated, not intended_only, no known repeats
SELECT * FROM 'plans.parquet'
WHERE action = 'adopt'
  AND NOT intended_only
  AND action_date IS NOT NULL
  AND possible_repeat_of IS NULL;
```

## Common Pitfalls

1. **Superseded/joint filer trades:** Always filter `superseded_by IS NULL AND NOT is_joint_filer_copy` on Form 4 data to avoid double-counting (they represent ~9% of trade rows).
2. **Plan dates before 2001/after 2026:** Some outliers exist due to typos in filings. Filter `action_date BETWEEN '2001-01-01' AND '2027-12-31'` for clean analysis.
3. **Checkbox links are weaker:** `link_method = 'checkbox_window'` can pick up later trades by mistake on plans with no end date. Prefer `footnote_date` or require `link_confidence >= 0.8` + a known `plan_end_date`.
4. **`trades.parquet` ≠ all trades:** It only contains trades with some plan signal. `other_trades.parquet` has everything else.
