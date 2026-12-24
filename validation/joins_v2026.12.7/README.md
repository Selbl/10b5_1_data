# Joins and consistency: v2026.12.7

`python scripts/join_checks.py dist/releases/v2026.12.7 validation/joins_v2026.12.7/checks.json`. What each check means is in
[the v2026.12.3 report](../joins_v2026.12.3/README.md).

This release splits the Form 4 trades in two: `trades` has the plan trades, `other_trades` has all the rest and is optional.

| | v2026.12.6 | v2026.12.7 |
|---|---:|---:|
| Rows in `trades` | 11,449,093 | 1,517,832 |
| Rows in `other_trades` | | 9,931,261 |
| Both together | 11,449,093 | 11,449,093 |
| `trades.parquet` | 266 MB | 32 MB |
| `other_trades.parquet` | | 236 MB |
| Plan rows | 30,878 | 30,878 |
| Distinct plans | 28,883 | 28,883 |
| Links between plans and trades | 266,742 | 266,742 |
| Plan rows flagged for review | 6,712 | 6,713 |

- **Nothing lost or repeated.** No `trade_id` is in both files, and together they have the same rows as `trades` in v2026.12.6.
- **Nothing else moved.** Every plan has the same outcome. Links, insiders, insider_companies and filings are identical, value for value.
- **The one change to a plan** is the review flag on `0000950170-25-029206:08` (Robert Blum, C0514 and C0515). See the v2026.12.6 report.
- **Differences between any two builds.** Four trades with several footnotes name another of the passages read (`passage_sha256`),
  and seven share totals in `footnote_plans` differ after the eighth decimal. Neither comes from the split.

## Why a row is in `trades`

| | Rows |
|---|---:|
| Linked to a plan | 249,181 |
| Not linked, own footnote about a plan | 1,247,462 |
| Only the checkbox on its Form 4 | 21,189 |

Another 10,559 rows have only the checkbox and are in `other_trades`, because the box covers the whole form and says nothing about
them: shares withheld for tax (F) 5,122, grants (A) 5,067, returns to the company (D) 363, inheritances (W) 4, voting trusts (Z) 3.

## By transaction code

| Code | `trades` | `other_trades` |
|---|---:|---:|
| S | 1,196,912 | 2,033,332 |
| A | 1,582 | 2,548,538 |
| M | 196,740 | 1,820,998 |
| P | 86,701 | 1,260,839 |
| F | 5,570 | 833,442 |
| J | 5,842 | 465,165 |
| C | 14,979 | 344,899 |
| D | 3,925 | 333,035 |
| G | 2,540 | 163,862 |
| X | 1,175 | 71,439 |
| U | 21 | 18,503 |
| I | 229 | 14,701 |
| L | 1,599 | 10,292 |
| E | 1 | 3,810 |
| H | 0 | 2,795 |
| W | 8 | 2,562 |
| Z | 1 | 1,630 |
| O | 5 | 1,393 |
| none | 2 | 26 |
