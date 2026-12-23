"""`10b5 progress`: how far the paid runs have got. Read-only: it never opens the warehouse for
writing, never sends a model request, and only reads the spend ledgers, the answer caches and
(with ANTHROPIC_API_KEY set, free) the account's list of batches.

A run's answers arrive a batch (up to 5,000 requests) at a time, so "answered" moves in steps.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import click

MILESTONES = (0.25, 0.5, 0.75)


@dataclass
class Run:
    label: str
    pattern: str  # in the command line of the running process
    home: Path  # holds llm_cache.sqlite, llm_spend.sqlite (and run_state.json)


def runs(data_dir: Path) -> list[Run]:
    return [
        Run("Main run (10-K/10-Q and Form 4)", "10b5 backfill run", data_dir / "cache"),
        Run("8-K run", "10b5 eightk run", data_dir / "8k"),
    ]


@dataclass
class Status:
    label: str
    pid: int | None
    started: datetime | None
    command: str
    total: int | None
    answered: int
    batches: int
    usd: float

    @property
    def share(self) -> float | None:
        return min(1.0, self.answered / self.total) if self.total else None

    def eta_seconds(self, now: datetime) -> float | None:
        if not (self.started and self.total and self.answered):
            return None
        rate = self.answered / max(1.0, (now - self.started).total_seconds())
        return max(0.0, (self.total - self.answered) / rate)


def _processes() -> list[tuple[int, datetime, str]]:
    out = subprocess.run(["ps", "-axo", "pid=,lstart=,command="], capture_output=True, text=True).stdout
    procs = []
    for line in out.splitlines():
        parts = line.split(None, 6)
        if len(parts) < 7 or "caffeinate" in parts[6]:
            continue
        started = datetime.strptime(" ".join(parts[1:6]), "%a %b %d %H:%M:%S %Y").astimezone()
        procs.append((int(parts[0]), started, parts[6]))
    return procs


def _ro(path: Path) -> sqlite3.Connection | None:
    if not path.exists():
        return None
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def _ledger(home: Path, since: datetime | None) -> tuple[int, int, float]:
    """(requests, batches, USD) billed since ``since``."""
    con = _ro(home / "llm_spend.sqlite")
    if con is None:
        return 0, 0, 0.0
    row = con.execute(
        "SELECT COALESCE(SUM(requests), 0), COUNT(*), COALESCE(SUM(usd), 0) FROM llm_spend WHERE at >= ?",
        ((since or datetime(2000, 1, 1, tzinfo=UTC)).astimezone(UTC).isoformat(),),
    ).fetchone()
    con.close()
    return int(row[0]), int(row[1]), float(row[2])


def _opt(command: str, name: str, default: str | None = None) -> str | None:
    words = command.split()
    return words[words.index(name) + 1] if name in words[:-1] else default


def _count_to_send(run: Run, command: str, data_dir: Path) -> int:
    """Distinct prompts in the run's queue that its cache had no answer for."""
    from tenb51.extract.io import read_jsonl
    from tenb51.extract.llm_schema import build_user_prompt
    from tenb51.extract.providers.anthropic import AnthropicProvider
    from tenb51.extract.runner import ResultCache
    from tenb51.schema import QueueItem

    if "eightk" in run.pattern:
        items = list(read_jsonl(run.home / "queue.jsonl", QueueItem))
    else:
        from datetime import date

        from tenb51.backfill import dated_only
        from tenb51.extract.io import open_store, read_queue

        since = _opt(command, "--since")
        with tempfile.TemporaryDirectory() as tmp:  # the run holds the warehouse: read a copy
            for suffix in ("", ".wal"):
                src = data_dir / f"warehouse.duckdb{suffix}"
                if src.exists():
                    shutil.copy2(src, Path(tmp) / src.name)
            store = open_store(Path(tmp) / "warehouse.duckdb")
            items = dated_only(
                read_queue(store, date.fromisoformat(since) if since else None), "--all-footnotes" in command
            )
            store.close()
    info = AnthropicProvider(_opt(command, "--model", "claude-haiku-5-5"), client=object()).info()
    keys = {ResultCache.key(info, build_user_prompt(it)) for it in items}
    con = _ro(run.home / "llm_cache.sqlite")
    cached = {k for (k,) in con.execute("SELECT key FROM llm_cache")} if con else set()
    return len(keys - cached)


def _saved(run: Run) -> dict | None:
    """The newest of run_state.json (written by the run itself) and progress_total.json."""
    states = [json.loads(p.read_text()) for p in (run.home / "run_state.json", run.home / "progress_total.json")
              if p.exists()]  # fmt: skip
    return max(states, key=lambda st: st["started_at"]) if states else None


