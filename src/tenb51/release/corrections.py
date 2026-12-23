"""User corrections, applied as an overrides layer on top of the extracted data.

Corrections live in the repository, not in the database, so they survive
re-extraction: every release re-applies them to freshly built tables.

``data/corrections/corrections.csv`` columns:

    correction_id  unique ID, for example C0001
    status         accepted | pending | rejected (only accepted rows are applied)
    table          plans | trades (for other_trades too) | filings | plan_trade_links | insiders | insider_companies | footnote_plans
    key            primary-key value; composite keys joined with "|"
    field          column to change, or __delete__ to drop the row
    old_value      value the reporter saw (optional; used to detect stale corrections)
    new_value      replacement value (empty means NULL)
    reason         short explanation
    evidence_url   link to the filing text that supports the fix
    reported_by    GitHub handle or name, as the reporter wished to be credited
    issue          GitHub issue number

Missing rows (for example a plan the extractor never found) go in
``data/corrections/additions/<table>.csv`` with the table's release columns;
they are loaded with ``extraction_method = 'manual'``.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path

import duckdb

from .public_schema import TABLES

DELETE = "__delete__"
CORRECTION_COLUMNS = (
    "correction_id",
    "status",
    "table",
    "key",
    "field",
    "old_value",
    "new_value",
    "reason",
    "evidence_url",
    "reported_by",
    "issue",
)
# Columns a correction may not set directly: they are derived by the builder.
PROTECTED = {"is_llm_extracted", "corrected", "correction_ids", "plan_outcome"}


@dataclass
class Correction:
    correction_id: str
    status: str
    table: str
    key: str
    field: str
    old_value: str
    new_value: str
    reason: str = ""
    evidence_url: str = ""
    reported_by: str = ""
    issue: str = ""


@dataclass
class CorrectionReport:
    applied: list[str]
    already_applied: list[str]
    stale: list[tuple[str, str]]  # (id, why)
    missing_row: list[str]
    additions: dict[str, int]

    def as_dict(self) -> dict:
        return {
            "applied": self.applied,
            "already_applied": self.already_applied,
            "stale": [{"correction_id": c, "reason": r} for c, r in self.stale],
            "missing_row": self.missing_row,
            "additions": self.additions,
        }


class CorrectionError(ValueError):
    pass


def load_corrections(path: Path) -> list[Correction]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        missing = set(CORRECTION_COLUMNS[:7]) - set(reader.fieldnames or [])
        if missing:
            raise CorrectionError(f"{path}: missing columns {sorted(missing)}")
        out = [Correction(**{k: (row.get(k) or "").strip() for k in CORRECTION_COLUMNS}) for row in reader]
    seen: set[str] = set()
    for c in out:
        if c.table == "other_trades":  # split off after corrections, by the corrected values
            c.table = "trades"
        if not c.correction_id:
            raise CorrectionError(f"{path}: a row has no correction_id")
        if c.correction_id in seen:
            raise CorrectionError(f"{path}: duplicate correction_id {c.correction_id}")
        seen.add(c.correction_id)
        if c.status not in {"accepted", "pending", "rejected"}:
            raise CorrectionError(f"{c.correction_id}: status must be accepted, pending or rejected")
        if c.table not in TABLES:
            raise CorrectionError(f"{c.correction_id}: unknown table {c.table!r}")
        table = TABLES[c.table]
        if c.field != DELETE:
            if c.field not in table.column_names:
                raise CorrectionError(f"{c.correction_id}: unknown column {c.table}.{c.field}")
            if c.field in PROTECTED or c.field in table.primary_key:
                raise CorrectionError(f"{c.correction_id}: {c.field} cannot be corrected directly")
        if len(c.key.split("|")) != len(table.primary_key):
            raise CorrectionError(
                f"{c.correction_id}: key must have {len(table.primary_key)} part(s) for {c.table}"
            )
    return out


def _key_clause(table_name: str) -> str:
    pk = TABLES[table_name].primary_key
    return " AND ".join(f'CAST("{col}" AS VARCHAR) = ?' for col in pk)


def _has_column(con: duckdb.DuckDBPyConnection, table: str, column: str) -> bool:
    return column in [r[0] for r in con.execute(f'DESCRIBE "{table}"').fetchall()]


def apply_corrections(
    con: duckdb.DuckDBPyConnection,
    corrections_dir: Path,
    tables: set[str] | None = None,
    report: CorrectionReport | None = None,
) -> CorrectionReport:
    """Apply accepted corrections and additions for ``tables`` (default all) in ``con``.

    Tables must already have the release columns (see ``build.stage_tables``).
    """
    report = report or CorrectionReport([], [], [], [], {})
    tables = set(TABLES) if tables is None else tables

    additions_dir = corrections_dir / "additions"
    if additions_dir.is_dir():
        for csv_path in sorted(additions_dir.glob("*.csv")):
            name = csv_path.stem
            if name not in TABLES:
                raise CorrectionError(f"{csv_path}: no release table named {name}")
            if name == "other_trades":
                raise CorrectionError(
                    f"{csv_path}: put the rows in trades.csv; the build decides which file they go to"
                )
            if name not in tables:
                continue
            report.additions[name] = _load_additions(con, name, csv_path)

    for c in load_corrections(corrections_dir / "corrections.csv"):
        if c.status != "accepted" or c.table not in tables:
            continue
        where = _key_clause(c.table)
        params = c.key.split("|")
        if c.field == DELETE:
            n = con.execute(f'SELECT count(*) FROM "{c.table}" WHERE {where}', params).fetchone()[0]
            if n == 0:
                report.missing_row.append(c.correction_id)
                continue
            con.execute(f'DELETE FROM "{c.table}" WHERE {where}', params)
            report.applied.append(c.correction_id)
            continue

        row = con.execute(
            f'SELECT CAST("{c.field}" AS VARCHAR) FROM "{c.table}" WHERE {where}', params
        ).fetchone()
        if row is None:
            report.missing_row.append(c.correction_id)
            continue
        current = row[0] or ""
        if same_value(current, c.new_value, TABLES[c.table].column(c.field).type):
            report.already_applied.append(c.correction_id)
            _mark(con, c, where, params)
            continue
        if c.old_value and not same_value(current, c.old_value, TABLES[c.table].column(c.field).type):
            report.stale.append((c.correction_id, f"expected {c.old_value!r}, found {current!r}"))
            continue
        col_type = TABLES[c.table].column(c.field).type
        con.execute(
            f'UPDATE "{c.table}" SET "{c.field}" = CAST(? AS {_sql_type(col_type)}) WHERE {where}',
            [c.new_value or None, *params],
        )
        _mark(con, c, where, params)
        report.applied.append(c.correction_id)
    return report


def _mark(con, c: Correction, where: str, params: list[str]) -> None:
    if not _has_column(con, c.table, "corrected"):
        return
    con.execute(
        f'''UPDATE "{c.table}" SET corrected = TRUE,
            correction_ids = CASE
              WHEN correction_ids IS NULL OR correction_ids = '' THEN ?
              WHEN list_contains(string_split(correction_ids, ';'), ?) THEN correction_ids
              ELSE correction_ids || ';' || ? END
            WHERE {where}''',
        [c.correction_id, c.correction_id, c.correction_id, *params],
    )


def _sql_type(t: str) -> str:
    from .public_schema import DUCKDB_TYPES

    return DUCKDB_TYPES[t]


def same_value(a: str, b: str, col_type: str) -> bool:
    a, b = (a or "").strip(), (b or "").strip()
    if col_type == "boolean":
        return (
            a.lower() in {"true", "1", "t", "yes"}
            and b.lower() in {"true", "1", "t", "yes"}
            or (a.lower() in {"false", "0", "f", "no", ""} and b.lower() in {"false", "0", "f", "no", ""})
        )
    if col_type in {"number", "integer"} and a and b:
        try:
            return float(a) == float(b)
        except ValueError:
            return False
    return a == b


def _load_additions(con: duckdb.DuckDBPyConnection, table_name: str, csv_path: Path) -> int:
    from .public_schema import DUCKDB_TYPES

    table = TABLES[table_name]
    with csv_path.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        return 0
    unknown = set(rows[0]) - set(table.column_names)
    if unknown:
        raise CorrectionError(f"{csv_path}: unknown columns {sorted(unknown)}")
    cols = table.column_names
    has_prov = "extraction_method" in cols
    placeholders = ", ".join(f"CAST(? AS {DUCKDB_TYPES[table.column(c).type]})" for c in cols)
    for r in rows:
        values = {c: (r.get(c) or None) for c in cols}
        if has_prov:
            values.update(
                extraction_method="manual",
                is_llm_extracted="false",
                needs_review=values.get("needs_review") or "false",
                **(
                    {"intended_only": values.get("intended_only") or "false"} if table_name == "plans" else {}
                ),
                corrected="true",
                confidence=values.get("confidence") or "1.0",
            )
        for pk in table.primary_key:
            if not values.get(pk):
                raise CorrectionError(f"{csv_path}: a row is missing primary key {pk}")
        con.execute(
            f'INSERT INTO "{table_name}" ({", ".join(chr(34) + c + chr(34) for c in cols)}) VALUES ({placeholders})',
            [values[c] for c in cols],
        )
    return len(rows)
