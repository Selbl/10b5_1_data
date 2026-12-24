"""Build a frozen, versioned dataset release from the pipeline database.

Input: the pipeline warehouse (``data/warehouse.duckdb``), with one table per
``tenb51.schema.ALL_MODELS`` key. ``reconcile.py`` turns its rows into the
public tables of ``public_schema``; this module fills derived columns
(``source_url`` when absent, ``is_llm_extracted``), applies user corrections,
validates, and writes the files.

Output, under ``<out>/<version>/``::

    plans.parquet  plans.csv.gz   ... one pair per table
    datapackage.json              Frictionless descriptor with the schema
    DATA_DICTIONARY.md            human-readable column reference
    RELEASE_NOTES.md              counts, LLM share, review flags, corrections
    extraction_*.parquet          the passages the language model read and what it answered
    manifest.json                 version, schema version, sha256 and row counts
    corrections_applied.csv       the accepted corrections used in this build
    LICENSE-DATA.md, CITATION.cff copied from the repository
"""

from __future__ import annotations

import csv
import datetime as dt
import gzip
import hashlib
import json
import re
import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import duckdb

from . import corrections as corr
from .dictionary import render_data_dictionary
from .eightk_source import has_eightk, load_eightk
from .public_schema import EDGAR_ARCHIVE, RELEASE_SCHEMA_VERSION, TABLES, Table
from .reconcile import (
    ReconcileStats,
    _wh_tables,
    build_dependents,
    count_filing_events,
    reconcile,
    split_trades,
)
from .trust_source import load_trusts

VERSION_RE = re.compile(r"^v(\d{4})\.(0[1-9]|1[0-2])(?:\.(\d+))?$")
DATASET_NAME = "10b5-1-plans"
DATASET_TITLE = "Rule 10b5-1 Plan Disclosures and Insider Trades (EDGAR)"
LICENSE = {
    "name": "CC-BY-4.0",
    "path": "https://creativecommons.org/licenses/by/4.0/",
    "title": "Creative Commons Attribution 4.0",
}


class ReleaseError(RuntimeError):
    pass


@dataclass
class ReleaseResult:
    version: str
    out_dir: Path
    row_counts: dict[str, int]
    problems: list[str]


def default_version(today: dt.date | None = None) -> str:
    today = today or dt.date.today()
    return f"v{today:%Y.%m}"


def check_version(version: str) -> None:
    if not VERSION_RE.match(version):
        raise ReleaseError(f"release version must look like vYYYY.MM or vYYYY.MM.N, got {version!r}")


# ---------------------------------------------------------------- staging


def _edgar_url_sql(accession_col: str, cik_col: str) -> str:
    """EDGAR filing index URL from an accession and a CIK, in SQL."""
    return (
        f"'{EDGAR_ARCHIVE}/' || CAST(CAST({cik_col} AS BIGINT) AS VARCHAR) || '/' "
        f"|| replace({accession_col}, '-', '') || '/' || {accession_col} || '-index.htm'"
    )


_URL_SOURCES = {
    "filings": ("accession", "issuer_cik"),
    "plans": ("filing_accession", "issuer_cik"),
    "trades": ("accession", "issuer_cik"),
}


CORE = {"plans", "trades"}


def stage_tables(
    con: duckdb.DuckDBPyConnection, corrections_dir: Path
) -> tuple[ReconcileStats, corr.CorrectionReport]:
    """Create the release tables in ``main`` from the warehouse attached as ``wh``.

    Order matters: corrections to plans and trades apply before links and
    insiders are derived, so a deleted or added plan is reflected everywhere. Corrections to
    filings come last, once the 8-Ks and Form 4s behind the plans are in.
    """
    fixes = corr.load_corrections(corrections_dir / "corrections.csv")
    stats = reconcile(con, fixes)
    for name in CORE:
        _derive(con, TABLES[name])
    report = corr.apply_corrections(con, corrections_dir, CORE)
    # These went in before the plans got their IDs: the table already had the values, or no longer has the row.
    early = [c for c in (*report.already_applied, *report.missing_row) if c in stats.corrected_early]
    report.applied = sorted([*report.applied, *early])
    report.already_applied = [c for c in report.already_applied if c not in stats.corrected_early]
    report.missing_row = [c for c in report.missing_row if c not in stats.corrected_early]
    build_dependents(
        con, after_links=lambda: corr.apply_corrections(con, corrections_dir, {"plan_trade_links"}, report)
    )
    _derive(con, TABLES["filings"])
    corr.apply_corrections(
        con, corrections_dir, {"filings", "insiders", "insider_companies", "footnote_plans"}, report
    )
    count_filing_events(con)
    split_trades(con)
    return stats, report


