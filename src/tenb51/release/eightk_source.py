"""Bring the Form 8-K routine's files into a release build.

The 8-K routine keeps its passages and the model's answers in files, not in the warehouse
(docs/eightk.md). A release that includes them loads one model's answers from
``pipeline/8k/results/<provider>__<model>/`` and the passages next to them.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
from pydantic import BaseModel

from tenb51.eightk import EightKDocument
from tenb51.schema import ExtractionRun, PlanRecord, QueueItem
from tenb51.store import _sql_type

# Table in the build connection -> its row model.
EIGHTK_TABLES: dict[str, type[BaseModel]] = {
    "eightk_documents": EightKDocument,
    "eightk_queue": QueueItem,
    "eightk_runs": ExtractionRun,
    "eightk_records": PlanRecord,
}


def load_eightk(con: duckdb.DuckDBPyConnection, results: Path) -> int:
    """Create the ``eightk_*`` tables. Returns the number of passages the model has not answered."""
    results = Path(results)
    root = results.parent.parent
    files = {
        "eightk_documents": sorted(root.glob("*q*/documents.jsonl.gz")),
        "eightk_queue": sorted(root.glob("*q*/queue.jsonl.gz")),
        "eightk_runs": [results / "llm_runs.jsonl.gz"],
        "eightk_records": [results / "plan_records.jsonl.gz"],
    }
    for table, paths in files.items():
        if not paths or not all(p.exists() for p in paths):
            raise FileNotFoundError(
                f"no {table.removeprefix('eightk_')} for {results}; expected pipeline/8k/results/<model>/ "
                "with the quarters' folders two levels up"
            )
        columns = {n: _sql_type(f.annotation) for n, f in EIGHTK_TABLES[table].model_fields.items()}
        spec = ", ".join(f"'{n}': '{t}'" for n, t in columns.items())
        con.execute(
            f"CREATE TABLE {table} AS SELECT * FROM read_json(?, format = 'newline_delimited', "
            f"compression = 'gzip', columns = {{{spec}}})",
            [[str(p) for p in paths]],
        )
    return con.execute("""
        SELECT count(DISTINCT passage_sha256) FROM eightk_queue
        WHERE passage_sha256 NOT IN (SELECT passage_sha256 FROM eightk_runs WHERE status = 'ok')""").fetchone()[
        0
    ]


def has_eightk(con: duckdb.DuckDBPyConnection) -> bool:
    return bool(con.execute("SELECT 1 FROM duckdb_tables() WHERE table_name = 'eightk_records'").fetchone())
