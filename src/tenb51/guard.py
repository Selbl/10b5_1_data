"""``10b5 guard``: the checks that let the pipeline run unattended (docs/automation.md).

    10b5 guard save        # note what the warehouse holds: paid answers, filings, trades
    10b5 guard check       # fail unless all of it is still there, unchanged
    10b5 guard schedule    # fail if a scheduled step has not happened (GitHub Actions, weekly)

Claude's answers were paid for and are only in the warehouse, so the scheduled jobs compare them
row for row before and after they run.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import click

PAID = "llm_provider = 'anthropic'"
STATUS = Path("pipeline/status")
DRAFT_DAY = 15  # the quarterly job runs from this day of January, April, July and October
FIRST_BUILD = date(2027, 1, 1)  # the first quarter with a scheduled build that publishes nothing
GRACE_DAYS = 9  # a weekly step this late has been missed


def snapshot(con) -> dict:
    """Counts of what the warehouse holds, and a fingerprint of every paid row (order-free)."""
    out = {}
    for table in ("llm_runs", "plan_records"):
        n, total = con.execute(
            f"SELECT count(*), sum(('0x' || substr(md5(CAST(t AS VARCHAR)), 1, 15))::BIGINT::HUGEINT) "
            f"FROM {table} t WHERE {PAID}"
        ).fetchone()
        out[f"paid_{table}"] = {"rows": n, "fingerprint": str(total or 0)}
    for table in ("filings", "llm_queue", "trades"):
        out[table] = con.execute(f"SELECT count(DISTINCT accession) FROM {table}").fetchone()[0]
    return out


def compare(saved: dict, now: dict) -> list[str]:
    """What is missing or changed. More filings, passages and trades than before is fine."""
    problems = []
    for key, was in saved.items():
        got = now.get(key)
        if isinstance(was, dict):
            if got != was:
                rows = got["rows"] if got else 0
                problems.append(f"{key}: {rows:,} rows, not the {was['rows']:,} saved, or some have changed")
        elif got is None or got < was:
            problems.append(f"{key}: {got or 0:,} filings, fewer than the {was:,} saved")
    return problems


def late_steps(batches: Path, eightk: Path, status: Path, since: str, today: date) -> list[str]:
    """Scheduled steps that should have happened by ``today`` and did not, from the repository alone."""
    from tenb51.batch import QueueItem, list_batches, missing_weeks, read_gz, read_manifest, week_bounds
    from tenb51.eightk import unread

    problems = []
    for week in missing_weeks(batches, since, today):
        if (today - week_bounds(week)[1]).days >= 3:
            problems.append(f"{week}: not fetched from EDGAR, or some filings failed (GitHub, weekly batch)")
    for b in list_batches(batches):
        m = read_manifest(b)
        waited = (today - date.fromisoformat(str(m["fetched_at"])[:10])).days
        if m["status"] != "done" and waited >= GRACE_DAYS:
            problems.append(f"{b.name}: waiting {waited} days for the Mac to read it (weekly job)")
    quarters = sorted(p.parent for p in eightk.glob("*q*/manifest.json"))
    if quarters:
        through = date.fromisoformat(read_manifest(quarters[-1])["through"])
        if (today - through).days >= GRACE_DAYS:
            problems.append(f"8-Ks: fetched only through {through} (GitHub, weekly batch)")
        items = [it for q in quarters[-2:] for it in read_gz(q / "queue.jsonl.gz", QueueItem)]
        # filed up to a week before it is fetched, then a week for the Mac
        old = [
            it for it in unread(items, eightk / "results") if (today - it.filed_date).days >= 7 + GRACE_DAYS
        ]
        if old:
            problems.append(f"8-Ks: {len(old)} passages not read yet by the Mac (weekly job)")
    first = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)
    if first >= FIRST_BUILD and today >= first + timedelta(days=DRAFT_DAY - 1 + GRACE_DAYS):
        name = f"{first.year}q{(first.month + 2) // 3}"
        if not (status / f"quarterly-{name}.json").exists():
            problems.append(f"the dataset build of {first:%B %Y} has not finished (quarterly job on the Mac)")
    return problems


@click.group()
def guard() -> None:
    """Checks for unattended runs: nothing paid for is lost, and no scheduled step is missed."""


_file = click.option(
    "--file", "path", type=click.Path(path_type=Path), default=None,
    help="Default: guard.json next to the warehouse.",
)  # fmt: skip


def _open(path: Path | None):
    import duckdb

    from tenb51.config import load_settings

    db = Path(load_settings().warehouse)
    if not db.exists():
        raise click.ClickException(f"no warehouse at {db}")
    return duckdb.connect(str(db), read_only=True), path or db.with_name("guard.json")


@guard.command("save")
@_file
def save_cmd(path) -> None:
    """Note what the warehouse holds now, for ``check``."""
    con, path = _open(path)
    now = snapshot(con)
    if not now["paid_llm_runs"]["rows"]:
        raise click.ClickException("no paid answers in this warehouse: copy the backfilled one first")
    path.write_text(json.dumps({"saved_at": datetime.now(UTC).isoformat(), "holds": now}, indent=2) + "\n")
    click.echo(json.dumps(now, indent=2))


@guard.command("check")
@_file
def check_cmd(path) -> None:
    """Fail unless the warehouse still holds everything ``save`` noted."""
    con, path = _open(path)
    if not path.exists():
        raise click.ClickException(f"no {path}: run scripts/seed_automation.sh")
    if problems := compare(json.loads(path.read_text())["holds"], snapshot(con)):
        raise click.ClickException("the warehouse has lost data:\n  " + "\n  ".join(problems))
    click.echo("warehouse check: every paid answer is there and unchanged")


@guard.command("schedule")
@click.option("--since", default="2026-W40", show_default=True, help="First week that must have a batch.")
@click.option("--today", default=None, help="Check as of this day (testing).")
def schedule_cmd(since, today) -> None:
    """Fail if a scheduled step is late. Reads only the repository."""
    problems = late_steps(
        Path("pipeline/batches"), Path("pipeline/8k"), STATUS, since,
        date.fromisoformat(today) if today else date.today(),
    )  # fmt: skip
    if problems:
        raise click.ClickException("late:\n  " + "\n  ".join(problems))
    click.echo("every scheduled step is up to date")
