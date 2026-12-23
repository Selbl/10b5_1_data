"""Descriptive counts, stress tests and the adoption-to-first-trade figure for a built release.

    python scripts/validation_checks.py <release dir> <output dir>

Reads the release only. Needs matplotlib and pandas, which the package itself does not (pip install matplotlib pandas).
Plan dates and trades in the figure both come from Form 4 footnotes, so no plan-trade link is used.
"""

import json
import sys
from pathlib import Path

import duckdb
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

R, OUT = Path(sys.argv[1]), Path(sys.argv[2])
AMENDED = "2023-02-27"  # amended Rule 10b5-1(c)(1) in effect
c = duckdb.connect()
for t in ("plans", "trades", "plan_trade_links", "extraction_passages"):
    c.execute(f"create view {t} as select * from '{R}/{t}.parquet'")
res = {}


def run(key, sql):
    cur = c.execute(sql)
    names = [d[0] for d in cur.description]
    res[key] = [dict(zip(names, r, strict=True)) for r in cur.fetchall()]
    return res[key]


# One row per plan.
c.execute("""create table pl as select plan_id, min(insider_id) insider_id, min(insider_cik) insider_cik,
    min(issuer_cik) issuer_cik, any_value(adoption_date) ad, max(plan_end_date) e, max(aggregate_shares) sh,
    bool_or(direction <> 'unknown') has_dir, bool_or(nullif(trim(insider_title), '') is not null) has_title,
    min(filing_date) fd, bool_or(intended_only) intended, bool_and(possible_repeat_of is not null) rep,
    max(case action when 'adopt' then 3 when 'modify' then 2 else 1 end) k, min(arrangement_type) typ,
    min(direction) dir, bool_or(extraction_method = 'xbrl') tagged, count(distinct filing_accession) nacc,
    min(filing_accession) acc from plans group by 1""")
run(
    "plans_total",
    "select count(*) plans, count(*) filter (where not rep and not intended) conservative, "
    "count(*) filter (where intended) intended, count(*) filter (where rep) possible_repeats from pl",
)
run(
    "plans_by_evidence",
    "select case k when 3 then 'adoption disclosed' when 2 then 'modification only' "
    "else 'termination only' end evidence, count(*) plans from pl group by 1 order by 2 desc",
)
run("plans_by_type", "select typ, count(*) plans from pl group by 1 order by 2 desc")
run("plans_by_direction", "select dir, count(*) plans from pl group by 1 order by 2 desc")
run(
    "missing_fields",
    """select coalesce(g, 'all') grp, count(*) plans, sum((ad is null)::int) adoption_date,
    sum((e is null)::int) end_date, sum((sh is null)::int) shares, sum((not has_dir)::int) direction,
    sum((not has_title)::int) title, sum((insider_cik is null)::int) insider_cik,
    sum((ad is not null and e is not null and sh is not null and has_dir and has_title and insider_cik is not null)::int)
    complete from (select *, case when fd < '2023-04-01' then '1 before Apr 2023' when tagged then '3 since, tagged'
    else '2 since, not tagged' end g from pl) group by rollup (g) order by 1""",
)

# One row per plan dated by a Form 4 footnote: insider, company, date, with its first open-market trade.
c.execute("""create table first_trades as
    select insider_id, issuer_cik, footnote_plan_adoption_date ad, min(transaction_date) ft,
        bool_or(is_director or is_officer) dir_off, arg_min(accession, transaction_date) acc, count(*) n_trades
    from trades where footnote_plan_adoption_date is not null and superseded_by is null and not is_joint_filer_copy
        and not is_derivative and transaction_code in ('S', 'P') and transaction_date is not null group by 1, 2, 3""")