def _derive(con: duckdb.DuckDBPyConnection, table: Table) -> None:
    cols = set(table.column_names)
    name = table.name
    if "source_url" in cols and name in _URL_SOURCES:
        acc, cik = _URL_SOURCES[name]
        con.execute(
            f'UPDATE "{name}" SET source_url = {_edgar_url_sql(acc, cik)} '
            # the bulk Form 4 rows carry the link of the SEC's quarterly zip, not of the filing
            f"WHERE (source_url IS NULL OR source_url = '' OR source_url LIKE '%.zip') AND {acc} IS NOT NULL AND {cik} IS NOT NULL"
        )
    if "is_llm_extracted" in cols:
        con.execute(f'''UPDATE "{name}" SET is_llm_extracted = (coalesce(extraction_method, '') = 'llm')''')
    if "needs_review" in cols:
        con.execute(f'UPDATE "{name}" SET needs_review = coalesce(needs_review, FALSE)')
        if "xbrl_llm_agree" in cols:
            con.execute(
                f'UPDATE "{name}" SET needs_review = TRUE WHERE xbrl_llm_agree = FALSE AND NOT coalesce(corrected, FALSE)'
            )
    if "review_reason" in cols:  # a reviewed correction may clear the flag
        con.execute(f'UPDATE "{name}" SET review_reason = NULL WHERE NOT needs_review')
    if "confidence" in cols:
        con.execute(
            f'UPDATE "{name}" SET confidence = 1.0 WHERE confidence IS NULL '
            f"AND extraction_method IN ('xbrl', 'form4_xml', 'manual')"
        )
    if "corrected" in cols:
        con.execute(f'UPDATE "{name}" SET corrected = coalesce(corrected, FALSE)')


# ---------------------------------------------------------------- checks


