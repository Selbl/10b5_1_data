# Error rates of v2026.12.10, from 500 random plans

Checked 2026-12-24 by Claude, not by a person. Claude Opus read the filings of 500 random plans without seeing our data
($6.32). Every difference, every termination and 82 more plans, 340 in all, were then checked against the filings. The
other 160 agreed with Opus and are represented by the 77 agreeing plans that were read at random (one had an error).

Rates are weighted back to all 30,543 plans. Brackets are 95% ranges.

| | Wrong or missing | Wrong only |
|---|---:|---:|
| Any field | 13% (9 to 19) | 9% (6 to 14) |
| Any field but the share count | 12% (8 to 17) | 6% (3 to 10) |
| Not an insider's plan at all | 1.4% (0.4 to 5) | |
| Person | 0.3% (0 to 4) | |
| Action | 0.5% (0.1 to 4) | |
| Adoption date | 2.0% (0.7 to 6) | 1.4% (0.4 to 6) |
| Termination date | 2.3% (0.6 to 9) | 0.3% (0 to 5) |
| Scheduled end date | 6% (3 to 12) | 1.1% (0.2 to 7) |
| Direction | 4% (2 to 9) | 1.3% (0.4 to 5) |
| Share count | 7% (3 to 14) | 5% (2 to 11) |

"Missing" means the filing gives the value and our field is empty (or "unknown" for the direction). Each field's rate is
out of the plans where the field has a value or should have one. 27 values the filings leave unclear are not counted as errors.

## Patterns the sample supports

| | Wrong or missing | Wrong only |
|---|---:|---:|
| Adoptions | 11% (7 to 17) | 8% (5 to 14) |
| Terminations | 46% (36 to 57) | 16% (10 to 25) |
| Not flagged `needs_review` | 8% (4 to 15) | 5% (2 to 10) |
| Flagged `needs_review` | 36% (25 to 48) | 28% (17 to 41) |

- **Terminations are the weak spot, mostly through blanks.** Of the 65 with an end date in our data or the filing, 44 lack it
  in our data. In the release, 1,747 of 2,378 terminations have no end date; for 1,150 of them our own data already hold a
  candidate, as a day in `duration_text` or on the matched adoption. These candidates were counted, not checked.
- **The adoption date of a termination** is wrong or missing in 12% (7 to 22), against 1% (0.2 to 6) for adoptions. The usual
  causes are our matching: it took the plan that replaced the ended one, or an older plan.
- **Plans that ran out are stored as terminations.** The action is wrong in 7% (3 to 14) of terminations: 13 of the 16 found
  had ended by their own terms, two were suspensions and one was only intended.
- **`needs_review` works**: flagged plans have clearly more errors.

## What it does not show

- No difference between sources, forms or periods: the ranges overlap. Any field, wrong or missing: tagged 12% (6 to 20), text
  since 2023 18% (12 to 25), older 8-Ks 15% (8 to 28), older 10-Ks and 10-Qs 17% (8 to 31).
- Whether terminations also have more *wrong* values than adoptions: 16% against 8%, but the ranges overlap.
- Changes of plans: only 20 were drawn.
- Plans the dataset misses, since the sample starts from its rows.

## Causes

Of 143 errors, 67 are model misreadings, 66 our own rules, 11 wrong company tags and 2 company text (3 have two causes). In
tagged plans, 11 of the 14 *wrong* values come from the company's tags, while the blanks come from our rules. Weighted to all
plans, company tags touch about 4%, model misreadings 6% and our rules 6%. So company reporting is one real source, not the
main one.

## Limits

- The second reader and the checker are both Claude models. The checker saw our values, and Opus saw one passage per plan.
- Entities such as a sponsor or a 10% holder count as correct, with a note in the methodology.
- `adoption_date` is not defined for changes of a plan, so it was not judged there.
- The rates describe v2026.12.10 as frozen, before the errors in `errors.csv` are corrected.

## Files

- `sample.csv`: the 500 plans drawn. `answers.jsonl`, `spend.jsonl`, `differences.csv`: Opus's answers, their cost and where they differ.
- `sheet.csv`: every plan with a verdict per field; `read` says why it was read, and is empty for the 160 that were not.
- `verdicts.txt`: the findings as written down. `errors.csv`: the same, one per line with the right value, cause and link.
- `rates.csv`, `causes.csv`: all rates by source, action, period, form and flag. Made with `check.py`.
