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
    # by filing too: the same footnote is on many Form 4s, and the others keep their answers
    keys = {(r.accession, r.passage_sha256, r.llm_provider, r.llm_model, r.llm_prompt_version) for r in runs}
    store.con.executemany(
        "DELETE FROM plan_records WHERE extraction_method = 'llm' AND accession = ? AND passage_sha256 = ? "
        "AND llm_provider = ? AND llm_model = ? AND llm_prompt_version = ?",
        [list(k) for k in keys],
    )
    store.upsert("llm_runs", runs)
    store.upsert("plan_records", records)


def answered(store: Any) -> set[tuple[str, str]]:
    """(accession, passage) of every passage some model has answered."""
    rows = store.con.execute("SELECT DISTINCT accession, passage_sha256 FROM llm_runs WHERE status = 'ok'")
    return set(rows.fetchall())


def drop_second_answers(store: Any) -> int:
    """Keep one reading per passage: drop a local model's where Claude, or a newer prompt of the
    same model, has answered it too. Never touches a paid answer. Returns the runs dropped."""
    better = """EXISTS (SELECT 1 FROM llm_runs b WHERE b.accession = t.accession
        AND b.passage_sha256 = t.passage_sha256 AND b.status = 'ok' AND (b.llm_provider = 'anthropic'
        OR (b.llm_provider = t.llm_provider AND b.llm_model = t.llm_model
            AND b.llm_prompt_version > t.llm_prompt_version)))"""
    local = "t.llm_provider = 'ollama'"
    store.con.execute("BEGIN")
    try:
        store.con.execute(
            f"DELETE FROM plan_records t WHERE extraction_method = 'llm' AND {local} AND {better}"
        )
        n = store.con.execute(f"DELETE FROM llm_runs t WHERE {local} AND {better}").fetchone()[0]
        store.con.execute("COMMIT")
    except Exception:
        store.con.execute("ROLLBACK")
        raise
    return n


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
