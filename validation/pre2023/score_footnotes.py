"""Score a run on the labelled Form 4 footnotes: python validation/pre2023/score_footnotes.py RUN_DIR"""

import json
import sys
from collections import defaultdict

sys.path.insert(0, "validation/pre2023")
from footnote_labels import TERMINATIONS, label

run = sys.argv[1]
rows = [json.loads(line) for line in open("validation/pre2023/sample_queue.jsonl") if '"form4_footnote"' in line]
recs = defaultdict(list)
for line in open(f"{run}/plan_records.jsonl"):
    r = json.loads(line)
    recs[r["passage_sha256"]].append(r)
n = det = det_ok = date_n = date_ok = name_ok = sh_ok = 0
PLAN_SHARES = {138: 208000}  # the only footnote that states a plan total
errs = []
for i, row in enumerate(rows):
    g = label(i)
    if g is None:
        continue
    n += 1
    got = recs.get(row["passage_sha256"], [])
    adopts = [r for r in got if r["action"] in ("adopt", "modify")]
    if g is False:
        det_ok += not got
        if got:
            errs.append((i, "false plan", got))
        continue
    det += 1
    if not adopts:
        errs.append((i, "missed", got))
        continue
    det_ok += 1
    owner = row["passage_text"].split("\n")[0].removeprefix("Reporting person: ")
    name_ok += adopts[0]["insider_name"].lower() == owner.lower()
    date_n += 1
    want = g or None
    # an amended plan may come back as adopt + modify; joint filers as one adopt each
    if all(r["plan_date"] == want for r in adopts if r["action"] == "adopt"):
        date_ok += 1
    else:
        errs.append((i, f"date want {want}", [(r["action"], r["plan_date"]) for r in got]))
    if adopts[0]["aggregate_shares"] == PLAN_SHARES.get(i):
        sh_ok += 1
    else:
        errs.append((i, f"shares want {PLAN_SHARES.get(i)} got {adopts[0]['aggregate_shares']}", []))
    if i in TERMINATIONS and not any(
        r["action"] == "terminate" and r["plan_date"] == TERMINATIONS[i] for r in got
    ):
        errs.append((i, "missed termination", got))
print(
    f"scored {n}: plan found/none correct {det_ok}/{n}, adoption date right {date_ok}/{date_n}, name = reporting person {name_ok}/{date_n}, shares {sh_ok}/{date_n}"
)
for e in errs:
    print(
        " ",
        e[0],
        e[1],
        e[2]
        if isinstance(e[2], list) and e[2] and isinstance(e[2][0], tuple)
        else [(r["action"], r["plan_date"]) for r in e[2]],
    )
    print("     ", rows[e[0]]["passage_text"].replace("\n", " | ")[:300])
