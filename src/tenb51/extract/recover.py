"""Read a paid run's finished Message Batches back from Anthropic into the answer cache, free.

A batch keeps running on Anthropic's side when the run that sent it dies (a closed Terminal, a
crash, Ctrl-C), it is billed either way, and its answers stay downloadable for 29 days. Each
request's custom_id is ``p`` + its position in the run's queue, and the queue is read in a
fixed order, so rebuilding the same queue maps every answer back to its passage. A re-run then
finds those answers in the cache and pays only for what never came back.

Batches come from the ledger and from listing the account's batches (the ledger has no row for
a batch whose run died while it was still in flight). Another run's batches on the same account
(the 8-K run, say) are told apart by checking that each plan's quoted evidence is in the passage
it maps to.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from tenb51.extract.budget import Ledger, Usage, usage_cost
from tenb51.extract.llm_schema import LlmExtraction, build_user_prompt
from tenb51.extract.providers import ProviderError
from tenb51.extract.runner import ResultCache, usable

CUSTOM_ID = re.compile(r"^p(\d{7})$")
MIN_MATCH = 0.5  # below this share of quotes found in their passages, the batch is not this run's


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


@dataclass
class BatchReport:
    batch_id: str
    status: str  # recovered, in_progress, other_run, expired, empty
    answers: int = 0
    new: int = 0
    quotes_checked: int = 0
    quotes_found: int = 0
    usd: float = 0.0


@dataclass
class Recovery:
    batches: list[BatchReport] = field(default_factory=list)

    @property
    def new(self) -> int:
        return sum(b.new for b in self.batches)

    @property
    def pending(self) -> list[str]:
        return [b.batch_id for b in self.batches if b.status == "in_progress"]


def ledger_batch_ids(path: str, since: datetime | None = None) -> dict[str, str | None]:
    """batch_id -> note, for every batch the ledger knows (written at or after ``since``)."""
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        rows = con.execute(
            "SELECT batch_id, note FROM llm_spend WHERE batch_id IS NOT NULL AND at >= ?",
            ((since or datetime(2000, 1, 1, tzinfo=UTC)).isoformat(),),
        ).fetchall()
        con.close()
    except sqlite3.Error:
        return {}
    return dict(rows)


def listed_batch_ids(client: Any, since: datetime) -> list[str]:
    out = []
    for b in client.messages.batches.list(limit=100):
        created = (
            b.created_at if isinstance(b.created_at, datetime) else datetime.fromisoformat(str(b.created_at))
        )
        if created.tzinfo is None:
            created = created.replace(tzinfo=UTC)
        if created < since:
            break  # newest first
        out.append(b.id)
    return out


def recover(
    provider: Any,
    items: list,
    cache: ResultCache,
    *,
    ledger_path: str,
    since: datetime | None = None,
    exclude: Iterable[str] = (),
    echo: Callable[[str], None] = print,
) -> Recovery:
    """Fill ``cache`` with every answer of this run's finished batches that it lacks."""
    info = provider.info()
    texts = [_norm(it.passage_text) for it in items]
    keys = [ResultCache.key(info, build_user_prompt(it)) for it in items]
    since = since or datetime.now(UTC) - timedelta(days=29)
    known = ledger_batch_ids(ledger_path, since)
    excluded = set(exclude)
    ids = [
        b for b in dict.fromkeys([*known, *listed_batch_ids(provider._client, since)]) if b not in excluded
    ]
    ledger = Ledger(ledger_path)
    out = Recovery()
    for bid in ids:
        batch = provider._retry(provider._client.messages.batches.retrieve, bid)
        rep = BatchReport(bid, "in_progress")
        out.batches.append(rep)
        if batch.processing_status != "ended":
            echo(f"{bid}: still processing on Anthropic's side; run recover again once it ends")
            continue
        before = provider.billed
        rows: list[tuple[str, Any]] = []
        try:
            entries = provider._retry(lambda b: list(provider._client.messages.batches.results(b)), bid)
        except ProviderError:
            rep.status = "expired"  # older than 29 days, or deleted
            echo(f"{bid}: results no longer available")
            continue
        for entry in entries:
            m = CUSTOM_ID.match(entry.custom_id)
            if entry.result.type != "succeeded" or not m:
                continue
            if not str(getattr(entry.result.message, "model", info.model)).startswith(info.model):
                rep.quotes_checked += 1  # another model's batch (a pilot, say)
                continue
            try:
                comp = provider._to_completion(entry.result.message)
            except ProviderError:
                continue  # refused or truncated: billed, but nothing to keep
            i = int(m.group(1))
            if i >= len(items) or not usable(comp):
                rep.quotes_checked += 1  # an index past this queue: not this run's batch
                continue
            for plan in LlmExtraction.model_validate_json(comp.text).plans:
                rep.quotes_checked += 1
                rep.quotes_found += _norm(plan.evidence)[:120] in texts[i]
            rows.append((keys[i], comp))
        usage: Usage = provider.billed - before
        rep.usd = usage_cost(info.model, usage, batch=True)
        rep.answers = len(rows)
        if rep.quotes_checked and rep.quotes_found / rep.quotes_checked < MIN_MATCH:
            rep.status = "other_run"
            echo(
                f"{bid}: skipped, only {rep.quotes_found}/{rep.quotes_checked} quotes are in the passages "
                "they map to (another run's batch, or the queue changed since)"
            )
            continue
        new = [(k, c) for k, c in rows if cache.get(k) is None]
        cache.put_many(new, info.model_digest)
        rep.new, rep.status = len(new), "recovered" if rows else "empty"
        note = known.get(bid, "missing")
        if note == "missing" or (note or "").startswith("worst case"):
            # the ledger had no row for it, or only its worst case: put down what was billed
            ledger._db.execute("DELETE FROM llm_spend WHERE batch_id = ?", (bid,))
            ledger.add(info.model, usage, rep.usd, batch=True, batch_id=bid, note="recovered: billed")
        echo(
            f"{bid}: {rep.answers} answers, {rep.new} new to the cache, "
            f"quotes found {rep.quotes_found}/{rep.quotes_checked}, billed ${rep.usd:,.4f}"
        )
    ledger.close()
    return out
