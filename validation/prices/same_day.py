"""Compare each open-market Form 4 price with what other insiders of the same company
reported on the same day. Needs no outside data.

    python validation/prices/same_day.py dist/releases/v2026.12.3

Writes same_day.json and same_day_outliers.csv next to this script.
"""
import json
import sys
from pathlib import Path

import duckdb

rel, here = Path(sys.argv[1]), Path(__file__).parent
c = duckdb.connect()
# Codes P and S, non-derivative, priced; without amended rows and joint-filer copies.
c.sql(f"""create table t as
select *, trade_id in (select trade_id from '{rel}/plan_trade_links.parquet') as linked
from '{rel}/trades.parquet'
where transaction_code in ('P','S') and not is_derivative and price > 0
  and superseded_by is null and not coalesce(is_joint_filer_copy, false)""")
c.sql("""create table byins as select issuer_cik, transaction_date, insider_id, median(price) p
from t group by all""")
# The benchmark leaves out the insider's own trades.
c.sql("""create table bench as
select a.issuer_cik, a.transaction_date, a.insider_id, median(b.p) other, count(*) n_other
from byins a join byins b using (issuer_cik, transaction_date)
where a.insider_id <> b.insider_id group by all""")
c.sql("""create table m as select t.*, other, n_other, price/other as ratio
from t join bench using (issuer_cik, transaction_date, insider_id)""")

out = {"release": rel.name}
for name, w in {"all": "true", "linked_to_plan": "linked"}.items():
    n = c.sql(f"select count(*) from t where {w}").fetchall()[0][0]
    r = c.sql(f"""select count(*), avg((abs(ratio-1)<=.05)::int), avg((abs(ratio-1)<=.10)::int),
      avg((abs(ratio-1)<=.25)::int), count(*) filter (ratio>2 or ratio<.5) from m where {w}""").fetchall()[0]
    d = c.sql(f"""select count(*) filter (transaction_date>filing_date),
      count(*) filter (filing_date-transaction_date>365),
      count(*) filter (dayofweek(transaction_date) in (0,6)) from t where {w}""").fetchall()[0]
    out[name] = {"open_market_trades": n, "comparable": r[0], "within_5pct": round(r[1], 5),
                 "within_10pct": round(r[2], 5), "within_25pct": round(r[3], 5),
                 "off_by_more_than_2x": r[4], "dated_after_filing": d[0],
                 "filed_over_a_year_late": d[1], "dated_on_a_weekend": d[2]}
(here / "same_day.json").write_text(json.dumps(out, indent=2) + "\n")
c.sql("""copy (select trade_id, issuer_cik, ticker, security_title, insider_name, transaction_date, filing_date,
  linked, shares, price, other as other_insiders_price, n_other, round(ratio,4) ratio, source_url
  from m where linked and abs(ratio-1)>.10 order by abs(ln(ratio)) desc, trade_id) to '%s' (header)""" % (here / "same_day_outliers.csv"))
print(json.dumps(out, indent=2))
