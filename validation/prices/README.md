# Price checks (same-day comparison v2026.12.3, closing prices v2026.12.11)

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

## Closing prices (`fetch_sec_closes.py`, `load_sec_closes.py`, `closing_price.py`)

Each price against that day's closing price, from the SEC's
[fails-to-deliver files](https://www.sec.gov/data-research/sec-markets-data/fails-deliver-data).
They are free, need no account, use the prices of the day (not split-adjusted) and were
published at the time. A stock appears only on days when it had failed deliveries, the price is
missing before April 2007, and there is no daily high or low. A file's price is the previous
trading day's close; on a sample, that alignment gave the smallest differences.

| | All | Linked to a plan |
|---|---|---|
| Trades | 3,433,109 | 193,885 |
| From April 2007 | 2,922,246 | 178,909 |
| Checked | 1,340,198 | 70,887 |
| Within 5% of the close | 91.7% | 93.1% |
| Within 10% | 96.8% | 98.6% |
| Within 25% | 98.9% | 99.9% |
| Off by more than 2x | 6,091 | 44 |
| Same trades, close 60 trading days later: within 10% | 41.2% | 35.0% |

"All" is `trades` and `other_trades` together. On v2026.12.3 the linked trades gave 93.5% within 5% and 98.7% within 10%, with 60,248 checked.

The last row shows the check has power: with the wrong date, most trades fail it.
Trades that could not be checked are not known to be right or wrong.

`closing_price_misses.csv` lists the 99 linked trades more than 25% away, with a rule-based
cause (`closing_price.json` has the counts for all trades). The causes are guesses from patterns,
not readings of each filing:

- 22: ordinary shares priced against a US-listed ADS.
- 20: fit a close within 5 trading days. Includes splits and volatile stocks, so these are not all date errors.
- 8: a big move that day; the price lies between the two closes.
- 5: preferred stock, not the common stock.
- 4: other insiders report the same price.
- 7: a decimal point, an option exercise price, or a year typed wrong.
- 33: unexplained.

Among all trades, misses also include purchases at an IPO or offering price, other share classes
filed under the main ticker, and tickers that belong to another company. For 303 misses at 59
companies, the price fits the close of another ticker the same company has used.

## Other free sources considered

- Tiingo: as-traded highs and lows, but needs an account and allows 500 symbols a month free.
- Alpha Vantage: 25 requests a day free, latest 100 days only. EODHD: 20 calls a day, one year.
- Yahoo: its terms forbid automated collection. Stooq: reported to need a key behind a CAPTCHA.

No outside prices are stored in this repository.

## The `price_check` column (from v2026.12.5)

The rule uses only other Form 4s, never a closing price. `price_flag.py` tests it against the closes used above and writes
`price_flag.json` and `price_flag_linked.csv` (v2026.12.9). Of the 193,618 open-market trades linked to a plan, 19 are `unusual`, 137,643
`in_line` and 55,956 `not_checked`. Nine of the 19 can be compared with a close, and all nine are more than 1.5 times off.
The rule misses 43 linked trades that are that far off, so `in_line` and `not_checked` do not mean correct.