def validate(con: duckdb.DuckDBPyConnection) -> list[str]:
    """Return a list of blocking errors. An empty list means the release can ship."""
    errors: list[str] = []
    for name, table in TABLES.items():
        n = con.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
        if n == 0:
            continue
        pk = ", ".join(f'"{c}"' for c in table.primary_key)
        dup = con.execute(
            f'SELECT count(*) FROM (SELECT {pk} FROM "{name}" GROUP BY {pk} HAVING count(*) > 1)'
        ).fetchone()[0]
        if dup:
            errors.append(f"{name}: {dup} duplicate primary key value(s) on ({pk})")
        for c in table.columns:
            if c.required:
                nulls = con.execute(f'SELECT count(*) FROM "{name}" WHERE "{c.name}" IS NULL').fetchone()[0]
                if nulls:
                    errors.append(f"{name}.{c.name}: {nulls} empty value(s) in a required column")
            if c.enum:
                allowed = ", ".join("'" + v + "'" for v in c.enum)
                bad = con.execute(
                    f'SELECT count(*) FROM "{name}" WHERE "{c.name}" IS NOT NULL AND "{c.name}" NOT IN ({allowed})'
                ).fetchone()[0]
                if bad:
                    errors.append(f"{name}.{c.name}: {bad} value(s) outside {list(c.enum)}")
        if "source_url" in table.column_names:
            bad = con.execute(
                f"SELECT count(*) FROM \"{name}\" WHERE source_url NOT LIKE 'https://www.sec.gov/%'"
            ).fetchone()[0]
            if bad:
                errors.append(f"{name}.source_url: {bad} link(s) not on www.sec.gov")
        if "is_llm_extracted" in table.column_names:
            bad = con.execute(
                f'SELECT count(*) FROM "{name}" WHERE is_llm_extracted AND '
                f"(llm_model IS NULL OR llm_model = '' OR llm_prompt_version IS NULL OR llm_prompt_version = '')"
            ).fetchone()[0]
            if bad:
                errors.append(f"{name}: {bad} LLM-extracted row(s) without llm_model or llm_prompt_version")
        for col, ref_table, ref_col in table.foreign_keys:
            if con.execute(f'SELECT count(*) FROM "{ref_table}"').fetchone()[0] == 0:
                continue
            orphans = con.execute(
                f'SELECT count(*) FROM "{name}" a WHERE a."{col}" IS NOT NULL AND NOT EXISTS '
                f'(SELECT 1 FROM "{ref_table}" b WHERE b."{ref_col}" = a."{col}")'
            ).fetchone()[0]
            if orphans:
                errors.append(f"{name}.{col}: {orphans} value(s) with no match in {ref_table}.{ref_col}")
    if con.execute("SELECT count(*) FROM plans").fetchone()[0]:
        bad = con.execute(
            "SELECT count(*) FROM plans WHERE action_date IS NOT NULL AND plan_end_date IS NOT NULL "
            "AND plan_end_date < action_date AND action = 'adopted'"
        ).fetchone()[0]
        if bad:
            errors.append(f"plans: {bad} adoption(s) whose plan_end_date is before action_date")
    return errors


# ---------------------------------------------------------------- writing


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _order_by(table: Table) -> str:
    return ", ".join(f'"{c}"' for c in table.primary_key)


def _same_table(con: duckdb.DuckDBPyConnection, a: Path, b: Path) -> bool:
    """Whether two Parquet files hold the same columns, types and rows."""
    x, y = (f"read_parquet('{p.as_posix()}')" for p in (a, b))
    if (
        con.execute(f"DESCRIBE SELECT * FROM {x}").fetchall()
        != con.execute(f"DESCRIBE SELECT * FROM {y}").fetchall()
    ):
        return False
    differ = f"SELECT 1 FROM (SELECT * FROM {x} EXCEPT ALL SELECT * FROM {y}) LIMIT 1"
    counts = con.execute(f"SELECT (SELECT count(*) FROM {x}) = (SELECT count(*) FROM {y})").fetchone()[0]
    return counts and con.execute(differ).fetchone() is None


def write_tables(con: duckdb.DuckDBPyConnection, out: Path, like: Path | None = None) -> dict[str, dict]:
    """Write every table. A table that is the same in the release folder ``like`` keeps that Parquet file.

    DuckDB can split the same rows into row groups differently from one run to the next, so without this
    an unchanged table would get a new checksum and would have to be uploaded again.
    """
    files: dict[str, dict] = {}
    for name, table in TABLES.items():
        pq = out / f"{name}.parquet"
        csv_plain = out / f"{name}.csv"
        order = _order_by(table)
        con.execute(
            f"COPY (SELECT * FROM \"{name}\" ORDER BY {order}) TO '{pq.as_posix()}' "
            f"(FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 100000)"
        )
        con.execute(
            f"COPY (SELECT * FROM \"{name}\" ORDER BY {order}) TO '{csv_plain.as_posix()}' "
            f"(HEADER, DELIMITER ',', DATEFORMAT '%Y-%m-%d')"
        )
        # Gzip ourselves with mtime=0 so identical data gives identical bytes.
        gz = out / f"{name}.csv.gz"
        with csv_plain.open("rb") as src, gz.open("wb") as raw:
            with gzip.GzipFile(filename=f"{name}.csv", mode="wb", fileobj=raw, mtime=0) as dst:
                shutil.copyfileobj(src, dst)
        csv_plain.unlink()
        old_gz, old_pq = (like / gz.name, like / pq.name) if like else (None, None)
        if like and old_gz.exists() and old_pq.exists() and _sha256(old_gz) == _sha256(gz):
            if _same_table(con, old_pq, pq):
                shutil.copyfile(old_pq, pq)
        rows = con.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
        files[name] = {
            "rows": rows,
            "parquet": {"path": pq.name, "bytes": pq.stat().st_size, "sha256": _sha256(pq)},
            "csv_gz": {"path": gz.name, "bytes": gz.stat().st_size, "sha256": _sha256(gz)},
        }
    return files


