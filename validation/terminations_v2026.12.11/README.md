# A fresh sample of terminations, for v2026.12.11

Checked 2026-12-24 by Claude, not by a person. The check of v2026.12.10 found that terminations were the weak spot. After the
rules and corrections that followed, 100 terminations that had not been checked before were drawn at random, 25 from each
source, and read against their filings.

**The rates describe the first build of v2026.12.11.** The errors found here, and others of the same patterns, were then
corrected and the version was built again. The final version should be a little better, but these rows cannot show by how much.

Weighted to all terminations. Brackets are 95% ranges, and they are wide.

| | v2026.12.10, wrong or missing | Now, wrong or missing | v2026.12.10, wrong only | Now, wrong only |
|---|---:|---:|---:|---:|
| Any field | 46% (36 to 57) | 21% (11 to 35) | 16% (10 to 25) | 11% (4 to 23) |
| Scheduled end date | 59% (44 to 73) | 23% (10 to 42) | 3% (1 to 13) | 10% (3 to 28) |
| Adoption date | 12% (7 to 22) | 9% (3 to 23) | 6% (3 to 13) | 2% (0 to 13) |
| Termination date | 2% (1 to 9) | 0% (0 to 9) | 0% (0 to 5) | 0% (0 to 9) |
| Action (not ended early) | 7% (3 to 14) | 3% (1 to 13) | 7% (3 to 14) | 3% (1 to 13) |
| Direction | 8% (3 to 16) | 0% (0 to 11) | 2% (0 to 8) | 0% (0 to 11) |
| Share count | 9% (4 to 20) | 12% (4 to 31) | 5% (1 to 15) | 6% (1 to 23) |

Each field's rate is out of the terminations where it has a value or the filing gives one. Terminations are about 7% of all plans.

- **The drop is mostly in empty end dates.** For the other fields, and for wrong values, the ranges overlap, so this sample does not
  show a change. That includes the end date: 2 of 44 were wrong here and 1 of 65 before.
- **Tagged terminations and older 8-Ks do better than the rest.** 4 of 25 have an error in each, against 14 of 25 in older 10-K and
  10-Q text and 13 of 25 in text since 2023. Tagged rows are most of the terminations (1,575 of 2,113 not checked before), so they
  weigh most in the table.
- **Causes** of the 35 rows with an error: 23 our rules, 11 model misreadings, 1 company tag.

## What was fixed after reading them

- A termination on the very day that an earlier filing gave as the plan's end is a plan that ran out. So is one the filing explains
  with all shares having been sold ("became fully exercised and therefore terminated").
- An end date is also taken from the adoption when the same filing reports both, more than two weeks apart.
- "Cancelled" plans and "would have expired on" are now read like "terminated" and "scheduled to end".
- An undated termination no longer takes a plan adopted days before its filing, which is the plan that replaces it.
- Five rows read from text were not terminations of a plan at all, such as the end of someone's employment. All terminations read from
  text were searched for others like them.

## Limits

The reader saw our values, which makes agreeing easier. `sample.csv` has the verdict on every field, with a note on each error, and
`rates.csv` all rates, made with `scripts/error_sample.py`.
