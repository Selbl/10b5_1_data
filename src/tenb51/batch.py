"""Weekly batches: fetched in GitHub Actions, tagged by the LLM on a Mac, both through git.

A batch is one ISO week of EDGAR filings, kept in the repository under
``pipeline/batches/<YYYY-Www>/``:

    manifest.json               what the batch covers, counts, and its status
    filings.jsonl.gz            10-K / 10-Q filings of the week
    xbrl_plan_records.jsonl.gz  plans read from Item 408 Inline XBRL tags (no LLM needed)
    trades.jsonl.gz             Form 4 trades of the week
    queue.jsonl.gz              passages for the LLM: untagged Item 408 sections, keyword
                                windows and plan-related Form 4 footnotes
    results/<model>/            what the Mac's model returned (plan_records, llm_runs, review_flags)

``10b5 batch fetch`` builds a batch (GitHub Actions, weekly). ``10b5 batch drain`` loads
every batch the warehouse has not seen, runs the LLM on its queue and writes the results
back into the batch (the Mac, weekly), so the repository holds every input and output a
release is built from.
"""

from __future__ import annotations

import gzip
import json
import logging
import tempfile
import time
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import click
import requests
from pydantic import BaseModel

from tenb51.schema import ExtractionRun, Filing, PlanRecord, QueueItem, Trade

log = logging.getLogger(__name__)

BATCH_ROOT = Path("pipeline/batches")
FILES = {
    "filings": ("filings.jsonl.gz", Filing),
    "xbrl_plan_records": ("xbrl_plan_records.jsonl.gz", PlanRecord),
    "trades": ("trades.jsonl.gz", Trade),
    "queue": ("queue.jsonl.gz", QueueItem),
}


# ----------------------------------------------------------------- weeks


def week_id(d: date) -> str:
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def week_bounds(batch_id: str) -> tuple[date, date]:
    """Monday and Sunday of an ISO week id such as 2026-W51."""
    y, w = batch_id.split("-W")
    monday = date.fromisocalendar(int(y), int(w), 1)
    return monday, monday + timedelta(days=6)


def last_full_week(today: date | None = None) -> str:
    today = today or date.today()
    return week_id(today - timedelta(days=today.isoweekday()))  # last Sunday


# ----------------------------------------------------------------- files


def write_gz(path: Path, rows: Iterable[BaseModel]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    # mtime=0 keeps the bytes identical for identical content, so git sees no change
    with open(path, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as fh:
        for r in rows:
            fh.write((r.model_dump_json() + "\n").encode())
            n += 1
    return n


def read_gz(path: Path, model: type[BaseModel]) -> list:
    if not path.exists():
        return []
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return [model.model_validate_json(line) for line in fh if line.strip()]


def read_manifest(batch_dir: Path) -> dict:
    return json.loads((batch_dir / "manifest.json").read_text())


def write_manifest(batch_dir: Path, manifest: dict) -> None:
    (batch_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True, default=str) + "\n"
    )


def list_batches(root: Path = BATCH_ROOT) -> list[Path]:
    """Every batch: the weeks, and older filings brought in later (named by their years)."""
    return sorted(p for p in root.glob("*") if (p / "manifest.json").exists())


def model_slug(provider: str, model: str) -> str:
    return f"{provider}__{model}".replace("/", "_").replace(":", "-")


# ----------------------------------------------------------------- fetch


def build_batch(
    client,
    batch_id: str,
    root: Path = BATCH_ROOT,
    *,
    queue_tagged: bool = False,
    form4: bool = True,
    limit: int | None = None,
) -> dict:
    """Fetch one week from EDGAR into a batch directory. Runs in a throwaway warehouse."""
    from tenb51.fetch.pipeline import ingest_form4_recent, ingest_periodic
    from tenb51.store import Store

    start, end = week_bounds(batch_id)
    out = root / batch_id
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp) / "week.duckdb")
        periodic = ingest_periodic(client, store, start, end, daily=True, limit=limit)
        f4 = ingest_form4_recent(client, store, start, end, limit=limit) if form4 else None
        filings = store.read("filings")
        xbrl = store.read("plan_records", "extraction_method = 'xbrl'")
        trades = store.read("trades")
        queue = store.read("llm_queue")
        store.close()
    if not queue_tagged:
        # tagged filings are read from their XBRL; the LLM gets what has no tags
        queue = [q for q in queue if not q.has_xbrl_tags]
    key = lambda r: tuple(str(getattr(r, k, "")) for k in ("accession", "passage_sha256", "row_key"))  # noqa: E731
    counts = {
        "filings": write_gz(out / FILES["filings"][0], sorted(filings, key=key)),
        "xbrl_plan_records": write_gz(out / FILES["xbrl_plan_records"][0], sorted(xbrl, key=key)),
        "trades": write_gz(out / FILES["trades"][0], sorted(trades, key=key)),
        "queue": write_gz(out / FILES["queue"][0], sorted(queue, key=key)),
    }
    manifest = {
        "batch": batch_id,
        "filed_from": start,
        "filed_to": end,
        "fetched_at": datetime.now(UTC).replace(microsecond=0),
        "queue_tagged": queue_tagged,
        "counts": counts,
        "fetch_errors": {"periodic": periodic.errors, "form4": f4.errors if f4 else 0},
        "status": "queued" if counts["queue"] else "done",
        # a week fetched again keeps the answers it has; only passages new to it are read
        "results": read_manifest(out).get("results", {}) if (out / "manifest.json").exists() else {},
    }
    if counts["queue"] and _all_read(out, queue):
        manifest["status"] = "done"
    write_manifest(out, manifest)
    return manifest


