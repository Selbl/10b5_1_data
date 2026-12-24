"""``10b5 eightk``: Form 8-K, a routine of its own that shares nothing with the other forms' data.

    10b5 eightk scope                  # count the 8-Ks that mention 10b5-1, sample them, price the LLM step
    10b5 eightk fetch --from 2001-01-01    # EDGAR only, free; resumes by quarter
    10b5 eightk price                  # price the LLM step on what was fetched; calls no model
    10b5 eightk run --provider anthropic --max-usd 10 --yes

Before Item 408 (2023) some companies announced an insider's plan only in an 8-K: in the main
document (Item 7.01 or 8.01) or in a press release attached to it (Exhibit 99). EDGAR full-text
search finds the documents that mention "10b5-1", and the text around each mention is queued
for the LLM.

It never opens the DuckDB warehouse. Fetched passages are files, one folder per quarter
(``pipeline/8k/<YYYYqN>/``), and the answer cache, spending ledger and results are under
``data/8k/``. The SEC's limit of 10 requests a second is per user, over all their machines, so
the default here is 2: together with the main backfill's 8 it stays within the limit.
"""

from __future__ import annotations

import gzip
import json
import random
import re
import time
from collections import Counter
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlencode

import click
import requests
from pydantic import BaseModel, ConfigDict

from tenb51.fetch.fts import PHRASE
from tenb51.schema import QueueItem

ROOT = Path("pipeline/8k")
SCOPE_DIR = Path("validation/8k")
DEFAULT_RPS = 2.0
WORKERS = 8
PAGE = 100
MAX_HITS = 10_000  # EDGAR serves no more than this for one query

# Mean answer per passage: about 300 tokens where a plan is reported and 40 where none is. In the
# labelled sample (validation/8k) about half of the forms and 1 in 20 press releases report one.
OUTPUT_TOKENS = {"main": 170, "press_release": 60}

_TICKER = re.compile(r"\(([A-Z][A-Z0-9.\-]{0,9})(?:,[^)]*)?\)\s*\(CIK")


class EightKDocument(BaseModel):
    """One document of an 8-K (the form itself or a press release) that mentions 10b5-1."""

    model_config = ConfigDict(extra="forbid")

    accession: str
    cik: int
    company_name: str
    ticker: str | None = None
    form: str
    filed_date: date
    items: list[str] = []
    document_type: str  # as in EDGAR: 8-K, 8-K/A, EX-99.1 ...
    source_url: str
    n_passages: int | None = None  # None: not read yet


# ---------------------------------------------------------------- full-text search


def document_kind(file_type: str) -> str:
    """'main' and 'press_release' are read; other exhibits (contracts, policies) are not."""
    t = file_type.upper()
    if t.startswith("8-K"):
        return "main"
    return "press_release" if t.startswith("EX-99") else "other"


def _page(client, start: date, end: date, offset: int = 0) -> dict:
    q = urlencode(
        {"q": PHRASE, "forms": "8-K", "dateRange": "custom", "startdt": start, "enddt": end, "from": offset}
    )
    # not cached: the answer for a quarter still open changes every day
    return client.get_json(f"https://efts.sec.gov/LATEST/search-index?{q}", use_cache=False)["hits"]


def _hits(client, start: date, end: date) -> list[dict]:
    first = _page(client, start, end)
    total = first["total"]
    n = int(total["value"])
    if total.get("relation") not in (None, "eq") or n > MAX_HITS:
        if start >= end:
            raise RuntimeError(f"{start}: more hits in one day than EDGAR serves")
        mid = start + (end - start) // 2
        return _hits(client, start, mid) + _hits(client, mid + timedelta(days=1), end)
    out = list(first["hits"])
    for offset in range(PAGE, n, PAGE):
        out += _page(client, start, end, offset)["hits"]
    return out


