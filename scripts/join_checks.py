"""Key, join and cross-table checks of a built release (read-only).

    python scripts/join_checks.py <release dir> <out.json>

Each check counts the rows that break a rule, out of the rows it applies to, with a few examples.
"""

import json
import pathlib
import sys

import duckdb

R, OUT = pathlib.Path(sys.argv[1]), sys.argv[2]
c = duckdb.connect()
pkg = {r["name"]: r["schema"] for r in json.loads((R / "datapackage.json").read_text())["resources"]}
for t in pkg:
    c.execute(f"create view {t} as select * from '{R}/{t}.parquet'")
both = " union all by name ".join(f"select * from {t}" for t in ("trades", "other_trades") if t in pkg)
c.execute(f"create view all_trades as {both}")  # trades alone has every trade before v2026.12.7
res = {"release": R.name, "checks": []}


def check(group, name, bad, total, cols="*", order="hash(b)"):
    """``bad``: a query giving one row per breach; ``total``: a query giving the number of rows tested."""
    c.execute(f"create or replace temp table bad as {bad}")
    n = c.execute("select count(*) from bad").fetchone()[0]
    of = c.execute(total).fetchone()[0]
    cur = c.execute(f"select {cols} from bad b order by {order} limit 5")
    names = [d[0] for d in cur.description]
    ex = [{k: str(v) for k, v in zip(names, r, strict=True) if v is not None} for r in cur.fetchall()]
    res["checks"].append({"group": group, "check": name, "breaches": n, "of": of, "examples": ex})
    print(f"{'ok  ' if not n else 'LOOK'} {n:>9,} of {of:>10,}  {group}: {name}")


def count(t, where="true"):
    return f"select count(*) from {t} where {where}"


# ---------------------------------------------------------------- 1. keys and links between tables
for t, s in pkg.items():
    pk = s["primaryKey"]
    pk = ", ".join([pk] if isinstance(pk, str) else pk)
    check(
        "keys",
        f"{t}: {pk} is unique",
        f"select {pk}, count(*) n from {t} group by {pk} having n > 1",
        count(t),
    )
    must = [f["name"] for f in s["fields"] if f.get("constraints", {}).get("required")]
    check("keys", f"{t}: required columns are filled", f"select * from {t} where {' or '.join(f'{m} is null' for m in must)}", count(t))  # fmt: skip

FK = [
    ("plans", "filing_accession", "filings", "accession"),
    ("plans", "insider_id", "insiders", "insider_id"),
    ("plans", "insider_id, issuer_cik", "insider_companies", "insider_id, issuer_cik"),
    ("plans", "possible_repeat_of", "plans", "plan_event_id"),
    ("trades", "insider_id", "insiders", "insider_id"),
    ("trades", "insider_id, issuer_cik", "insider_companies", "insider_id, issuer_cik"),
    *([("other_trades", "insider_id", "insiders", "insider_id"), ("other_trades", "insider_id, issuer_cik", "insider_companies", "insider_id, issuer_cik")] if "other_trades" in pkg else []),
    ("plan_trade_links", "plan_id", "plans", "plan_id"),
    ("plan_trade_links", "trade_id", "trades", "trade_id"),
    ("footnote_plans", "insider_id", "insiders", "insider_id"),
    ("footnote_plans", "insider_id, issuer_cik", "insider_companies", "insider_id, issuer_cik"),
    ("footnote_plans", "plan_id", "plans", "plan_id"),
    ("insider_companies", "insider_id", "insiders", "insider_id"),
    ("filings", "superseded_by", "filings", "accession"),
]
for a, ak, b, bk in FK:
    first = ak.split(",")[0]
    check("links between tables", f"{a}.({ak}) is in {b}", f"select * from {a} where {first} is not null and ({ak}) not in (select ({bk}) from {b})", count(a, f"{first} is not null"))  # fmt: skip
