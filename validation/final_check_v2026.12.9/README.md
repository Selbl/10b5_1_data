# Last check of v2026.12.9 before Zenodo

v2026.12.9 fixes what [the check of v2026.12.8](../final_check_v2026.12.8/README.md) found. Free steps only, no paid model.

**This verdict was withdrawn on December 24, 2026:** the sample below covers only two sources and gives no rate by field, and more errors were
found afterwards, mostly in company tags. See [v2026.12.10](../final_check_v2026.12.10/README.md).

**Verdict at the time: ready to upload, with the limits below stated.** Every problem on the earlier list is fixed or stated as a limit.
Rows read from older text still have errors, in roughly 1 in 10 to 1 in 20, so `is_llm_extracted` and `needs_review` matter.

## What was fixed

| Problem | Result |
|---|---|
| Wrong share counts on the list | 473 emptied. Two of the 475 were right and stay |
| Wrong share counts not on the list | A search of the counts read from text found 205 more, also emptied |
| Checkbox links contradicted by a footnote on another row of the same Form 4 | Removed; links fell by 4,211 in all |
| Terminations and adoptions with the wrong date or label | Each read in its filing, 68 corrections |
| Filings that write "10b-5-1" or "10b-5(1)", and two 8-Ks cut off in reading | Read with the local model: 116 new plan rows, checked against the filings |
| The same spellings in the scheduled search | Added to both searches, with tests |
| Kinds of error found in the fresh sample | Searched for in the whole dataset: 66 more corrections |

Where a filing gives only a group's total, a rate or dollars, the count is left empty and no per-person figure is made up.
All corrections, with reason and filing, are in `corrections_applied.csv` in the release (C0977 to C1807).

## Fresh sample, read against the original filings

The two sources that did worst last time, with new random rows (seed 99). An error is one wrong field, not a wrong plan.
The range is a 95% Wilson interval. `sample.csv` lists the rows.

| Source | v2026.12.8 | Fresh sample |
|---|---|---|
| 8-K | 7 of 40, 18% (9 to 32%) | 3 of 40, 8% (3 to 20%) |
| Text-only 10-K/10-Q before July 2023 | 4 of 40, 10% (4 to 23%) | 2 of 40, 5% (1 to 17%) |

- The sample came from a trial build that had every fix above except the last 66 corrections and 18 to the new rows. The five
  errors were then corrected, along with others of the same kind. The final build was not sampled again.
- The ranges overlap, so the samples alone do not prove a lower rate.
- The errors: a termination date that is the date of a share repurchase, a gift plan stored as a sale, a count of shares already
  sold, a count of options to be exercised, and a person only entitled to set up a plan.
- One 8-K row is a matter of definition. Its end date is the day the options expire. The data dictionary now says
  `plan_end_date` can be that day. Counted as an error, the 8-K rate would be 10% (4 to 23%).

## Checks run again on the final build

- [Joins](../joins_v2026.12.9/README.md): 74 checks, no new breach.
- [Closing prices](../prices/README.md): of 70,823 linked trades, 93.1% are within 5% of the close and 98.6% within 10%.
- All 19 checksums in the manifest match, and every CSV has as many rows as its Parquet file.
- None of the 678 share counts judged wrong is left. No termination falls on the adoption day of its own plan.

## Known limits

Also in section 9 of [the methodology](../../docs/methodology.md).

- **Number of plans.** 28,725 is an upper bound, because 6,088 are undated adoptions and many repeat another filing. If each
  person's undated adoptions at one company are one plan, or one already counted, there are 25,142.
- **8-K adoption dates.** About 1 in 13 (3 to 20%) is the start of trading or an "as of" date, as measured in v2026.12.8.
- **Share counts from text.** Some wrong ones are certainly left.
- **Plans held by trusts, funds and other entities** are sometimes missed.
- **"Adopted or intends to adopt".** When a filing says this of several people together, the plans are kept as adopted.
- **Checkbox links** are inferences. Prefer `link_confidence` of 0.8 or more (55,714 of the 63,474).
- The other sources were not sampled again. Their rates are in the v2026.12.8 report.