# What the language model was given and what it answered, straight from the warehouse, so a
# reader can check any extracted row without running a model. File name -> warehouse table.
EXTRACTION_FILES = {
    "extraction_passages": "llm_queue",
    "extraction_runs": "llm_runs",
    "extraction_records": "plan_records",
}
# The 8-K routine's rows of the same three kinds, when the release includes them.
EIGHTK_EXTRACTION = {
    "extraction_passages": "eightk_queue",
    "extraction_runs": "eightk_runs",
    "extraction_records": "eightk_records",
}


def write_extraction(con: duckdb.DuckDBPyConnection, out: Path) -> dict[str, dict]:
    """The passages, the model's runs over them, and every record read, before reconciliation."""
    files: dict[str, dict] = {}
    for name, table in EXTRACTION_FILES.items():
        sources = [f"SELECT * FROM wh.{table}"] if table in _wh_tables(con) else []
        if has_eightk(con):
            sources.append(f"SELECT * FROM {EIGHTK_EXTRACTION[name]}")
        if not sources:
            continue
        rows = " UNION ALL BY NAME ".join(sources)
        path = out / f"{name}.parquet"
        con.execute(
            f"COPY (SELECT * FROM ({rows}) ORDER BY ALL) "
            f"TO '{path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 100000)"
        )
        files[name] = {
            "rows": con.execute(f"SELECT count(*) FROM ({rows})").fetchone()[0],
            "path": path.name,
            "bytes": path.stat().st_size,
            "sha256": _sha256(path),
        }
    return files


def datapackage(version: str, files: dict[str, dict], released: str) -> dict:
    resources = []
    for name, table in TABLES.items():
        fields = []
        for c in table.columns:
            f = {"name": c.name, "type": c.type, "description": c.description}
            constraints = {}
            if c.required:
                constraints["required"] = True
            if c.enum:
                constraints["enum"] = list(c.enum)
            if constraints:
                f["constraints"] = constraints
            fields.append(f)
        schema: dict = {"fields": fields, "primaryKey": list(table.primary_key)}
        if table.foreign_keys:
            schema["foreignKeys"] = [
                {"fields": col, "reference": {"resource": ref, "fields": ref_col}}
                for col, ref, ref_col in table.foreign_keys
            ]
        resources.append(
            {
                "name": name,
                "path": files[name]["csv_gz"]["path"],
                "format": "csv",
                "compression": "gz",
                "mediatype": "text/csv",
                "encoding": "utf-8",
                "description": table.description,
                "hash": f"sha256:{files[name]['csv_gz']['sha256']}",
                "bytes": files[name]["csv_gz"]["bytes"],
                "schema": schema,
                "x_parquet": files[name]["parquet"],
                "x_rows": files[name]["rows"],
            }
        )
    return {
        "profile": "data-package",
        "name": DATASET_NAME,
        "title": DATASET_TITLE,
        "version": version.lstrip("v"),
        "x_schema_version": RELEASE_SCHEMA_VERSION,
        "created": released,
        "licenses": [LICENSE],
        "sources": [{"title": "SEC EDGAR", "path": "https://www.sec.gov/edgar"}],
        "resources": resources,
    }


