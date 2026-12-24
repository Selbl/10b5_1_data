# Joins and consistency: v2026.12.9

`python scripts/join_checks.py dist/releases/v2026.12.9 validation/joins_v2026.12.9/checks.json`. What each check means is in
[the v2026.12.3 report](../joins_v2026.12.3/README.md). What changed in the data is in
[the final check](../final_check_v2026.12.9/README.md).

| | v2026.12.8 | v2026.12.9 |
|---|---:|---:|
| Plan rows | 30,637 | 30,712 |
| Distinct plans | 28,652 | 28,725 |
| Rows of type Rule 10b5-1 | 30,483 | 30,560 |
| Rows of type unknown | 154 | 152 |
| Rows with a share count | 23,880 | 23,158 |
| Plan rows flagged for review | 6,653 | 6,626 |
| Rows only announced as intended | 106 | 147 |
| Links between plans and trades | 266,315 | 262,104 |
| Trades linked to a plan | 249,156 | 248,433 |
| Rows in `trades` | 1,517,832 | 1,517,832 |
| Rows in `other_trades` | 9,931,261 | 9,931,261 |

- **Checks.** 74 checks, 11 with breaches, the same ones as in v2026.12.8 and none with more breaches than before.
- **Trades linked to more than one plan** fell from 11,745 to 8,925, because links that a footnote contradicts are gone.
- **Sold more than twice the planned shares** fell from 236 plans to 218, and more than ten times from 28 to 20.
