"""Bring the plans of insiders' trusts and companies into a release build.

``scripts/recover_trust_plans.py`` writes them to one file. Each line is a plan record with the
insider in ``insider_name`` and ``owner_cik``, and the trust or company in ``held_by``.
"""

from __future__ import annotations

from pathlib import Path

import duckdb

from tenb51.schema import PlanRecord
from tenb51.store import _sql_type


def load_trusts(con: duckdb.DuckDBPyConnection, path: Path) -> int:
    if not Path(path).exists():
        raise FileNotFoundError(f"no recovered trust plans at {path}; run scripts/recover_trust_plans.py")
    columns = {n: _sql_type(f.annotation) for n, f in PlanRecord.model_fields.items()}
    columns |= {"held_by": "VARCHAR", "owner_cik": "BIGINT", "section": "VARCHAR"}
    spec = ", ".join(f"'{n}': '{t}'" for n, t in columns.items())
    con.execute(
        f"CREATE TABLE trust_records AS SELECT * FROM read_json(?, format = 'newline_delimited', "
        f"compression = 'gzip', columns = {{{spec}}})",
        [str(path)],
    )
    return con.execute("SELECT count(*) FROM trust_records").fetchone()[0]


def has_trusts(con: duckdb.DuckDBPyConnection) -> bool:
    return bool(con.execute("SELECT 1 FROM duckdb_tables() WHERE table_name = 'trust_records'").fetchone())