c.execute("create temp table reps as select plan_event_id, issuer_cik, unnest(string_split(repeat_accessions, ';')) accession from plans where repeat_accessions is not null")  # fmt: skip
check("links between tables", "plans.repeat_accessions are in filings", "select * from reps where trim(accession) not in (select accession from filings)", count("reps"))  # fmt: skip
check("links between tables", "a trade linked to a plan has its Form 4 in filings", "select distinct t.accession from plan_trade_links join trades t using (trade_id) where t.accession not in (select accession from filings)", "select count(distinct t.accession) from plan_trade_links join trades t using (trade_id)")  # fmt: skip
check("links between tables", "every insider is used in plans or a trades file", "select * from insiders where insider_id not in (select insider_id from plans union select insider_id from all_trades)", count("insiders"))  # fmt: skip
check("links between tables", "every listed 8-K and Form 4 is used", """select * from filings where form not like '10-%' and accession not in
    (select filing_accession from plans union select trim(accession) from reps union select accession from trades)""", count("filings", "form not like '10-%'"))  # fmt: skip

# the two files of trades
if "other_trades" in pkg:
    SIGN = """(trade_id in (select trade_id from plan_trade_links) or coalesce(footnote_mentions_plan, false) or footnote_plan_adoption_date is not null
        or (coalesce(rule_10b5_1_checkbox, false) and coalesce(transaction_code, '') not in ('A', 'D', 'F', 'W', 'Z')))"""
    check("two files of trades", "no trade_id is in both", "select trade_id from trades intersect select trade_id from other_trades", count("all_trades"))  # fmt: skip
    check("two files of trades", "every row of trades has a sign of a plan", f"select * from trades where not {SIGN}", count("trades"))
    check("two files of trades", "no row of other_trades has one", f"select * from other_trades where {SIGN}", count("other_trades"))
    same = [[(f["name"], f["type"]) for f in pkg[t]["fields"]] for t in ("trades", "other_trades")]
    assert same[0] == same[1], "the two files have different columns"

# one fact stored in two places
check("same fact twice", "plan and its filing: same company, form and date", "select p.plan_event_id, p.issuer_cik, f.issuer_cik f_cik, p.filing_form, f.form, p.filing_date, f.filing_date f_date from plans p join filings f on p.filing_accession = f.accession where p.issuer_cik <> f.issuer_cik or p.filing_form <> f.form or p.filing_date <> f.filing_date", count("plans"))  # fmt: skip
check("same fact twice", "trade and its filing: same company, form and date", "select t.trade_id, t.issuer_cik, f.issuer_cik f_cik, t.form, f.form f_form, t.filing_date, f.filing_date f_date from trades t join filings f using (accession) where t.issuer_cik <> f.issuer_cik or t.form <> f.form or t.filing_date <> f.filing_date", "select count(*) from trades join filings using (accession)")  # fmt: skip
check("same fact twice", "a trade's Form 4 is one company's", "select accession, count(distinct issuer_cik) n from all_trades group by 1 having n > 1", "select count(distinct accession) from all_trades")  # fmt: skip
check("same fact twice", "no plan comes from a filing an amendment replaced", "select p.plan_event_id, f.accession, f.superseded_by from plans p join filings f on p.filing_accession = f.accession where f.superseded_by is not null", count("plans"))  # fmt: skip
for t in ("plans", "all_trades", "footnote_plans"):
    check("same fact twice", f"{t}: insider_id is cik:<insider_cik>", f"select * from {t} where (insider_cik is not null and insider_id <> 'cik:' || insider_cik) or (insider_cik is null and insider_id like 'cik:%')", count(t))  # fmt: skip
