"""Compare open-market Form 4 prices with SEC-published closing prices.

    python validation/prices/closing_price.py dist/releases/v2026.12.3 closes.duckdb

A trade on day T is compared with the close on T (published on the next settlement date).
Writes closing_price.json and closing_price_misses.csv; neither contains the outside price.
"""
import json
import sys
from pathlib import Path

import duckdb

rel, here = Path(sys.argv[1]), Path(__file__).parent
c = duckdb.connect()
c.execute(f"attach '{sys.argv[2]}' as p (read_only)")
q = lambda s: c.execute(s).fetchall()
# from v2026.12.7 the trades without a sign of a plan are in a second file
files = [str(f) for f in (rel / "trades.parquet", rel / "other_trades.parquet") if f.exists()]
trades = f"read_parquet({files}, union_by_name=true)"
c.execute(f"""create table t as select *, regexp_replace(upper(regexp_replace(trim(ticker),'^[A-Za-z ]+:','')),'[^A-Z0-9]','','g') as sym,
  trade_id in (select trade_id from '{rel}/plan_trade_links.parquet') as linked
from {trades} where transaction_code in ('P','S') and not is_derivative and price > 0
  and superseded_by is null and not coalesce(is_joint_filer_copy, false)""")
# "N/A" and the like would otherwise match real tickers such as NA (Nano Labs)
c.execute("update t set sym='' where sym in ('NA','NONE','NULL','NOTAPPLICABLE') and upper(trim(ticker))<>'NA'")
c.execute("create table cal as select sd, row_number() over (order by sd) as i from (select distinct sd from p.closes)")
# next settlement date after each trade date, and the calendar position
c.execute("""create table days as select td, cal.sd, cal.i from (select distinct transaction_date as td from t) d
asof join cal on d.td < cal.sd where cal.sd - td <= 5 and dayofweek(td) not in (0,6)""")
c.execute("""create table m as select t.*, d.i, x.px as close, x.descr, price/x.px as ratio, pv.px as prev_close
from t join days d on t.transaction_date=d.td join p.closes x on x.sd=d.sd and x.sym=t.sym
left join cal cp on cp.i=d.i-1 left join p.closes pv on pv.sd=cp.sd and pv.sym=t.sym""")
# placebo: the same trades against the close 60 trading days later
c.execute("""create table pl as select m.linked, m.price/x.px as ratio from m join cal on cal.i=m.i+60
join p.closes x on x.sd=cal.sd and x.sym=m.sym""")


def stats(tab, w):
    r = q(f"""select count(*), avg((abs(ratio-1)<=.05)::int), avg((abs(ratio-1)<=.10)::int),
      avg((abs(ratio-1)<=.25)::int), count(*) filter (ratio>2 or ratio<.5) from {tab} where {w}""")[0]
    return dict(zip(("checked", "within_5pct", "within_10pct", "within_25pct", "off_by_more_than_2x"),
                    [r[0], *(round(v, 5) if v is not None else None for v in r[1:4]), r[4]]))


out = {"release": rel.name}
for name, w in {"linked_to_plan": "linked", "all": "true"}.items():
    out[name] = {"open_market_trades": q(f"select count(*) from t where {w}")[0][0],
                 "from_april_2007": q(f"select count(*) from t where {w} and transaction_date>='2007-04-01'")[0][0],
                 **stats("m", w), "placebo_60_days_later": stats("pl", w),
                 "by_year": {y: [n, round(a, 4)] for y, n, a in q(f"""select year(transaction_date), count(*),
                   avg((abs(ratio-1)<=.10)::int) from m where {w} group by 1 order by 1""")}}

# What the misses (more than 25% from the close) have in common; the first match wins.
c.execute(f"""create table opt as select distinct accession, price from {trades}
where transaction_code in ('M','X','C') and price > 0""")
c.execute("""create table peers as select issuer_cik, transaction_date, median(price) as med, count(distinct insider_id) as ni
from t group by all""")
# the same month and day in the filing's year: the transaction year may be mistyped
c.execute("""create table yr as select m.trade_id, bool_or(abs(m.price/x.px-1)<=.03) as hit from m
join p.closes x on x.sym=m.sym and x.sd - (m.transaction_date + to_years((year(m.filing_date)-year(m.transaction_date))::int))::date between 1 and 5
where abs(ratio-1)>.25 and m.filing_date-m.transaction_date between 300 and 4000 group by 1""")
c.execute("""create table near as select m.trade_id, bool_or(abs(m.price/x.px-1)<=.05) as hit from m
join cal on cal.i between m.i-5 and m.i+5 and cal.i<>m.i join p.closes x on x.sd=cal.sd and x.sym=m.sym
where abs(ratio-1)>.25 group by 1""")
c.execute("""create table miss as select m.*, case
  when acquired_disposed <> case transaction_code when 'P' then 'A' else 'D' end then 'direction contradicts the code'
  when exists (select 1 from opt where opt.accession=m.accession and opt.price=m.price) then 'equals an option exercise price in the filing'
  when price=shares or abs(price/(shares*close)-1)<.1 then 'share count or total value in the price field'
  when least(abs(ratio/10-1),abs(ratio/100-1),abs(ratio/1000-1),abs(ratio*10-1),abs(ratio*100-1),abs(ratio*1000-1))<.05 then 'decimal point (factor of 10, 100 or 1,000)'
  when regexp_matches(lower(security_title),'pref|warrant|note|unit|bond|debent|right|deposit|fund|perpetual|redeem') then 'another security, not the common stock'
  when prev_close is not null and price between .97*least(close,prev_close) and 1.03*greatest(close,prev_close) then 'big price move that day (between the two closes)'
  when yr.hit then 'fits the close a year or more later, near the filing date'
  when near.hit then 'fits a close within 5 trading days (split or date)'
  when ratio<.75 and regexp_matches(descr,'ADR|ADS|SPON|DEPOS') and not regexp_matches(upper(security_title),'ADS|ADR|DEPOS') then 'ordinary shares priced against an ADS'
  when pe.ni>=2 and abs(m.price/pe.med-1)<=.05 then 'other insiders report the same price'
  else 'unexplained' end as cause
from m left join yr using (trade_id) left join near using (trade_id) left join peers pe using (issuer_cik, transaction_date) where abs(ratio-1)>.25""")
for name, w in {"linked_to_plan": "linked", "all": "true"}.items():
    out[name]["misses_over_25pct"] = dict(q(f"select cause, count(*) from miss where {w} group by 1 order by 2 desc"))
(here / "closing_price.json").write_text(json.dumps(out, indent=2) + "\n")
c.execute(f"""copy (select trade_id, issuer_cik, ticker, security_title, insider_name, transaction_date, filing_date,
  transaction_code, acquired_disposed, shares, price, case when ratio>1 then 'above' else 'below' end as versus_close,
  cause, source_url from miss where linked order by cause, trade_id) to '{here}/closing_price_misses.csv' (header)""")
print(json.dumps(out, indent=1))
if len(sys.argv) > 3:  # optional local file with the outside prices, for looking into the misses
    c.execute(f"copy (select * from miss) to '{sys.argv[3]}'")
