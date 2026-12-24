"""Bring the Form 8-K routine's files into a release build.

The 8-K routine keeps its passages and the model's answers in files, not in the warehouse
(docs/eightk.md). A release that includes them loads one model's answers from
``pipeline/8k/results/<provider>__<model>/`` and the passages next to them.

The sentence the model quoted shows two kinds of answer that are not an adopted insider's plan;
``screen`` finds them. A plan someone only intends to adopt reaches ``plans`` with ``intended_only``
set. The company's own buyback credited to an officer who mentions it stays in
``extraction_records`` only.
"""

from __future__ import annotations

import gzip
import json
import re
from collections import defaultdict
from collections.abc import Sequence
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

_PLANNED = re.compile(
    r"\b(?:intends?|intention|expects?|expected|plans? to|anticipates?|proposes?|will|would)\b(?:\s+[\w,]+){0,8}?\s+"
    r"(?:enter(?:ing)?|adopt(?:ing)?|establish(?:ing)?|implement(?:ing)?|institut(?:e|ing)|initiat(?:e|ing)|"
    r"set(?:ting)? up|put(?:ting)? in place)\b",
    re.I,
)
# "expects to exercise the option and sell the shares via a Rule 10b5-1 plan"
_PLANNED_SALE = re.compile(
    r"\b(?:intends?|intention|expects?|expected|plans? to|anticipates?|proposes?)\b[^.;]{0,250}?"
    r"\b(?:sell|sales?|purchase|buy|exercise|dispose)\b[^.;]{0,200}?"
    r"\b(?:via|through|under|pursuant to|using|by means of)\s+an?\s+(?:[^\s.;]+\s+){0,5}?(?:10b-?5-1|trading plan)",
    re.I,
)
_DONE = re.compile(
    r"\b(?:entered|adopted|established|implemented|instituted|executed|initiated|dated|created|set up|in place|"
    r"terminated|has filed|ha(?:s|ve) an?)\b",
    re.I,
)
_BUYBACK = re.compile(r"\brepurchas|\bbuy-?\s?back", re.I)
_PERSON = re.compile(r"\b(?:(?i:officers?|executives?|directors?|chairman|insiders?|his|her|my)|C[EFO]O|I)\b")
_NOT_NAMES = {"the", "and", "inc", "mr", "ms", "mrs", "dr", "jr", "sr", "iii", "phd", "officer", "director"}


def _names(insider: str, sentence: str) -> bool:
    words = [w for w in re.findall(r"[^\W\d_][\w'’-]{2,}", insider) if w.lower() not in _NOT_NAMES]
    return any(re.search(rf"\b{re.escape(w)}\b", sentence, re.I) for w in words)


def screen(record: dict, evidence: str) -> str | None:
    """Judge one answer by the sentence the model quoted for it.

    ``planned``: an adoption that had not happened yet, with no date. ``buyback``: the company's own
    repurchases. ``check``: it reads as planned but has a date or also says something was adopted.
    """
    text = re.sub(r"\s+", " ", evidence)
    if record["action"] == "adopt" and _PLANNED.search(text):
        return "check" if record.get("plan_date") or _DONE.search(text) else "planned"
    if (
        record["action"] == "adopt"
        and _PLANNED_SALE.search(text)
        and not (record.get("plan_date") or _DONE.search(text))
    ):
        return "planned"
    if _BUYBACK.search(text) and not _PERSON.search(text) and not _names(record["insider_name"], text):
        return "buyback"
    return None


def _read(path: Path) -> list[dict]:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def screen_answers(results: Path) -> list[tuple[int, str]]:
    """(position in ``plan_records.jsonl.gz``, verdict) of each answer ``screen`` has a verdict on."""
    details = results / "llm_extraction_details.jsonl.gz"
    if not details.exists():
        return []
    evidence = {(d["accession"], d["passage_sha256"]): d.get("evidence") or [] for d in _read(details)}
    by_passage: dict[tuple, list[tuple[int, dict]]] = defaultdict(list)
    for i, r in enumerate(_read(results / "plan_records.jsonl.gz")):
        by_passage[(r["accession"], r["passage_sha256"])].append((i, r))
    verdicts = []
    planned = set()
    silent = []  # undated adoptions whose own quote says neither that they happened nor that they are intended
    for key, rows in by_passage.items():
        quotes = evidence.get(key, [])
        if len(quotes) != len(rows):  # a quote cannot be tied to its answer
            continue
        for (i, r), quote in zip(rows, quotes, strict=True):
            who = (r["accession"], r["insider_name"])
            if v := screen(r, quote):
                verdicts.append((i, v))
                if v == "planned":
                    planned.add(who)
            elif r["action"] == "adopt" and not r.get("plan_date") and not _DONE.search(quote):
                silent.append((i, who))
    # The form says "intends to adopt" and its press release only describes the plan.
    return verdicts + [(i, "planned") for i, who in silent if who in planned]