def release_stats(con: duckdb.DuckDBPyConnection) -> dict:
    s: dict = {}
    for name in ("plans", "trades", "other_trades"):
        row = con.execute(
            f"SELECT count(*), count(*) FILTER (WHERE is_llm_extracted), "
            f'count(*) FILTER (WHERE needs_review), count(*) FILTER (WHERE corrected) FROM "{name}"'
        ).fetchone()
        s[name] = dict(zip(("rows", "llm_rows", "needs_review", "corrected"), row, strict=True))
    s["plans_by_year"] = con.execute(
        "SELECT year(filing_date) y, count(*) FROM plans GROUP BY y ORDER BY y"
    ).fetchall()
    s["plans_by_method"] = con.execute(
        "SELECT extraction_method, count(*) FROM plans GROUP BY 1 ORDER BY 2 DESC, 1"
    ).fetchall()
    s["llm_models"] = con.execute(
        "SELECT llm_provider, llm_model, llm_prompt_version, count(*) FROM plans "
        "WHERE is_llm_extracted GROUP BY ALL ORDER BY 4 DESC, 1, 2, 3"
    ).fetchall()
    s["plan_outcomes"] = con.execute(
        "SELECT plan_outcome, count(DISTINCT plan_id) FROM plans GROUP BY 1 ORDER BY 2 DESC, 1"
    ).fetchall()
    # Undated adoptions often repeat one plan, each with its own plan_id. At the least, all of an insider's at one
    # company are a single plan, or none that a dated adoption there does not already count.
    s["undated_plans"] = con.execute("""
        WITH a AS (SELECT plan_id, insider_id, issuer_cik, min(action_date) d, min(filing_date) f FROM plans
                   WHERE action = 'adopt' GROUP BY ALL),
             u AS (SELECT * FROM a WHERE d IS NULL)
        SELECT count(DISTINCT plan_id), count(DISTINCT (insider_id, issuer_cik)) FILTER (WHERE NOT EXISTS (
            SELECT 1 FROM a WHERE a.insider_id = u.insider_id AND a.issuer_cik = u.issuer_cik AND a.d <= u.f))
        FROM u""").fetchone()
    s["footnote_plans"] = con.execute(
        "SELECT count(*), count(*) FILTER (WHERE plan_id IS NULL) FROM footnote_plans"
    ).fetchone()
    s["filings_by_form"] = con.execute(
        "SELECT split_part(form, '/', 1) f, count(*) FROM filings GROUP BY f ORDER BY f"
    ).fetchall()
    s["last_form4"] = con.execute(
        "SELECT max(d) FROM (SELECT max(filing_date) d FROM trades UNION ALL SELECT max(filing_date) FROM other_trades)"
    ).fetchone()[0]
    s["filing_date_range"] = con.execute(
        "SELECT min(filing_date), max(filing_date) FROM filings WHERE form LIKE '10-%'"
    ).fetchone()
    return s


