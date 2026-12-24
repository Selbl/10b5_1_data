# Check of v2026.12.11

v2026.12.11 is v2026.12.10 with 250 corrections (C2273 to C2522) and new rules for terminations. The error rate of v2026.12.10 is in
[error_sample_v2026.12.10](../error_sample_v2026.12.10/README.md). A new sample of terminations is in
[terminations_v2026.12.11](../terminations_v2026.12.11/README.md).

## What changed

- The 143 errors of the 500-plan check are corrected, with others found while testing the rules. `causes.csv` gives the cause of each.
- Adoption dates of ended plans are read from more wordings, and a termination is no longer matched to a plan that was over
  or that replaces the plan ended.
- Scheduled end dates of terminations come from the filing's text, or from the adoption where the plan is certain.
- Plans that ran out, or sold all their shares, are taken off the terminations.
- A name that is only a job title is flagged `needs_review`.

| | v2026.12.10 | v2026.12.11 |
|---|---:|---:|
| Rows of `plans` | 30,543 | 30,387 |
| Terminations | 2,378 | 2,228 |
| Terminations with a scheduled end date | 631 | 1,467 |
| Flagged `needs_review` | 6,478 | 6,450 |

No `plan_event_id` is new. Some `plan_id`s of terminations changed, and with them links to trades and `plan_outcome`.

## Checks

- Keys and links between tables have no breach in the [join checks](../joins_v2026.12.11/checks.json).
- `other_trades` is the same as in v2026.12.10. It differs from v2026.12.9 by 4 rows, which moved to `trades`.
- One correction (C1730) reports itself as not applied. A later one, C2517, gives the same field its right value.
- Four corrections point at rows that no longer exist, the same four as in v2026.12.10.
