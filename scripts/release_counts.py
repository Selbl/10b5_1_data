"""Read-only counts of a built release for the companion paper: python scripts/release_counts.py <release dir> <out.json>."""

import datetime
import json
import pathlib
import sys

import duckdb

R = sys.argv[1]
out = sys.argv[2]
c = duckdb.connect()
tables = [
    "plans",
    "trades",
    "plan_trade_links",
    "footnote_plans",
    "filings",
    "insiders",
    "insider_companies",
    "extraction_passages",
    "extraction_runs",
    "extraction_records",
]
if (pathlib.Path(R) / "other_trades.parquet").exists():  # from v2026.12.7 trades has plan trades only
    tables.insert(2, "other_trades")
for t in tables:
    c.execute(f"create view {t} as select * from '{R}/{t}.parquet'")
res = {
    "release": pathlib.Path(R).name,
    "source": f"dist/releases/{pathlib.Path(R).name} (*.parquet), read with DuckDB {duckdb.__version__}",
    "queries": {},
}


def run(key, sql):
    cur = c.execute(sql)
    names = [d[0] for d in cur.description]
    rows = [dict(zip(names, r, strict=False)) for r in cur.fetchall()]
    res["queries"][key] = {"sql": " ".join(sql.split()), "rows": rows}


FORM = "case when filing_form like '8-K%' then '8-K' when filing_form like '10-K%' or filing_form like '10-Q%' then '10-K/10-Q' else filing_form end"
PER = "case when filing_date < date '2023-04-01' then 'before 2023-04-01' when filing_date <= date '2023-12-31' then '2023-04-01 to 2023-12-31' else 'from 2024-01-01' end"
run(
    "1_plans_scope",
    "select count(*) rows, count(distinct plan_id) plans, count(distinct issuer_cik) issuers, count(distinct insider_id) insiders, min(filing_date) first_filing_date, max(filing_date) last_filing_date, min(action_date) first_action_date, max(action_date) last_action_date from plans",
)
run(
    "2a_rows_by_form_and_period",
    f"select {FORM} form_group, {PER} period, count(*) rows from plans group by all order by 1,2",
)
run(
    "2b_rows_by_extraction_method",
    "select extraction_method, count(*) rows from plans group by 1 order by 2 desc",
)
run(
    "2c_rows_by_form_period_method",
    f"select {FORM} form_group, {PER} period, extraction_method, count(*) rows from plans group by all order by 1,2,3",
)
for col in ["action", "arrangement_type", "direction"]:
    run(f"3_rows_by_{col}", f"select {col}, count(*) rows from plans group by 1 order by 2 desc")
run(
    "4_rows_with_a_value",
    """select count(*) rows, count(action_date) action_date, count(plan_end_date) plan_end_date, count(aggregate_shares) aggregate_shares,
  count(nullif(trim(insider_title),'')) insider_title, count(insider_cik) insider_cik, count(announced_date) announced_date, count(notes) notes,
  count(*) filter (where needs_review) needs_review, count(possible_repeat_of) possible_repeat_of, count(*) filter (where intended_only) intended_only from plans""",
)
run(
    "5a_xbrl_llm_agreement",
    """select case when extraction_method='xbrl' and llm_model is not null then 'found by both' when extraction_method='xbrl' then 'XBRL only' else 'LLM only' end source,
  xbrl_llm_agree, count(*) rows from plans group by all order by 1,2""",
)
# field-level comparison: matched rows keep the XBRL values; the LLM's reading is in extraction_records
run(
    "5b_matched_field_agreement",
    """
with m as (select plan_event_id, filing_accession acc, action, action_date, aggregate_shares, plan_end_date,
                  lower(regexp_extract(insider_name, '([A-Za-z\\-'']+)\\W*(jr|sr|ii|iii|iv)?\\.?\\W*$', 1)) surname
           from plans where extraction_method='xbrl' and llm_model is not null),
     l as (select accession acc, action, plan_date, aggregate_shares, plan_end_date,
                  lower(regexp_extract(insider_name, '([A-Za-z\\-'']+)\\W*(jr|sr|ii|iii|iv)?\\.?\\W*$', 1)) surname
           from extraction_records where extraction_method='llm'),
     j as (select m.plan_event_id, any_value(m.action_date) xd, any_value(m.aggregate_shares) xs, any_value(m.plan_end_date) xe,
                  count(*) n, any_value(l.plan_date) ld, any_value(l.aggregate_shares) ls, any_value(l.plan_end_date) le
           from m join l using (acc, action, surname) group by 1)
select (select count(*) from m) matched_events, count(*) filter (where n = 1) compared_one_llm_reading,
  count(*) filter (where n = 1 and xd is not null and ld is not null) both_dates, count(*) filter (where n = 1 and xd = ld) dates_agree,
  count(*) filter (where n = 1 and xs is not null and ls is not null) both_shares,
  count(*) filter (where n = 1 and abs(xs - ls) <= 0.01 * greatest(abs(xs), abs(ls), 1)) shares_agree,
  count(*) filter (where n = 1 and xe is not null and le is not null) both_end_dates, count(*) filter (where n = 1 and xe = le) end_dates_agree
from j""",
)
run(
    "6a_links_by_method",
    "select link_method, count(*) links, count(distinct plan_id) plans from plan_trade_links group by 1 order by 1",
)
run("6b_plans_with_a_link", "select count(distinct plan_id) plans_with_a_link from plan_trade_links")
both = " union all by name ".join(f"select * from {t}" for t in ("trades", "other_trades") if t in tables)
c.execute(f"create view all_trades as {both}")
if "other_trades" in tables:
    run(
        "7a2_two_files_of_trades_by_code",
        "select transaction_code, count(*) filter (where f = 1) trades, count(*) filter (where f = 2) other_trades from (select transaction_code, 1 f from trades union all select transaction_code, 2 from other_trades) group by 1 order by count(*) desc, 1",
    )
    run(
        "7a3_why_a_row_is_in_trades",
        "select case when trade_id in (select trade_id from plan_trade_links) then '1 linked to a plan' when footnote_mentions_plan or footnote_plan_adoption_date is not null then '2 not linked, footnote about a plan' else '3 checkbox only' end why, count(*) rows from trades group by 1 order by 1",
    )