def settled(run: ExtractionRun) -> bool:
    """Whether asking again would change nothing: answered, or the model itself failed on it.
    A server that was down is worth another try."""
    return run.status != "error" or (run.error or "").startswith(("truncated:", "refusal:"))


def _all_read(batch_dir: Path, queue: list[QueueItem]) -> bool:
    """Whether some model's results in the batch cover every passage, with the current prompt."""
    from tenb51.extract.llm_schema import PROMPT_VERSION

    wanted = {(q.accession, q.passage_sha256) for q in queue}
    for res in (batch_dir / "results").glob("*"):
        runs = read_gz(res / "llm_runs.jsonl.gz", ExtractionRun)
        if wanted <= {
            (r.accession, r.passage_sha256)
            for r in runs
            if settled(r) and r.llm_prompt_version == PROMPT_VERSION
        }:
            return True
    return False


def missing_weeks(root: Path, since: str, today: date | None = None) -> list[str]:
    """Full weeks from ``since`` on with no batch, or whose last fetch missed filings (tried again
    for four weeks). Oldest first."""
    today = today or date.today()
    last, out = week_bounds(last_full_week(today))[0], []
    monday = week_bounds(since)[0]
    while monday <= last:
        bdir = root / week_id(monday)
        if not (bdir / "manifest.json").exists():
            out.append(bdir.name)
        elif monday >= today - timedelta(days=35) and any(read_manifest(bdir)["fetch_errors"].values()):
            out.append(bdir.name)
        monday += timedelta(days=7)
    return out


# ----------------------------------------------------------------- drain


def import_batch(store, batch_dir: Path) -> dict[str, int]:
    """Load a batch's inputs (and any results in it) into the warehouse. Loading twice changes nothing.

    Filings the warehouse already has from elsewhere (the backfill, a bulk Form 4 data set) keep their
    rows: those may have been corrected since. A batch that was fetched again replaces its own rows.
    """
    manifest = read_manifest(batch_dir)
    inputs = str(manifest.get("fetched_at"))
    answers = json.dumps(manifest.get("results", {}), sort_keys=True)
    key = f"batch:{batch_dir.name}"
    before = (store.get_state(f"{key}:inputs"), store.get_state(f"{key}:answers"))
    if before == (inputs, answers):
        return {}
    n = _import_inputs(store, batch_dir, first=before[0] is None) if before[0] != inputs else {}
    n |= _import_answers(store, batch_dir)
    store.set_state(key, manifest.get("status", ""))
    store.set_state(f"{key}:inputs", inputs)
    store.set_state(f"{key}:answers", answers)
    return n


def _import_inputs(store, batch_dir: Path, *, first: bool) -> dict[str, int]:
    from tenb51.fetch.pipeline import LOADED

    rows = {table: read_gz(batch_dir / name, model) for table, (name, model) in FILES.items()}

    def held(table: str, accessions: set[str]) -> set[str]:
        got = store.con.execute(
            f"SELECT DISTINCT accession FROM {table} WHERE accession IN (SELECT unnest(?))",
            [sorted(accessions)],
        )
        return {r[0] for r in got.fetchall()}

    periodic = {f.accession for f in rows["filings"]}
    keep = held("filings", periodic) if first else set()
    bulk = {k.removeprefix(LOADED) for k in store.state_keys(LOADED)}
    in_bulk = {
        t.accession
        for t in rows["trades"]
        if f"{t.filed_date.year}q{(t.filed_date.month - 1) // 3 + 1}" in bulk
    }
    keep |= held("trades", in_bulk)
    rows = {table: [r for r in found if r.accession not in keep] for table, found in rows.items()}

    # replaced whole, so a second fetch with other keys leaves no stale rows behind
    store.delete_accessions("trades", {r.accession for r in rows["trades"]})
    if again := sorted(periodic - keep):
        store.con.execute(
            "DELETE FROM plan_records WHERE extraction_method = 'xbrl' AND accession IN (SELECT unnest(?))",
            [again],
        )
    target = {"xbrl_plan_records": "plan_records", "queue": "llm_queue"}
    n = {table: store.upsert(target.get(table, table), found) for table, found in rows.items()}
    return n | {"filings_already_held": len(keep)}