def search(client, start: date, end: date) -> list[EightKDocument]:
    """Every document of an 8-K filed in [start, end] that mentions the phrase, exhibits included."""
    from tenb51.fetch.edgar import document_url

    out: dict[str, EightKDocument] = {}
    for h in _hits(client, start, end):
        s = h["_source"]
        accession, filename = h["_id"].split(":", 1)
        cik = int(s["ciks"][0])
        display = (s.get("display_names") or [""])[0]
        ticker = _TICKER.search(display)
        out[h["_id"]] = EightKDocument(
            accession=accession,
            cik=cik,
            company_name=re.split(r"\s+\((?:[A-Z0-9.\-, ]+\)\s+\()?CIK", display)[0].strip(),
            ticker=ticker.group(1) if ticker else None,
            form=s.get("form") or "8-K",
            filed_date=date.fromisoformat(s["file_date"]),
            items=s.get("items") or [],
            document_type=s.get("file_type") or "",
            source_url=document_url(cik, accession, filename),
        )
    return sorted(out.values(), key=lambda d: (d.filed_date, d.source_url))


# ---------------------------------------------------------------------- passages


def read_document(client, doc: EightKDocument) -> list[QueueItem]:
    """The text around each mention of 10b5-1 in one document, as LLM queue rows."""
    from tenb51.fetch.passages import html_to_text, keyword_windows, to_queue_items

    raw = client.get_bytes(doc.source_url)
    text = raw.decode("utf-8", "replace") if doc.source_url.endswith(".txt") else html_to_text(raw)
    return to_queue_items(
        keyword_windows(text),
        accession=doc.accession,
        cik=doc.cik,
        form=doc.form,
        filed_date=doc.filed_date,
        has_xbrl_tags=False,
        source_url=doc.source_url,
    )


def read_documents(
    client, docs: Iterable[EightKDocument], workers: int = WORKERS
) -> Iterator[tuple[EightKDocument, list[QueueItem] | Exception]]:
    """Read several documents at a time, in order. One that fails gives its exception.

    A download waits on EDGAR far longer than the gap between two requests, so reading one by
    one would not reach the request rate. The client's limiter keeps all threads within it.
    """

    def one(d: EightKDocument) -> list[QueueItem] | Exception:
        try:
            return read_document(client, d)
        except Exception as e:  # one bad document must not stop the quarter
            return e

    docs = list(docs)
    with ThreadPoolExecutor(workers) as pool:
        yield from zip(docs, pool.map(one, docs), strict=True)


def quarters(start: date, end: date) -> Iterator[tuple[str, date, date]]:
    """(name, first day, last day) of each calendar quarter; whole quarters, up to ``end``."""
    from tenb51.fetch.index import quarters_between

    for y, q in quarters_between(start, end):
        a = date(y, 3 * q - 2, 1)
        b = date(y + (q == 4), 1 if q == 4 else 3 * q + 1, 1) - timedelta(days=1)
        yield f"{y}q{q}", a, min(b, end)


def _client(rps: float):
    from tenb51.config import load_settings
    from tenb51.fetch.edgar import EdgarClient

    s = load_settings()
    # more retries than the default: full-text search often answers 500 several times in a row
    return EdgarClient(s.user_agent, s.data_dir / "8k" / "raw", max_rps=rps, retries=8)


def load_queue(root: Path = ROOT, *, main_only: bool = False) -> list[QueueItem]:
    from tenb51.batch import read_gz

    items: list[QueueItem] = []
    for folder in sorted(root.glob("*q*")):
        rows = read_gz(folder / "queue.jsonl.gz", QueueItem)
        if main_only:
            docs = read_gz(folder / "documents.jsonl.gz", EightKDocument)
            main = {d.source_url for d in docs if document_kind(d.document_type) == "main"}
            rows = [r for r in rows if r.source_url in main]
        items += rows
    return items


@click.group()
def eightk() -> None:
    """Form 8-K: insiders' plans announced in current reports. Separate from the other forms."""


