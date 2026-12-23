# Where the problems are: v2026.12.4

Which parts of the data a second pass should cover. `problem_areas.py` reads the release and calls no
model. `targets.csv` lists the plan rows (4,081 events, some in two groups); `counts.json` has the counts.
Being listed means "worth rereading", not "wrong". Error rates inside the groups have not been measured.

## Worth a paid second reading

Estimated with `tenb51.extract.pricing` (prices as of 2026-12-20, batch API) with answers of 600 to 900 tokens.
**These figures are too high.** Past paid runs averaged 105 to 125 tokens an answer with the prompt cached. Repriced that
way, group A costs about $5 on Opus 5.5, $11 at most (see below). Nothing has been run.

| Group | Rows | With linked trades | Passages | Sonnet 5.5 | Opus 5.5 |
|---|---:|---:|---:|---:|---:|
| A. The filing's tag and the model's reading differ on shares or date | 916 | 499 | 667 | $3-4 | $7-10 |
| D. 10-K/Q text from July 2023, flagged | 978 | 394 | 675 | $3-4 | $7-10 |
| C. 10-K/Q text before July 2023, first disclosure of a plan | 2,025 | 215 | 1,242 | $5-8 | $15-19 |
| B. Name is a company, a bare surname or unnamed people | 364 | 2 | 295 | $1-2 | $4-5 |
| All, each passage once | 4,081 | | 2,649 | $11-16 | $30-40 |

- **A** matters most: it touches share counts, and over half have linked trades. In 840 rows the share
  counts differ; the release uses the tag in 645, the text in 176. In 16 read by eye, the causes were tags
  1,000 or 1,000,000 times too high (already replaced by the text), a tag adding up two plans of one person,
  a gift or an award's shares counted by only one side, and conditional awards. Some have no single right
  answer, so the pass needs a rule for awards first.
- **C** is where the manual check found its two false plans (2 of 8). Another here: an arbitration over a
  Canadian Solar executive's plan, repeated in the 10-Ks of Invesco currency and commodity funds.

## Free fixes, by rule

- **Undated Form 4 footnotes.** Up to 812 footnotes (2,074 forms, 7,467 trade rows) write an adoption date
  that the data lacks. Two patterns seen: a fund as the adopter ("adopted by TA Associates, Inc. on
  March 12, 2010") and "December 14,2005" without a space. Some of the 812 will be other dates.
- **Names (group B)** can mostly be dropped or flagged by rule instead of reread.
- **Flags with no reason.** 2,636 flagged plan rows have none of the visible causes (disagreement, repeat,
  missing date, missing SEC number, note). A `review_reason` column would let users decide.
- **Links.** 12,105 of the low-confidence footnote links are one company, Morningstar. 382 plans traded
  more than twice their stated shares.

## Trades: where prices miss the market

From `validation/prices` (v2026.12.3): share of checked trades more than 25% from the close.

| Trades | Miss rate |
|---|---:|
| Footnote mentions a 10b5-1 plan | 0.16% |
| No such footnote | 1.6% |
| Filed within 5 days | 0.9% |
| Filed 300 days or more after the trade | 8.3% |
| On a 4/A | 3.0% |
| Price under $1 | 7.3% |
| Preferred stock, notes, warrants, funds | 15% |

The misses are spread out: the 25 companies with the most hold 12% of them. In the filings read, the odd
value was in the Form 4 itself, so rereading would not change it. A flag is the right tool.

## Mostly not fixable

6,059 plan rows from 8-Ks and from 10-K/Q text before July 2023 have no date. In 86% the passage has no
exact date near the words for adopting, and in most of the ones read the filing gives only an announcement
date or a month. Half the 10-K/Q rows before July 2023 repeat an earlier disclosure (Apple's standing
list of officers, for one) and are marked in `possible_repeat_of`.

## The second reading of group A, ready to run

`scripts/second_reading.py`. On v2026.12.4 it picks 743 rows (397 with linked trades): the 916 of group A without tags that
are exactly 1,000 or 1,000,000 times the text, which the release already corrects. With 60 controls, 630 passages.

```bash
python scripts/second_reading.py prepare dist/releases/v2026.12.5    # free; again on each release before running
python scripts/second_reading.py run --max-usd 10 --yes              # PAID: Opus 5.5, never above the cap
python scripts/second_reading.py recover                             # free; only after a run that died
python scripts/second_reading.py score                               # free
```

- **Blind.** Opus gets the passage and prompt Haiku got, and is not told either value.
- **Apart.** Answers and spending go in `data/second_reading/`. The warehouse, the release and Haiku's answers are not touched,
  and `PROMPT_VERSION` and `SCHEMA_VERSION` stay as they are.
- **Saved as it goes.** Each batch is cached when it ends. Running again sends only what is missing.
- **Measured.** `score` counts how often Opus backs the tag, Haiku or neither, and how many released values would change. The
  controls, where tag and Haiku agree, show how often Opus departs from a value that is probably right. `hand_check.csv` has
  40 rows with the values in random order and no source, to settle who is right.
- **Not settled by a model.** Whether a plan's total counts gifted shares, or awards that have not vested, is a rule to choose.
