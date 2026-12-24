"""Draw a random sample of plans to check against the filings, and work out error rates from it.

    python scripts/error_sample.py draw dist/releases/<version> validation/<folder>/sample.csv
    python scripts/error_sample.py rates validation/<folder>/sample.csv

``draw`` picks rows at random within groups: adoptions, terminations and changed plans of each source, so that
there are enough terminations to compare with adoptions. Older 10-K and 10-Q adoptions are split further into
rows with and without a date, because most have none. Whoever checks the sample writes, for each field, ``ok``,
``wrong``, ``missing`` (the filing states it, the row is empty), ``unclear`` (the filing does not settle it) or
``n/a``, and for a wrong or missing field the likely cause.

The three dates are checked apart. ``adoption_date`` is the day the plan was adopted, on every row: for a
termination, the day the ended plan had been adopted. ``termination_date`` is the day a plan was ended, and
``other_action_date`` the day it was changed.

``rates`` gives the errors seen and a rate that weights every row by how many plans of its group it stands for,
for each field, split by source, action, both together, period and review flag.
"""

from __future__ import annotations

import csv
import math
from collections import Counter
from pathlib import Path

import click
import duckdb

FIELDS = [
    "is_a_plan",
    "insider_name",
    "action",
    "adoption_date",
    "termination_date",
    "other_action_date",
    "plan_end_date",
    "direction",
    "aggregate_shares",
    "intended_only",
]
VERDICTS = {"ok", "wrong", "missing", "unclear", "n/a"}
BAD = {"wrong", "missing"}
CAUSES = {"model_misread", "company_tag", "company_text", "ambiguous", "our_rules"}
SOURCE = """case when extraction_method = 'xbrl' then 'tagged'
    when filing_date >= date '2023-02-27' then 'text since the 2023 amendments'
    when filing_form like '8-K%' then '8-K text before the amendments'
    else '10-K and 10-Q text before the amendments' end"""
GROUP = f"""{SOURCE} || ': ' || action || case
    when action <> 'adopt' or extraction_method = 'xbrl' or filing_date >= date '2023-02-27'
        or filing_form like '8-K%' then ''
    when action_date is null then ', undated' else ', dated' end"""


