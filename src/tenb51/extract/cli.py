"""``10b5 extract``, ``10b5 review`` and ``10b5 gold`` commands."""

from __future__ import annotations

import json
import re
import sys
import tomllib
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import click

from tenb51.extract import io
from tenb51.extract.budget import Budget, BudgetError, Ledger
from tenb51.extract.compare import compare
from tenb51.extract.providers import DEFAULT_PROVIDER, get_provider, list_providers
from tenb51.extract.runner import Extractor, ResultCache
from tenb51.schema import ExtractionRun, PlanRecord, QueueItem

DEFAULT_CACHE = "data/cache/llm_cache.sqlite"
DEFAULT_LEDGER = "data/cache/llm_spend.sqlite"
DEFAULT_MAX_USD = 50.0
PAID_PROVIDERS = {"anthropic"}  # priced in tenb51/extract/pricing.py, so a cap can be enforced
DB_HELP = "DuckDB warehouse (default $TENB51_DATA_DIR/warehouse.duckdb)."


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-")


def load_config(path: str | None) -> dict[str, Any]:
    if not path:
        return {}
    with open(path, "rb") as fh:
        cfg = tomllib.load(fh)
    for k in list(cfg) + list(cfg.get("options", {})):
        if "key" in k.lower() or "token" in k.lower() or "secret" in k.lower():
            raise click.UsageError(
                f"{path}: put API keys in environment variables, not the config file ({k})"
            )
    return cfg


