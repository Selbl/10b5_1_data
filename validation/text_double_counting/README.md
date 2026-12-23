# Share counts from text that may count shares twice (v2026.12.6)

`python validation/text_double_counting/find_sums.py dist/releases/v2026.12.6 validation/text_double_counting/sums.csv`.
Nothing in the dataset was changed.

When a plan has no tags, the language model lists the amounts in the text and the code adds them. That is wrong when one
amount is part of another: "sell 4,000 shares each month ... the maximum is 40,000" became 44,000. 6,995 plan rows have a
share count read only from text, and 824 of those are a sum of two or more amounts (`sums.csv`). 97 rows were drawn at random
and read by Claude; the last columns apply the share found to the whole group.

| Sign in the text | Rows | Read | Clearly counted twice | Estimate |
|---|---:|---:|---:|---:|
| One amount is the sum of the others | 47 | 14 | 13 | 44 |
| Same amount twice, with options | 7 | 7 | 6 | 6 |
| One amount is a multiple of the other (monthly amount and total) | 140 | 18 | 14 | 109 |
| Wording of a part or a ceiling ("of which", "not to exceed") | 193 | 24 | 8 | 64 |
| No sign | 418 | 34 | 3 | 37 |
| The total is printed in the text | 19 | 0 | | |
| **All** | **824** | **97** | **44** | **about 260** |

So roughly 3 in 10 sums, or 4% of the share counts read only from text, are probably too high. Most are in 8-Ks before 2023.
The samples are small and unclear rows were counted as correct, so take this as a rough size. The first three groups (194 rows)
could be fixed by rule after a look at each; the rest need the text read again.