# "Adopted prior to February 27, 2023" is stored as that date, but is not an adoption date.
run("dated_on_amendment_day", f"select count(*) n from first_trades where dir_off and ad = '{AMENDED}'")
c.execute(
    f"create view fig as select *, ft - ad gap, ad > '{AMENDED}' post from first_trades "
    f"where dir_off and ad <> '{AMENDED}'"
)
GAPS = """count(*) plans, count(*) filter (where gap < 0) before_adoption, count(*) filter (where gap between 0 and 89)
    d0_89, count(*) filter (where gap = 90) d90, count(*) filter (where gap = 91) d91, count(*) filter (where gap > 365)
    over_365, median(gap) filter (where gap >= 0) median_days"""
run("first_trade_gap", f"select post, {GAPS} from fig group by 1 order by 1")
run(
    "first_trade_gap_by_month",
    f"select strftime(ad, '%Y-%m') m, {GAPS} from fig "
    "where ad between '2022-09-01' and '2023-08-31' group by 1 order by 1",
)
run(
    "placebo_not_director_or_officer",
    f"select ad > '{AMENDED}' post, {GAPS} from (select *, ft - ad gap from "
    f"first_trades where not dir_off and ad <> '{AMENDED}') group by 1 order by 1",
)

# Links.
run(
    "links_contradicted_by_footnote",
    """select link_method, count(*) links,
    count(*) filter (where t.footnote_plan_adoption_date <> pl.ad) footnote_gives_other_date,
    count(*) filter (where abs(t.footnote_plan_adoption_date - pl.ad) > 7) more_than_7_days_off,
    count(distinct plan_id) filter (where t.footnote_plan_adoption_date <> pl.ad) plans_affected
    from plan_trade_links l join pl using (plan_id) join trades t using (trade_id) group by 1 order by 1""",
)
run(
    "plans_resting_only_on_contradicted_links",
    """select count(*) n from (select plan_id from plan_trade_links l
    join pl using (plan_id) join trades t using (trade_id) group by 1
    having bool_and(coalesce(t.footnote_plan_adoption_date <> pl.ad, false)))""",
)
run(
    "checkbox_only_plans_first_trade",
    f"""select count(*) plans, count(*) filter (where ft - ad < 90) under_90 from (
    select plan_id, min(t.transaction_date) ft, any_value(pl.ad) ad from plan_trade_links l join pl using (plan_id)
    join trades t using (trade_id) where pl.ad > '{AMENDED}' and transaction_code in ('S', 'P') and not is_derivative
    and (is_director or is_officer) and t.footnote_plan_adoption_date is null
    and plan_id not in (select plan_id from plan_trade_links where link_method = 'footnote_date') group by 1)""",
)

# Coverage: directors' and officers' plans dated by a Form 4 footnote should also be in a 10-K or 10-Q.
c.execute("""create table cover as select f.*, (select min(abs(p.action_date - f.ad)) from plans p
    where p.insider_id = f.insider_id and p.issuer_cik = f.issuer_cik and p.action in ('adopt', 'modify')
    and not p.intended_only) off from first_trades f where dir_off and ft >= ad and ad between '2023-07-01' and '2025-12-31'""")
run(
    "footnote_plans_found_in_plans",
    """select year(ad) y, count(*) n, count(*) filter (where off = 0) same_date,
    count(*) filter (where off <= 7) within_7_days from cover group by rollup (1) order by 1""",
)

