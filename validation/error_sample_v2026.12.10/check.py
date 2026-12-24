"""Compare Opus's blind reading with the sampled plans, and work out error rates once each row is settled.

    python validation/error_sample_v2026.12.10/check.py sheet sample.csv differences.csv sheet.csv
    python validation/error_sample_v2026.12.10/check.py fill sheet.csv verdicts.txt <release>/plans.parquet errors.csv
    python validation/error_sample_v2026.12.10/check.py rates sheet.csv

``sheet`` says which rows must be read in the filing: every row where Opus differs or gave no answer, every
termination, and a random share of the rows where Opus agrees. Rows that agree and were not picked stay in the
sheet with ``read`` empty. ``fill`` puts the verdicts written while reading (verdicts.txt) into the sheet and lists
the errors one by one in errors.csv. ``rates`` lets the agreeing rows that were read stand for the ones that were not, and
weights every group (source, action) by its size in the release. Ranges are 95%.
"""

from __future__ import annotations

import csv
import math
import random
import re
from collections import Counter, defaultdict
from pathlib import Path

import click
import duckdb

FIELDS = [
    "is_a_plan", "insider_name", "action", "intended_only", "adoption_date", "termination_date",
    "other_action_date", "plan_end_date", "direction", "aggregate_shares",
]  # fmt: skip
VERDICTS = {"ok", "wrong", "missing", "unclear", "n/a"}
BAD = {"wrong", "missing"}
CAUSES = {"model_misread", "company_tag", "company_text", "ambiguous", "our_rules"}
SHARE, LEAST = 0.3, 8  # of the agreeing rows in each group, read this share and at least this many


@click.group()
def cli() -> None:
    pass


