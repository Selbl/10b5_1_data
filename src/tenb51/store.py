"""DuckDB warehouse: one table per model in ``schema.ALL_MODELS``.

Tables are created from the Pydantic models, so the schema module stays the
single source of truth. Writes are upserts on each table's natural key, which
keeps every pipeline step idempotent.
"""

from __future__ import annotations

import logging
import tempfile
import types
import typing
from collections.abc import Iterable, Sequence
from datetime import date, datetime
from enum import Enum
from pathlib import Path

import duckdb
from pydantic import BaseModel

from tenb51.schema import ALL_MODELS

log = logging.getLogger(__name__)

BULK_ROWS = 1000  # from this many rows on, an upsert is one DELETE and one INSERT

KEYS: dict[str, tuple[str, ...]] = {
    "filings": ("accession",),
    "insiders": ("insider_id",),
    "llm_queue": ("accession", "section", "passage_sha256"),
    "plan_records": (
        "accession",
        "extraction_method",
        "insider_name",
        "action",
        "plan_date",
        "xbrl_member",
        "passage_sha256",
        "llm_model",
        "llm_prompt_version",
    ),
    "llm_runs": ("accession", "passage_sha256", "llm_provider", "llm_model", "llm_prompt_version"),
    "plans": ("plan_id", "accession", "action"),
    "trades": ("accession", "row_key"),
    "plan_trade_links": ("plan_id", "trade_accession", "trade_row_key"),
    "state": ("key",),
}


def _sql_type(annotation: typing.Any) -> str:
    origin = typing.get_origin(annotation)
    if origin in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        return _sql_type(args[0])
    if origin is list:
        return _sql_type(typing.get_args(annotation)[0]) + "[]"
    if isinstance(annotation, type):
        if issubclass(annotation, bool):
            return "BOOLEAN"
        if issubclass(annotation, Enum) or issubclass(annotation, str):
            return "VARCHAR"
        if issubclass(annotation, int):
            return "BIGINT"
        if issubclass(annotation, float):
            return "DOUBLE"
        if issubclass(annotation, datetime):
            return "TIMESTAMP"
        if issubclass(annotation, date):
            return "DATE"
    raise TypeError(f"no SQL type for {annotation!r}")


def ddl(table: str, model: type[BaseModel]) -> str:
    cols = [f'"{name}" {_sql_type(f.annotation)}' for name, f in model.model_fields.items()]
    return f'CREATE TABLE IF NOT EXISTS "{table}" ({", ".join(cols)})'


class Store:
    def __init__(self, path: str | Path = ":memory:"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.con = duckdb.connect(str(path))
        for table, model in ALL_MODELS.items():
            self.con.execute(ddl(table, model))
        self.con.execute('CREATE TABLE IF NOT EXISTS "state" ("key" VARCHAR, "value" VARCHAR)')

    def close(self) -> None:
        self.con.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ writes

    def upsert(self, table: str, rows: Iterable[BaseModel]) -> int:
        model = ALL_MODELS[table]
        cols = list(model.model_fields)
        rows = list(rows)
        # not for tables with a timestamp: JSON and parameters treat time zones differently
        if len(rows) >= BULK_ROWS and "TIMESTAMP" not in ddl(table, model):
            try:
                return self._upsert_bulk(table, rows)
            except duckdb.Error as e:
                log.warning("bulk write to %s failed (%s); writing row by row", table, e)
        records = [r.model_dump(mode="python") for r in rows]
        if not records:
            return 0
        keys = KEYS[table]
        # delete-then-insert keeps this portable and handles NULLs in keys
        self.con.execute("BEGIN")
        try:
            cond = " AND ".join(f'"{k}" IS NOT DISTINCT FROM ?' for k in keys)
            self.con.executemany(
                f'DELETE FROM "{table}" WHERE {cond}', [[r[k] for k in keys] for r in records]
            )
            placeholders = ", ".join("?" for _ in cols)
            quoted = ", ".join(f'"{c}"' for c in cols)
            self.con.executemany(
                f'INSERT INTO "{table}" ({quoted}) VALUES ({placeholders})',
                [[r[c] for c in cols] for r in records],
            )
            self.con.execute("COMMIT")
        except Exception:
            self.con.execute("ROLLBACK")
            raise
        return len(records)

    def _upsert_bulk(self, table: str, rows: list[BaseModel]) -> int:
        """Same result as the row-by-row upsert, but the table is scanned once, not once per row."""
        model = ALL_MODELS[table]
        types_ = ", ".join(f"'{n}': '{_sql_type(f.annotation)}'" for n, f in model.model_fields.items())
        cols = ", ".join(f'"{n}"' for n in model.model_fields)
        match = " AND ".join(f't."{k}" IS NOT DISTINCT FROM i."{k}"' for k in KEYS[table])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rows.jsonl"
            with open(path, "w", encoding="utf-8") as fh:
                fh.writelines(r.model_dump_json() + "\n" for r in rows)
            self.con.execute(
                "CREATE OR REPLACE TEMP TABLE incoming AS SELECT * FROM "
                f"read_json(?, format = 'newline_delimited', columns = {{{types_}}})",
                [str(path)],
            )
        try:
            self.con.execute("BEGIN")
            try:
                self.con.execute(
                    f'DELETE FROM "{table}" AS t WHERE EXISTS (SELECT 1 FROM incoming AS i WHERE {match})'
                )
                self.con.execute(f'INSERT INTO "{table}" ({cols}) SELECT {cols} FROM incoming')
                self.con.execute("COMMIT")
            except Exception:
                self.con.execute("ROLLBACK")
                raise
        finally:
            self.con.execute("DROP TABLE IF EXISTS incoming")
        return len(rows)

    def set_state(self, key: str, value: str) -> None:
        self.con.execute('DELETE FROM "state" WHERE "key" = ?', [key])
        self.con.execute('INSERT INTO "state" VALUES (?, ?)', [key, value])

    def get_state(self, key: str, default: str | None = None) -> str | None:
        row = self.con.execute('SELECT "value" FROM "state" WHERE "key" = ?', [key]).fetchone()
        return row[0] if row else default

    def state_keys(self, prefix: str) -> list[str]:
        rows = self.con.execute('SELECT "key" FROM "state" WHERE starts_with("key", ?)', [prefix]).fetchall()
        return sorted(r[0] for r in rows)

    # ------------------------------------------------------------------- reads

    def read(self, table: str, where: str = "", params: Sequence[object] = ()) -> list[BaseModel]:
        model = ALL_MODELS[table]
        cur = self.con.execute(f'SELECT * FROM "{table}" {("WHERE " + where) if where else ""}', list(params))
        names = [d[0] for d in cur.description]
        return [model.model_validate(dict(zip(names, row, strict=True))) for row in cur.fetchall()]

    def count(self, table: str) -> int:
        return self.con.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]

    def delete_accessions(self, table: str, accessions: Iterable[str]) -> None:
        """Drop every row of these filings, so a fuller source can replace them."""
        accs = sorted(set(accessions))
        if accs:
            self.con.execute(f'DELETE FROM "{table}" WHERE accession IN (SELECT unnest(?))', [accs])

    def has_accession(self, table: str, accession: str) -> bool:
        return bool(
            self.con.execute(f'SELECT 1 FROM "{table}" WHERE accession = ? LIMIT 1', [accession]).fetchone()
        )
