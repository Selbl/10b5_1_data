"""Row counts, company key and duplicate flags of a built release, checked against what the documentation says.

    python scripts/verify_release.py <release dir> [out.json]

Reads the Parquet and CSV files of a release and nothing else. A quicker companion to join_checks.py, which tests every
key and link. Exits with 1 when a check fails.
"""

import json
import sys
from pathlib import Path

import duckdb

R = Path(sys.argv[1])
c = duckdb.connect()
pkg = {r["name"]: [f["name"] for f in r["schema"]["fields"]] for r in json.loads((R / "datapackage.json").read_text())["resources"]}  # fmt: skip
for t in pkg:
    c.execute(f"create view {t} as select * from '{R}/{t}.parquet'")
c.execute("create view all_trades as select * from trades union all by name select * from other_trades")
res, failed = {"release": R.name, "checks": [], "info": {}}, []


def rows(sql):
    cur = c.execute(sql)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r, strict=True)) for r in cur.fetchall()]


def one(sql):
    return c.execute(sql).fetchone()[0]


def check(name, breaches, of):
    res["checks"].append({"check": name, "breaches": breaches, "of": of})
    if breaches:
        failed.append(name)
    print(f"{'ok  ' if not breaches else 'FAIL'} {breaches:>8,} of {of:>11,}  {name}")


def info(name, value):
    res["info"][name] = value
    print(f"     {name}: {json.dumps(value, default=str)}")


# 1. the same rows in Parquet and CSV
info("rows", {t: one(f"select count(*) from {t}") for t in pkg})
for t in pkg:
    n = one(f"select count(*) from read_csv('{R}/{t}.csv.gz', all_varchar=true, header=true)")
    check(f"{t}: CSV has as many rows as Parquet", abs(n - res["info"]["rows"][t]), n)

# 2. issuer_cik: one type everywhere, no zero-padding, and the same company list
KEYED = [t for t, cols in pkg.items() if "issuer_cik" in cols]
info("tables without issuer_cik", [t for t in pkg if t not in KEYED])
info("issuer_cik type", {t: one(f"select typeof(issuer_cik) from {t} limit 1") for t in KEYED})
check(
    "issuer_cik has one type in every table",
    len(set(res["info"]["issuer_cik type"].values())) - 1,
    len(KEYED),
)
for t in KEYED:
    n = res["info"]["rows"][t]
    check(f"{t}: issuer_cik is filled and has 1 to 10 digits", one(f"select count(*) from {t} where issuer_cik is null or issuer_cik not between 1 and 9999999999"), n)  # fmt: skip
    check(f"{t}: issuer_cik in the CSV is plain digits, no leading zeros", one(f"select count(*) from read_csv('{R}/{t}.csv.gz', all_varchar=true, header=true) where issuer_cik is null or not regexp_full_match(issuer_cik, '[1-9][0-9]*')"), n)  # fmt: skip
    if t != "insider_companies" and "insider_id" in pkg[t]:
        check(f"{t}: every issuer_cik is in insider_companies", one(f"select count(*) from {t} where issuer_cik not in (select issuer_cik from insider_companies)"), n)  # fmt: skip
check("insiders: issuer_ciks lists exactly the companies in insider_companies", one("""select count(*) from
    (select insider_id, list_sort(string_split(issuer_ciks, ';')::bigint[]) a from insiders) full join
    (select insider_id, list_sort(list(issuer_cik)) b from insider_companies group by 1) using (insider_id)
    where a is distinct from b"""), res["info"]["rows"]["insiders"])  # fmt: skip

# 3. superseded_by: replaced by a later 4/A, and never linked or counted
N = one("select count(*) from all_trades where superseded_by is not null")
c.execute("create temp table forms as select accession, any_value(form) form, any_value(filing_date) filed, any_value(issuer_cik) co from all_trades group by 1")  # fmt: skip
check("superseded_by names a 4/A in the data, same company, filed no earlier", one("""select count(*) from all_trades t left join forms f
    on f.accession = t.superseded_by where t.superseded_by is not null
    and (f.form is distinct from '4/A' or f.co <> t.issuer_cik or f.filed < t.filing_date)"""), N)  # fmt: skip
check("no link uses a superseded trade", one("select count(*) from plan_trade_links join trades using (trade_id) where superseded_by is not null"), res["info"]["rows"]["plan_trade_links"])  # fmt: skip

