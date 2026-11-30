"""Build the silver evaluation set from two model runs plus hand adjudication.

    python scripts/build_silver_set.py --db data/warehouse.duckdb --out validation/silver_2024.jsonl

Labels start from the passages where Qwen 3.6 35B-A3B and Qwen 3.6 27B returned the
same plans (prompt 2026-11-30.1), every XBRL disagreement was checked against the
filing, and the passages where the two models differed were read and settled by hand
(``OVERRIDES``). This is not the hand-labelled gold set described in docs/extract.md:
it cannot catch a mistake both models make the same way. Use it to compare models
and to catch regressions; replace it with ``10b5 gold label`` work when that exists.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import UTC, datetime

from tenb51.extract.gold.labels import GoldLabel, is_hard_case, stratum_of
from tenb51.extract.gold.score import gold_plans_from_records
from tenb51.extract.io import read_plan_records, read_queue, write_jsonl
from tenb51.store import Store

BASE_MODEL = "qwen3.6:35b-a3b-q8_0"
LABELER = "claude-adjudicated"

# accession -> insider name -> fields to set, where the base run was wrong (read by hand)
OVERRIDES: dict[str, dict[str, dict]] = {
    # 2,250 SARs expire on each of four dates: 9,000 per director
    "0000060086-24-000196": {
        n: {"aggregate_shares": 9000.0}
        for n in (
            "Ann E. Berman",
            "Charles M. Diker",
            "Paul J. Fribourg",
            "Walter L. Harris",
            "Anthony Welters",
        )
    },
    # 49,638 sits under "Total Shares ... to be Sold" (header spans two cells)
    "0000950170-24-121514": {"James Miln": {"direction": "sale"}},
    "0001136893-24-000139": {"Ms. Denise Williams": {"insider_name": "Denise Williams"}},
    "0001628280-24-044995": {"Mark Eisner, M.D., M.P.H.": {"insider_name": "Mark Eisner"}},
}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="data/warehouse.duckdb")
    ap.add_argument("--out", default="validation/silver_2024.jsonl")
    args = ap.parse_args()

    store = Store(args.db)
    queue = read_queue(store)
    by_sha = defaultdict(list)
    for r in read_plan_records(store, "llm"):
        if r.llm_model == BASE_MODEL:
            by_sha[r.passage_sha256].append(r)

    labels, seen = [], set()
    now = datetime.now(UTC)
    for item in sorted(queue, key=lambda q: (q.accession, q.passage_sha256)):
        if item.passage_sha256 in seen:
            continue
        seen.add(item.passage_sha256)
        plans = gold_plans_from_records(by_sha.get(item.passage_sha256, []))
        fixes = OVERRIDES.get(item.accession, {})
        plans = [p.model_copy(update=fixes.get(p.insider_name, {})) for p in plans]
        labels.append(
            GoldLabel(
                accession=item.accession,
                cik=item.cik,
                passage_sha256=item.passage_sha256,
                section=str(item.section),
                form=item.form,
                filed_date=item.filed_date,
                stratum=stratum_of(item),
                hard_case=is_hard_case(item.passage_text),
                passage_text=item.passage_text,
                status="done",
                labeler=LABELER,
                labeled_at=now,
                states_no_plans=not plans,
                plans=plans,
                notes="silver: two-model consensus, disagreements settled by hand",
            )
        )
    n = write_jsonl(args.out, labels)
    print(f"{n} passages, {sum(len(g.plans) for g in labels)} plans -> {args.out}")


if __name__ == "__main__":
    main()
