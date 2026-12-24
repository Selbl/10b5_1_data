# Last check of v2026.12.8 before Zenodo

A last look at the released files, made with free steps only. Nothing in v2026.12.8 was changed.

**Verdict: not ready to upload yet.** The files open cleanly and the plan-trade links and Form 4 dates hold up. But 475 share
counts are wrong and can be fixed from a list, and at least 38 filings with plans were never read or were read only in part.

## Rows read against the original filings

New random rows, not checked before. The range is a 95% Wilson interval.

| Source | Rows in the release | Read | With an error | Rate (range) |
|---|---:|---:|---:|---|
| Tagged 10-K/10-Q | 15,253 | 50 | 3 | 6% (2 to 16%) |
| Text-only 10-K/10-Q from July 2023 | 274 | 40 | 0 | 0% (0 to 9%) |
| Text-only 10-K/10-Q before July 2023 | 1,320 | 40 | 4 | 10% (4 to 23%) |
| 8-K | 6,184 | 40 | 7 | 18% (9 to 32%) |
| `footnote_plans` | 48,629 | 40 | 0 | 0% (0 to 9%) |
| Links by footnote date | 140,715 | 30 | 0 | 0% (0 to 11%) |
| Links by checkbox | 53,469 | 30 | 1 | 3% (1 to 17%) |
| Share counts from one amount in the text | 4,345 | 60 | 9 | 15% (8 to 26%) |

"Rows in the release" counts only rows not checked in earlier rounds. An error is one wrong field, not a wrong plan. One of the
four older text-only errors is doubtful. For one more checkbox link the filing does not settle which plan is meant. In the 8-Ks
the errors are the share count (4) and an adoption date that is really the start of trading or an "as of" date (3).

## Second look at earlier corrections

The filing was read first and the earlier decision opened after.

- 40 of the 302 corrected share counts: none was wrong. In one (Snow, Medco) the filing gives options exercised and fewer
  shares sold, and either could be used.
- 12 sums called right: none was wrong. The 4 flagged counts were all still wrong or unclear, as their flag says.
- 20 of the 286 plan type changes: none was wrong.

## To fix before release

| Problem | Rows | Where |
|---|---:|---|
| One total for a group, given to every person in it | 269 | `wrong_share_counts.csv` |
| Amount per week, month or quarter stored as the plan's total | 135 | same |
| Dollars stored as shares (41 tagged, 27 from text) | 68 | same |
| Shares the person would keep, stored as the plan's count | 3 | same |
| Filings that write the rule as "10b-5-1" or "10b-5(1)", which the search missed | about 95 plan rows in 36 filings | `filings_not_read.csv` |
| Two 8-Ks (Emerald Oil 2012, Halliburton 2022) whose reading was cut off | about 12 to 15 | same |
| Checkbox links where a footnote on another row of the same Form 4 names a plan adopted more than 20 days away | about 4,370 links | a rule can find them |
| Terminations dated on the adoption day of the same plan | about 30, most already flagged | a rule can find most |

Of the 475 share counts, 144 already carry `needs_review`. The sample suggests roughly 200 more wrong counts from text that the
list does not have, but the range is wide (none to about 700). All 3,182 tagged counts that are a multiple of 10,000 were
searched for dollar amounts. In 80 of the other tagged counts there were none.

Also to fix: methodology section 1 says coverage starts in 2020 (the data start in 2001) and that there are no tags before
2024 (filings from 2023 have them). The site address in `CITATION.cff` gives a 404 until the site is published.

*Added while fixing these for v2026.12.9:* two of the 475 are right after all (rows 0001144204-07-031264:01 and :02, each "up to a
maximum of 800,000 shares"), so 473 were wrong. A search of all other counts read from text found 205 more
(`more_wrong_share_counts.csv`), close to the 200 estimated above.

## To state as known limits

- **Undated plans.** 5,900 adoption rows have no date. They come from 2,765 pairs of person and company, because
  companies repeat the same plan in filing after filing. Each has its own `plan_id`, so the count of 28,652 plans is too
  high. Use dated rows to count adoptions.
- **8-K adoption dates.** Perhaps 1 in 13 is the start of trading or an "as of" date (range 3 to 20%).
- **Plans held by trusts, funds and other entities** are sometimes missed, perhaps 100 in 8-Ks (range 12 to 340). No named
  insider was missed in random samples of 45 older 10-K/10-Qs, 20 newer ones and 20 8-Ks that mention the rule.
- **Filings since July 2023 with no plan row.** In a random 1,500 of 73,493, none discloses an insider's plan.
- **Low-confidence checkbox links.** If the contradicted links are kept, use confidence 0.8 or more: 1.4% of those are
  contradicted, against 24% at 0.4.

## The files on their own

Every CSV equals its Parquet file, every column matches the data dictionary, the checksums match and the SQL example runs.
The manifest has no checksum for six small files such as `CITATION.cff` and `DATA_DICTIONARY.md`. The README's install and
pipeline commands were not run.