def load_eightk(con: duckdb.DuckDBPyConnection, results: Path | Sequence[Path]) -> int:
    """Create the ``eightk_*`` tables. Returns the number of passages no model has answered.

    ``results``: one folder of answers per model, best first. A passage's answer comes from the first
    folder that has one, so a second model adds only what the first has not read.
    ``eightk_records`` has every answer, ``eightk_plan_records`` those that go on to ``plans``.
    """
    folders = [Path(r) for r in ([results] if isinstance(results, (str, Path)) else results)]
    root = folders[0].parent.parent
    con.execute(
        "CREATE TABLE eightk_review_flags (accession VARCHAR, insider_name VARCHAR, kind VARCHAR, field VARCHAR, note VARCHAR)"
    )
    con.execute("CREATE TEMP TABLE eightk_verdicts (pos BIGINT, verdict VARCHAR)")
    _load(con, "eightk_documents", sorted(root.glob("*q*/documents.jsonl.gz")), folders[0])
    _load(con, "eightk_queue", sorted(root.glob("*q*/queue.jsonl.gz")), folders[0])
    for n, folder in enumerate(folders):
        _load(con, "new_runs", [folder / "llm_runs.jsonl.gz"], folder, "eightk_runs")
        _load(con, "new_records", [folder / "plan_records.jsonl.gz"], folder, "eightk_records")
        con.execute("CREATE TEMP TABLE new_verdicts (pos BIGINT, verdict VARCHAR)")
        if verdicts := screen_answers(folder):
            con.executemany("INSERT INTO new_verdicts VALUES (?, ?)", verdicts)
        flags = folder / "review_flags.jsonl.gz"
        rows = _read(flags) if flags.exists() else []
        if n == 0:
            con.execute("CREATE TABLE eightk_runs AS SELECT * FROM new_runs LIMIT 0")
            con.execute("CREATE TABLE eightk_records AS SELECT * FROM new_records LIMIT 0")
        else:
            seen = """(accession, passage_sha256) IN
                (SELECT (accession, passage_sha256) FROM eightk_runs WHERE status = 'ok')"""
            read_before = {
                r[0] for r in con.execute("SELECT DISTINCT accession FROM eightk_records").fetchall()
            }
            rows = [r for r in rows if r.get("accession") not in read_before]
            con.execute(f"DELETE FROM new_records WHERE {seen}")
            con.execute(f"DELETE FROM new_runs WHERE {seen}")
        # rows go on in file order, so a verdict's position moves with its row
        start = con.execute("SELECT count(*) FROM eightk_records").fetchone()[0]
        con.execute(
            """INSERT INTO eightk_verdicts SELECT ? + k.i, v.verdict FROM new_verdicts v JOIN
               (SELECT rowid AS pos, row_number() OVER (ORDER BY rowid) - 1 AS i FROM new_records) k USING (pos)""",
            [start],
        )
        con.execute("INSERT INTO eightk_records SELECT * FROM new_records ORDER BY rowid")
        con.execute("INSERT INTO eightk_runs SELECT * FROM new_runs ORDER BY rowid")
        if rows:
            con.executemany(
                "INSERT INTO eightk_review_flags VALUES (?, ?, ?, ?, ?)",
                [[r.get(k) for k in ("accession", "insider_name", "kind", "field", "note")] for r in rows],
            )
        for table in ("new_runs", "new_records", "new_verdicts"):
            con.execute(f"DROP TABLE {table}")
    con.execute("""
        CREATE TABLE eightk_plan_records AS
        SELECT r.* REPLACE (coalesce(r.needs_review, FALSE) OR v.verdict IS NOT DISTINCT FROM 'check' AS needs_review),
               v.verdict IS NOT DISTINCT FROM 'planned' AS intended_only
        FROM eightk_records r LEFT JOIN eightk_verdicts v ON v.pos = r.rowid
        WHERE v.verdict IS DISTINCT FROM 'buyback'
        ORDER BY r.rowid""")
    return con.execute("""
        SELECT count(DISTINCT passage_sha256) FROM eightk_queue
        WHERE passage_sha256 NOT IN (SELECT passage_sha256 FROM eightk_runs WHERE status = 'ok')""").fetchone()[
        0
    ]


def _load(con, name: str, paths: list[Path], results: Path, like: str | None = None) -> None:
    table = like or name
    if not paths or not all(p.exists() for p in paths):
        raise FileNotFoundError(
            f"no {table.removeprefix('eightk_')} for {results}; expected pipeline/8k/results/<model>/ "
            "with the quarters' folders two levels up"
        )
    columns = {n: _sql_type(f.annotation) for n, f in EIGHTK_TABLES[table].model_fields.items()}
    spec = ", ".join(f"'{n}': '{t}'" for n, t in columns.items())
    con.execute(
        f"CREATE {'TEMP' if like else ''} TABLE {name} AS SELECT * FROM read_json(?, format = 'newline_delimited', "
        f"compression = 'gzip', columns = {{{spec}}})",
        [[str(p) for p in paths]],
    )


def has_eightk(con: duckdb.DuckDBPyConnection) -> bool:
    return bool(con.execute("SELECT 1 FROM duckdb_tables() WHERE table_name = 'eightk_records'").fetchone())
