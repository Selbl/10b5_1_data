"""``10b5 backfill``: fill the warehouse with history, price the LLM step, then run it.

    10b5 backfill fetch --from 2001-01-01 --to 2026-12-31   # EDGAR only, free; resumable
    10b5 backfill price                                    # what each Claude model would cost
    10b5 backfill run --provider anthropic --model claude-haiku-5-5 --max-usd 50 --yes
    10b5 backfill spent                                    # what paid runs have been billed

Fetching: before Item 408 (filed before 2023-07-01) only 10-K/10-Qs whose main document
mentions "10b5-1" give passages, so those are found with EDGAR full-text search; later
filings come from the full index (they carry Item 408 tags or an Item 408 section). Form 4
footnotes come from the SEC's quarterly insider data sets (2006 onwards).

Running sends every passage the model has not answered yet, once per distinct prompt,
through the provider's batch API where it has one (Claude: half price). It refuses to start
without --yes. --max-usd (default $50) is a hard cap on what the run is billed: batches are
sized so that even at their worst case they fit in what is left, and each finished batch is
counted at the tokens the API billed. When the cap is reached the run stops; re-running
resumes, and pays only for what is left.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import click

from tenb51.extract.pricing import BATCH_DISCOUNT, PRICES, PRICES_AS_OF, PRICES_URL, Workload, cost

ITEM408_START = date(2023, 7, 1)
INSIDER_DATASETS_START = (2006, 1)

# Measured on validation/pre2023 (Qwen 3.6 tokenizer): about 4.0 characters a token, and mean
# answers of 170 tokens for a footnote and 60-80 for a 10-K/10-Q passage. Claude 4.7 and later
# use a tokenizer that gives about 30% more tokens for the same text (pricing page).
CHARS_PER_TOKEN = 4.0
CLAUDE_TOKENIZER = 1.3
OUTPUT_TOKENS = {"form4_footnote": 170, "item408": 80, "keyword_window": 60}
# Opus 5.5 and Fable cannot turn thinking off; at effort low they think little on easy
# passages, but that is a guess until a pilot measures it
THINKING_TOKENS = {"claude-opus-5-5": (0, 300), "claude-fable-5-2": (0, 300)}


def _quarters(start: date, end: date):
    d = date(start.year, 3 * ((start.month - 1) // 3) + 1, 1)
    while d <= end:
        nxt = date(d.year + (d.month == 10), 1 if d.month == 10 else d.month + 3, 1)
        yield max(d, start), min(nxt - timedelta(days=1), end)
        d = nxt


@click.group(help="Backfill history: fetch from EDGAR (free), price the LLM step, run it.")
def backfill() -> None:
    pass


@backfill.command("fetch")
@click.option("--from", "start", default="2001-01-01", show_default=True)
@click.option("--to", "end", default=None, help="Default: today.")
@click.option("--no-periodic", is_flag=True, help="Skip 10-K/10-Qs.")
@click.option("--no-form4", is_flag=True, help="Skip the insider data sets.")
@click.option("--limit", type=int, default=None, help="At most N filings a quarter (testing).")
def fetch_cmd(start, end, no_periodic, no_form4, limit) -> None:
    """Fetch history into the warehouse. Needs TENB51_USER_AGENT. Safe to re-run: it resumes."""
    from tenb51.cli import _client, _store
    from tenb51.fetch import fts, index
    from tenb51.fetch.pipeline import ingest_entries, ingest_insider_datasets

    start, end = date.fromisoformat(start), date.fromisoformat(end) if end else date.today()
    client = _client()
    with _store() as store:
        if not no_periodic:
            for a, b in _quarters(start, end):
                if b < ITEM408_START:
                    entries = list(fts.primary_entries(client, '"10b5-1"', a, b))
                    how = "full-text search"
                else:
                    entries = list(index.discover(client, a, b, index.PERIODIC_FORMS))
                    how = "full index"
                c = ingest_entries(client, store, entries, limit=limit)
                store.set_state("backfill_periodic_done", b.isoformat())
                click.echo(f"{a}..{b} ({how}): {len(entries)} filings, {c}")
        if not no_form4:
            first = max((start.year, (start.month - 1) // 3 + 1), INSIDER_DATASETS_START)
            quarters = [
                (a.year, (a.month - 1) // 3 + 1)
                for a, _ in _quarters(date(first[0], 3 * first[1] - 2, 1), end)
            ]
            # one state key per quarter loaded (set by ingest_insider_datasets), so a run with a
            # later --from, or a quarter the SEC had not posted yet, never hides an earlier gap
            from tenb51.fetch.pipeline import LOADED

            loaded = {k.removeprefix(LOADED) for k in store.state_keys(LOADED)}
            for y, q in quarters:
                if f"{y}q{q}" in loaded:
                    continue
                c = ingest_insider_datasets(client, store, [(y, q)])
                click.echo(f"{y}q{q}: {c}")


def dated_only(items, all_footnotes: bool = False) -> list:
    """The backfill sends a Form 4 footnote only if it writes a date, unless told otherwise."""
    from tenb51.fetch.form4 import states_a_date

    if all_footnotes:
        return list(items)
    return [it for it in items if it.section != "form4_footnote" or states_a_date(it.passage_text)]


ALL_FOOTNOTES_HELP = (
    "Also send Form 4 footnotes that write no date (by default they are skipped: they say no "
    "more than the plan flag on the trade)."
)


def measure(items) -> dict:
    """Workload of the queue: distinct prompts by section, and their size in Claude tokens."""
    from tenb51.extract.llm_schema import SYSTEM_PROMPT, build_user_prompt

    by: dict[str, dict] = {}
    seen: set[str] = set()
    for it in items:
        p = build_user_prompt(it)
        if p in seen:
            continue  # sent once (runner dedupes identical prompts)
        seen.add(p)
        s = by.setdefault(it.section, {"passages": 0, "chars": 0})
        s["passages"] += 1
        s["chars"] += len(p)
    from tenb51.extract.runner import json_schema

    tok = CLAUDE_TOKENIZER / CHARS_PER_TOKEN
    schema_chars = len(json.dumps(json_schema()))  # the structured-output schema goes with every request
    return {
        "system_tokens": round((len(SYSTEM_PROMPT) + schema_chars) * tok),
        "sections": {
            sec: {
                "passages": s["passages"],
                "user_tokens": round(s["chars"] / s["passages"] * tok),
                "output_tokens": OUTPUT_TOKENS.get(sec, 80),
            }
            for sec, s in by.items()
        },
    }


def _total(model: str, m: dict, *, thinking: int, cache_hit_rate: float, batch: bool = True) -> float:
    return sum(
        cost(
            model,
            Workload(s["passages"], m["system_tokens"], s["user_tokens"], s["output_tokens"] + thinking),
            batch=batch,
            cache_hit_rate=cache_hit_rate,
        )
        for s in m["sections"].values()
    )


def price_table(m: dict, models=tuple(PRICES), cache_hit_rate: float = 0.9) -> list[dict]:
    rows = []
    for model in models:
        lo, hi = THINKING_TOKENS.get(model, (0, 0))
        rows.append(
            {
                "model": model,
                "batch_usd": round(_total(model, m, thinking=lo, cache_hit_rate=cache_hit_rate), 4),
                "batch_usd_high": round(_total(model, m, thinking=hi, cache_hit_rate=cache_hit_rate), 4),
                "batch_no_cache_usd": round(_total(model, m, thinking=hi, cache_hit_rate=0.0), 4),
                "standard_no_cache_usd": round(
                    _total(model, m, thinking=hi, cache_hit_rate=0.0, batch=False), 2
                ),
            }
        )
    return rows


@backfill.command("price")
@click.option("--model", "models", multiple=True, help="Only these models (default: all priced).")
@click.option("--cache-hit-rate", type=float, default=0.9, show_default=True)
@click.option("--since", default=None, help="Only passages filed on or after this date.")
@click.option("--json", "as_json", is_flag=True)
@click.option("--all-footnotes", is_flag=True, help=ALL_FOOTNOTES_HELP)
def price_cmd(models, cache_hit_rate, since, as_json, all_footnotes) -> None:
    """Estimate the cost of the LLM step over the warehouse queue. Calls no model."""
    from tenb51.extract.io import open_store, read_queue

    store = open_store()
    items = dated_only(read_queue(store, date.fromisoformat(since) if since else None), all_footnotes)
    store.close()
    m = measure(items)
    rows = price_table(m, models or tuple(PRICES), cache_hit_rate)
    if as_json:
        click.echo(json.dumps({"workload": m, "prices": rows, "as_of": PRICES_AS_OF}, indent=2))
        return
    n = sum(s["passages"] for s in m["sections"].values())
    click.echo(f"{len(items):,} queued passages, {n:,} distinct prompts:")
    for sec, s in sorted(m["sections"].items()):
        click.echo(
            f"  {sec:15s} {s['passages']:>9,}  ~{s['user_tokens']:,} tokens in, ~{s['output_tokens']} out"
        )
    click.echo(f"  system prompt + schema ~{m['system_tokens']:,} tokens per request")
    click.echo(
        f"\nBatch API ({int(BATCH_DISCOUNT * 100)}% off), system prompt cached on {cache_hit_rate:.0%}:"
    )
    for r in rows:
        rng = f"${r['batch_usd']:,.2f}" + (
            f" to ${r['batch_usd_high']:,.2f}" if r["batch_usd_high"] != r["batch_usd"] else ""
        )
        click.echo(f"  {r['model']:20s} {rng:>22s}   (no cache hits: ${r['batch_no_cache_usd']:,.2f})")
    click.echo(f"\nPrices from {PRICES_URL} as of {PRICES_AS_OF}. Token sizes are estimates.")


@backfill.command("run")
@click.option("--provider", default="anthropic", show_default=True)
@click.option("--model", default=None, help="Default: the provider's default.")
@click.option("--since", default=None, help="Only passages filed on or after this date.")
@click.option(
    "--max-usd",
    type=float,
    default=50.0,
    show_default=True,
    help="Hard cap on what this run is billed. It stops before a batch could pass it.",
)
@click.option("--yes", is_flag=True, help="Required: confirms you accept the cost.")
@click.option("--no-batch", is_flag=True, help="Send requests one by one (full price).")
@click.option("--workers", type=int, default=8, show_default=True)
@click.option("--all-footnotes", is_flag=True, help=ALL_FOOTNOTES_HELP)
@click.pass_context
def run_cmd(ctx, provider, model, since, max_usd, yes, no_batch, workers, all_footnotes) -> None:
    """Run the LLM over every passage it has not answered yet, and load the results."""
    from tenb51.extract.cli import extract
    from tenb51.extract.io import open_store, read_queue
    from tenb51.extract.providers import get_provider

    store = open_store()
    items = dated_only(read_queue(store, date.fromisoformat(since) if since else None), all_footnotes)
    store.close()
    info = get_provider(provider, model).info() if provider != "anthropic" else None
    name = model or (info.model if info else "claude-haiku-5-5")
    if provider == "anthropic":
        if name not in PRICES:
            raise click.UsageError(f"no price for {name}; add it to tenb51/extract/pricing.py")
        row = price_table(measure(items), (name,))[0]
        est = row["standard_no_cache_usd"] if no_batch else row["batch_no_cache_usd"]  # no cache hits assumed
        click.echo(f"{name}: estimated ${est:,.2f} for this queue (cached answers are not resent).")
        if est > max_usd:
            click.echo(
                f"That is above the ${max_usd:,.2f} cap: the run will stop at the cap with part of "
                "the queue done, and a later run can finish it."
            )
    if not yes:
        raise click.ClickException("not started: add --yes to run (this spends money on paid providers)")
    ctx.invoke(
        extract, provider=provider, model=model, since=date.fromisoformat(since) if since else None,
        batch=not no_batch, workers=workers, max_usd=max_usd,
        dated_footnotes_only=not all_footnotes,
    )  # fmt: skip


def _since(value: str | None) -> datetime:
    if not value:
        return datetime.now(UTC) - timedelta(days=3)
    t = datetime.fromisoformat(value)
    return t if t.tzinfo else t.replace(tzinfo=UTC)


@backfill.command("recover")
@click.option("--model", default="claude-haiku-5-5", show_default=True, help="The model the lost run used.")
@click.option(
    "--since", "batches_since", help="Only batches created after this time (ISO). Default: 3 days ago."
)
@click.option("--filed-since", help="The --since the lost run was given, if any.")
@click.option("--all-footnotes", is_flag=True, help="Give it if the lost run was given it.")
@click.option("--cache", "cache_path", default="data/cache/llm_cache.sqlite", show_default=True)
@click.option("--ledger", "ledger_path", default="data/cache/llm_spend.sqlite", show_default=True)
def recover_cmd(model, batches_since, filed_since, all_footnotes, cache_path, ledger_path) -> None:
    """Free: read a stopped run's finished batches back from Anthropic into the cache.

    Run it after a `backfill run` died (closed Terminal, crash, Ctrl-C) and before running it
    again: the re-run then pays only for the passages whose answers never came back."""
    from tenb51.config import load_settings
    from tenb51.extract.io import open_store, read_queue
    from tenb51.extract.providers import get_provider
    from tenb51.extract.recover import ledger_batch_ids, recover
    from tenb51.extract.runner import ResultCache

    try:
        store = open_store()
    except Exception as exc:  # duckdb holds one writer: the run may still be going
        raise click.ClickException(f"cannot open the warehouse ({exc}); is a run still going?") from exc
    items = dated_only(
        read_queue(store, date.fromisoformat(filed_since) if filed_since else None), all_footnotes
    )
    store.close()
    other = ledger_batch_ids(str(load_settings().data_dir / "8k" / "llm_spend.sqlite"))
    rec = recover(
        get_provider("anthropic", model), items, ResultCache(cache_path),
        ledger_path=ledger_path, since=_since(batches_since), exclude=other, echo=click.echo,
    )  # fmt: skip
    click.echo(f"{rec.new:,} answers added to the cache. Reading them cost nothing.")
    if rec.pending:
        click.echo(f"{len(rec.pending)} batch(es) still processing: run this again once they end.")
    else:
        click.echo("Now re-run the same `10b5 backfill run ...` command: it sends only what is missing.")


@backfill.command("spent")
@click.option("--ledger", "ledger_path", default="data/cache/llm_spend.sqlite", show_default=True)
def spent_cmd(ledger_path) -> None:
    """What paid runs have been billed, by model, from the local ledger. Calls no API."""
    from tenb51.extract.budget import Ledger

    ledger = Ledger(ledger_path)
    rows = ledger.totals()
    if not rows:
        click.echo("No paid requests recorded.")
    for model, requests, usd in rows:
        click.echo(f"  {model:20s} {requests or 0:>9,} requests  ${usd:,.4f}")
    click.echo(f"Total: ${ledger.total_usd():,.4f} (at the prices in tenb51/extract/pricing.py)")
    ledger.close()
