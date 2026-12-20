"""Weekly batches: fetched in GitHub Actions, tagged by the LLM on a Mac, both through git.

A batch is one ISO week of EDGAR filings, kept in the repository under
``pipeline/batches/<YYYY-Www>/``:

    manifest.json               what the batch covers, counts, and its status
    filings.jsonl.gz            10-K / 10-Q filings of the week
    xbrl_plan_records.jsonl.gz  plans read from Item 408 Inline XBRL tags (no LLM needed)
    trades.jsonl.gz             Form 4 trades of the week
    queue.jsonl.gz              passages for the LLM: untagged Item 408 sections, keyword
                                windows and plan-related Form 4 footnotes
    results/<model>/            what the Mac's model returned (plan_records, llm_runs)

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
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import click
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
    return sorted(p for p in root.glob("*-W*") if (p / "manifest.json").exists())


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
        "results": {},
    }
    write_manifest(out, manifest)
    return manifest


# ----------------------------------------------------------------- drain


def import_batch(store, batch_dir: Path) -> dict[str, int]:
    """Load a batch's inputs (and any results already in it) into the warehouse. Idempotent."""
    n = {}
    for table, (name, model) in FILES.items():
        rows = read_gz(batch_dir / name, model)
        target = {"xbrl_plan_records": "plan_records", "queue": "llm_queue"}.get(table, table)
        if table == "trades":
            # the batch holds each filing's whole set of trade rows: replace, so a re-fetch
            # with different row keys leaves no stale rows behind
            store.delete_accessions("trades", {r.accession for r in rows})
        n[table] = store.upsert(target, rows)
    for res in sorted((batch_dir / "results").glob("*")):
        from tenb51.extract import io

        runs = read_gz(res / "llm_runs.jsonl.gz", ExtractionRun)
        recs = read_gz(res / "plan_records.jsonl.gz", PlanRecord)
        io.replace_llm_output(store, runs, recs)
        n[f"results:{res.name}"] = len(recs)
    store.set_state(f"batch:{batch_dir.name}", read_manifest(batch_dir).get("status", ""))
    return n


def export_results(store, batch_dir: Path, provider: str, model: str) -> dict[str, int]:
    """Write the warehouse's LLM output for this batch's queue back into the batch."""
    queue = read_gz(batch_dir / FILES["queue"][0], QueueItem)
    shas = sorted({q.passage_sha256 for q in queue})
    out = batch_dir / "results" / model_slug(provider, model)
    if not shas:
        return {"llm_runs": 0, "plan_records": 0}
    from tenb51.extract.llm_schema import PROMPT_VERSION

    marks = ",".join("?" for _ in shas)
    where = f"passage_sha256 IN ({marks}) AND llm_provider = ? AND llm_model = ? AND llm_prompt_version = ?"
    params = [*shas, provider, model, PROMPT_VERSION]
    runs = store.read("llm_runs", where, params)
    recs = store.read("plan_records", f"extraction_method = 'llm' AND {where}", params)

    def key(r):
        return (
            r.accession,
            r.passage_sha256,
            getattr(r, "insider_name", ""),
            str(getattr(r, "plan_date", "")),
        )

    counts = {
        "llm_runs": write_gz(out / "llm_runs.jsonl.gz", sorted(runs, key=key)),
        "plan_records": write_gz(out / "plan_records.jsonl.gz", sorted(recs, key=key)),
    }
    manifest = read_manifest(batch_dir)
    done = {r.passage_sha256 for r in runs if r.status == "ok"}
    manifest["results"][model_slug(provider, model)] = {
        "provider": provider,
        "model": model,
        "prompt_version": runs[0].llm_prompt_version if runs else None,
        "passages_ok": len(done),
        "passages": len(shas),
        **counts,
        "tagged_at": datetime.now(UTC).replace(microsecond=0),
    }
    manifest["status"] = "done" if done >= set(shas) else "partial"
    write_manifest(batch_dir, manifest)
    return counts


# ----------------------------------------------------------------- CLI


@click.group(help="Weekly batches in the repository: fetched by GitHub Actions, tagged on the Mac.")
def batch() -> None:
    pass


@batch.command("fetch")
@click.option("--week", "batch_id", default=None, help="ISO week, e.g. 2026-W51 (default: last full week).")
@click.option("--root", type=click.Path(path_type=Path), default=BATCH_ROOT, show_default=True)
@click.option(
    "--queue-tagged", is_flag=True, help="Also queue passages of XBRL-tagged filings, for a cross-check."
)
@click.option("--no-form4", is_flag=True, help="Skip Form 4s.")
@click.option("--limit", type=int, default=None, help="At most N filings of each kind (testing).")
def fetch_cmd(batch_id, root, queue_tagged, no_form4, limit) -> None:
    """Fetch one week from EDGAR into pipeline/batches/<week>/ (needs TENB51_USER_AGENT)."""
    from tenb51.cli import _client

    batch_id = batch_id or last_full_week()
    manifest = build_batch(
        _client(), batch_id, root, queue_tagged=queue_tagged, form4=not no_form4, limit=limit
    )
    click.echo(json.dumps(manifest, indent=2, default=str))


@batch.command("drain")
@click.option("--root", type=click.Path(path_type=Path), default=BATCH_ROOT, show_default=True)
@click.option("--provider", default="ollama", show_default=True)
@click.option("--model", default=None, help="Default: the provider's default (Qwen 3.6 35B-A3B for ollama).")
@click.option("--week", "only", multiple=True, help="Only these batches (repeatable).")
@click.pass_context
def drain_cmd(ctx, root, provider, model, only) -> None:
    """Load new batches into the warehouse, run the LLM on their queues, write the results back."""
    from tenb51.extract.cli import extract
    from tenb51.extract.io import open_store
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
        accs = sorted({q.accession for q in read_gz(bdir / FILES["queue"][0], QueueItem)})
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as fh:
            fh.write("\n".join(accs))
        ctx.invoke(extract, provider=provider, model=model, only_accessions=fh.name)
        Path(fh.name).unlink(missing_ok=True)
        store = open_store()
        summary[bdir.name] = {
            "loaded": loaded,
            "tagged": export_results(store, bdir, info.provider, info.model),
        }
        store.close()
    click.echo(json.dumps(summary, indent=2, default=str))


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
