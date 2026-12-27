# 10b5-1 plans: an open research dataset

[![Dataset DOI](https://img.shields.io/badge/dataset-10.5281%2Fzenodo.25606293-blue)](https://doi.org/10.5281/zenodo.25606293)
[![Paper DOI](https://img.shields.io/badge/paper-10.5281%2Fzenodo.25616943-blue)](https://doi.org/10.5281/zenodo.25616943)

**[Browse the data](https://selbl.github.io/10b5_1_data/)** · **[Download the latest release](https://github.com/Selbl/10b5_1_data/releases/latest)** · **[Read the paper](https://doi.org/10.5281/zenodo.25616943)**

An open, versioned dataset of Rule 10b5-1 trading plans adopted and terminated by
officers and directors of US public companies, built only from public SEC EDGAR data:

- **Item 408(a) disclosures** in 10-K and 10-Q filings, read from the SEC's ECD Inline XBRL
  tags and, for every filing, from the text of the plan passage (Item 9B / Part II Item 5)
  by a local open-weight language model, with tag/LLM disagreements flagged for review.
- **Form 4 trades** from the SEC Insider Transactions Data Sets, including the Rule 10b5-1
  checkbox (`AFF10B5ONE`) and plan-related footnotes. `trades` has the plan trades; every other Form 4 trade is in
  `other_trades`, a large optional file with the same columns.

Tables carry CIKs, tickers and accession numbers, so researchers can merge their own
licensed data (CRSP, Compustat, etc.). No licensed data is redistributed here.

## Using the data

The released files need no setup beyond DuckDB, pandas or R. The queries below run in DuckDB from the folder with the
files. Counts are for v2026.12.11.

**Always leave out replaced and repeated Form 4 rows.** A trade that a later 4/A reports again has `superseded_by`, and a
Form 4 filed by several owners repeats each trade once per owner (`is_joint_filer_copy`). Together they are 9% of the rows
of `trades`.

```sql
SELECT * FROM 'trades.parquet'
WHERE superseded_by IS NULL AND NOT is_joint_filer_copy
  AND transaction_code = 'S' AND NOT is_derivative;   -- open-market sales only
```

**Safe plan-trade links.** Links are inferred. Keep those where a Form 4 footnote gives the plan's own adoption date and
only one plan fits: 183,048 of 263,405 links, 10,264 plans. Links with `link_method = 'checkbox_window'` rest on the
10b5-1 checkbox alone, and on a plan with no end date they can pick up later trades by mistake. If you need them, use
`link_confidence >= 0.8` and plans with a `plan_end_date`.

```sql
SELECT * FROM 'plan_trade_links.parquet' JOIN 'trades.parquet' USING (trade_id)
WHERE link_method = 'footnote_date' AND link_confidence = 1 AND NOT is_joint_filer_copy;
```

**Counting plans.** `plans` has one row per event, so an adoption and its termination are two rows with one `plan_id`.
5,972 adoptions have no date, and many repeat a plan that another filing reports. For most work, keep adoptions with a date
(21,507 plans):

```sql
SELECT * FROM 'plans.parquet'
WHERE action = 'adopt' AND NOT intended_only AND action_date IS NOT NULL AND possible_repeat_of IS NULL;
```

`possible_repeat_of IS NULL` alone is not enough: it leaves 26,223 plans and marks only 2,307 of the undated adoptions. To
get the lower bound of 25,061 plans in the release notes, keep one undated adoption per insider and company, and only
if no adoption there is dated on or before its filing:

```sql
WITH a AS (
  SELECT *, min(action_date) OVER (PARTITION BY insider_id, issuer_cik) AS first_dated,
         row_number() OVER (PARTITION BY insider_id, issuer_cik, action_date IS NULL ORDER BY filing_date, plan_event_id) AS n
  FROM 'plans.parquet' WHERE action = 'adopt')
SELECT plan_id FROM a
WHERE action_date IS NOT NULL OR (n = 1 AND (first_dated IS NULL OR first_dated > filing_date))
UNION                                                  -- plans known only from a termination or a change
SELECT plan_id FROM 'plans.parquet'
WHERE plan_id NOT IN (SELECT plan_id FROM 'plans.parquet' WHERE action = 'adopt');
```

**Terminations: drop, then audit.** They are the weakest part of the data. In a sample of 100, 21% (95% range 11 to 35) had
a field wrong or missing, mostly the end date. The errors found were then corrected. Across all plans, rows flagged
`needs_review` had an error in 36% of cases against 8% of the others (sample of v2026.12.10).

```sql
-- DROP: flagged, undated, or dated after the filing. Keeps 1,595 of 2,228.
SELECT * FROM 'plans.parquet'
WHERE action = 'terminate' AND NOT needs_review AND action_date <= filing_date;
```

AUDIT: for an event study, open `source_url` for each event you keep and check the date and that the plan was ended early.
`plan_end_date` is empty on 761 terminations; for 230 of them the adoption row with the same `plan_id` has it.

**Transfers read as sales.** Some plans hand shares over instead of selling them, such as vested stock passed to an employer
by a director who holds it as a nominee, and `direction` can say `sale` by mistake. `needs_review` does not catch these. Where it
matters, require a linked trade with `transaction_code = 'S'`, or read `source_url`.

**Merging.** `issuer_cik` is a plain number with no leading zeros in every table that has it; pad it to 10 digits to match
text keys. `plan_trade_links` has no company column (join through `plans` or `trades`), and `insiders` lists companies in
`issuer_ciks` (use `insider_companies` for one row per company).

**`plan_outcome = 'unknown'`** (8,329 plans, 29%) is mostly missing information, not a gap in Form 4 data; see
[the breakdown](docs/methodology.md#what-happened-to-each-plan).

`python scripts/verify_release.py <release dir>` repeats the counts, the key check and the duplicate check behind this section.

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

# 3. Recent Form 4s not yet in a bulk data set (the SEC posts them months late);
#    later, `10b5 fetch insider-datasets --pending` swaps in each data set once it is out
10b5 fetch form4-recent --since 2026-10-01

# 4. LLM extraction on the queue (local model by default), XBRL cross-check, then a release
10b5 extract --since 2024-01-01
10b5 review
10b5 release build --version v2026.12   # reconcile, apply corrections, validate, write files

10b5 status   # row counts
```

To load the whole history since 2001 instead, see [`docs/reproduce.md`](docs/reproduce.md).

Everything is written to a DuckDB warehouse at `data/warehouse.duckdb`; raw EDGAR responses are
cached under `data/raw/`, so re-runs download only what is new. Requests are capped at 8 per
second by default (`TENB51_MAX_RPS`, max 10, per SEC fair-access rules).

Extraction, paid-model options and the validation harness are described in
[`docs/extract.md`](docs/extract.md).

The shared data contract for all stages is [`src/tenb51/schema.py`](src/tenb51/schema.py).

## Releases, documentation and corrections

- [Reproduce this dataset](docs/reproduce.md): check a row against its source, or rebuild everything, 8-Ks included.
- [Methodology](docs/methodology.md): sources, extraction, XBRL and LLM reconciliation, trade links, validation.
- [Data dictionary](docs/DATA_DICTIONARY.md): every released column (generated by `10b5 release dictionary`).
- [Making a release](docs/releasing.md): build, Zenodo DOI, GitHub release, browse site.
- [Improving the data](docs/improving.md): where the known errors come from, and what would find more.
- [Corrections](docs/corrections.md): found an error? Use the *Data correction* issue form.
- [Browse site](https://selbl.github.io/10b5_1_data/): `site/`, deployed to GitHub Pages from the latest release.

## How to cite

Cite the release you used and the paper that describes the dataset:

- **Dataset:** Elbl Droguett, S. (2026). *Rule 10b5-1 Plan Disclosures and Insider Trades (EDGAR)* (v2026.12.11) [Data set].
  Zenodo. <https://doi.org/10.5281/zenodo.25606294>
- **Paper:** Elbl Droguett, S. (2026). *An Open Dataset of Rule 10b5-1 Trading Plans*. Zenodo.
  <https://doi.org/10.5281/zenodo.25616943>

Every release has its own DOI. <https://doi.org/10.5281/zenodo.25606293> always leads to the latest one.
The dataset builds on Elbl Droguett, S. (2025), *Strategic Timing of Disclosure and Insider Trading under 10b5-1 Plans*,
Stanford University, <https://doi.org/10.25740/bw831jc1565>.

## Licenses

- **Code**: MIT, see [LICENSE](LICENSE).
- **Data** (released tables and derived files): [Creative Commons Attribution 4.0 International
  (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/). Please cite the dataset release
  (DOI on each GitHub release; see [CITATION.cff](CITATION.cff) and [LICENSE-DATA.md](LICENSE-DATA.md)). The underlying SEC filings are public records.
