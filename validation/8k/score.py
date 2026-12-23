"""Score a run on the 305 labelled 8-K passages: python validation/8k/score.py RUN_DIR

A run is `10b5 extract --queue validation/8k/sample_queue.jsonl --out-dir DIR`.
"""

import json
import sys
from pathlib import Path

run, here = Path(sys.argv[1]), Path(__file__).parent
labels = [json.loads(x) for x in open(here / "labels.jsonl")]
runs = {(r["accession"], r["passage_sha256"]): r for r in map(json.loads, open(run / "llm_runs.jsonl"))}


def count(kind, label, found):
    rows = [d for d in labels if d["label"] == label and kind in (None, d["kind"])]
    return sum((runs[d["accession"], d["passage_sha256"]]["n_records"] > 0) == found for d in rows), len(rows)


versions = {r["llm_prompt_version"] for r in runs.values()}
print(
    f"{len(runs)} passages, {sum(r['status'] != 'ok' for r in runs.values())} errors, prompt {', '.join(versions)}"
)
found, n = count(None, "insider_plan", True)
print(f"passages that report an insider's plan: found {found} of {n}, missed {n - found}")
print("  forms {} of {}".format(*count("main", "insider_plan", True)))
print("  press releases {} of {}".format(*count("press_release", "insider_plan", True)))
extra, n = count(None, "none", True)
print(f"passages that report none: extra plans in {extra} of {n}")
print("only intended, given as adopted: {} of {}".format(*count(None, "insider_intends", True)))
