"""Data behind the example figures and tables of the companion paper.

    python scripts/paper_exhibits.py <release dir> <output dir>

Reads the release only and needs nothing but DuckDB. Every file it writes is small (at most a few hundred rows).
Queries that use open-market sales leave out derivatives, amended rows and joint-filer copies.
"""

import csv
import json
import sys
from pathlib import Path

import duckdb

AMENDED = "2023-02-27"  # amended Rule 10b5-1(c)(1) in effect
ADOPTED = "action = 'adopt' and arrangement_type = 'rule10b5_1' and not intended_only and possible_repeat_of is null"
CLEAN = "superseded_by is null and not is_joint_filer_copy and not is_derivative"
KNOWN = "'AAPL','MSFT','NVDA','AMZN','META','GOOGL','NFLX','CRM','ADBE','COST','SBUX','NKE','DIS','UBER','ABNB','PLTR'"

QUERIES = {
    # Figure: plans disclosed over time, by the form that disclosed them.
    "adoptions_by_quarter": f"""
        select date_trunc('quarter', filing_date)::date as quarter,
            count(distinct plan_id) filter (where filing_form like '8-K%') form_8k,
            count(distinct plan_id) filter (where filing_form not like '8-K%') form_10k_10q
        from plans where {ADOPTED} group by 1 order by 1""",
    # Figure: days from adoption to the first open-market trade, one row per day. Same rule as validation_checks.py.
    "days_to_first_trade": """
        select period, gap, count(*) plans from first_trades where gap between 0 and 365 group by 1, 2 order by 1, 2""",
    "days_to_first_trade_summary": """
        select period, count(*) plans, count(*) filter (where gap < 0) before_adoption,
            count(*) filter (where gap between 0 and 89) under_90, count(*) filter (where gap > 365) over_365,
            median(gap) filter (where gap >= 0) median_days
        from first_trades group by 1 order by 1""",
    # Figure: how much of officers' and directors' open-market selling is under a plan, from the Form 4 checkbox.
    "sales_under_plans_by_quarter": """
        select date_trunc('quarter', transaction_date)::date as quarter, count(*) sales,
            count(*) filter (where box) sales_under_plan, count(distinct insider_id) sellers,
            count(distinct insider_id) filter (where box) sellers_under_plan,
            round(sum(value)) value, round(sum(value) filter (where box)) value_under_plan,
            round(max(value)) largest_sale, round(max(value) filter (where box)) largest_sale_under_plan
        from sales group by 1 order by 1""",
    "sales_left_out": f"""
        select count(*) filter (where rule_10b5_1_checkbox is null) no_checkbox_value,
            count(*) filter (where price_check = 'unusual') unusual_price,
            count(*) filter (where price is null or price <= 0) no_price
        from all_trades where {CLEAN} and transaction_code = 'S' and (is_officer or is_director)
            and transaction_date >= '2023-04-01' and transaction_date <= filing_date""",
    # Table: the typical plan by role. Plans first reported in a 10-K or 10-Q from July 2023.
    "plans_by_role": """
        select coalesce(role, 'All') role, count(*) plans, count(distinct insider_id) insiders,
            avg((direction = 'sale')::int) share_sale, median(aggregate_shares) median_shares,
            count(aggregate_shares) with_shares, median(days) median_days, count(days) with_days,
            count(*) filter (where plan_outcome in ('terminated','traded','possible_trades','no_trades_seen')) resolved,
            count(*) filter (where plan_outcome = 'traded') traded,
            count(*) filter (where plan_outcome = 'terminated') terminated,
            count(*) filter (where plan_outcome = 'possible_trades') possible_trades,
            count(*) filter (where plan_outcome = 'no_trades_seen') no_trades_seen
        from by_role group by rollup (role) order by 1""",
    "role_titles": """
        select role, insider_title, count(*) plans from by_role group by 1, 2
        qualify row_number() over (partition by role order by count(*) desc, insider_title) <= 12 order by 1, 3 desc, 2""",
    # Table: one plan and its trades. Candidates to choose from: complete, tag and text agree, linked by footnote date only.
    "example_plans": f"""
        select p.*, s.trade_days, s.sold, s.first_trade, s.last_trade from (
            select plan_id, plan_event_id, issuer_name, ticker, insider_name, insider_title, adoption_date, plan_end_date,
                direction, aggregate_shares, plan_outcome, filing_form, filing_date, source_url
            from plans where {ADOPTED} and xbrl_llm_agree and not needs_review and direction = 'sale'
                and filing_date >= '2023-07-01' and aggregate_shares > 0 and plan_end_date is not null) p
        join (select plan_id, count(distinct transaction_date) trade_days, sum(shares) sold, min(transaction_date)
                first_trade, max(transaction_date) last_trade, bool_and(link_method = 'footnote_date'
                and link_confidence = 1) sure
            from plan_trade_links join trades using (trade_id)
            where {CLEAN} and transaction_code = 'S' group by 1) s using (plan_id)
        where sure and trade_days between 3 and 6 and sold = aggregate_shares
        order by ticker in ({KNOWN}) desc, filing_date desc, plan_id limit 25""",
}