def wilson(bad: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """A 95% range for a share, usable when few or no errors were seen."""
    if not n:
        return 0.0, 1.0
    p, d = bad / n, 1 + z * z / n
    mid, half = p + z * z / (2 * n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return max(0.0, (mid - half) / d), min(1.0, (mid + half) / d)


@click.group()
def cli() -> None:
    """Sample plans for checking and report error rates."""


@cli.command()
@click.argument("release", type=click.Path(path_type=Path, exists=True))
@click.argument("out", type=click.Path(path_type=Path))
@click.option("--adoptions", type=int, default=75, show_default=True, help="Per source.")
@click.option("--terminations", type=int, default=45, show_default=True, help="Per source.")
@click.option("--changes", type=int, default=5, show_default=True, help="Per source.")
@click.option("--seed", default="error-sample", show_default=True)
def draw(release: Path, out: Path, adoptions: int, terminations: int, changes: int, seed: str) -> None:
    """Draw the sample. The same release and seed always give the same rows."""
    if out.exists():
        raise click.ClickException(f"{out} exists; a checked sample is never overwritten")
    dated = round(adoptions * 8 / 15)  # 40 of 75
    cur = duckdb.connect().execute(
        f"""with p as (select *, {SOURCE} source, {GROUP} sample_group from read_parquet($plans)),
        r as (select *, count(*) over (partition by sample_group) group_rows,
            row_number() over (partition by sample_group order by md5(plan_event_id || $seed)) k,
            case when action = 'terminate' then $terminations when action = 'modify' then $changes
                when sample_group like '%, dated' then $dated
                when sample_group like '%, undated' then $adoptions - $dated else $adoptions end wanted
            from p)
        select source, sample_group, group_rows, least(group_rows, wanted) group_drawn, plan_event_id,
            issuer_name, filing_form, filing_date, needs_review, insider_name value_name, action value_action,
            action_date value_action_date, adoption_date value_adoption_date, plan_end_date value_end_date,
            direction value_direction, aggregate_shares value_shares, intended_only value_intended_only, source_url
        from r where k <= wanted order by source, sample_group, k""",
        dict(
            plans=str(release / "plans.parquet"),
            seed=seed,
            adoptions=adoptions,
            terminations=terminations,
            changes=changes,
            dated=dated,
        ),
    )
    head = [d[0] for d in cur.description]
    rows = cur.fetchall()
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(head + FIELDS + ["cause", "note"])
        w.writerows(list(r) + [""] * (len(FIELDS) + 2) for r in rows)
    for (group, size), n in Counter(r[1:3] for r in rows).items():
        click.echo(f"{n} of {size:,} | {group}")
    click.echo(f"{len(rows)} rows")


SPLITS = {
    "all": lambda r: "all plans",
    "source": lambda r: r["source"],
    "action": lambda r: r["value_action"],
    "period": lambda r: "before the amendments" if "before" in r["source"] else "since the amendments",
    "source and action": lambda r: f"{r['source']}: {r['value_action']}",
    "flagged for review": lambda r: "flagged" if r["needs_review"].lower() == "true" else "not flagged",
}


@cli.command()
@click.argument("sample", type=click.Path(path_type=Path, exists=True))
@click.option("--out", type=click.Path(path_type=Path), help="Also write the table as CSV.")
def rates(sample: Path, out: Path | None) -> None:
    """Error rates for each field, by source, action, period and review flag."""
    rows = list(csv.DictReader(sample.open()))
    for r in rows:
        for f in FIELDS:
            if r[f] not in VERDICTS:
                raise click.ClickException(f"{r['plan_event_id']} {f}: {r[f] or 'not checked'}")
        causes = set(filter(None, r["cause"].split(";")))
        if any(r[f] in BAD for f in FIELDS) and not (causes and causes <= CAUSES):
            raise click.ClickException(f"{r['plan_event_id']}: an error needs a cause")
        r["weight"] = int(r["group_rows"]) / int(r["group_drawn"])
    # wrong and missing are counted apart: an empty field misleads nobody
    measures = {
        **{(f, "wrong or missing"): (lambda r, f=f: r[f] in BAD) for f in FIELDS},
        **{(f, "wrong"): (lambda r, f=f: r[f] == "wrong") for f in FIELDS},
        ("any field", "wrong or missing"): lambda r: any(r[f] in BAD for f in FIELDS),
        ("any field", "wrong"): lambda r: any(r[f] == "wrong" for f in FIELDS),
        ("any field but share count", "wrong or missing"): lambda r: any(
            r[f] in BAD for f in FIELDS if f != "aggregate_shares"
        ),
    }
    table = [["split", "group", "field", "measure", "errors", "checked", "rate", "low", "high"]]
    for split, group_of in SPLITS.items():
        for group in sorted({group_of(r) for r in rows}):
            for (field, what), bad in measures.items():
                of = [r for r in rows if group_of(r) == group and r.get(field) != "n/a"]
                if not of:
                    continue
                w = [r["weight"] for r in of]
                rate = sum(r["weight"] for r in of if bad(r)) / sum(w)
                # rows that stand for different numbers of plans tell less than their count says
                n = sum(w) ** 2 / sum(x * x for x in w)
                lo, hi = wilson(rate * n, n)
                seen = sum(1 for r in of if bad(r))
                table.append(
                    [split, group, field, what, seen, len(of), round(rate, 4), round(lo, 4), round(hi, 4)]
                )
    for t in table:
        click.echo(" | ".join(map(str, t)))
    if out:
        with out.open("w", newline="") as f:
            csv.writer(f, lineterminator="\n").writerows(table)
    click.echo(f"causes: {dict(Counter(c for r in rows for c in r['cause'].split(';') if c))}")


if __name__ == "__main__":
    cli()
