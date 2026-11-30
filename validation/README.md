# Validation sets

## `silver_2024.jsonl`: model comparison and regression set

231 plan passages (101 plan events) from 300 real filings: 50 10-Ks filed on 2024-04-01
and 250 10-Qs filed 2024-11-04 to 2024-11-08. Built with `scripts/build_silver_set.py`.

**How it was labelled.** Two local models (Qwen 3.6 35B-A3B and Qwen 3.6 27B, both
8-bit, prompt `2026-11-30.1`) agreed on 225 passages. The 6 where they differed were
read and settled by hand. Every disagreement with the XBRL tags was also checked against
the filing; the 4 that remain are filer tagging slips (Marchex, Syndax, Targa, Great
Lakes Dredge & Dock). A random 8 of the 43 filings with plans were also read in full and found correct.

**What it is not.** This is not the hand-labelled gold set in `docs/extract.md`. A mistake
both models make the same way is not caught, so the scores below are an upper bound. Use
it to compare models and catch regressions until `10b5 gold label` work replaces it.

```bash
10b5 gold score validation/silver_2024.jsonl --db data/warehouse.duckdb
```

## Scoreboard (Mac M5 Pro, 64 GB, Ollama 0.40)

| Model | Seconds per passage | Precision | Recall | Shares | Other fields | Recall vs XBRL tags |
|---|---:|---:|---:|---:|---:|---:|
| qwen3.6:35b-a3b-q8_0 | 2.1 | 100% | 100% | 95% | 100% | 96% |
| qwen3.6:27b-q8_0 | 12.5 | 100% | 100% | 98% | 100% | 96% |

"Other fields" are name, title, action, Rule/non-Rule, direction, plan date and end date.
"Recall vs XBRL tags" misses are the 4 filer tagging slips. Shares is the one field where
the models differ: how to total a plan stated in tranches ("2,250 SARs expire on each of
four dates") or as gross RSUs that vest.