def render_release_notes(
    version: str,
    released: str,
    stats: dict,
    report: corr.CorrectionReport,
    warnings: list[str],
    scoreboard: str | None,
    rstats: ReconcileStats | None = None,
) -> str:
    p, t, o = stats["plans"], stats["trades"], stats["other_trades"]
    lo, hi = stats["filing_date_range"]
    lines = [
        f"# Release {version}",
        "",
        f"Released {released}. Schema version {RELEASE_SCHEMA_VERSION}. Data licensed CC BY 4.0.",
        "",
        "## Contents",
        "",
        "| Table | Rows | LLM-extracted | Flagged for review | Corrected |",
        "|---|---:|---:|---:|---:|",
        f"| plans | {p['rows']:,} | {p['llm_rows']:,} | {p['needs_review']:,} | {p['corrected']:,} |",
        f"| trades | {t['rows']:,} | {t['llm_rows']:,} | {t['needs_review']:,} | {t['corrected']:,} |",
        f"| other_trades | {o['rows']:,} | {o['llm_rows']:,} | {o['needs_review']:,} | {o['corrected']:,} |",
        "",
        "`trades` has the plan trades: linked to a plan, with a footnote about one, or on a Form 4 with the 10b5-1 "
        "box ticked. `other_trades` is optional and has every other Form 4 trade, with the same columns.",
        "",
        "`extraction_passages`, `extraction_runs` and `extraction_records` hold the passages the language "
        "model read and what it answered, before reconciliation (docs/reproduce.md).",
        "",
        f"10-K and 10-Q filings screened from {lo or 'n/a'} to {hi or 'n/a'}. Rows in `filings`: "
        + (", ".join(f"{n:,} {f}" for f, n in stats["filings_by_form"]) or "none")
        + ". 8-Ks and Form 4s are listed only where they report a plan or a trade under one.",
        "",
        f"Form 4 trades run to {stats['last_form4'] or 'n/a'} (filing date). A plan that ends later is `still_open` "
        "in `plan_outcome`, never `no_trades_seen`.",
        "",
        "### Plan events by filing year",
        "",
        "| Year | Events |",
        "|---|---:|",
        *[f"| {y} | {n:,} |" for y, n in stats["plans_by_year"]],
        "",
        "### Plan events by extraction method",
        "",
        "| Method | Events |",
        "|---|---:|",
        *[f"| {m} | {n:,} |" for m, n in stats["plans_by_method"]],
        "",
    ]
    lines += [
        "### Plans by outcome",
        "",
        "| Outcome (`plan_outcome`) | Plans |",
        "|---|---:|",
        *[f"| {o} | {n:,} |" for o, n in stats["plan_outcomes"]],
        "",
        f"Counted by plan (`plan_id`), not by row: the {stats['plans']['rows']:,} rows of `plans` are "
        f"{sum(n for _, n in stats['plan_outcomes']):,} plans, because a termination matched to its "
        "adoption shares that plan's `plan_id` and outcome.",
        "",
    ]
    n_plans, (undated, fewest) = sum(n for _, n in stats["plan_outcomes"]), stats["undated_plans"]
    if undated:
        lines += [
            f"That count is an upper bound. {undated:,} of these plans are adoptions with no date, and many repeat a "
            f"plan another filing reports. If all of a person's undated adoptions at one company are one plan, or one "
            f"already counted with a date, there are {n_plans - undated + fewest:,} plans. The true number is between "
            "the two. Use rows with an `action_date` to count adoptions.",
            "",
        ]
    if stats["footnote_plans"][0]:
        n, unmatched = stats["footnote_plans"]
        lines += [
            f"`footnote_plans` has {n:,} plan adoption dates read from Form 4 footnotes; {unmatched:,} match no "
            "plan in `plans` on the exact date.",
            "",
        ]
    if stats["llm_models"]:
        lines += [
            "### Models used for LLM-extracted rows",
            "",
            "| Provider | Model | Prompt version | Rows |",
            "|---|---|---|---:|",
            *[f"| {a} | {b} | {c} | {n:,} |" for a, b, c, n in stats["llm_models"]],
            "",
        ]
    if rstats:
        lines += [
            "## XBRL and LLM reconciliation",
            "",
            f"{rstats.matched:,} event(s) found by both XBRL tags and the LLM, {rstats.xbrl_only:,} by XBRL only, "
            f"{rstats.llm_only:,} by the LLM only; {rstats.disagreements:,} flagged for review because the two "
            f"readings differ or only one found the event. {rstats.superseded_filings:,} filing(s) superseded by an "
            f"amendment, {rstats.duplicate_events_dropped:,} repeated disclosure(s) folded into the first, "
            f"{rstats.possible_repeats:,} kept but marked as a possible repeat, "
            f"{rstats.terminations_matched:,} termination(s) matched to their adoption, "
            f"{rstats.plans_that_ran_out:,} plan(s) that had expired taken off the terminations, "
            f"{rstats.scheduled_ends_read:,} scheduled end(s) of terminated plans read from the filing and "
            f"{rstats.scheduled_ends_from_adoptions:,} taken from the plan's adoption, "
            f"{rstats.insiders_matched_to_cik:,} plan event(s) matched to a Form 4 reporting-owner CIK. "
            f"{rstats.trades_superseded:,} Form 4 row(s) superseded by a 4/A. "
            f"{rstats.eightk_plan_events:,} plan reading(s) came from Form 8-Ks; "
            f"{rstats.eightk_set_aside:,} more were left out as the company's own buyback. "
            f"{rstats.intended_only:,} event(s) are plans an insider only intended to adopt (`intended_only`). "
            f"{rstats.announcement_dates_cleared:,} plan date(s) were emptied because the text gives that date only "
            f"for the announcement; of these, {rstats.announcement_dates_confirmed:,} were given back because the "
            "insider's Form 4 footnotes give that date as the adoption date. "
            f"{rstats.surnames_completed:,} plan reading(s) with a bare surname got the insider's full name. "
            f"{rstats.group_names_flagged:,} event(s) name a group or an unnamed role rather than one insider "
            '(such as "certain of our executive officers"); they are kept and flagged for review. '
            f"{rstats.company_plans_dropped:,} reading(s) that name the company itself were left out as its own buyback. "
            f"{rstats.footnote_dates_from_rule:,} trade row(s) got the adoption date of their footnote from a fixed rule. "
            f"{rstats.announced_dates:,} event(s) have an `announced_date` and "
            f"{rstats.events_with_notes:,} have `notes`.",
            "",
            f"{rstats.non_rule_plans_left_out:,} row(s) on a trading arrangement that is not under Rule 10b5-1 were left "
            "out of `plans`, before trades were linked. `extraction_records` still has the readings.",
            "",
            f"Tags corrected from the text: {rstats.shares_rescaled:,} share count(s) tagged 1,000 or 1,000,000 times "
            f"too high; {rstats.double_tags_folded:,} plan(s) tagged both as Rule 10b5-1 and non-Rule kept once; "
            f"{rstats.types_from_text:,} plan type(s) taken from the text; "
            f"{rstats.modifications_from_text:,} tag(s) of an adoption or termination that the text calls a "
            f"modification; {rstats.scheduled_ends_tagged_as_terminations:,} scheduled end date(s) tagged as a "
            f"termination dropped; {rstats.names_from_text:,} name(s) taken from the text; "
            f"{rstats.empty_tags_dropped:,} tag(s) with only a name dropped. "
            f"{rstats.terminations_after_filing:,} tagged termination(s) dated after their filing are kept, flagged "
            f"for review, and do not make a plan count as terminated. {rstats.trust_plans:,} plan reading(s) in the "
            f"name of an insider's trust or company were added under the insider. "
            f"{rstats.footnote_dates_not_adoptions:,} trade(s) lost a footnote date that was a limit or an end "
            '("adopted prior to February 27, 2023"), not an adoption date.',
            "",
        ]
    if scoreboard:
        lines += ["## Extraction accuracy", "", scoreboard.strip(), ""]
    lines += [
        "## Corrections",
        "",
        f"{len(report.applied)} correction(s) applied, {len(report.already_applied)} already reflected in the "
        f"extracted data, {len(report.stale)} stale (not applied), {len(report.missing_row)} pointing at rows "
        "not in this release.",
    ]
    for name, n in report.additions.items():
        lines.append(f"{n} row(s) added by hand to {name}.")
    for cid, why in report.stale:
        lines.append(f"- {cid} not applied: {why}")
    if warnings:
        lines += ["", "## Build warnings", "", *[f"- {w}" for w in warnings]]
    lines += [
        "",
        "## Known limits",
        "",
        "Section 9 of docs/methodology.md lists them, with the error rates measured in random samples. The main ones: "
        "share counts and 8-K adoption dates read from text are wrong more often than the rest; plans held by trusts "
        "and funds are sometimes missed; links by checkbox (`checkbox_window`) are inferences, best used at a "
        "`link_confidence` of 0.8 or more.",
        "",
        "## Citation",
        "",
        "Cite the version DOI shown on Zenodo for this release; see CITATION.cff.",
        "",
    ]
    return "\n".join(lines)