def _total(run: Run, started: datetime, command: str, data_dir: Path) -> int:
    st = _saved(run)
    if st and abs(datetime.fromisoformat(st["started_at"]).timestamp() - started.timestamp()) < 600:
        return int(st["total"])
    click.echo(f"counting what the {run.label} has to send (once, a minute or two)...", err=True)
    total = _count_to_send(run, command, data_dir)
    (run.home / "progress_total.json").write_text(
        json.dumps({"started_at": started.isoformat(), "total": total})
    )
    return total


def status(run: Run, data_dir: Path) -> Status:
    procs = [p for p in _processes() if run.pattern in p[2]]
    if procs:
        pid, started, command = procs[0]
        total: int | None = _total(run, started, command, data_dir)
    else:  # finished or stopped: report the last run
        pid, command = None, ""
        st = _saved(run)
        started = datetime.fromisoformat(st["started_at"]) if st else None
        total = int(st["total"]) if st else None
    answered, batches, usd = _ledger(run.home, started)
    return Status(run.label, pid, started, command, total, answered, batches, usd)


def in_flight(since: datetime, known: set[str]) -> list[dict]:
    """Batches still processing on Anthropic's side (needs ANTHROPIC_API_KEY; reading is free)."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return []
    import anthropic

    out = []
    for b in anthropic.Anthropic().messages.batches.list(limit=20):
        if b.created_at < since:
            break
        if b.processing_status == "in_progress" and b.id not in known:
            c = b.request_counts
            done = c.succeeded + c.errored + c.canceled + c.expired
            out.append({"id": b.id, "done": done, "total": done + c.processing})
    return out


def _hours(seconds: float) -> str:
    h = seconds / 3600
    return f"about {h:.0f} h" if h >= 1.5 else f"about {seconds / 60:.0f} min"


def describe(s: Status, now: datetime) -> list[str]:
    state = "running" if s.pid else "not running"
    when = f", started {s.started.astimezone():%-I:%M %p}" if s.started else ""
    lines = [f"{s.label}: {state}{when}"]
    if s.total:
        lines.append(
            f"  {s.answered:,} of {s.total:,} requests answered ({s.share:.0%}) in {s.batches} batches, "
            f"${s.usd:,.2f} billed"
        )
    else:
        lines.append(f"  {s.answered:,} requests answered in {s.batches} batches, ${s.usd:,.2f} billed")
    eta = s.eta_seconds(now)
    if s.pid and eta is not None:
        lines.append(f"  {_hours(eta)} left at this pace")
    elif s.pid and not s.answered:
        lines.append("  first batch still processing (most take under an hour)")
    return lines


def notify(title: str, text: str) -> None:
    script = f"display notification {json.dumps(text)} with title {json.dumps(title)}"
    subprocess.run(["osascript", "-e", script], capture_output=True)


@click.command("progress")
@click.option(
    "--watch", type=float, default=0, help="Refresh every this many minutes, with Mac notifications."
)
def progress(watch: float) -> None:
    """Free and read-only: how far the paid runs have got, what they have cost, time left."""
    from tenb51.config import load_settings

    data_dir = load_settings().data_dir
    seen: dict[str, tuple[bool, float]] = {}
    while True:
        now = datetime.now().astimezone()
        stats = [status(r, data_dir) for r in runs(data_dir)]
        click.echo(f"\n{now:%-I:%M %p}")
        for s in stats:
            click.echo("\n".join(describe(s, now)))
        starts = [s.started for s in stats if s.started and s.pid]
        if starts:
            known = set()
            for r in runs(data_dir):
                con = _ro(r.home / "llm_spend.sqlite")
                if con:
                    known |= {
                        b for (b,) in con.execute("SELECT batch_id FROM llm_spend WHERE batch_id IS NOT NULL")
                    }
            for b in in_flight(min(starts), known):
                click.echo(
                    f"Anthropic is working on batch {b['id'][-8:]}: {b['done']:,} of {b['total']:,} done"
                )
        for s in stats:
            was_running, last_share = seen.get(s.label, (bool(s.pid), s.share or 0.0))
            share = s.share or 0.0
            if watch and s.pid:
                for m in MILESTONES:
                    if last_share < m <= share:
                        notify("10b5-1 extraction", f"{s.label}: {m:.0%} done, ${s.usd:,.2f} billed")
            if watch and was_running and not s.pid:
                if s.total and s.answered >= s.total * 0.98:
                    notify("10b5-1 extraction", f"{s.label} finished: ${s.usd:,.2f} billed")
                else:
                    notify(
                        "10b5-1 extraction",
                        f"{s.label} stopped at {share:.0%}. Run the recover command before re-running.",
                    )
            seen[s.label] = (bool(s.pid), share)
        if not watch:
            return
        time.sleep(watch * 60)