@cli.command()
@click.argument("sample", type=click.Path(path_type=Path, exists=True))
@click.argument("differences", type=click.Path(path_type=Path, exists=True))
@click.argument("out", type=click.Path(path_type=Path))
def sheet(sample: Path, differences: Path, out: Path) -> None:
    """Join the sample with differences.csv (from scripts/error_sample_reader.py) and pick the rows to read."""
    if out.exists():
        raise click.ClickException(f"{out} exists; a filled sheet is never overwritten")
    rows = list(csv.DictReader(sample.open()))
    opus = {r["plan_event_id"]: r for r in csv.DictReader(differences.open())}
    if set(opus) != {r["plan_event_id"] for r in rows}:
        raise click.ClickException("the two files do not hold the same plans")
    agree = defaultdict(list)
    for r in rows:
        d = opus[r["plan_event_id"]]
        r["opus"], r["opus_plan"] = d["differences"] or "agrees", d["second_reading"]
        if d["differences"]:
            r["read"] = "yes: not read by Opus" if d["differences"] == "not_read" else "yes: differs"
        elif r["value_action"] == "terminate":
            r["read"] = "yes: termination"
        else:
            r["read"] = ""
            agree[r["sample_group"]].append(r)
    for g, same in agree.items():
        n = min(len(same), max(LEAST, math.ceil(SHARE * len(same))))
        for r in random.Random(f"agree {g}").sample(same, n):
            r["read"] = "yes: agrees, random"
    head = [h for h in rows[0] if h not in ("cause", "note")] + ["cause", "note"]
    with out.open("w", newline="") as f:
        w = csv.DictWriter(f, head, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    click.echo(f"{len(rows)} rows, {dict(Counter(r['read'] or 'not read' for r in rows))}")


SHORT = {
    "plan": "is_a_plan", "name": "insider_name", "action": "action", "intended": "intended_only",
    "adopted": "adoption_date", "ended": "termination_date", "end": "plan_end_date", "direction": "direction",
    "shares": "aggregate_shares",
}  # fmt: skip
OURS = {
    "insider_name": "value_name", "action": "value_action", "intended_only": "value_intended_only",
    "adoption_date": "value_adoption_date", "termination_date": "value_action_date",
    "other_action_date": "value_action_date", "plan_end_date": "value_end_date", "direction": "value_direction",
    "aggregate_shares": "value_shares",
}  # fmt: skip


def applies(r: dict, field: str) -> bool:
    """Whether a field with no finding was there to be checked: it holds a value, and belongs to the kind of row."""
    if field == "is_a_plan":
        return True
    only = {"termination_date": "terminate", "other_action_date": "modify"}
    if field in only and r["value_action"] != only[field]:
        return False
    if field == "adoption_date" and r["value_action"] == "modify":  # not defined for changes of a plan
        return False
    return r[OURS[field]] != ""


@cli.command()
@click.argument("sheet_file", type=click.Path(path_type=Path, exists=True))
@click.argument("verdicts", type=click.Path(path_type=Path, exists=True))
@click.argument("plans", type=click.Path(path_type=Path, exists=True))
@click.argument("errors", type=click.Path(path_type=Path))
def fill(sheet_file: Path, verdicts: Path, plans: Path, errors: Path) -> None:
    """Put the verdicts into the sheet and list the errors."""
    rows = list(csv.DictReader(sheet_file.open()))
    ends = dict(duckdb.sql(f"SELECT plan_event_id, duration_text FROM '{plans}'").fetchall())
    found = defaultdict(list)
    for line in verdicts.read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        left, _, comment = line.partition(" | ")
        n, short, verdict, right, cause = left.split(" ")
        r, field = rows[int(n) - 1], SHORT[short]
        ours = "" if field == "is_a_plan" else r[OURS[field]]
        blank = ours in ("", "unknown")
        fits = verdict in VERDICTS - BAD or field == "is_a_plan" or (verdict == "missing") == blank
        if not r["read"] or verdict not in VERDICTS or not fits:
            raise click.ClickException(f"line does not fit the row: {line} (ours: {ours!r})")
        if cause == "auto":  # an end date the row holds as words was read, but not made into a date
            words = re.search(r"\d{4}", ends[r["plan_event_id"]] or "")
            cause = "our_rules" if words or r["source"] == "tagged" else "model_misread"
        found[int(n)].append((field, verdict, "" if right == "-" else right, cause, comment, ours))
    out = []
    for n, r in enumerate(rows, 1):
        if not r["read"]:
            continue
        of = {f[0]: f for f in found[n]}
        gone = of.get("is_a_plan", ("", ""))[1] == "wrong"
        for f in FIELDS:
            r[f] = of[f][1] if f in of else ("ok" if applies(r, f) and not gone else "n/a")
        bad = [f for f in found[n] if f[1] in BAD]
        r["cause"] = ";".join(sorted({c for f in bad for c in f[3].split(";")}))
        r["note"] = "; ".join(f"{f[0]} {f[1]}" + (f", should be {f[2]}" if f[2] else "") + (f" ({f[4]})" if f[4] else "")
                              for f in found[n])  # fmt: skip
        out += [[n, r["plan_event_id"], r["source"], r["value_action"], r["issuer_name"], r["value_name"], *f[:2],
                 f[5], f[2], f[3], f[4], r["source_url"]] for f in found[n]]  # fmt: skip
    with sheet_file.open("w", newline="") as f:
        w = csv.DictWriter(f, rows[0], lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    with errors.open("w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow("sample_row,plan_event_id,source,action,issuer_name,insider_name,field,verdict,release_value,"
                   "right_value,cause,comment,source_url".split(","))  # fmt: skip
        w.writerows(out)
    click.echo(f"{sum(bool(r['read']) for r in rows)} rows read, {len(out)} findings")


def weights(rows: list[dict]) -> list[tuple[dict, float]]:
    """Rows that were read, each with the number of release rows it stands for."""
    by = defaultdict(list)
    for r in rows:
        by[r["sample_group"]].append(r)
    out = []
    for g, rs in by.items():
        size = {int(r["group_rows"]) for r in rs}
        if len(size) != 1:
            raise click.ClickException(f"{g}: one group, several sizes {size}")
        base = size.pop() / len(rs)
        same = [r for r in rs if r["read"] in ("", "yes: agrees, random")]
        picked = [r for r in same if r["read"]]
        if same and not picked:
            raise click.ClickException(f"{g}: no agreeing row was read")
        for r in rs:
            if r["read"]:
                out.append((r, base * (len(same) / len(picked) if r["read"] == "yes: agrees, random" else 1)))
    return out


def estimate(rows: list[tuple[dict, float]], fields: list[str], count: set[str] = BAD):
    """Errors, rows, weighted rate and its 95% range.

    The range is Wilson's, on the number of rows a simple random sample would need for the same precision. That
    number follows from the design: random rows in every group, all differing rows read, and a share of the agreeing
    ones. The error rate among agreeing rows, used for the range only, is pooled over the groups so that a group
    with none found does not look certain.
    """
    of = [(r, w) for r, w in rows if any(r[f] != "n/a" for f in fields)]
    if not of:
        return None
    is_bad = lambda r: any(r[f] in count for f in fields)  # noqa: E731
    total = sum(w for _, w in of)
    p, z = sum(w for r, w in of if is_bad(r)) / total, 1.96
    same = [r for r, _ in of if r["read"] == "yes: agrees, random"]
    q = (sum(map(is_bad, same)) + 0.5) / (len(same) + 1)
    by = defaultdict(list)
    for r, w in of:
        by[r["sample_group"]].append((r, w))
    mid = var = 0.0
    for rs in by.values():
        full = [(r, w) for r, w in rs if r["read"] != "yes: agrees, random"]
        part = [w for r, w in rs if r["read"] == "yes: agrees, random"]
        base = int(rs[0][0]["group_rows"]) / int(rs[0][0]["group_drawn"])
        agree = sum(part) / base  # drawn rows, read or not, that the agreeing ones stand for
        n = len(full) + agree
        g = (sum(is_bad(r) for r, _ in full) + (agree * q if part else 0)) / n
        g = min(max(g, 0.5 / (n + 1)), 1 - 0.5 / (n + 1))
        share = sum(w for _, w in rs) / total
        extra = agree / n * q * (1 - q) * (agree / len(part) - 1) if part else 0
        mid += share * g
        var += share**2 * (g * (1 - g) + extra) / n
    n = mid * (1 - mid) / var
    d = 1 + z * z / n
    centre, half = p + z * z / (2 * n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (
        sum(is_bad(r) for r, _ in of),
        len(of),
        p,
        max(0.0, (centre - half) / d),
        min(1.0, (centre + half) / d),
    )


@cli.command()
@click.argument("filled", type=click.Path(path_type=Path, exists=True))
def rates(filled: Path) -> None:
    """Error rates by field for each source, action and period, then overall."""
    rows = list(csv.DictReader(filled.open()))
    for r in rows:
        if not r["read"]:
            continue
        for f in FIELDS:
            if r[f] not in VERDICTS:
                raise click.ClickException(f"{r['plan_event_id']} {f}: {r[f] or 'not checked'}")
        causes = set(filter(None, r["cause"].split(";")))
        if any(r[f] in BAD for f in FIELDS) and not (causes and causes <= CAUSES):
            raise click.ClickException(f"{r['plan_event_id']}: an error needs a cause")
    w = weights(rows)
    period = {True: "before the amendments", False: "since the amendments"}
    cuts = {"all": lambda r: "all plans"}
    cuts["source"] = lambda r: r["source"]
    cuts["action"] = lambda r: r["value_action"]
    cuts["period"] = lambda r: period["before" in r["source"]]
    cuts["form"] = lambda r: r["filing_form"].removesuffix("/A")
    cuts["flagged for review"] = lambda r: r["needs_review"]
    cuts["source and action"] = lambda r: f"{r['source']}, {r['value_action']}"
    sets = [(f, [f]) for f in FIELDS] + [
        ("any field", FIELDS),
        ("any field but share count", [f for f in FIELDS if f != "aggregate_shares"]),
    ]
    print("cut,group,field,counting,errors_seen,rows_read,rate,low,high")
    for cut, of in cuts.items():
        for g in sorted({of(r) for r, _ in w}):
            for name, fs in sets:
                for counting, what in (("wrong or missing", BAD), ("wrong", {"wrong"})):
                    e = estimate([(r, x) for r, x in w if of(r) == g], fs, what)
                    if not e:
                        continue
                    print(f'{cut},"{g}",{name},{counting},{e[0]},{e[1]},{e[2]:.4f},{e[3]:.4f},{e[4]:.4f}')
    whole = sum(x for _, x in w)
    print("\ncut,group,cause,errors_seen,share_of_all_plans")  # a plan with two causes counts under both
    for cut in ("all", "source", "action"):
        for g in sorted({cuts[cut](r) for r, _ in w}):
            for c in sorted(CAUSES):
                got = [x for r, x in w if cuts[cut](r) == g and c in r["cause"].split(";")]
                if got:
                    print(f'{cut},"{g}",{c},{len(got)},{sum(got) / whole:.4f}')


if __name__ == "__main__":
    cli()
