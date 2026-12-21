# Pre-2023 validation (2020–2022)

Before Item 408 (fiscal periods from April 2023), insiders' plans were disclosed voluntarily
and anywhere in a filing, or only in Form 4 footnotes. This set checks that extraction works there.

## Sample

Built with `scripts/pre2023_sample.py` (the same fetch pipeline the backfill uses):

- 300 10-K / 10-Qs drawn at random from 12 busy filing days, 2020–2022;
- 104 10-K / 10-Qs from EDGAR full-text search for phrases used for plans (54 general, 50
  insider-specific such as "entered into a pre-arranged stock trading plan");
- 150 Form 4 plan footnotes drawn at random from the 2021 Q3 SEC insider data set.

That gives `sample_queue.jsonl`: 246 10-K/10-Q passages (Item 9B / Part II Item 5 sections and
keyword windows) from 159 filings with a passage, and 150 footnotes.

## Labels

Labelled by Claude, reading every passage: `periodic_labels.py` (45 plans in 16 filings;
every other filing reports none) and `footnote_labels.py` (137 scored footnotes; 13 filed by
funds or other entities, or ambiguous, are skipped). These are one reader's labels, not
double-labelled human gold.

```bash
python validation/pre2023/score_periodic.py validation/pre2023/runs/ollama__qwen3.6-35b-a3b-q8_0
python validation/pre2023/score_footnotes.py validation/pre2023/runs/ollama__qwen3.6-35b-a3b-q8_0
```

## What the first run found, and the fixes

| Problem | Fix |
|---|---|
| Before 2023, when Item 9B / Item 5 existed, keyword windows elsewhere were dropped (23 of 76 filings with mentions) | Keep the section and every window outside it for pre-Item 408 filings |
| Form 4 footnotes say "the reporting person", so the model had no name | Queued footnotes start with `Reporting person: <filer names>` |
| Share totals wrong for plans listed as several awards (Gentex: 47,388 for 41,188) | The model lists `share_amounts`; the code adds them up |
| "March 2020" came back as 2020-03-01 | A date that is not written in the passage is dropped and flagged |
| Exhibit lists ("10.2 Rule 10b5-1 Sales Plan – Wolfson") read as adoptions; plans that "completed in accordance with their terms" read as terminations; fund and company plans | Prompt rules; "the Company" is now a placeholder name |
| Footnote share counts were the shares traded (5 of 6) | Prompt rule: only a stated plan total |
| "Mr. Houston" passed as a full name | Honorific + surname is flagged `name_single_token` |

## Scores (prompt 2026-12-20.4)

| Model | Set | Precision | Recall | Plan date | End date | Shares |
|---|---|---:|---:|---:|---:|---:|
| 35B-A3B | 10-K / 10-Q (45 plans) | 96% (2 extra) | 100% | 45/45 | 45/45 | 44/45 |
| 35B-A3B | Form 4 footnotes (137) | 100% | 100% | 135/136 | – | 136/136 |
| 27B | 10-K / 10-Q (45 plans) | 100% | 100% | 45/45 | 45/45 | 44/45 |
| 27B | Form 4 footnotes (137) | 100% | 100% | 136/136 | – | 136/136 |

27B missed the one footnote termination (Lindstrom, "terminated ... on September 24, 2021");
35B missed one footnote date (Billingsley, "effective 8/15/2021"). As on the 2024 set, the
two models are close; 35B-A3B stays the default and 27B the second opinion.

The two extras are a BDC's own buyback plan (named "the Company", now dropped by the
placeholder rule) and Fundamental Global Investors, LLC, a fund (since 2026-12-21
dropped: a name that looks like a company, fund or trust gives no plan record). The share miss is Dropbox's "Mr. Houston", where whether the plan
covers the 2.1m vested shares is a judgement call. A prompt rule written badly in round 3
made the model drop iRobot's six named insiders; rounds are compared on the whole set for that reason.

## Claude pilot (2026-12-21, prompt 2026-12-20.4, Batch API)

Billed $3.75 in all (`10b5 backfill spent`). Scores after the wider company/fund name rule
(re-scored from the cached answers, no new calls):

| Model | 10-K / 10-Q precision | Recall | Footnotes right | Billed |
|---|---:|---:|---:|---:|
| Haiku 5.5 | 98% (1 extra) | 100% | 131/137 | $0.03 |
| Sonnet 5.5 | 98% (1 extra) | 100% | 137/137 | $0.54 |
| Opus 5.5 | 100% | 100% | 137/137 | $1.08 |
| Fable 5.2 | 100% | 100% | 137/137 | $2.10 |

Every model got every adoption date it reported right. Haiku's six footnote misses besides the
termination are footnotes with no date, which the backfill does not send. The one extra is
D. Kyle Cerminara, for Fundamental Global's plan. Haiku 5.5 is the backfill model.