check("same fact twice", "insiders.n_plan_events is the number of plan rows", "select insider_id, any_value(n_plan_events) said, count(p.plan_event_id) got from insiders i left join plans p using (insider_id) group by 1 having coalesce(said, 0) <> got", count("insiders"))  # fmt: skip
check("same fact twice", "insiders.n_trades is the number of trade rows", "with t as (select insider_id, count(*) n from all_trades group by 1) select insider_id, n_trades said, coalesce(n, 0) got from insiders left join t using (insider_id) where coalesce(n_trades, 0) <> coalesce(n, 0)", count("insiders"))  # fmt: skip
check("same fact twice", "filings.n_plan_events is the number of plan rows", "with p as (select filing_accession accession, count(*) n from plans group by 1) select accession, form, n_plan_events said, coalesce(n, 0) got, repeat from filings left join p using (accession) left join (select distinct trim(accession) accession, true repeat from reps) using (accession) where coalesce(n_plan_events, 0) <> coalesce(n, 0)", count("filings"))  # fmt: skip
check("same fact twice", "plans.n_trades_linked is the number of links", "with l as (select plan_id, count(*) n from plan_trade_links group by 1) select plan_event_id, n_trades_linked said, coalesce(n, 0) got from plans left join l using (plan_id) where action = 'adopt' and coalesce(n_trades_linked, 0) <> coalesce(n, 0)", count("plans", "action = 'adopt'"))  # fmt: skip
check("same fact twice", "plans.n_filings_disclosing counts the filing and its repeats", "select plan_event_id, n_filings_disclosing said, 1 + len(string_split(repeat_accessions, ';')) got from plans where n_filings_disclosing <> 1 + coalesce(len(string_split(repeat_accessions, ';')), 0)", count("plans"))  # fmt: skip
check("same fact twice", "a plan_id has one company, insider and type", "select plan_id, count(distinct issuer_cik) a, count(distinct insider_id) b, count(distinct arrangement_type) c from plans group by 1 having a > 1 or b > 1 or c > 1", "select count(distinct plan_id) from plans")  # fmt: skip
check("same fact twice", "a plan_id has one adoption row", "select plan_id, any_value(insider_name) who, any_value(issuer_name) co, list(filing_accession) acc, list(aggregate_shares) sh, count(*) n from plans where action = 'adopt' group by 1 having n > 1", "select count(distinct plan_id) from plans where action = 'adopt'")  # fmt: skip
check("same fact twice", "a termination has its adoption's date, if both have one", "select a.plan_id, a.adoption_date, t.adoption_date t_date from plans a join plans t using (plan_id) where a.action = 'adopt' and t.action = 'terminate' and a.adoption_date <> t.adoption_date", "select count(*) from plans a join plans t using (plan_id) where a.action = 'adopt' and t.action = 'terminate'")  # fmt: skip
check("same fact twice", "footnote_plans.plan_id: same insider, company and date", "select f.insider_id, f.adoption_date, p.adoption_date p_date from footnote_plans f join (select distinct plan_id, insider_id, issuer_cik, adoption_date from plans) p using (plan_id) where f.insider_id <> p.insider_id or f.issuer_cik <> p.issuer_cik or f.adoption_date is distinct from p.adoption_date", count("footnote_plans", "plan_id is not null"))  # fmt: skip

# ---------------------------------------------------------------- 2. a linked trade agrees with its plan
c.execute("""create temp table pl as select plan_id, any_value(issuer_cik) issuer_cik, any_value(issuer_name) issuer_name,
    any_value(insider_id) insider_id, any_value(insider_name) insider_name, min(action_date) filter (action <> 'terminate') ad,
    max(plan_end_date) ed, min(action_date) filter (action = 'terminate' and action_date <= filing_date) td,
    max(direction) filter (action <> 'terminate') dir, max(aggregate_shares) filter (action <> 'terminate') sh,
    count(*) filter (action = 'modify') n_mod, any_value(filing_accession) acc from plans group by 1""")
c.execute("""create temp table lk as select l.*, p.issuer_name, p.insider_name, p.ad, p.ed, p.td, p.dir, p.sh, p.n_mod, p.acc plan_filing,
    p.issuer_cik p_co, p.insider_id p_in, t.issuer_cik t_co, t.insider_id t_in, t.transaction_date, t.transaction_code code,
    t.acquired_disposed way, t.shares, t.price, t.is_derivative, t.accession form4, t.superseded_by, t.is_joint_filer_copy,
    t.filing_date t_filed from plan_trade_links l join pl p using (plan_id) join trades t using (trade_id)""")