SETUP = [
    f"""create table first_trades as
        select case when ad > '{AMENDED}' then 'after' else 'before' end period, ft - ad gap from (
            select insider_id, issuer_cik, footnote_plan_adoption_date ad, min(transaction_date) ft,
                bool_or(is_director or is_officer) dir_off
            from trades where footnote_plan_adoption_date is not null and {CLEAN} and transaction_code in ('S', 'P')
                and transaction_date is not null group by 1, 2, 3)
        where dir_off and ad <> '{AMENDED}'""",
    f"""create table sales as
        select insider_id, transaction_date, rule_10b5_1_checkbox box, shares * price as value from all_trades
        where {CLEAN} and transaction_code = 'S' and (is_officer or is_director) and rule_10b5_1_checkbox is not null
            and transaction_date >= '2023-04-01' and transaction_date <= filing_date
            and price > 0 and price_check <> 'unusual'""",
    f"""create table by_role as
        select *, plan_end_date - adoption_date as days, case
            when t ~ '.*(chief executive|\\bceo\\b|principal executive).*' then 'Chief executive'
            when t ~ '.*(chief financial|\\bcfo\\b|principal financial).*' then 'Chief financial officer'
            when t ~ '.*(officer|president|counsel|secretary|treasurer|controller|\\b[escg]?vp\\b|\\bc[a-z]o\\b).*'
                then 'Other officer'
            when t ~ '.*(director|chair|board|trustee).*' then 'Director'
            else 'Other or not given' end as role
        from (select *, lower(coalesce(insider_title, '')) t from plans
            where {ADOPTED} and filing_date >= '2023-07-01' and filing_form not like '8-K%')""",
]


def main(release: Path, out: Path) -> None:
    c = duckdb.connect()
    for t in ("plans", "trades", "plan_trade_links"):
        c.execute(f"create view {t} as select * from '{release}/{t}.parquet'")
    # from v2026.12.7 trades holds plan trades only; the share of sales under plans needs both files
    both = [
        f"select * from '{f}'" for t in ("trades", "other_trades") if (f := release / f"{t}.parquet").exists()
    ]
    c.execute(f"create view all_trades as {' union all by name '.join(both)}")
    for sql in SETUP:
        c.execute(sql)
    out.mkdir(parents=True, exist_ok=True)
    counts = {}
    for name, sql in QUERIES.items():
        cur = c.execute(sql)
        cols = [d[0] for d in cur.description]
        rows = cur.fetchall()
        counts[name] = len(rows)
        with (out / f"{name}.csv").open("w", newline="") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(cols)
            w.writerows(rows)
        if name == "example_plans":
            c.execute("create table example_ids (plan_id varchar)")
            c.executemany("insert into example_ids values (?)", [(r[0],) for r in rows] or [("",)])
    cur = c.execute(
        f"""select plan_id, transaction_date, filing_date, shares, price, transaction_code, link_method,
            footnote_plan_adoption_date, rule_10b5_1_checkbox, price_check, trades.source_url
        from example_ids join plan_trade_links using (plan_id) join trades using (trade_id)
        where {CLEAN} order by plan_id, transaction_date, trade_id"""
    )
    with (out / "example_trades.csv").open("w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow([d[0] for d in cur.description])
        w.writerows(cur.fetchall())
    (out / "about.json").write_text(json.dumps({"release": release.name, "rows": counts}, indent=1) + "\n")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