def _import_answers(store, batch_dir: Path) -> dict[str, int]:
    from tenb51.extract import io
    from tenb51.extract.compare import ReviewFlag

    n = {}
    for res in sorted((batch_dir / "results").glob("*")):
        runs = read_gz(res / "llm_runs.jsonl.gz", ExtractionRun)
        recs = read_gz(res / "plan_records.jsonl.gz", PlanRecord)
        io.replace_llm_output(store, runs, recs)
        # where Claude has read the filing too, its reading and its flags stand
        paid = {
            a
            for (a,) in store.con.execute(
                "SELECT DISTINCT accession FROM llm_runs WHERE llm_provider = 'anthropic' AND status = 'ok' "
                "AND accession IN (SELECT unnest(?))",
                [sorted({r.accession for r in runs})],
            ).fetchall()
        }
        flags = [f for f in read_gz(res / "review_flags.jsonl.gz", ReviewFlag) if f.accession not in paid]
        for provider, model in {(r.llm_provider, r.llm_model) for r in runs}:
            io.replace_review_flags(store, flags, {r.accession for r in runs}, provider, model)
        n[f"results:{res.name}"] = len(recs)
    io.drop_second_answers(store)
    return n


def save_results(
    batch_dir: Path,
    runs: list[ExtractionRun],
    recs: list[PlanRecord],
    provider: str,
    model: str,
    flags: Iterable[BaseModel] = (),
) -> dict[str, int]:
    """Write a model's answers to this batch's queue into the batch, and note them in the manifest."""
    passages = {(q.accession, q.passage_sha256) for q in read_gz(batch_dir / FILES["queue"][0], QueueItem)}
    out = batch_dir / "results" / model_slug(provider, model)

    def key(r):
        return (
            r.accession,
            getattr(r, "passage_sha256", ""),
            getattr(r, "insider_name", None) or "",
            r.model_dump_json(),
        )

    counts = {
        "llm_runs": write_gz(out / "llm_runs.jsonl.gz", sorted(runs, key=key)),
        "plan_records": write_gz(out / "plan_records.jsonl.gz", sorted(recs, key=key)),
        "review_flags": write_gz(out / "review_flags.jsonl.gz", sorted(flags, key=key)),
    }
    manifest = read_manifest(batch_dir)
    manifest["results"][model_slug(provider, model)] = {
        "provider": provider,
        "model": model,
        "prompt_version": runs[0].llm_prompt_version if runs else None,
        "passages_ok": len({(r.accession, r.passage_sha256) for r in runs if r.status == "ok"}),
        "passages": len(passages),
        **counts,
        "tagged_at": datetime.now(UTC).replace(microsecond=0),
    }
    done = {(r.accession, r.passage_sha256) for r in runs if settled(r)}
    manifest["status"] = "done" if done >= passages else "partial"
    write_manifest(batch_dir, manifest)
    return counts


# ----------------------------------------------------------------- CLI


@click.group(help="Weekly batches in the repository: fetched by GitHub Actions, tagged on the Mac.")
def batch() -> None:
    pass


@batch.command("fetch")
@click.option("--week", "batch_id", default=None, help="ISO week, e.g. 2026-W51 (default: last full week).")
@click.option(
    "--missing-since",
    default=None,
    help="Fetch every full week from this one on that is missing or missed filings (the scheduled run).",
)
@click.option("--max-minutes", type=float, default=None, help="Start no new week after this long.")
@click.option("--root", type=click.Path(path_type=Path), default=BATCH_ROOT, show_default=True)
@click.option(
    "--queue-tagged", is_flag=True, help="Also queue passages of XBRL-tagged filings, for a cross-check."
)
@click.option("--no-form4", is_flag=True, help="Skip Form 4s.")
@click.option("--limit", type=int, default=None, help="At most N filings of each kind (testing).")
def fetch_cmd(batch_id, missing_since, max_minutes, root, queue_tagged, no_form4, limit) -> None:
    """Fetch one week from EDGAR into pipeline/batches/<week>/ (needs TENB51_USER_AGENT)."""
    from tenb51.cli import _client

    if batch_id and missing_since:
        raise click.UsageError("give either --week or --missing-since")
    weeks = missing_weeks(root, missing_since) if missing_since else [batch_id or last_full_week()]
    # the newest first: what is new matters more than closing an old gap
    weeks, t0 = sorted(weeks, reverse=True), time.monotonic()
    client, failed = _client(), []
    for n, week in enumerate(weeks):
        if n and max_minutes and time.monotonic() - t0 > max_minutes * 60:
            click.echo(f"stopped after {max_minutes:g} minutes; left for the next run: {' '.join(weeks[n:])}")
            break
        try:
            m = build_batch(client, week, root, queue_tagged=queue_tagged, form4=not no_form4, limit=limit)
        except (RuntimeError, requests.RequestException) as e:  # one week must not stop the others
            failed.append(week)
            click.echo(f"{week}: not fetched: {e}", err=True)
            continue
        click.echo(json.dumps(m, indent=2, default=str))
    if failed:
        raise click.ClickException(f"not fetched, tried again by the next run: {' '.join(failed)}")


