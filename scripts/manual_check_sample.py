"""Draw the fresh random sample that a person checks by hand (validation/manual_check/).

Passages come from four sources (10-K/10-Q before and after Item 408, Form 4 footnotes, Form
8-K), each split by whether the model found a plan: the ones with a plan measure precision, the
ones without measure missed plans. ``population`` is the number of distinct passages in the cell,
to weight the results. Filings in any earlier labelled set are left out, because the prompt was
tuned on them. Reads the warehouse and pipeline/8k; writes only the sample, and calls no model.

    python scripts/manual_check_sample.py --db data/warehouse.duckdb
"""

from __future__ import annotations

import argparse
import gzip
import json
import random
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

ITEM408_START = date(2023, 7, 1)  # as in tenb51.backfill
EARLIER_SETS = [
    "validation/pre2023/sample_queue.jsonl",
    "validation/silver_2024.jsonl",
    "validation/8k/sample_queue.jsonl",
]
ANSWER_FIELDS = [
    "insider_name", "insider_title", "action", "arrangement_type", "direction", "plan_date",
    "plan_end_date", "duration_text", "aggregate_shares", "needs_review",
]  # fmt: skip
EIGHTK = Path("pipeline/8k")


def _day(v) -> date:
    return v if isinstance(v, date) else date.fromisoformat(str(v)[:10])


def _source(form: str, section: str, filed: date) -> str:
    if section == "form4_footnote":
        return "form4_footnote"
    if form.startswith("8-K"):
        return "8k"
    return "periodic_before_item408" if filed < ITEM408_START else "periodic_item408"


def _warehouse(db: str, model: str) -> tuple[list[dict], set, dict]:
    import duckdb

    con = duckdb.connect(db, read_only=True)

    def rows(sql: str, params=()) -> list[dict]:
        cur = con.execute(sql, params)
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r, strict=True)) for r in cur.fetchall()]

    queue = rows(
        "SELECT accession, cik, form, filed_date, section, passage_text, passage_sha256, source_url FROM llm_queue"
    )
    runs = {
        r["passage_sha256"]
        for r in rows("SELECT passage_sha256 FROM llm_runs WHERE status = 'ok' AND llm_model = ?", [model])
    }
    plans = defaultdict(lambda: defaultdict(list))
    for r in rows(
        f"SELECT accession, passage_sha256, {', '.join(ANSWER_FIELDS)} FROM plan_records "
        "WHERE extraction_method = 'llm' AND llm_model = ?",
        [model],
    ):
        plans[r["passage_sha256"]][r["accession"]].append({k: r[k] for k in ANSWER_FIELDS})
    con.close()
    return queue, runs, plans


def _eightk(model: str) -> tuple[list[dict], set, dict]:
    queue = [r for p in sorted(EIGHTK.glob("*/queue.jsonl.gz")) for r in _read(p)]
    results = EIGHTK / "results" / f"anthropic__{model}"
    runs = {r["passage_sha256"] for r in _read(results / "llm_runs.jsonl.gz") if r["status"] == "ok"}
    plans = defaultdict(lambda: defaultdict(list))
    for r in _read(results / "plan_records.jsonl.gz"):
        plans[r["passage_sha256"]][r["accession"]].append({k: r.get(k) for k in ANSWER_FIELDS})
    return queue, runs, plans


def _read(path: Path) -> list[dict]:
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def draw(sources, exclude: set[str], n_plan: int, n_none: int, seed: int) -> list[dict]:
    cells: dict[tuple[str, bool], dict[str, dict]] = defaultdict(dict)
    for queue, runs, plans in sources:
        for q in queue:
            sha = q["passage_sha256"]
            if sha not in runs or q["accession"] in exclude:
                continue
            # identical passages share one answer, which may be stored under another filing
            by_filing = plans.get(sha, {})
            answer = by_filing.get(q["accession"]) or next(iter(by_filing.values()), [])
            src = _source(q["form"], q["section"], _day(q["filed_date"]))
            # one entry per distinct passage: the same footnote is repeated on many Form 4s
            cells[src, bool(answer)].setdefault(sha, {**q, "answer": answer})
    rng = random.Random(seed)
    out = []
    for (src, found), items in sorted(cells.items()):
        pick = rng.sample(sorted(items), min(n_plan if found else n_none, len(items)))
        out += [
            {"source": src, "model_found_plan": found, "population": len(items), **items[sha]} for sha in pick
        ]
    rng.shuffle(out)  # so the order gives no hint of what the model answered
    return [{"id": i, **r} for i, r in enumerate(out, 1)]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", help="Warehouse; without it only 8-Ks are sampled.")
    ap.add_argument("--model", default="claude-haiku-5-5")
    ap.add_argument("--per-plan", type=int, default=8, help="Passages with a plan, per source.")
    ap.add_argument("--per-none", type=int, default=5, help="Passages without a plan, per source.")
    ap.add_argument("--seed", type=int, default=20261223)
    ap.add_argument("--exclude", action="append", default=[], help="More JSONL files whose filings to skip.")
    ap.add_argument("--out", type=Path, default=Path("validation/manual_check/sample.jsonl"))
    a = ap.parse_args()

    if a.out.exists():
        raise SystemExit(f"{a.out} exists: a drawn sample is never overwritten")
    exclude = {
        json.loads(line)["accession"]
        for f in EARLIER_SETS + a.exclude
        for line in Path(f).read_text().splitlines()
        if line.strip()
    }
    sources = [_eightk(a.model)] + ([_warehouse(a.db, a.model)] if a.db else [])
    sample = draw(sources, exclude, a.per_plan, a.per_none, a.seed)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    with a.out.open("w") as f:
        for r in sample:
            f.write(
                json.dumps(r, default=lambda v: v.isoformat() if isinstance(v, date | datetime) else str(v))
                + "\n"
            )
    for cell in sorted({(r["source"], r["model_found_plan"], r["population"]) for r in sample}):
        n = sum((r["source"], r["model_found_plan"]) == cell[:2] for r in sample)
        print(f"{cell[0]:26} plan found: {cell[1]!s:5} {n:3} of {cell[2]:,}")


if __name__ == "__main__":
    main()
