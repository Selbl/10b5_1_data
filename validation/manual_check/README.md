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

Status: drawn, not checked yet.
