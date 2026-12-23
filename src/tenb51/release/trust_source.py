"""Bring the plans of insiders' trusts and companies into a release build.

``scripts/recover_trust_plans.py`` writes them to one file. Each line is a plan record with the
insider in ``insider_name`` and ``owner_cik``, and the trust or company in ``held_by``.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import duckdb

from tenb51.schema import PlanRecord
from tenb51.store import _sql_type


def load_trusts(con: duckdb.DuckDBPyConnection, paths: Path | Sequence[Path]) -> int:
    """``paths``: one file per model, best first. A passage's plans come from the first that has any."""
    paths = [Path(p) for p in ([paths] if isinstance(paths, (str, Path)) else paths)]
    for path in paths:
        if not path.exists():
            raise FileNotFoundError(f"no recovered trust plans at {path}; run scripts/recover_trust_plans.py")
    columns = {n: _sql_type(f.annotation) for n, f in PlanRecord.model_fields.items()}
    columns |= {"held_by": "VARCHAR", "owner_cik": "BIGINT", "section": "VARCHAR"}
    spec = ", ".join(f"'{n}': '{t}'" for n, t in columns.items())
    for n, path in enumerate(paths):
        read = f"SELECT * FROM read_json(?, format = 'newline_delimited', compression = 'gzip', columns = {{{spec}}})"
        if n == 0:
            con.execute(f"CREATE TABLE trust_records AS {read}", [str(path)])
        else:
            con.execute(
                f"INSERT INTO trust_records SELECT * FROM ({read}) n WHERE NOT EXISTS (SELECT 1 FROM trust_records t "
                "WHERE t.accession = n.accession AND t.passage_sha256 = n.passage_sha256)",
                [str(path)],
            )
    return con.execute("SELECT count(*) FROM trust_records").fetchone()[0]


def has_trusts(con: duckdb.DuckDBPyConnection) -> bool:
    return bool(con.execute("SELECT 1 FROM duckdb_tables() WHERE table_name = 'trust_records'").fetchone())