run("7a_row_counts", " union all ".join(f"select '{t}' table_name, count(*) rows from {t}" for t in tables))
run(
    "7b_trades_transaction_years",
    "select min(year(transaction_date)) first_year, max(year(transaction_date)) last_year from all_trades",
)
run(
    "7b2_trades_transaction_dates_outside_2001_to_filing",
    "select count(*) filter (where transaction_date < date '2001-01-01') before_2001, count(*) filter (where transaction_date > filing_date) after_filing_date, quantile_disc(year(transaction_date), 0.001) year_p0_1, quantile_disc(year(transaction_date), 0.999) year_p99_9 from all_trades",
)
run(
    "7c2_footnote_plan_adoption_dates_outside_1999_to_2026",
    "select count(*) filter (where adoption_date < date '1999-01-01') before_1999, count(*) filter (where adoption_date > date '2026-12-31') after_2026, quantile_disc(year(adoption_date), 0.001) year_p0_1, quantile_disc(year(adoption_date), 0.999) year_p99_9 from footnote_plans",
)
run(
    "1b_plans_action_date_after_filing_date",
    "select count(*) rows, count(*) filter (where action_date > filing_date + 30) more_than_30_days_after from plans where action_date > filing_date",
)
run(
    "7c_footnote_plan_adoption_years",
    "select min(year(adoption_date)) first_year, max(year(adoption_date)) last_year from footnote_plans",
)
run(
    "8a_plans_by_outcome",
    "select plan_outcome, count(distinct plan_id) plans from plans group by 1 order by 2 desc",
)
run(
    "8b_footnote_plans_without_plan_id",
    "select count(*) rows, count(*) filter (where adoption_date < date '2023-04-01') adopted_before_2023_04_01 from footnote_plans where plan_id is null",
)
run(
    "8c_tagged_rows_without_matching_reading",
    "select count(*) filter (where not xbrl_llm_agree) read_but_not_found, count(*) filter (where xbrl_llm_agree is null) filing_not_read from plans where extraction_method='xbrl' and llm_model is null",
)
res["notes"] = [
    "Rows of plans are plan events; a matched termination shares its adoption's plan_id.",
    "5a: 'found by both' rows keep the XBRL values; xbrl_llm_agree false there means a compared field (plan_date, plan_end_date, aggregate_shares, arrangement_type) differs while both gave a value. 'XBRL only' rows with false are events the LLM read the filing for but did not find; null means the LLM did not read the filing. LLM-only rows with false are events in a filing with XBRL tags that the tags lack.",
    "8c: the released rows. The 'by XBRL only' figure in RELEASE_NOTES.md is larger because it is counted while matching, before repeated disclosures are folded, and includes filings the LLM did not read.",
    "7b/7c: the extreme years are typos in the filings (for example a transaction year of 12 or an adoption year of 2901); 7b2/7c2 count them and give the 0.1% and 99.9% years.",
    "5b: plans does not store the LLM's own values for matched events, so they are taken from extraction_records: the LLM reading in the same filing with the same action and surname, counted only where exactly one reading fits. Shares agree within 1%, as in reconcile.",
]
json.dump(
    res,
    open(out, "w"),
    indent=1,
    default=lambda v: v.isoformat() if isinstance(v, (datetime.date, datetime.datetime)) else str(v),
)
for k, v in res["queries"].items():
    print(k, v["rows"])
