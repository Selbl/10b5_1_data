# Share counts from text that may count shares twice

When a plan has no tags, the language model lists the amounts in the text and the code adds them. That is wrong when one
amount is part of another: "sell 4,000 shares each month ... the maximum is 40,000" became 44,000. In v2026.12.6, 6,995 plan
rows have a share count read only from text, and 824 of those are a sum of two or more amounts (`sums.csv`, made with
`python validation/text_double_counting/find_sums.py dist/releases/v2026.12.6 validation/text_double_counting/sums.csv`).

A first look at 97 rows drawn at random suggested that about 260 of the 824 were wrong. For v2026.12.8, Claude read the
passages behind all 824. `decisions.csv` has the decision for each row.

| Sign in the text | Rows | Corrected | Flagged | Sum is right |
|---|---:|---:|---:|---:|
| One amount is the sum of the others | 47 | 44 | 0 | 3 |
| One amount is a multiple of the other (monthly amount and total) | 140 | 109 | 20 | 11 |
| Same amount twice, with options | 7 | 5 | 0 | 2 |
| Wording of a part or a ceiling ("of which", "not to exceed") | 193 | 82 | 22 | 89 |
| The total is printed in the text | 19 | 1 | 2 | 16 |
| No sign | 418 | 61 | 44 | 313 |
| **All** | **824** | **302** | **88** | **434** |

## How the right number is chosen

Each share the plan covers counts once, and the number must come from the filing's text:

1. If the filing gives a total ("the maximum number of shares to be sold is ..."), the count is that total. Amounts per day,
   month or price step, and parts of the total, are not added to it.
2. If options are exercised and the filing says that shares from that exercise are sold, the larger amount counts, not both.
3. Shares the insider owns, dollar amounts and shares of an older version of the plan are not part of the count.
4. In 20 rows the total is worked out from amounts in the text, such as three quarters of 10,000 shares and one of 12,000,
   or written there in words.
5. Separate amounts (own shares, options, restricted stock, gifts) stay added up.

Of the 302, 299 went down and 3 went up. They are corrections C0534 to C0835 in `data/corrections/corrections.csv`, each with
its quote or sum. No paid model was used.

## Flagged, not changed

88 rows have `needs_review` and the reason `share_sum_unclear` (C0836 to C0976):

- 39: amounts per day, week, month or quarter with no total in the filing. Most of these are too low as a plan total.
- 15: one amount for the plans of several people together.
- 12: options exercised and shares sold, without saying whether they are the same shares.
- 22: others, such as shares owned rather than covered, or a limit without a total.

## What is left

About 45 counts are probably still too high, all of them flagged. That is under 1% of the counts read only from text. This is a judgement
from the reading, not a measurement. One reader made each decision, so a few more may be wrong. The other 6,171 counts read
only from text are a single amount and were not read again here. Sums in filings read after v2026.12.6 are not checked.
