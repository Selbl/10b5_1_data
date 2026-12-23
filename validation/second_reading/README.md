# Second reading of 743 plan rows, v2026.12.5

Opus 5.5 read 630 passages again, without seeing either value: 743 rows where the XBRL tag and Haiku's reading of the text differ, and
60 controls where they agree. Cost $5.70, 23 December 2026. Nothing in the dataset has been changed.
Made by `scripts/second_reading.py`; one line per row in `changes.csv`.

| | Rows |
|---|---:|
| Rows read | 743 |
| Would change, and the new value is plain in the text (`apply`) | 390 |
| Would change, but a person should decide (`look`) | 160 |
| Stay as they are | 193 |

The 390 rows hold 317 share counts and 87 dates; 183 have linked trades. A row can have one value in each group.
On the controls Opus matched both values in 57 of 60, found no matching plan in 2, and differed in 1.

## What was wrong

- **Our tag reader adds up amounts it should keep apart** (`fetch/xbrl408.py`, `tranche_amounts`). When a filer tags a person's dates
  without a trading-arrangement axis and the amounts with one, every amount goes to one total. So an ended plan and its replacement are
  summed (Shaman: two plans of 127,942 became 255,884 on both rows), and so is one number tagged twice (Tesh: 5,763 became 11,526).
- **The first tagged amount is taken as the total** when the plan lists several ("25,000 shares and 21,850 RSUs").
- **Brackets are read as a minus sign.** 44 rows have a negative total; 38 of them are in `apply`.
- **The tagged date is another date**: the first trade, the end of the quarter, the adoption of a plan that has now ended.

## Where Opus is not to be trusted

Opus and Haiku make the same mistake, so their agreement is not proof. Both add up every amount in the passage, even when one is part of
the other ("up to 75,000 shares, including up to 50,100 RSUs"), is a gift, or is options exercised and kept. About 65 of the 160 `look`
rows are of this kind, and there the released value is usually right. `advise_shares` holds back a sum when the words between the
amounts suggest it, when the amounts sit in neighbouring table columns, and when the tags split one plan over several rows.

Rows with no tag have only Haiku's total, so the same double counting can be there with nothing to contradict it. Not measured.

The rules were written after reading the filings' text for all 89 dates, the changes to a single amount, and most of the sums, so no
error rate from that reading is independent.

New totals are the most the plan allows, before shares withheld for tax, as in the rest of the column.