@batch.command("drain")
@click.option("--root", type=click.Path(path_type=Path), default=BATCH_ROOT, show_default=True)
@click.option("--provider", default="ollama", show_default=True)
@click.option("--model", default=None, help="Default: the provider's default (Qwen 3.6 35B-A3B for ollama).")
@click.option("--week", "only", multiple=True, help="Only these batches (repeatable).")
@click.pass_context
def drain_cmd(ctx, root, provider, model, only) -> None:
    """Load new batches into the warehouse, run the LLM on their queues, write the results back."""
    from tenb51.extract.cli import extract
    from tenb51.extract.compare import ReviewFlag
    from tenb51.extract.io import open_store, read_jsonl, write_jsonl
    from tenb51.extract.providers import get_provider

    info = get_provider(provider, model).info()
    slug = model_slug(info.provider, info.model)
    summary = {}
    for bdir in list_batches(root):
        if only and bdir.name not in only:
            continue
        store = open_store()
        loaded = import_batch(store, bdir)
        manifest = read_manifest(bdir)
        pending = manifest["counts"].get("queue", 0) and (
            slug not in manifest.get("results", {}) or manifest.get("status") != "done"
        )
        store.close()
        if not pending:
            summary[bdir.name] = {"loaded": loaded, "tagged": False}
            continue
        # the batch's own copy of its passages: the warehouse may hold the filing from the backfill
        with tempfile.TemporaryDirectory() as tmp:
            queue = Path(tmp) / "queue.jsonl"
            write_jsonl(queue, read_gz(bdir / FILES["queue"][0], QueueItem))
            tags = Path(tmp) / "xbrl.jsonl"
            write_jsonl(tags, read_gz(bdir / FILES["xbrl_plan_records"][0], PlanRecord))
            ctx.invoke(
                extract,
                provider=provider,
                model=model,
                queue_path=str(queue),
                xbrl_path=str(tags),
                out_dir=tmp,
            )
            out = next(Path(tmp).glob("*/llm_runs.jsonl")).parent
            tagged = save_results(
                bdir,
                list(read_jsonl(out / "llm_runs.jsonl", ExtractionRun)),
                list(read_jsonl(out / "plan_records.jsonl", PlanRecord)),
                info.provider,
                info.model,
                list(read_jsonl(out / "review_flags.jsonl", ReviewFlag)),
            )
        store = open_store()
        import_batch(store, bdir)
        store.close()
        summary[bdir.name] = {"loaded": loaded, "tagged": tagged}
    click.echo(json.dumps(summary, indent=2, default=str))


@batch.command("pending")
@click.option("--root", type=click.Path(path_type=Path), default=BATCH_ROOT, show_default=True)
@click.option("--eightk", type=click.Path(path_type=Path), default=Path("pipeline/8k"), show_default=True)
def pending_cmd(root, eightk) -> None:
    """List what the Mac has not read yet; exit 3 when there is nothing."""
    from tenb51.eightk import load_queue, unread

    todo = [b.name for b in list_batches(root) if read_manifest(b)["status"] != "done"]
    if n := len(unread(load_queue(eightk), eightk / "results")):
        todo.append(f"{n} 8-K passages")
    click.echo("to read: " + (", ".join(todo) or "nothing"))
    if not todo:
        raise SystemExit(3)


@batch.command("status")
@click.option("--root", type=click.Path(path_type=Path), default=BATCH_ROOT, show_default=True)
def status_cmd(root) -> None:
    """One line per batch: week, status, counts."""
    for bdir in list_batches(root):
        m = read_manifest(bdir)
        c = m["counts"]
        click.echo(
            f"{m['batch']}  {m['status']:8s} filings={c['filings']:>5} xbrl={c['xbrl_plan_records']:>4} "
            f"trades={c['trades']:>6} queue={c['queue']:>5}  results={','.join(m.get('results', {})) or '-'}"
        )
