"""Reading the queue and writing results: JSONL files or the DuckDB warehouse.

The warehouse is ``tenb51.store.Store`` (owned by the fetch stage). Extract
writes ``llm_runs`` and ``plan_records`` (method "llm"), plus its own
``review_flags`` table.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import date
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from tenb51.schema import ExtractionRun, PlanRecord, QueueItem

M = TypeVar("M", bound=BaseModel)

# ------------------------------------------------------------------ JSONL


def read_jsonl(path: str | Path, model: type[M]) -> Iterator[M]:
    with open(path, encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            line = line.strip()
            if line:
                try:
                    yield model.model_validate_json(line)
                except ValueError as exc:
                    raise ValueError(f"{path}:{n}: {exc}") from exc


def write_jsonl(path: str | Path, rows: Iterable[BaseModel], *, append: bool = False) -> int:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with open(path, "a" if append else "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(row.model_dump_json() + "\n")
            n += 1
    return n


# -------------------------------------------------------------- warehouse


def open_store(path: str | Path | None = None) -> Any:
    from tenb51.config import load_settings
    from tenb51.store import Store

    return Store(path or load_settings().warehouse)


def read_queue(store: Any, since: date | None = None) -> list[QueueItem]:
    rows = store.read("llm_queue", "filed_date >= ?", [since]) if since else store.read("llm_queue")
    return sorted(rows, key=lambda q: (q.filed_date, q.accession, q.passage_sha256))


def read_plan_records(store: Any, method: str, accessions: Iterable[str] | None = None) -> list[PlanRecord]:
    rows = store.read("plan_records", "extraction_method = ?", [method])
    wanted = set(accessions) if accessions is not None else None
    return [r for r in rows if wanted is None or r.accession in wanted]


def replace_llm_output(store: Any, runs: list[ExtractionRun], records: list[PlanRecord]) -> None:
    """Idempotent write: a re-run with the same model and prompt replaces its old rows.

    Old LLM plan rows for the same passage and model are deleted first, so a
    record the model no longer reports (or reports under another name) goes away.
    """
    keys = {(r.passage_sha256, r.llm_provider, r.llm_model, r.llm_prompt_version) for r in runs}
    store.con.executemany(
        "DELETE FROM plan_records WHERE extraction_method = 'llm' AND passage_sha256 = ? "
        "AND llm_provider = ? AND llm_model = ? AND llm_prompt_version = ?",
        [list(k) for k in keys],
    )
    store.upsert("llm_runs", runs)
    store.upsert("plan_records", records)


def replace_review_flags(
    store: Any, flags: list[BaseModel], accessions: Iterable[str], provider: str, model: str
) -> None:
    """``review_flags`` is extract's own table (not part of the release)."""
    from tenb51.extract.compare import ReviewFlag
    from tenb51.store import ddl

    store.con.execute(ddl("review_flags", ReviewFlag))
    store.con.executemany(
        "DELETE FROM review_flags WHERE accession = ? AND llm_provider = ? AND llm_model = ?",
        [[a, provider, model] for a in set(accessions)],
    )
    if flags:
        cols = list(ReviewFlag.model_fields)
        store.con.executemany(
            f"INSERT INTO review_flags ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
            [[getattr(f, c) for c in cols] for f in flags],
        )


def read_runs(store: Any) -> list[ExtractionRun]:
    return store.read("llm_runs")
