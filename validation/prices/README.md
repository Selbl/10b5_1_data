# Price checks (v2026.12.3)

Open-market (P and S), non-derivative, priced trades. Amended rows and joint-filer copies are left out.

## Same-day comparison (`same_day.py`)

Each price against the median reported by other insiders of the same company on the same day.
This uses no outside data. It can only test days when two or more insiders traded, and two
insiders can both be wrong. Share classes and preferred stock are not separated.

| | All | Linked to a plan |
|---|---|---|
| Trades | 3,370,392 | 167,574 |
| Could be compared | 1,344,340 | 73,051 |
| Within 5% | 97.1% | 98.4% |
| Within 10% | 98.8% | 99.8% |
| Off by more than 2x | 4,132 | 6 |

`same_day_outliers.csv` lists the 124 linked trades more than 10% away. A pair of insiders who
disagree can appear twice, and a listed trade can be the correct one.

Five were read against the filing. In all five our value is what the filing says:

- URBN, 2025-12-10: 79198, and the same filing's next row has 79.198 (missing decimal point).
- UTHR, 2025-11-13: 1290.00 for 1,290 shares; the footnote gives $466.045 to $466.95.
- UTHR, 2026-03-04: 146.03, the option exercise price, on a row coded S but marked acquired.
- MORN, 2006-06-12: 4.10, beside sales at 42.14 and 42.20. Not explained in the filing.
- MSTR, 2025-06-05: 370.70, in line with that filing's next-day sales. The other insiders' 85.00 is the odd one.

## Outside prices

Not run yet. No prices are stored in this repository.