# Sizes and duplicates.
run(
    "tagged_shares_vs_text",
    """select count(*) tagged_with_shares, count(*) filter (where hit) times_1000_or_more,
    count(*) filter (where s > 1e8) over_100m from (select p.aggregate_shares s,
    exists (select 1 from ex r where r.accession = p.filing_accession and r.d = p.action_date
        and (r.sh * 1000 = p.aggregate_shares or r.sh * 1000000 = p.aggregate_shares))
    and not exists (select 1 from ex r where r.accession = p.filing_accession and r.d = p.action_date
        and r.sh = p.aggregate_shares) hit from plans p where extraction_method = 'xbrl' and aggregate_shares > 0)""".replace(
        "ex r",
        f"(select accession, plan_date d, aggregate_shares sh from '{R}/extraction_records.parquet' "
        "where extraction_method = 'llm') r",
    ),
)
run(
    "sold_vs_plan_size",
    """select count(*) plans, count(*) filter (where s > sh * 1.01) sold_more,
    count(*) filter (where s > sh * 2) sold_over_twice, median(s / sh) median_share_sold from (
    select plan_id, any_value(pl.sh) sh, sum(t.shares) s from plan_trade_links l join pl using (plan_id)
    join trades t using (trade_id) where link_method = 'footnote_date' and link_confidence = 1 and transaction_code = 'S'
    and not is_derivative and pl.ad >= '2023-04-01' and pl.sh > 0 group by 1)""",
)
run(
    "same_filing_look_alikes",
    """select count(*) groups, sum(n - 1) extra_plans from (select count(*) n from pl
    where ad is not null and sh is not null group by insider_id, issuer_cik, ad, sh, e
    having count(*) > 1 and count(distinct acc) = 1)""",
)

# Dates.
run(
    "weekend_adoptions",
    """select count(*) n, avg((dayofweek(ad) in (0, 6))::int) share from pl
    where ad is not null and fd >= '2023-04-01'""",
)
run(
    "adoption_date_in_reported_quarter",
    """select filing_form like '10-K%' is_10k, count(*) n,
    avg((action_date between period_of_report - 100 and period_of_report)::int) in_quarter from plans
    where action = 'adopt' and filing_date >= '2023-07-01' and filing_form similar to '10-[KQ].*'
    and action_date is not null group by 1 order by 1""",
)
run(
    "terminations_dated_after_quarter_end",
    """select count(*) n, count(*) filter (where action_date > period_of_report)
    after_end from plans where action = 'terminate' and filing_date >= '2023-07-01'
    and filing_form similar to '10-[KQ].*' and action_date is not null""",
)

OUT.mkdir(parents=True, exist_ok=True)
(OUT / "checks.json").write_text(json.dumps(res, indent=1, default=str) + "\n")

plt.rcParams.update({"font.family": "sans-serif", "font.size": 10, "axes.edgecolor": "#8a8a86"})
fig, axes = plt.subplots(2, 1, figsize=(9, 7), sharex=True, sharey=True)
for ax, post, name in zip(
    axes,
    (False, True),
    (
        "Before the amendments: plans adopted before February 27, 2023",
        "After the amendments: plans adopted after February 27, 2023",
    ),
    strict=True,
):
    rows = dict(
        c.execute(
            "select gap, count(*) from fig where post = ? and gap between 0 and 365 group by 1", [post]
        ).fetchall()
    )
    s = next(r for r in res["first_trade_gap"] if r["post"] == post)
    ax.bar(list(rows), list(rows.values()), width=1.0, color="#2a78d6", linewidth=0)
    ax.axvline(90, color="#d00000", linestyle=":", linewidth=1.6)
    ax.set_title(f"{name}  (n = {s['plans']:,})", loc="left", fontsize=11)
    valid = s["plans"] - s["before_adoption"]
    ax.text(
        0.985,
        0.93,
        f"First trade before day 90: {s['d0_89'] / valid:.1%}\nMedian: {s['median_days']:.0f} days",
        transform=ax.transAxes,
        ha="right",
        va="top",
        color="#52514e",
    )
    ax.set_ylabel("Number of plans")
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(axis="y", color="#e6e6e2", linewidth=0.7)
    ax.set_axisbelow(True)
    ax.tick_params(labelbottom=True)
axes[0].text(93, axes[0].get_ylim()[1] * 0.97, "day 90", color="#52514e", va="top")
axes[1].set_xlabel("Days from plan adoption to first trade (one bar per day)")
axes[1].set_xlim(-2, 366)
axes[1].set_xticks([0, 30, 60, 90, 120, 180, 240, 300, 365])
fig.tight_layout()
for ext in ("png", "pdf"):
    fig.savefig(OUT / f"adoption_to_first_trade.{ext}", dpi=200)
