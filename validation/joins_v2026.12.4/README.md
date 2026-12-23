# Joins and consistency: v2026.12.4

`python scripts/join_checks.py dist/releases/v2026.12.4 validation/joins_v2026.12.4/checks.json`. What each check means, how to read
the files and the published figures are in [the v2026.12.3 report](../joins_v2026.12.3/README.md); the published comparisons are unchanged.

| | v2026.12.3 | v2026.12.4 |
|---|---:|---:|
| Plans "terminated" the day they were adopted | 340 | 0 |
| Footnote links dated after the plan's termination | 2,297 | 157 |
| Checkbox links in the first 90 days, plan adopted after February 27, 2023 | 6,356 | 0 |
| Links to grants or tax withholding | 7,034 | 0 |
| Names with two `insider_id`s in one company | 38 | 10 |
| Plan rows with no SEC number for the insider | 2,580 | 2,341 |
| Last Form 4 filing date | March 31, 2026 | September 30, 2026 |
| Trades | 11,225,910 | 11,449,093 |
| Links | 242,105 | 267,158 |
| Plans with a linked trade | 11,562 | 13,254 |
| Outcome `traded` | 10,764 | 12,455 |
| Outcome `still_open` | 4,414 | 2,539 |
| Outcome `no_trades_seen` | 1,337 | 1,645 |
| Outcome `terminated` | 2,428 | 2,433 |

- **Terminations.** The total hardly moves, because they were on the wrong plan rather than extra. Of the 340, 229 now end an
  older plan in the data and 111 have a `plan_id` of their own, as the plan they ended is not in the data. The filing gives the old
  plan's date in 91 cases: 67 agree with the plan chosen, 14 name a plan we do not have (and none was chosen), and 10 name another
  plan than the one chosen. The other 249 filings do not give a date that a simple search finds.
- **Form 4s.** From 2026 Q2 the SEC posts its quarterly files in another folder. The loader took "not found" for "not posted yet".
  It now looks the file up on the SEC's page and stops with an error if the page itself has changed. 3,171 new footnotes have not been
  read by a model; fixed rules date most plans without it, and 476 have a date the rules did not take as an adoption date.
- **`no_trades_seen`** was never given to a plan that ends after the last Form 4 loaded, in either version.
- Still there: 4,036 footnote links after the plan's end date (mostly Morningstar), 250 plans that traded more than twice their shares.
