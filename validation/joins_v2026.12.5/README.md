# Joins and consistency: v2026.12.5

`python scripts/join_checks.py dist/releases/v2026.12.5 validation/joins_v2026.12.5/checks.json`. What each check means is in
[the v2026.12.3 report](../joins_v2026.12.3/README.md).

| | v2026.12.4 | v2026.12.5 |
|---|---:|---:|
| Plan rows | 30,942 | 30,889 |
| Distinct plans | 28,925 | 28,887 |
| Names with two `insider_id`s in one company | 10 | 0 |
| Plan rows with no SEC number for the insider | 2,341 | 2,280 |
| Plan rows flagged for review | 7,084 | 7,037 |
| Flagged rows with a `review_reason` | none (no column) | 7,037 |
| Trades with a plan footnote and its adoption date | 791,274 | 822,015 |
| Trades with a plan footnote but no date | 659,991 | 629,250 |
| Links by footnote date | 196,345 | 198,294 |
| Links by checkbox | 70,813 | 68,180 |
| Trades linked to a plan | 248,742 | 248,729 |
| Trades linked to more than one plan | 12,774 | 12,257 |
| Footnote links dated after the plan's termination | 157 | 121 |
| First trade before day 90, plans before / after February 27, 2023 | 61.9% / 1.5% | 61.9% / 1.5% |

- **Terminations** now go to the plan whose adoption date the filing states. It states one for 569 terminations, and that changed
  the adoption date on 103 rows. 21 still differ, mostly the second of two terminations on one day.
- **Footnote dates.** 30,741 trade rows gained a date: 29,494 from a fixed rule (`plan_made_date`) and 1,247 from the local model,
  which read the 476 passages with a date the rules did not take. No date was changed or lost. Most rows are funds
  ("adopted by TA Associates, Inc. on March 7, 2008"). 241 trades lost their link because the footnote names another plan, and 228
  gained one. For sales to cover taxes under a stock award, the date can be that of the award agreement holding the instruction.
- **Company rows.** Rows naming the company itself were left out when the passage is about buying back shares.
- **`review_reason`.** 257 rows only have `other_check`: a first comparison flagged them, and tag and text now agree on most.
- No trade price changed. How `price_check` compares with closing prices is in [validation/prices](../prices/README.md).
- Still there: 4,044 footnote links after the plan's end date (mostly Morningstar), 250 plans that traded more than twice their shares.
