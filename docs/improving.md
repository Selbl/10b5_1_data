# Improving the data

The dataset has errors, and most can be traced to a source. This page says where the known ones come from and what
would find more of them. To report or fix a single row, see [corrections](corrections.md).

## How many errors there are, and where they come from

500 random plans of v2026.12.10 were checked against their filings. Weighted to all plans, 13% (95% range 9 to 19) have some field
wrong or missing, and 9% (6 to 14) have one wrong. The [report](../validation/error_sample_v2026.12.10/README.md) has each field, form and
period, and `errors.csv` there lists every error found.

- **Terminations are the weak spot**: 46% (36 to 57) have something wrong or missing, against 11% (7 to 17) of adoptions. Most of it is
  empty end dates. The adoption date of the ended plan is wrong or missing in 12%, and 7% are plans that ran out or were not ended early.
- **The causes are mixed.** Of the 143 errors, 67 are misreadings by the language model, 66 come from our own rules for combining sources,
  and 13 from the company's tags or text. The company is a real source of error, but not the main one.
- **Rows flagged `needs_review`** have clearly more errors: 36% against 8%.
- The sample shows no difference between forms or between the years before and after the 2023 amendments. The ranges are wide, so a small
  difference could exist.

These rates are for v2026.12.10. In v2026.12.11 the errors found were corrected and the rules for terminations changed. A
[fresh sample of 100 terminations](../validation/terminations_v2026.12.11/README.md) then had something wrong or missing in 21% (11 to 35),
and something wrong in 11% (4 to 23). Adoptions were not sampled again. What is left in terminations:

- Some scheduled end dates and share counts that the filing gives are still empty. `plan_id` leads to the adoption, which often has them.
- Terminations read from text have more errors than tagged ones, 27 of 50 against 4 of 25 outside the older 8-Ks.

A second list, [`causes.csv`](../validation/final_check_v2026.12.10/causes.csv), has the 464 corrections made in v2026.12.10. There 324 were errors in
tags, because that search compared tags with text. It shows what the search looked for, not how common each cause is.

Where a tag differs from the text of the same filing, either can be wrong, so read both.

## What would help, by cost

1. **Compare every tag with the text of its filing (free, local model).** This found most of the 464 corrections in v2026.12.10. Look at blank
   tags first, then at dates and share counts that differ. Read the filing before changing anything: many differences are
   false alarms.
2. **Check who the plan belongs to (free).** In 8-Ks and older 10-Ks, look for rows whose name is the officer who signed the
   filing, a role instead of a name, or a company buying back its own shares.
3. **Look for one plan kept as two rows (free).** Same filing, person, action and date, with the other fields equal or empty in
   one row. Two rows can be right: some people adopt two plans on one day, often one to cover taxes, and a trust can hold its own.
4. **Ask pointed questions (free, local model, hours).** The first reading asked for "the number of shares". Asking instead what
   each number *is* (the whole plan's maximum, a group's total, an amount per month, dollars, shares already sold) finds
   mistakes that a plain second reading repeats. The questions are in `scripts/second_text_reading.py`.
5. **Read the text again with a larger model (paid).** In December 2026 the 7,505 text passages would have cost about $100 at batch
   prices. On 56 chosen passages, a large model caught 29 of 32 known mistakes and the local model 26. It also
   raised fewer false alarms: 6 of the 27 other rows, against 11. The passages were not random and most of the mistakes were share
   counts, so this says little about names or dates. About half of the errors in the random sample were
   misreadings, which is the most a better reader could remove.
6. **Label by hand.** Two readers can make the same mistake, so agreement between models is not proof. A set of filings labelled
   by people would be the most useful addition. See [extraction](extract.md).

## Measuring the error rate

`scripts/error_sample.py` draws a random sample from a release, grouped by source and by adoption, termination or change. Each
field is checked against the filing on its own, with adoption date, termination date and end date kept apart, and each error gets
a cause.

```bash
python scripts/error_sample.py draw dist/releases/<version> validation/<folder>/sample.csv
python scripts/error_sample.py rates validation/<folder>/sample.csv
```

`scripts/error_sample_reader.py` has a larger model read the same filings first, without seeing the stored values, so that the
differences can be checked by hand. That step costs money. Report rates with their ranges, and never from rows that were picked
because they looked wrong.

## Using the data as it is

- `needs_review` and `review_reason` mark rows where something did not fit.
- `is_llm_extracted` separates rows read from text from those that come from tags. Neither kind is free of errors.
- `source_url` opens the filing. Check it for any row a result depends on.
- `corrections_applied.csv` in each release lists every value that was changed, with the reason.