_rps = click.option(
    "--rps", type=click.FloatRange(0.1, 10), default=DEFAULT_RPS, show_default=True,
    help="EDGAR requests a second. The SEC allows 10 per user over all machines.",
)  # fmt: skip
_main_only = click.option("--main-only", is_flag=True, help="Leave out press releases (Exhibit 99).")
_root = click.option("--root", type=click.Path(path_type=Path), default=ROOT, show_default=True)


# ------------------------------------------------------------------------- fetch


@eightk.command("fetch")
@click.option("--from", "start", default="2001-01-01", show_default=True)
@click.option("--to", "end", default=None, help="Default: today.")
@click.option("--max-minutes", type=float, default=None, help="Start no new quarter after this long.")
@click.option("--again", is_flag=True, help="Search complete quarters again, for documents found since.")
@_rps
@_root
def fetch_cmd(start, end, max_minutes, again, rps, root) -> None:
    """Fetch the passages, quarter by quarter. Needs TENB51_USER_AGENT. Re-run to resume."""
    from tenb51.batch import read_manifest

    today = date.today()
    start, end = date.fromisoformat(start), min(date.fromisoformat(end) if end else today, today)
    client, t0 = _client(rps), time.monotonic()
    todo = list(quarters(start, end))
    for _ in range(2):  # EDGAR's search fails now and then: what failed is tried once more
        failed = []
        for name, a, b in todo:
            m = root / name / "manifest.json"
            if not again and m.exists() and read_manifest(root / name)["complete"]:
                continue
            if max_minutes and time.monotonic() - t0 > max_minutes * 60:
                click.echo(f"stopped before {name} after {max_minutes:g} minutes; re-run to go on")
                return
            try:
                m = _fetch_quarter(client, root / name, a, b, today)
            except (RuntimeError, requests.RequestException) as e:
                failed.append((name, a, b))
                click.echo(f"{name}: not fetched: {e}")
                continue
            if m["errors"]:
                failed.append((name, a, b))
            click.echo(
                f"{name}: {m['documents']} documents, {m['passages']} passages, {len(m['errors'])} errors, "
                f"{len(m['not_on_edgar'])} no longer on EDGAR"
            )
        todo = failed
        if not todo:
            return
    raise click.ClickException(f"re-run to finish: {', '.join(name for name, _, _ in todo)}")