def _parse_date(_: Any, __: Any, value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def _options(cfg: dict[str, Any], **cli: Any) -> dict[str, Any]:
    opts = dict(cfg.get("options", {}))
    opts.update({k: v for k, v in cli.items() if v is not None})
    return opts


# ------------------------------------------------------------------ extract


@click.command()
@click.option(
    "--provider",
    type=click.Choice(list_providers()),
    default=None,
    help=f"LLM backend (default {DEFAULT_PROVIDER}, a local model).",
)
@click.option("--model", default=None, help="Model name for the provider; each provider has a default.")
@click.option("--base-url", default=None, help="Server URL for ollama / openai-compatible.")
@click.option(
    "--config",
    "config_path",
    type=click.Path(exists=True, dir_okay=False),
    help="TOML file with provider, model, [options].",
)
@click.option("--since", callback=_parse_date, help="Only passages from filings on or after YYYY-MM-DD.")
@click.option("--db", "db_path", default=None, help=DB_HELP)
@click.option(
    "--queue",
    "queue_path",
    type=click.Path(exists=True, dir_okay=False),
    help="Read the queue from JSONL instead of the warehouse.",
)
@click.option(
    "--xbrl",
    "xbrl_path",
    type=click.Path(exists=True, dir_okay=False),
    help="XBRL plan_records JSONL to compare with (with --queue).",
)
@click.option(
    "--out-dir",
    default="data/extract",
    show_default=True,
    help="Where JSONL output goes when --queue is used.",
)
@click.option(
    "--cache", "cache_path", default=DEFAULT_CACHE, show_default=True, help="Result cache (SQLite)."
)
@click.option(
    "--only-accessions",
    type=click.Path(exists=True, dir_okay=False),
    help="File with one accession per line (e.g. to cross-check flagged rows with a second model).",
)
@click.option(
    "--only-passages",
    type=click.Path(exists=True, dir_okay=False),
    help="File with one 'accession passage_sha256' per line.",
)
@click.option("--unanswered", is_flag=True, help="Only passages no model has answered yet (warehouse mode).")
@click.option(
    "--max-passages",
    type=int,
    default=None,
    help="Stop, sending nothing, if there are more passages than this (for scheduled runs).",
)
@click.option("--limit", type=int, default=None, help="Process at most N passages.")
@click.option(
    "--batch", is_flag=True, help="Use the provider's batch API (Anthropic: half price, up to 24 h)."
)
@click.option(
    "--workers", type=int, default=1, show_default=True, help="Parallel requests for API providers."
)
@click.option("--effort", default=None, help="Anthropic effort level, e.g. low.")
@click.option("--seed", type=int, default=None, help="Sampling seed for local models.")
@click.option("--dry-run", is_flag=True, help="Count passages and estimate tokens without calling the model.")
@click.option(
    "--max-usd",
    type=float,
    default=DEFAULT_MAX_USD,
    show_default=True,
    help="Hard cap on what this run may be billed (paid providers). Requests that could pass it are not sent.",
)
@click.option(
    "--dated-footnotes-only",
    is_flag=True,
    help="Send a Form 4 footnote only if it writes a date (the rest say no more than the plan flag).",
)
@click.option(
    "--ledger",
    "ledger_path",
    default=DEFAULT_LEDGER,
    show_default=True,
    help="Where billed spend is recorded.",
)
def extract(
    provider,
    model,
    base_url,
    config_path,
    since,
    db_path,
    queue_path,
    xbrl_path,
    out_dir,
    cache_path,
    only_accessions,
    only_passages,
    unanswered,
    max_passages,
    limit,
    batch,
    workers,
    effort,
    seed,
    dry_run,
    max_usd,
    dated_footnotes_only,
    ledger_path,
) -> None:
    """Run the LLM over every plan passage in the queue and cross-check with XBRL tags."""
    cfg = load_config(config_path)
    provider = provider or cfg.get("provider") or DEFAULT_PROVIDER
    model = model or cfg.get("model")
    opts = _options(cfg, base_url=base_url, effort=effort, seed=seed)

    store = None
    if queue_path:
        items = list(io.read_jsonl(queue_path, QueueItem))
        if since:
            items = [it for it in items if it.filed_date >= since]
    else:
        store = io.open_store(db_path)
        items = io.read_queue(store, since)
    if only_accessions:
        wanted = {ln.strip() for ln in Path(only_accessions).read_text().splitlines() if ln.strip()}
        items = [it for it in items if it.accession in wanted]
    if only_passages:
        pairs = {tuple(ln.split()) for ln in Path(only_passages).read_text().splitlines() if ln.strip()}
        items = [it for it in items if (it.accession, it.passage_sha256) in pairs]
    if unanswered:
        if store is None:
            raise click.UsageError("--unanswered reads the warehouse; it does not go with --queue")
        done = io.answered(store)
        items = [it for it in items if (it.accession, it.passage_sha256) not in done]
    if dated_footnotes_only:
        from tenb51.fetch.form4 import states_a_date

        items = [it for it in items if it.section != "form4_footnote" or states_a_date(it.passage_text)]
    if limit:
        items = items[:limit]
    if max_passages is not None and len(items) > max_passages:
        raise click.ClickException(
            f"{len(items):,} passages to read, more than --max-passages {max_passages:,}: that is a backfill, "
            "run it by hand"
        )

    try:
        llm = get_provider(provider, model, **opts)
    except (ValueError, RuntimeError) as exc:
        raise click.UsageError(str(exc)) from exc
    budget = None
    if provider in PAID_PROVIDERS and not dry_run:
        try:
            budget = Budget(
                llm.model,
                max_usd,
                batch=batch,
                max_output_tokens=int(getattr(llm, "max_tokens", 4096)),
                ledger=Ledger(ledger_path),
            )
        except BudgetError as exc:
            raise click.UsageError(str(exc)) from exc
    extractor = Extractor(llm, ResultCache(cache_path), workers=workers, budget=budget)
    if budget is not None:
        extractor.state_path = Path(ledger_path).with_name("run_state.json")
    info = extractor.info
    click.echo(
        f"provider={info.provider} model={info.model} quantization={info.quantization or '-'}", err=True
    )
    if budget is not None:
        click.echo(f"spending cap for this run: ${max_usd:,.2f}", err=True)

    if dry_run:
        click.echo(extractor.estimate(items).describe(info))
        return
    if not items:
        click.echo("Queue is empty: nothing to extract.")
        return

    try:
        results = extractor.run(items, batch=batch)
    finally:
        if budget is not None:
            click.echo(budget.describe(), err=True)
    if extractor.skipped:
        # a filing is written only once all its passages have answers; the rest waits
        held = {items[i].accession for i in extractor.skipped}
        results = [r for r in results if r.accession not in held]
        items = [it for it in items if it.accession not in held]
        click.echo(
            f"spending cap reached: {len(extractor.skipped)} passages in {len(held)} filings not sent. "
            "Answers already received are cached; re-run with a higher --max-usd to finish.",
            err=True,
        )
    runs = [r.to_run() for r in results]
    llm_records = [rec for r in results for rec in r.plans]
    accessions = sorted({it.accession for it in items})
    tagged = {it.accession for it in items if it.has_xbrl_tags}

    if store is not None:
        xbrl = io.read_plan_records(store, "xbrl", accessions)
    else:
        xbrl = (
            [r for r in io.read_jsonl(xbrl_path, PlanRecord) if r.accession in set(accessions)]
            if xbrl_path
            else []
        )
    cmp = compare(xbrl, llm_records, runs=results, tagged_accessions=tagged)

    if store is not None:
        io.replace_llm_output(store, runs, cmp.llm_records)
        io.replace_review_flags(store, cmp.flags, accessions, info.provider, info.model)
        store.close()
        where = str(db_path or "warehouse")
    else:
        target = Path(out_dir) / f"{_slug(info.provider)}__{_slug(info.model)}"
        io.write_jsonl(target / "llm_runs.jsonl", runs)
        io.write_jsonl(target / "plan_records.jsonl", cmp.llm_records)
        io.write_jsonl(target / "review_flags.jsonl", cmp.flags)
        io.write_jsonl(target / "llm_extraction_details.jsonl", results)
        where = str(target)

    counts: dict[str, int] = {}
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1
    click.echo(
        json.dumps(
            {
                "passages": len(results),
                "cached": sum(r.cached for r in results),
                "not_sent_cap": len(extractor.skipped),
                "billed_usd": round(budget.spent_usd, 4) if budget is not None else None,
                "status": counts,
                "plan_records": len(llm_records),
                "xbrl_check": cmp.summary(),
                "written_to": where,
            },
            indent=2,
            default=str,
        )
    )


# ------------------------------------------------------------------- review


@click.command()
@click.option("--db", "db_path", default=None, help=DB_HELP)
@click.option(
    "--run-dir", type=click.Path(exists=True, file_okay=False), help="An extract output folder (JSONL mode)."
)
@click.option(
    "--xbrl",
    "xbrl_path",
    type=click.Path(exists=True, dir_okay=False),
    help="XBRL plan_records JSONL (JSONL mode).",
)
@click.option("--provider", default=None, help="Only this provider's LLM rows (warehouse mode).")
@click.option("--model", default=None, help="Only this model's LLM rows (warehouse mode).")
@click.option("--out", "out_path", default=None, help="Write flags to this JSONL or CSV file.")
def review(db_path, run_dir, xbrl_path, provider, model, out_path) -> None:
    """Recompute the XBRL-vs-LLM disagreement list and print the agreement summary."""
    if run_dir:
        llm = list(io.read_jsonl(Path(run_dir) / "plan_records.jsonl", PlanRecord))
        runs = list(io.read_jsonl(Path(run_dir) / "llm_runs.jsonl", ExtractionRun))
        xbrl = list(io.read_jsonl(xbrl_path, PlanRecord)) if xbrl_path else []
    else:
        with io.open_store(db_path) as store:
            llm = [
                r
                for r in io.read_plan_records(store, "llm")
                if (provider is None or r.llm_provider == provider)
                and (model is None or r.llm_model == model)
            ]
            runs = [
                r
                for r in io.read_runs(store)
                if (provider is None or r.llm_provider == provider)
                and (model is None or r.llm_model == model)
            ]
            xbrl = io.read_plan_records(store, "xbrl")
    ran = {r.accession for r in runs} | {r.accession for r in llm}
    result = compare([x for x in xbrl if x.accession in ran], llm, runs=runs)
    if out_path:
        if out_path.endswith(".csv"):
            import csv

            with open(out_path, "w", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(
                    fh, fieldnames=list(result.flags[0].model_dump()) if result.flags else ["accession"]
                )
                w.writeheader()
                for f in result.flags:
                    w.writerow(f.model_dump())
        else:
            io.write_jsonl(out_path, result.flags)
    click.echo(json.dumps(result.summary(), indent=2))


# --------------------------------------------------------------------- gold


@click.group()
def gold() -> None:
    """Build and score the hand-labelled validation set."""


@gold.command("sample")
@click.option("--db", "db_path", default=None, help=DB_HELP)
@click.option(
    "--queue",
    "queue_path",
    type=click.Path(exists=True, dir_okay=False),
    help="Queue JSONL instead of the warehouse.",
)
@click.option("-n", "n", type=int, default=400, show_default=True)
@click.option("--seed", type=int, default=20261129, show_default=True)
@click.option("--out", "out_path", default="validation/gold.jsonl", show_default=True)
def gold_sample(db_path, queue_path, n, seed, out_path) -> None:
    """Draw a stratified sample of passages to label."""
    from tenb51.extract.gold.labels import stratified_sample

    if Path(out_path).exists():
        raise click.UsageError(f"{out_path} exists; labels are never overwritten. Pick another --out.")
    if queue_path:
        items = list(io.read_jsonl(queue_path, QueueItem))
    else:
        with io.open_store(db_path) as store:
            items = io.read_queue(store)
    labels = stratified_sample(items, n, seed=seed)
    io.write_jsonl(out_path, labels)
    strata: dict[str, int] = {}
    for g in labels:
        strata[g.stratum] = strata.get(g.stratum, 0) + 1
    click.echo(
        json.dumps(
            {
                "written": len(labels),
                "to": out_path,
                "strata": strata,
                "hard_cases": sum(g.hard_case for g in labels),
                "double_label": sum(g.double_label for g in labels),
            },
            indent=2,
        )
    )


_EDIT_HELP = """\
# Label this passage. Edit the JSON below and save; lines starting with # are ignored.
# "plans": one object per adoption / termination / modification by a director or officer.
#   action: adopt | terminate | modify
#   arrangement_type: rule10b5_1 | non_rule10b5_1 | unknown
#   direction: sale | purchase | both | unknown
#   plan_date / plan_end_date: YYYY-MM-DD or null (null if only a month is given)
# "states_no_plans": true if the passage says no one adopted or terminated a plan.
# Set "status" to "skip" to skip it for now (e.g. the passage is cut off).
"""


@gold.command("label")
@click.argument("gold_path", type=click.Path(exists=True, dir_okay=False))
@click.option("--labeler", required=True, help="Your initials; stored on each label.")
@click.option(
    "--second", is_flag=True, help="Label only passages marked for double labelling (writes to a copy)."
)
@click.option(
    "--prefill-dir",
    type=click.Path(exists=True, file_okay=False),
    help="An extract output folder to prefill from (marked in notes).",
)
def gold_label(gold_path, labeler, second, prefill_dir) -> None:
    """Label passages one by one in your editor. Progress is saved after each one."""
    from tenb51.extract.gold.labels import GoldLabel
    from tenb51.extract.gold.score import gold_plans_from_records

    src = Path(gold_path)
    path = src.with_name(src.stem + f".{labeler}.second.jsonl") if second else src
    if second and not path.exists():
        io.write_jsonl(
            path,
            [
                g.model_copy(
                    update={
                        "status": "todo",
                        "plans": [],
                        "labeler": None,
                        "states_no_plans": None,
                        "labeled_at": None,
                    }
                )
                for g in io.read_jsonl(src, GoldLabel)
                if g.double_label
            ],
        )
    labels = list(io.read_jsonl(path, GoldLabel))
    prefill: dict[str, list[PlanRecord]] = {}
    if prefill_dir:
        for rec in io.read_jsonl(Path(prefill_dir) / "plan_records.jsonl", PlanRecord):
            prefill.setdefault(rec.passage_sha256 or "", []).append(rec)

    todo = [i for i, g in enumerate(labels) if g.status == "todo"]
    click.echo(f"{len(todo)} passages to label in {path}")
    for n, i in enumerate(todo, 1):
        g = labels[i]
        click.clear()
        click.echo(f"[{n}/{len(todo)}] {g.accession}  {g.form}  filed {g.filed_date}  ({g.stratum})\n")
        click.echo(g.passage_text)
        click.echo("\n" + "-" * 72)
        plans = gold_plans_from_records(prefill.get(g.passage_sha256, [])) if prefill else g.plans
        draft = {
            "status": "done",
            "states_no_plans": g.states_no_plans if g.states_no_plans is not None else not plans,
            "plans": [json.loads(p.model_dump_json()) for p in plans],
            "notes": g.notes,
        }
        header = _EDIT_HELP + ("# PREFILLED from a model run: check every field.\n" if prefill else "")
        if not click.confirm("Open editor for this passage?", default=True):
            break
        edited = click.edit(header + json.dumps(draft, indent=2), extension=".json")
        if edited is None:
            click.echo("No changes saved; stopping.")
            break
        body = "\n".join(ln for ln in edited.splitlines() if not ln.lstrip().startswith("#"))
        try:
            answer = json.loads(body)
            labels[i] = GoldLabel.model_validate(
                {
                    **g.model_dump(),
                    **answer,
                    "labeler": labeler,
                    "labeled_at": datetime.now(UTC),
                    "notes": ((answer.get("notes") or "") + (" [prefilled]" if prefill else "")).strip()
                    or None,
                }
            )
        except (json.JSONDecodeError, ValueError) as exc:
            click.echo(f"Could not read that ({exc}); the passage stays todo.", err=True)
            continue
        io.write_jsonl(path, labels)
    done = sum(g.status == "done" for g in labels)
    click.echo(f"{done}/{len(labels)} labelled in {path}")


def _load_runs(
    run_dirs: tuple[str, ...], db_path: str | None
) -> tuple[list[ExtractionRun], list[PlanRecord]]:
    runs: list[ExtractionRun] = []
    recs: list[PlanRecord] = []
    for d in run_dirs:
        runs += list(io.read_jsonl(Path(d) / "llm_runs.jsonl", ExtractionRun))
        recs += list(io.read_jsonl(Path(d) / "plan_records.jsonl", PlanRecord))
    if db_path:
        with io.open_store(db_path) as store:
            runs += io.read_runs(store)
            recs += io.read_plan_records(store, "llm")
    return runs, recs


@gold.command("score")
@click.argument("gold_path", type=click.Path(exists=True, dir_okay=False))
@click.option(
    "--run-dir",
    "run_dirs",
    multiple=True,
    type=click.Path(exists=True, file_okay=False),
    help="Extract output folder(s).",
)
@click.option("--db", "db_path", default=None, help="Score the LLM rows in a warehouse.")
@click.option("--markdown", "md_path", default=None, help="Write the scoreboard table here.")
@click.option("--json", "json_path", default=None, help="Write full scores here.")
@click.option("--min-precision", type=float, default=0.0)
@click.option("--min-recall", type=float, default=0.0)
@click.option("--min-field", multiple=True, help="FIELD=FLOOR, e.g. plan_date=0.9 (repeatable).")
def gold_score(
    gold_path, run_dirs, db_path, md_path, json_path, min_precision, min_recall, min_field
) -> None:
    """Field-level precision and recall per model; exits 1 if a gate fails."""
    from tenb51.extract.gold.labels import GoldLabel
    from tenb51.extract.gold.score import Gate, score_runs, scoreboard_markdown

    labels = list(io.read_jsonl(gold_path, GoldLabel))
    runs, recs = _load_runs(run_dirs, db_path)
    scores = score_runs(labels, runs, recs)
    if not scores:
        raise click.UsageError("no model runs found to score")
    table = scoreboard_markdown(scores)
    click.echo(table)
    if md_path:
        Path(md_path).write_text(table, encoding="utf-8")
    if json_path:
        Path(json_path).write_text(
            json.dumps(
                {
                    "|".join(k): {
                        "overall": v["overall"].as_dict(),
                        "by_stratum": {s: sc.as_dict() for s, sc in v["by_stratum"].items()},
                    }
                    for k, v in scores.items()
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    fields = {}
    for spec in min_field:
        name, _, floor = spec.partition("=")
        fields[name] = float(floor)
    gate = Gate(min_precision, min_recall, fields)
    failed = False
    for key, entry in scores.items():
        for msg in gate.check(entry["overall"]):
            click.echo(f"GATE FAILED {'/'.join(key)}: {msg}", err=True)
            failed = True
    if failed:
        sys.exit(1)


@gold.command("agreement")
@click.argument("first", type=click.Path(exists=True, dir_okay=False))
@click.argument("second", type=click.Path(exists=True, dir_okay=False))
def gold_agreement(first, second) -> None:
    """Agreement between two labellers on the double-labelled passages."""
    from tenb51.extract.gold.labels import GoldLabel
    from tenb51.extract.gold.score import labeller_agreement

    click.echo(
        json.dumps(
            labeller_agreement(io.read_jsonl(first, GoldLabel), io.read_jsonl(second, GoldLabel)), indent=2
        )
    )