SHOW = "link_method, issuer_name, insider_name, ad, ed, td, dir, transaction_date, code, way, shares, plan_filing, form4"
check(
    "linked trades",
    "same company and insider",
    "select * from lk where p_co <> t_co or p_in <> t_in",
    count("lk"),
    SHOW,
)
check(
    "linked trades",
    "trade not replaced by a 4/A",
    "select * from lk where superseded_by is not null",
    count("lk"),
    SHOW,
)
for m in ("footnote_date", "checkbox_window"):
    q = f"from lk where link_method = '{m}' and"
    n = f"select count(*) {q} true"
    check("linked trades", f"{m}: trade on or after adoption", f"select * {q} transaction_date < ad", n, SHOW)
    check(
        "linked trades",
        f"{m}: trade not after a disclosed termination",
        f"select * {q} transaction_date > td",
        n,
        SHOW,
    )
    check("linked trades", f"{m}: trade not after the scheduled end", f"select * {q} transaction_date > ed and td is null", n, SHOW)  # fmt: skip
    check("linked trades", f"{m}: a sale plan has no open-market purchase, and the reverse", f"select * {q} ((dir = 'sale' and code = 'P') or (dir = 'purchase' and code = 'S'))", f"{n} and dir in ('sale', 'purchase') and code in ('P', 'S')", SHOW)  # fmt: skip
check("linked trades", "footnote_date: trade no more than 3 years after adoption", "select * from lk where link_method = 'footnote_date' and transaction_date > ad + interval 3 year", count("lk", "link_method = 'footnote_date'"), SHOW)  # fmt: skip
check("linked trades", "links of one trade add up to a confidence of at most 1", "select trade_id, sum(link_confidence) s from plan_trade_links group by 1 having s > 1.0001", "select count(distinct trade_id) from plan_trade_links")  # fmt: skip
check("linked trades", "a trade linked to one plan only", "select trade_id, count(*) n, list(plan_id) plans from plan_trade_links group by 1 having n > 1", "select count(distinct trade_id) from plan_trade_links")  # fmt: skip
check("linked trades", "a plan is not terminated on the day it was adopted", "select a.plan_id, a.issuer_name, a.insider_name, a.action_date, a.aggregate_shares, t.aggregate_shares t_shares, a.n_trades_linked, a.plan_outcome, a.filing_accession from plans a join plans t using (plan_id) where a.action = 'adopt' and t.action = 'terminate' and a.action_date = t.action_date", "select count(distinct plan_id) from plans where action = 'terminate'")  # fmt: skip
check("linked trades", "checkbox_window: adopted after Feb 27, 2023, trade at least 90 days later", "select * from lk where link_method = 'checkbox_window' and ad > date '2023-02-27' and transaction_date - ad < 90", count("lk", "link_method = 'checkbox_window' and ad > date '2023-02-27'"), SHOW)  # fmt: skip
check("linked trades", "not a grant (A) or shares withheld for tax (F)", "select * from lk where code in ('A', 'F')", count("lk"), SHOW)  # fmt: skip
check("linked trades", "one name in one company has one insider_id", "select issuer_cik, any_value(issuer_name) co, list(distinct insider_name) names, list(distinct insider_id) ids from plans group by issuer_cik, lower(regexp_replace(insider_name, '[^A-Za-z]', '', 'g')) having count(distinct insider_id) > 1", "select count(distinct insider_id) from plans")  # fmt: skip
res["codes_of_linked_trades"] = [
    dict(zip(("method", "code", "way", "derivative", "links"), r, strict=True))
    for r in c.execute(
        "select link_method, code, way, is_derivative, count(*) from lk group by all order by 5 desc limit 24"
    ).fetchall()  # fmt: skip
]
# shares: open-market trades of one class, one plan per trade, joint filers' copies left out
c.execute("""create temp table sold as select plan_id, any_value(issuer_name) issuer_name, any_value(insider_name) insider_name,
    any_value(ad) ad, any_value(dir) dir, any_value(sh) planned, sum(shares) traded, count(*) n, min(transaction_date) d0,
    max(transaction_date) d1, max(shares) biggest, any_value(plan_filing) plan_filing, any_value(form4) a_form4, any_value(n_mod) n_mod,
    round(sum(shares) / any_value(sh), 2) ratio
    from lk where code in ('S', 'P') and not is_derivative and not coalesce(is_joint_filer_copy, false) and sh > 0
      and trade_id in (select trade_id from plan_trade_links group by 1 having count(*) = 1) group by 1""")
for lim in (1.01, 2, 10):
    check("shares", f"traded at most {lim} times the planned shares", f"select * from sold where traded > {lim} * planned", count("sold"), order="ratio desc" if lim == 10 else "hash(b)")  # fmt: skip