# 4. is_joint_filer_copy: each copy has its first owner's row in the same Form 4
N = one("select count(*) from all_trades where is_joint_filer_copy")
check("is_joint_filer_copy is never empty", one("select count(*) from all_trades where is_joint_filer_copy is null"), one("select count(*) from all_trades"))  # fmt: skip
check("a joint-filer copy repeats a first owner's row in the same Form 4", one("""select count(*) from all_trades a where is_joint_filer_copy
    and not exists (select 1 from all_trades b where b.accession = a.accession and not b.is_joint_filer_copy
        and b.insider_id <> a.insider_id and b.transaction_date is not distinct from a.transaction_date
        and b.shares is not distinct from a.shares and b.transaction_code is not distinct from a.transaction_code)"""), N)  # fmt: skip
for t in ("trades", "other_trades"):
    info(f"{t}: rows to leave out", rows(f"""select count(*) filter (where superseded_by is not null) superseded,
        count(*) filter (where is_joint_filer_copy) joint_copies,
        count(*) filter (where superseded_by is not null and is_joint_filer_copy) flagged_as_both,
        count(*) filter (where superseded_by is null and not is_joint_filer_copy) kept from {t}"""))  # fmt: skip
info(
    "links to joint-filer copies",
    one("select count(*) from plan_trade_links join trades using (trade_id) where is_joint_filer_copy"),
)
info(
    "trades linked to more than one plan",
    one("select count(*) from (select 1 from plan_trade_links group by trade_id having count(*) > 1)"),
)

# 5. how many plans: the counts each filter gives
D = "with a as (select plan_id, plan_event_id, insider_id, issuer_cik, action_date d, filing_date f from plans where action = 'adopt')"
info("counts of plans", rows(f"""{D}, undated as (select * from a where d is null), extra as (select * from undated u where not exists
        (select 1 from a where a.insider_id = u.insider_id and a.issuer_cik = u.issuer_cik and a.d <= u.f))
    select (select count(distinct plan_id) from plans) upper_bound, (select count(*) from undated) undated_adoptions,
        (select count(distinct plan_id) from plans) - (select count(*) from undated)
            + (select count(distinct (insider_id, issuer_cik)) from extra) lower_bound,
        (select count(*) from a where d is not null) dated_adoptions,
        (select count(distinct plan_id) from plans where possible_repeat_of is null) not_marked_as_repeat,
        (select count(*) from undated join plans using (plan_event_id) where possible_repeat_of is not null) undated_marked,
        (select count(*) from plans where possible_repeat_of is not null) rows_marked,
        (select count(*) from plans where action = 'adopt' and action_date is not null and possible_repeat_of is null
            and not intended_only) dated_not_marked_not_intended"""))  # fmt: skip

# 6. the Unknown outcome by reason: the first that applies, in the order the build tests them
c.execute("""create temp table unk as select plan_id, min(insider_cik) cik, min(filing_date) fd,
    min(action_date) filter (where action <> 'terminate') s, max(plan_end_date) filter (where action <> 'terminate') e,
    bool_and(action = 'terminate') only_termination from plans where plan_outcome = 'unknown' group by 1""")
REASON = """case when s is null and e is null then '1 no adoption date and no end date' when s is null then '2 no adoption date'
    when e is null then '3 no end date' when cik is null then '4 insider not matched to Form 4'
    else '5 Form 4 data do not cover the plan' end"""
info(
    "plans by outcome",
    rows("select plan_outcome, count(distinct plan_id) plans from plans group by 1 order by 2 desc, 1"),
)
info("unknown plans by reason", rows(f"""select {REASON} reason, count(*) plans, round(100 * count(*) / sum(count(*)) over (), 1) pct,
    count(*) filter (where fd < '2023-04-01') filed_before_april_2023 from unk group by 1 order by 1"""))  # fmt: skip
info("unknown plans, reasons that overlap", rows("""select count(*) plans, count(*) filter (where s is null) no_adoption_date,
    count(*) filter (where e is null) no_end_date, count(*) filter (where cik is null) insider_not_matched,
    count(*) filter (where only_termination) termination_only from unk"""))  # fmt: skip
info("unknown plans not covered by Form 4", rows(f"""select count(*) n, min(s) first_start, max(s) last_start, min(e) first_end,
    max(e) last_end, count(*) filter (where s < '2006-01-01') adopted_before_2006, count(*) filter (where e < s) ends_before_start
    from unk where {REASON} like '5%'"""))  # fmt: skip

if len(sys.argv) > 2:
    Path(sys.argv[2]).write_text(json.dumps(res, indent=1, default=str) + "\n")
print(f"{len(res['checks']) - len(failed)} of {len(res['checks'])} checks passed")
sys.exit(1 if failed else 0)
