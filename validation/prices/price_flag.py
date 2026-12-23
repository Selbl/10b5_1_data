"""Test trades.price_check, which uses only Form 4s, against SEC-published closing prices.

    python validation/prices/price_flag.py dist/releases/v2026.12.5 closes.duckdb

closes.duckdb comes from load_sec_closes.py. Writes price_flag.json and price_flag_linked.csv;
neither contains the outside price.
"""
import json
import sys
from pathlib import Path

import duckdb

rel, here = Path(sys.argv[1]), Path(__file__).parent
c = duckdb.connect()
files = [str(f) for f in (rel / "trades.parquet", rel / "other_trades.parquet") if f.exists()]  # two files from v2026.12.7
c.execute(f"attach '{sys.argv[2]}' as p (read_only)")
c.execute(f"""create table t as select *, regexp_replace(upper(regexp_replace(trim(ticker),'^[A-Za-z ]+:','')),'[^A-Z0-9]','','g') as sym,
  trade_id in (select trade_id from '{rel}/plan_trade_links.parquet') as linked, price_check = 'unusual' as flagged
from read_parquet({files}) where transaction_code in ('P','S') and not is_derivative and price > 0
  and superseded_by is null and not coalesce(is_joint_filer_copy, false)""")
c.execute("update t set sym='' where sym in ('NA','NONE','NULL','NOTAPPLICABLE') and upper(trim(ticker))<>'NA'")
c.execute("create table cal as select distinct sd from p.closes")
# the close of day T is published on the next settlement date
c.execute("""create table m as select t.*, price/x.px as ratio from t
left join (select td, cal.sd from (select distinct transaction_date as td from t) d asof join cal on d.td < cal.sd
           where cal.sd - td <= 5 and dayofweek(td) not in (0,6)) d on t.transaction_date=d.td
left join p.closes x on x.sd=d.sd and x.sym=t.sym""")
out = {"release": rel.name}
for name, w in {"linked_to_plan": "linked", "all": "true"}.items():
    out[name] = dict(zip(
        ("open_market_trades", "flagged", "flagged_with_a_close", "flagged_and_over_1.5x_off", "flagged_but_within_10pct",
         "over_1.5x_off", "over_1.5x_off_not_flagged"),
        c.execute(f"""select count(*), count(*) filter (flagged), count(ratio) filter (flagged),
          count(*) filter (flagged and (ratio>1.5 or ratio<1/1.5)), count(*) filter (flagged and abs(ratio-1)<=.1),
          count(*) filter (ratio>1.5 or ratio<1/1.5), count(*) filter (not flagged and (ratio>1.5 or ratio<1/1.5))
          from m where {w}""").fetchone()))  # fmt: skip
    out[name]["price_check"] = dict(c.execute(f"select price_check, count(*) from m where {w} group by 1 order by 1").fetchall())
    out[name]["reasons"] = {r: {"flagged": n, "with_a_close": k, "over_1.5x_off": b} for r, n, k, b in c.execute(f"""select
      price_check_reason, count(*), count(ratio), count(*) filter (ratio>1.5 or ratio<1/1.5) from m where {w} and flagged
      group by 1 order by 2 desc""").fetchall()}  # fmt: skip
(here / "price_flag.json").write_text(json.dumps(out, indent=2) + "\n")
c.execute(f"""copy (select trade_id, issuer_cik, ticker, security_title, insider_name, transaction_date, transaction_code,
  shares, price, price_check_reason, source_url from t where linked and flagged order by trade_id) to '{here}/price_flag_linked.csv' (header)""")
print(json.dumps(out, indent=1))