# ---------------------------------------------------------------- 3. the merges a researcher would do
MERGES = {
    "plans + filings": ("plans", "select count(*) from plans p left join filings f on p.filing_accession = f.accession"),
    "plans + insiders": ("plans", "select count(*) from plans left join insiders using (insider_id)"),
    "trades and other_trades + insiders": ("all_trades", "select count(*) from all_trades left join insiders using (insider_id)"),
    "trades and other_trades + insider_companies": ("all_trades", "select count(*) from all_trades left join insider_companies using (insider_id, issuer_cik)"),
    "plan_trade_links + trades": ("plan_trade_links", "select count(*) from plan_trade_links join trades using (trade_id)"),
    "plan_trade_links + plans (all rows)": ("plan_trade_links", "select count(*) from plan_trade_links join plans using (plan_id)"),
    "plan_trade_links + plans (action = adopt)": ("plan_trade_links", "select count(*) from plan_trade_links join plans using (plan_id) where action = 'adopt'"),
    "footnote_plans + plans (action = adopt)": ("footnote_plans", "select count(*) from footnote_plans left join (select * from plans where action = 'adopt') using (plan_id)"),
}  # fmt: skip
res["merges"] = []
for k, (t, q) in MERGES.items():
    before, after = c.execute(count(t)).fetchone()[0], c.execute(q).fetchone()[0]
    res["merges"].append({"merge": k, "rows_before": before, "rows_after": after})
    print(f"{'ok  ' if before == after else 'LOOK'} {before:>10,} -> {after:>10,}  merge {k}")

# ---------------------------------------------------------------- 4. figures others have published
c.execute("""create temp table sales as select insider_id, issuer_cik, footnote_plan_adoption_date ad, transaction_date d,
    transaction_date - footnote_plan_adoption_date gap from trades where transaction_code = 'S' and not is_derivative and form = '4'
    and superseded_by is null and not coalesce(is_joint_filer_copy, false) and transaction_date >= footnote_plan_adoption_date""")
FIRST = """select count(*) plans, count(distinct insider_id) insiders, count(distinct issuer_cik) companies, round(avg(m), 1) mean_days,
    median(m) median_days, round(avg((m <= 30)::int), 3) within_30, round(avg((m <= 60)::int), 3) within_60,
    round(avg((m <= 90)::int), 3) within_90, round(avg((m <= 183)::int), 3) within_6_months, round(avg((n = 1)::int), 3) one_sale_day
    from (select min(gap) m, min(d) f, count(distinct d) n from sales group by insider_id, issuer_cik, ad) where f between """
FIRST = FIRST.replace("select min(gap) m", "select insider_id, issuer_cik, min(gap) m")
WHO = "count(distinct insider_id) people, count(distinct issuer_cik) companies"
BENCH = {
    "people and companies with a plan trade filed in 2021": f"select 'all' who, {WHO} from trades where footnote_mentions_plan and year(filing_date) = 2021 union all select 'officers and directors', {WHO} from trades where footnote_mentions_plan and year(filing_date) = 2021 and (is_officer or is_director) union all select 'officers', {WHO} from trades where footnote_mentions_plan and year(filing_date) = 2021 and is_officer",
    "first sale 2018-01-02 to 2022-09-13": FIRST + "date '2018-01-02' and date '2022-09-13'",
    "first sale 2016-01-01 to 2020-05-31": FIRST + "date '2016-01-01' and date '2020-05-31'",
    "plan sales within 90 days of adoption, sold 2019 to 2026-03": "select d >= date '2023-04-01' from_april_2023, count(*) sales, round(avg((gap < 90)::int), 3) share from sales where d between date '2019-01-01' and date '2026-03-31' group by 1 order by 1",
}  # fmt: skip
res["benchmarks"] = {}
for k, q in BENCH.items():
    cur = c.execute(q)
    names = [d[0] for d in cur.description]
    res["benchmarks"][k] = [dict(zip(names, r, strict=True)) for r in cur.fetchall()]
    print(k, *res["benchmarks"][k], sep="\n    ")
pathlib.Path(OUT).write_text(json.dumps(res, indent=1))
