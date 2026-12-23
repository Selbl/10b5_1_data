# Joins, consistency and published figures: v2026.12.3

`python scripts/join_checks.py dist/releases/v2026.12.3 validation/joins_v2026.12.3/checks.json` (about 5 seconds, read-only).
`checks.json` has every check with its count and up to five examples. 52 of the 67 checks found nothing.

## Passed

- Keys are unique and required columns filled in all seven tables. All 13 references between tables find their match,
  as do repeated filings and the Form 4s of linked trades.
- Facts stored twice agree: company, form and dates of plans and trades with `filings`; every count column.
- Merging any table with `filings`, `insiders`, `insider_companies` or `trades` on its key keeps the row count.
- All 242,105 links join a trade and a plan of the same company and insider; none uses a trade replaced by a 4/A.
- CSV and Parquet hold the same values (pandas), and the checksums in `manifest.json` match.

## Problems

| Finding | Count |
|---|---:|
| Termination dated the day a new plan was adopted, attached to the new plan instead of the one it replaced | 340 plans |
| Checkbox link less than 90 days after adoption, plan adopted after February 27, 2023 | 6,356 links, 1,210 plans |
| Link to a grant (code A) or shares withheld for tax (F): the box covers the whole Form 4 | 7,034 links |
| Footnote link after the plan's end date: 3,172 of them Morningstar, whose filings list one plan three times with later end dates | 3,816 links |
| One person with two `insider_id`s, mostly a curly against a straight apostrophe | 38 names |
| Sale plan linked to an open-market purchase, or the reverse | 93 links |
| Footnote link before adoption, mostly a wrong year typed on a January to April Form 4 | 22 links |
| Traded more than the planned shares (over twice as many: 200) | 738 of 9,505 plans |

The first is the source of 2,210 of the 2,297 footnote links dated after a "termination". Not every plan over its share count
is an error: the count is not adjusted for splits, and many plans add "the net shares from" an award to a fixed number.

## For users

- `plan_trade_links` joined to all of `plans` repeats links (257,276 rows), because a plan has a row per event. With
  `action = 'adopt'` it loses 3,081 links of plans known only from a modification.
- 14,860 trades are linked to more than one plan; weight by `link_confidence`.
- pandas: read the CSVs with `keep_default_na=False, na_values=['']`, or the ticker "NA" and the text "None" turn into missing
  values. `insider_cik` is a decimal unless read as `Int64`. CIKs are numbers, so pad them to 10 digits to match text keys.
- 67 mistyped dates (such as year 12 or 2901) are outside the range of pandas before version 3.
- 2,279 trades have an empty insider name; the CIK is there.
- Form 4s end on March 31, 2026, while plans run to December 2026.

## Against published figures

| Figure | Published | Here |
|---|---:|---:|
| People with a plan trade, 2021 [1] | 5,900 | 6,014 |
| Companies with a plan trade, 2021 [1] | 1,700 | 1,628 |
| Officers and directors with a plan trade, 2021 [1] | 5,800 | 5,755 |
| Median days from adoption to first trade, January 2018 to September 2022 [1] | 71 | 68 |
| First trade within 60 days, same period [1] | 41.5% | 43.4% |
| First trade within 90 days, same period [1] | 63.8% | 65.4% |
| First trade within 6 months, same period [1] | 86.9% | 88.5% |
| First trade within 60 days, January 2016 to May 2020 [2] | 39% | 42.5% |
| Plans with a single trade, same period [2] | 49% | 34.9% |
| Plan sales within 90 days of adoption, before and after the amendment [3] | 31.1%, 1.7% | 28.0%, 1.2% |

[1] and [2] take timing from Form 144; we use sales dates in Form 4 footnotes, and count days with a sale. [2] has 20,595 plans
against our 8,833, because many Form 4 footnotes give no adoption date and we have no Form 144. [3] does not state its periods
in the summary we could read; ours are sales from January 2019 and from April 2023.

1. SEC, [Release 33-11138](https://www.sec.gov/files/rules/final/2022/33-11138.pdf), pages 129 to 131.
2. Larcker, Lynch, Quinn, Tayan and Taylor, [Gaming the System](https://corpgov.law.harvard.edu/2021/01/28/gaming-the-system-three-red-flags-of-potential-10b5-1-abuse/), 2021.
3. Kim, Kim and Rajgopal, [summary on the CLS Blue Sky Blog](https://clsbluesky.law.columbia.edu/2025/07/31/insider-trading-after-the-2022-rule-10b5-1-amendment/), 2025.
