"""Command line: ``10b5 <command>``."""

from __future__ import annotations

import importlib
import logging
from datetime import date, timedelta

import click

from tenb51 import __version__
from tenb51.config import load_settings


def _client(offline: bool = False):
    from tenb51.fetch.edgar import EdgarClient

    s = load_settings()
    return EdgarClient(s.user_agent, s.raw_dir, max_rps=s.max_rps, offline=offline)


def _store():
    from tenb51.store import Store

    return Store(load_settings().warehouse)


def _date(_ctx, _param, value):
    return date.fromisoformat(value) if value else None


def _quarter(s: str) -> tuple[int, int]:
    y, q = s.lower().split("q")
    return int(y), int(q)


@click.group()
@click.version_option(__version__, prog_name="10b5")
@click.option("-v", "--verbose", count=True)
def main(verbose: int) -> None:
    """Open dataset of Rule 10b5-1 trading plans from SEC EDGAR."""
    logging.basicConfig(level=logging.WARNING - 10 * verbose, format="%(levelname)s %(name)s: %(message)s")


@main.group()
def fetch() -> None:
    """Download and parse EDGAR data (needs TENB51_USER_AGENT)."""


@fetch.command("filings")
@click.option("--since", callback=_date, required=True, help="First filing date, YYYY-MM-DD")
@click.option("--until", callback=_date, help="Last filing date (default today)")
@click.option("--daily", is_flag=True, help="Use daily indexes (cheaper for a few days)")
@click.option("--limit", type=int, help="Process at most N filings (testing)")
@click.option("--refresh", is_flag=True, help="Re-process filings already in the warehouse")
@click.option("--offline", is_flag=True, help="Use only the local cache")
def fetch_filings(since, until, daily, limit, refresh, offline):
    """10-K/10-Q: Item 408 XBRL tags and plan passages for the LLM queue."""
    from tenb51.fetch.pipeline import ingest_periodic

    with _store() as st:
        c = ingest_periodic(
            _client(offline), st, since, until or date.today(), daily=daily, limit=limit, refresh=refresh
        )
    click.echo(f"filings: {c}")


MAX_PENDING_QUARTERS = 4


@fetch.command("insider-datasets")
@click.option("--from", "q_from", help="First quarter, e.g. 2024q1")
@click.option("--to", "q_to", help="Last quarter (default: same as --from)")
@click.option(
    "--pending",
    is_flag=True,
    help="Every ended quarter not loaded yet, from the warehouse's first Form 4 row on "
    "(the quarterly job). A quarter the SEC has not posted stays pending for the next run.",
)
@click.option("--offline", is_flag=True)
def fetch_insider(q_from, q_to, pending, offline):
    """SEC Insider Transactions Data Sets (Form 4 trades, AFF10B5ONE flag, footnotes)."""
    from tenb51.fetch.index import quarters_between
    from tenb51.fetch.pipeline import ingest_insider_datasets, pending_insider_quarters

    if pending == bool(q_from):
        raise click.UsageError("give either --from (and --to) or --pending")
    with _store() as st:
        if pending:
            qs = pending_insider_quarters(st, date.today())
            if len(qs) > MAX_PENDING_QUARTERS:
                raise click.ClickException(
                    f"{len(qs)} quarters pending ({qs[0][0]}q{qs[0][1]} on): that is a backfill. "
                    "Load them with --from/--to."
                )
            click.echo("pending: " + (" ".join(f"{y}q{q}" for y, q in qs) or "none"))
        else:
            (y1, q1), (y2, q2) = _quarter(q_from), _quarter(q_to or q_from)
            qs = list(quarters_between(date(y1, 3 * q1 - 2, 1), date(y2, 3 * q2 - 2, 1)))
        c = ingest_insider_datasets(_client(offline), st, qs)
    click.echo(f"insider data sets: {c}")


@fetch.command("form4-recent")
@click.option("--since", callback=_date, help="Default: 7 days ago")
@click.option("--until", callback=_date)
@click.option("--limit", type=int)
@click.option("--offline", is_flag=True)
def fetch_form4_recent(since, until, limit, offline):
    """Form 4 XML from the daily index, for the quarter not yet in the bulk data sets."""
    from tenb51.fetch.pipeline import ingest_form4_recent

    until = until or date.today()
    with _store() as st:
        c = ingest_form4_recent(_client(offline), st, since or until - timedelta(days=7), until, limit=limit)
    click.echo(f"form4: {c}")


@main.command()
def status() -> None:
    """Row counts in the local warehouse."""
    from tenb51.schema import ALL_MODELS

    with _store() as st:
        for t in ALL_MODELS:
            click.echo(f"{t:18s} {st.count(t):>10,d}")


# Stages owned by other modules register themselves if present.
for _name, _target in (
    ("extract", "tenb51.extract.cli:extract"),
    ("review", "tenb51.extract.cli:review"),
    ("gold", "tenb51.extract.cli:gold"),
    ("release", "tenb51.release.cli:release"),
    ("batch", "tenb51.batch:batch"),
    ("backfill", "tenb51.backfill:backfill"),
    ("eightk", "tenb51.eightk:eightk"),
    ("progress", "tenb51.progress:progress"),
    ("guard", "tenb51.guard:guard"),
):
    _mod, _attr = _target.split(":")
    try:
        main.add_command(getattr(importlib.import_module(_mod), _attr), _name)
    except (ImportError, AttributeError):
        pass


if __name__ == "__main__":
    main()