def _copy_corrections(corrections_dir: Path, out: Path) -> None:
    rows = [c for c in corr.load_corrections(corrections_dir / "corrections.csv") if c.status == "accepted"]
    with (out / "corrections_applied.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(corr.CORRECTION_COLUMNS)
        for c in rows:
            w.writerow([getattr(c, k) for k in corr.CORRECTION_COLUMNS])


def build_release(
    database: Path,
    out_root: Path,
    version: str,
    repo_root: Path,
    *,
    corrections_dir: Path | None = None,
    scoreboard: Path | None = None,
    released: str | None = None,
    allow_errors: bool = False,
    eightk: Path | Sequence[Path] | None = None,
    trusts: Path | Sequence[Path] | None = None,
    like: Path | None = None,
) -> ReleaseResult:
    """Build release ``version`` from ``database`` into ``out_root/version``.

    ``eightk`` is a folder of 8-K answers (``pipeline/8k/results/<model>``), or several, best model
    first; without it the release has no 8-K plans. ``trusts`` is the file, or files, of plans in the name of an insider's trust or
    company (``scripts/recover_trust_plans.py``).
    """
    check_version(version)
    database = Path(database)
    if not database.exists():
        raise ReleaseError(f"database not found: {database}")
    out = Path(out_root) / version
    if out.exists() and any(out.iterdir()):
        raise ReleaseError(f"{out} already exists; releases are immutable, pick a new version")
    out.mkdir(parents=True, exist_ok=True)
    released = released or dt.date.today().isoformat()
    corrections_dir = corrections_dir or repo_root / "data" / "corrections"

    problems: list[str] = []
    con = duckdb.connect()
    try:
        con.execute(f"ATTACH '{database.as_posix()}' AS wh (READ_ONLY)")
        if eightk:
            try:
                unread = load_eightk(con, eightk)
            except FileNotFoundError as e:
                shutil.rmtree(out)
                raise ReleaseError(str(e)) from e
            if unread:
                problems.append(f"{unread:,} Form 8-K passage(s) have no model answer yet")
        if trusts:
            try:
                load_trusts(con, trusts)
            except FileNotFoundError as e:
                shutil.rmtree(out)
                raise ReleaseError(str(e)) from e
        rstats, report = stage_tables(con, corrections_dir)
        problems += rstats.notes
        errors = validate(con)
        if errors and not allow_errors:
            shutil.rmtree(out)
            raise ReleaseError("release blocked by validation errors:\n  " + "\n  ".join(errors))
        problems += errors
        files = write_tables(con, out, like)
        extraction = write_extraction(con, out)
        stats = release_stats(con)
    finally:
        con.close()

    (out / "datapackage.json").write_text(json.dumps(datapackage(version, files, released), indent=2) + "\n")
    (out / "DATA_DICTIONARY.md").write_text(render_data_dictionary(version))
    score_text = scoreboard.read_text() if scoreboard and scoreboard.exists() else None
    (out / "RELEASE_NOTES.md").write_text(
        render_release_notes(version, released, stats, report, problems, score_text, rstats)
    )
    _copy_corrections(corrections_dir, out)
    for fname in ("LICENSE-DATA.md", "CITATION.cff"):
        if (repo_root / fname).exists():
            shutil.copy2(repo_root / fname, out / fname)
    manifest = {
        "dataset": DATASET_NAME,
        "version": version,
        "schema_version": RELEASE_SCHEMA_VERSION,
        "released": released,
        "license": LICENSE["name"],
        "tables": files,
        "extraction": extraction,
        "stats": {k: stats[k] for k in ("plans", "trades", "other_trades")},
        "corrections": report.as_dict(),
        "reconciliation": {k: v for k, v in vars(rstats).items() if k != "notes"},
        "warnings": problems,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, default=str) + "\n")
    return ReleaseResult(version, out, {k: v["rows"] for k, v in files.items()}, problems)