def _fetch_quarter(client, out: Path, a: date, b: date, today: date) -> dict:
    """Fetch one quarter into its folder, keeping what an earlier run already read."""
    from tenb51.batch import read_gz, write_gz, write_manifest

    known = {d.source_url: d for d in read_gz(out / "documents.jsonl.gz", EightKDocument)}
    queue = read_gz(out / "queue.jsonl.gz", QueueItem)
    docs, errors, gone, todo = [], [], [], []
    for d in search(client, a, b):
        # a PDF is a courtesy copy of a document that is also filed as HTML or text
        if document_kind(d.document_type) == "other" or d.source_url.lower().endswith(".pdf"):
            continue
        old = known.get(d.source_url)
        if old and old.n_passages is not None:
            docs.append(old)
        else:
            todo.append(d)
    for d, found in read_documents(client, todo):
        if isinstance(found, FileNotFoundError):  # the search lists it but EDGAR has no such file
            gone.append(d.source_url)
        elif isinstance(found, Exception):
            errors.append(f"{d.source_url}: {found}")
        else:
            queue += found
            d = d.model_copy(update={"n_passages": len(found)})
        docs.append(d)
    # the search leaves a document out now and then: what was read before stays
    found_now = {d.source_url for d in docs}
    docs += [d for url, d in known.items() if url not in found_now and d.n_passages is not None]
    docs.sort(key=lambda d: (d.filed_date, d.source_url))
    write_gz(out / "documents.jsonl.gz", docs)
    write_gz(out / "queue.jsonl.gz", sorted(queue, key=lambda q: (q.accession, q.passage_sha256)))
    # full-text search can lag a few days, so a quarter is complete a week after it ends
    next_quarter = date(b.year + 1, 1, 1) if b.month > 9 else date(b.year, (b.month - 1) // 3 * 3 + 4, 1)
    manifest = {
        "quarter": out.name,
        "through": b,
        "documents": len(docs),
        "passages": len(queue),
        "errors": errors,
        "not_on_edgar": gone,
        "complete": not errors and today >= next_quarter + timedelta(days=7),
    }
    write_manifest(out, manifest)
    return manifest


# --------------------------------------------------------------------- price, run


def _show_price(items: list[QueueItem], models: tuple[str, ...] = ()) -> None:
    from tenb51.backfill import measure, price_table
    from tenb51.extract.pricing import PRICES, PRICES_AS_OF

    m = measure(items)
    n = sum(s["passages"] for s in m["sections"].values())
    click.echo(f"{len(items):,} passages, {n:,} distinct prompts; Batch API, 90% to 0% cache hits:")
    for r in price_table(m, models or tuple(PRICES)):
        click.echo(f"  {r['model']:20s} ${r['batch_usd']:,.2f} to ${r['batch_no_cache_usd']:,.2f}")
    click.echo(f"Prices as of {PRICES_AS_OF}. Token sizes are estimates.")


@eightk.command("price")
@click.option("--model", "models", multiple=True, help="Only these models (default: all priced).")
@_main_only
@_root
def price_cmd(models, main_only, root) -> None:
    """Price the LLM step on the fetched passages. Calls no model."""
    _show_price(load_queue(root, main_only=main_only), models)


@eightk.command("run")
@click.option("--provider", default="anthropic", show_default=True)
@click.option("--model", default=None, help="Default: Haiku on Claude, or the provider's default.")
@click.option("--max-usd", type=float, default=10.0, show_default=True, help="Hard cap on this run's bill.")
@click.option("--yes", is_flag=True, help="Required: confirms you accept the cost.")
@_main_only
@_root
@click.pass_context
def run_cmd(ctx, provider, model, max_usd, yes, main_only, root) -> None:
    """Run the LLM on every passage it has not answered yet. Its answers go to pipeline/8k/results/."""
    from tenb51.config import load_settings
    from tenb51.extract.cli import extract
    from tenb51.extract.io import write_jsonl

    items = load_queue(root, main_only=main_only)
    if provider == "anthropic":
        model = model or "claude-haiku-5-5"
        _show_price(items, (model,))
    if not yes:
        raise click.ClickException("not started: add --yes to run (this spends money on paid providers)")
    if not items:
        raise click.ClickException(f"no passages in {root}: run `10b5 eightk fetch` first")
    home = load_settings().data_dir / "8k"
    write_jsonl(home / "queue.jsonl", items)
    ctx.invoke(
        extract, provider=provider, model=model, queue_path=str(home / "queue.jsonl"),
        out_dir=str(home / "extract"), cache_path=str(home / "llm_cache.sqlite"),
        ledger_path=str(home / "llm_spend.sqlite"), batch=provider == "anthropic", max_usd=max_usd,
    )  # fmt: skip
    click.echo(f"answers saved to {save_answers(home / 'extract', root / 'results')}: commit them to publish")


@eightk.command("recover")
@click.option("--model", default="claude-haiku-5-5", show_default=True)
@click.option(
    "--since", "batches_since", help="Only batches created after this time (ISO). Default: 3 days ago."
)
@_root
def recover_cmd(model, batches_since, root) -> None:
    """Free: read a stopped 8-K run's finished batches back from Anthropic, then re-run it."""
    from tenb51.backfill import _since
    from tenb51.config import load_settings
    from tenb51.extract.io import read_jsonl
    from tenb51.extract.providers import get_provider
    from tenb51.extract.recover import ledger_batch_ids, recover
    from tenb51.extract.runner import ResultCache

    home = load_settings().data_dir / "8k"
    if not (home / "queue.jsonl").exists():
        raise click.ClickException(f"no {home / 'queue.jsonl'}: no 8-K run to recover")
    items = list(read_jsonl(home / "queue.jsonl", QueueItem))  # the queue exactly as the run sent it
    other = ledger_batch_ids(str(load_settings().data_dir / "cache" / "llm_spend.sqlite"))
    rec = recover(
        get_provider("anthropic", model), items, ResultCache(home / "llm_cache.sqlite"),
        ledger_path=str(home / "llm_spend.sqlite"), since=_since(batches_since), exclude=other,
        echo=click.echo,
    )  # fmt: skip
    click.echo(f"{rec.new:,} answers added to the cache. Reading them cost nothing.")
    if rec.pending:
        click.echo(f"{len(rec.pending)} batch(es) still processing: run this again once they end.")
    else:
        click.echo("Now re-run `10b5 eightk run ...`: it sends only what is missing.")


def save_answers(extract_dir: Path, results: Path) -> Path:
    """Copy each model's answers next to the passages, so the repository holds both."""
    for src in sorted(extract_dir.glob("*/*.jsonl")):
        dst = results / src.parent.name / f"{src.name}.gz"
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(gzip.compress(src.read_bytes(), mtime=0))
    return results


# ------------------------------------------------------------------ read what is new


def unread(items: list[QueueItem], results: Path) -> list[QueueItem]:
    """Passages no model has answered, by the runs saved under ``results``. One a model failed on for
    good (not one that failed because the server was down) counts as read."""
    from tenb51.batch import read_gz, settled
    from tenb51.schema import ExtractionRun

    done = {
        (r.accession, r.passage_sha256)
        for path in results.glob("*/llm_runs.jsonl.gz")
        for r in read_gz(path, ExtractionRun)
        if r.status == "ok" or (r.llm_provider == "ollama" and settled(r))
    }
    return [it for it in items if (it.accession, it.passage_sha256) not in done]


def add_answers(extract_dir: Path, folder: Path) -> None:
    """Add one run's answers to a model's folder; a passage read again replaces its old rows."""

    def lines(path: Path) -> list[str]:
        if not path.exists():
            return []
        raw = path.read_bytes()
        return [x for x in (gzip.decompress(raw) if path.suffix == ".gz" else raw).decode().splitlines() if x]

    def key(line: str) -> tuple:
        d = json.loads(line)
        return d["accession"], d.get("passage_sha256")

    new_runs = {key(x) for x in lines(extract_dir / "llm_runs.jsonl")}
    folder.mkdir(parents=True, exist_ok=True)
    for name in ("llm_runs", "plan_records", "llm_extraction_details", "review_flags"):
        dst = folder / f"{name}.jsonl.gz"
        old = [x for x in lines(dst) if key(x) not in new_runs]
        rows = old + lines(extract_dir / f"{name}.jsonl")
        # flags name the filing, not the passage: the same one is not added twice
        rows = list(dict.fromkeys(rows)) if name == "review_flags" else rows
        dst.write_bytes(gzip.compress("".join(x + "\n" for x in rows).encode(), mtime=0))


@eightk.command("read-new")
@click.option("--model", default=None, help="Default: the local default model.")
@click.option("--max-passages", type=int, default=2000, show_default=True, help="Stop if there are more.")
@_root
@click.pass_context
def read_new_cmd(ctx, model, max_passages, root) -> None:
    """Free: read the passages no model has answered yet with the local model (the scheduled run)."""
    import tempfile

    from tenb51.batch import model_slug
    from tenb51.config import load_settings
    from tenb51.extract.cli import extract
    from tenb51.extract.io import write_jsonl
    from tenb51.extract.providers import get_provider

    items = unread(load_queue(root), root / "results")
    if not items:
        click.echo("8-K: nothing new to read")
        return
    info = get_provider("ollama", model).info()
    with tempfile.TemporaryDirectory() as tmp:
        write_jsonl(Path(tmp) / "queue.jsonl", items)
        ctx.invoke(
            extract, provider="ollama", model=model, queue_path=str(Path(tmp) / "queue.jsonl"), out_dir=tmp,
            cache_path=str(load_settings().data_dir / "8k" / "llm_cache.sqlite"), max_passages=max_passages,
        )  # fmt: skip
        out = next(Path(tmp).glob("*/llm_runs.jsonl")).parent
        add_answers(out, root / "results" / model_slug(info.provider, info.model))
    click.echo(f"8-K: {len(items)} new passages read")


# ------------------------------------------------------------------------- scope


def scope_summary(counts: list[dict], sample: dict[str, tuple[int, list[QueueItem]]]) -> dict:
    """Scale the sampled documents up to all documents: passages, tokens and price per model."""
    from tenb51.backfill import CHARS_PER_TOKEN, CLAUDE_TOKENIZER, measure, price_table
    from tenb51.extract.llm_schema import build_user_prompt

    out: dict = {}
    sections = {}
    for kind, (n_docs, items) in sample.items():
        total = sum(c[kind] for c in counts)
        chars = sum(len(build_user_prompt(it)) for it in items) / max(len(items), 1)
        sections[kind] = {
            "passages": round(total * len(items) / max(n_docs, 1)),
            "user_tokens": round(chars * CLAUDE_TOKENIZER / CHARS_PER_TOKEN),
            "output_tokens": OUTPUT_TOKENS[kind],
        }
        out[kind] = {"documents": total, "sampled": n_docs, "sampled_passages": len(items), **sections[kind]}
    system = measure([])["system_tokens"]
    for label, kinds in {"main_only": ["main"], "with_press_releases": list(sections)}.items():
        w = {"system_tokens": system, "sections": {k: sections[k] for k in kinds}}
        out[f"prices_{label}"] = price_table(w)
    return out


@eightk.command("scope")
@click.option("--from", "start", default="2001-01-01", show_default=True)
@click.option("--to", "end", default=None, help="Default: today.")
@click.option("--sample", "n_sample", type=int, default=150, show_default=True, help="Documents per kind.")
@click.option("--seed", type=int, default=8, show_default=True)
@click.option("--out", type=click.Path(path_type=Path), default=SCOPE_DIR, show_default=True)
@_rps
def scope_cmd(start, end, n_sample, seed, out, rps) -> None:
    """Count the 8-K documents that mention 10b5-1, read a random sample, price a full run."""
    from tenb51.extract.io import write_jsonl

    client = _client(rps)
    docs: list[EightKDocument] = []
    counts = []
    for name, a, b in quarters(date.fromisoformat(start), date.fromisoformat(end) if end else date.today()):
        found = search(client, a, b)
        docs += found
        kinds = Counter(document_kind(d.document_type) for d in found)
        filings = len({d.accession for d in found if document_kind(d.document_type) != "other"})
        counts.append(
            {"quarter": name, "filings": filings, **{k: kinds[k] for k in ("main", "press_release", "other")}}
        )
        click.echo(json.dumps(counts[-1]))
    rng = random.Random(seed)
    sample, rows, errors = {}, [], []
    for kind in ("main", "press_release"):
        pool = [d for d in docs if document_kind(d.document_type) == kind]
        items, n = [], 0
        for d, found in read_documents(client, rng.sample(pool, min(n_sample, len(pool)))):
            if isinstance(found, Exception):
                errors.append(f"{d.source_url}: {found}")
                continue
            n += 1
            items += found
            rows.append(d.model_copy(update={"n_passages": len(found)}))
        sample[kind] = (n, items)
    write_jsonl(out / "sample_documents.jsonl", rows)
    write_jsonl(out / "sample_queue.jsonl", [it for _, items in sample.values() for it in items])
    (out / "scope_counts.json").write_text(json.dumps(counts, indent=1) + "\n")
    summary = {"through": end or date.today().isoformat(), "errors": errors, **scope_summary(counts, sample)}
    (out / "scope_summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    click.echo(json.dumps(summary, indent=1))
