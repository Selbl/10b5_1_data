# Joins and consistency: v2026.12.8

`python scripts/join_checks.py dist/releases/v2026.12.8 validation/joins_v2026.12.8/checks.json`. What each check means is in
[the v2026.12.3 report](../joins_v2026.12.3/README.md).

Two changes from v2026.12.7: `plans` has only arrangements under Rule 10b5-1 (or of unknown type), and 302 share counts are corrected.

| | v2026.12.7 | v2026.12.8 |
|---|---:|---:|
| Plan rows | 30,878 | 30,637 |
| Distinct plans | 28,883 | 28,652 |
| Rows of type Rule 10b5-1 | 30,452 | 30,483 |
| Rows of type unknown | 153 | 154 |
| Rows of type non-Rule | 273 | 0 |
| Rows with a share count | 24,049 | 23,880 |
| Plan rows flagged for review | 6,713 | 6,653 |
| Links between plans and trades | 266,742 | 266,315 |
| Trades linked to a plan | 249,181 | 249,156 |
| Rows in `trades` | 1,517,832 | 1,517,832 |
| Rows in `other_trades` | 9,931,261 | 9,931,261 |

- **241 rows left.** 228 of the 273 tagged or read as non-Rule, and 13 that had been typed Rule 10b5-1 but are non-Rule in the filing's words.
- **45 of the 273 stay.** 44 are Rule 10b5-1 plans in the filing's text, with the wrong tag, and 1 is now unknown. `type_changes.csv` lists
  all 286 rows. For 33 of the rows left out, `same_event_kept_as` names another row of the same event that stays.
- **No trade changed file.** 25 trades lost their only link, and each still has another sign of a plan (its own footnote or the checkbox).
- **Nothing points to a removed row.** All links, `possible_repeat_of` and outcomes refer to rows in `plans`.
- **The readings are kept.** `extraction_records` and `extraction_passages` have the same rows as in v2026.12.7.
- **Checks.** 74 checks, 11 with breaches, the same ones as in v2026.12.7.
- **Share counts.** See [text_double_counting](../text_double_counting/README.md). No other plan's outcome, links or ID changed because of them.
