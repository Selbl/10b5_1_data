# Manual check of a fresh sample

52 passages drawn at random from the full Claude Haiku 5.5 run, for a person to check by hand:

```bash
python scripts/manual_check_sample.py --db data/warehouse.duckdb   # seed 20261223
```

Filings in the earlier labelled sets, which the prompt was tuned on, are left out.

| Source | Haiku found a plan | Haiku found none |
|---|---:|---:|
| 10-K/10-Q before July 2023 | 8 of 2,168 | 5 of 44,062 |
| 10-K/10-Q from July 2023 | 8 of 9,564 | 5 of 45,474 |
| Form 4 footnotes | 8 of 70,885 | 5 of 3,779 |
| Form 8-K | 8 of 5,215 | 5 of 11,695 |

The counts are distinct passages. Passages with a plan are over-sampled, so an overall figure
must weight each cell by its size (`population` in `sample.jsonl`). With five passages in each
"found none" cell, the check can catch frequent misses but cannot measure a low miss rate well.

## Result

Checked by Stefan Elbl Droguett on 2026-12-23. The page showed Haiku's answer only after the plans
had been counted. `checks.jsonl` has the answers, `python scripts/manual_check_score.py` scores them.

The count matched Haiku's in 45 of 52 passages. Claude then sorted the seven differences by the
rules Haiku was given (`ruling` in `checks.jsonl`):

| Passages | Difference | Haiku |
|---|---|---|
| 20, 37 | The company's own repurchase plan, which the dataset leaves out | right |
| 34, 47 | A second plan, in another footnote of the same Form 4 (a passage of its own) | right |
| 26 | "Certain of our executive officers", nobody named | wrong |
| 49 | A stock award taken for a plan | wrong |
| 15 | A plan of a partnership that holds shares; Haiku was told to leave entities out | counted as wrong |

| Source | Plan found: right | None found: right |
|---|---:|---:|
| 10-K/10-Q before July 2023 | 6 of 8 | 5 of 5 |
| 10-K/10-Q from July 2023 | 8 of 8 | 5 of 5 |
| Form 4 footnotes | 8 of 8 | 4 of 5 |
| Form 8-K | 8 of 8 | 5 of 5 |

41 of the 43 plans Haiku reported are real, and 311 of their 312 checked fields are right. The
wrong one is passage 22, where the announcement date stands in for an adoption date the text does
not give. Fields marked wrong in passages 1, 4, 5 and 32 are not counted: the footnotes do not give
the first three's marked details, and the text of the fourth does say it is a Rule 10b5-1 plan.

Limits:

- The sample is small. 8 of 8 is compatible with a true rate as low as 69%, and 5 of 5 with 55%
  (one-sided 95% bounds). Weighted by passages, 99% are right on both sides, but a cell with no
  errors in five or eight passages carries most of that figure, so do not quote it alone.
- The weak spot is 10-K/10-Q text from before July 2023: both extra plans come from there.
- Passages 7 and 43 report plans the insider only intends to adopt. They were accepted as plans in
  the check. The release has both, marked `intended_only` (see `src/tenb51/release/eightk_source.py`).
