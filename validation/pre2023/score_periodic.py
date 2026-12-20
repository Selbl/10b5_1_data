"""Score a run on the labelled 2020-2022 10-K/10-Q passages: python validation/pre2023/score_periodic.py RUN_DIR"""

import json
import re
import sys
from collections import defaultdict

sys.path.insert(0, "validation/pre2023")
from periodic_labels import PLANS


def key(name):
    toks = re.sub(r"\b(mr|mrs|ms|dr|jr|sr|iii|ii|m\.d|ph\.d)\b\.?|[,.]", " ", name.lower()).split()
    return toks[-1] if toks else name.lower()


run = sys.argv[1]
accs = {
    json.loads(line)["accession"]
    for line in open("validation/pre2023/sample_queue.jsonl")
    if '"form4_footnote"' not in line
}
pred = defaultdict(dict)
for line in open(f"{run}/plan_records.jsonl"):
    r = json.loads(line)
    if r["accession"] in accs:
        pred[r["accession"]].setdefault((key(r["insider_name"]), r["action"]), r)
tp = fp = fn = 0
fields = {"plan_date": [0, 0], "plan_end_date": [0, 0], "shares": [0, 0]}
out = []
for acc in sorted(accs):
    gold = {(key(n), a): (n, d, e, s) for n, a, d, e, s in PLANS.get(acc, [])}
    got = pred.get(acc, {})
    for k in gold.keys() - got.keys():
        fn += 1
        out.append(f"MISSED {acc} {gold[k][0]} {k[1]}")
    for k in got.keys() - gold.keys():
        fp += 1
        out.append(f"EXTRA  {acc} {got[k]['insider_name']} {k[1]} {got[k]['plan_date']}")
    for k in gold.keys() & got.keys():
        tp += 1
        n, d, e, s = gold[k]
        r = got[k]
        for f, want, have in (
            ("plan_date", d, r["plan_date"]),
            ("plan_end_date", e, r["plan_end_date"]),
            ("shares", s, r["aggregate_shares"]),
        ):
            fields[f][1] += 1
            ok = (want is None and have is None) or (
                want is not None
                and have is not None
                and float(want if f == "shares" else 0) == float(have if f == "shares" else 0)
                and (f == "shares" or want == have)
            )
            fields[f][0] += ok
            if not ok:
                out.append(f"FIELD  {acc} {n} {f}: want {want} got {have}")
p = tp / max(tp + fp, 1)
rc = tp / max(tp + fn, 1)
print(
    f"{len(accs)} filings, {sum(len(v) for k, v in PLANS.items() if k in accs)} gold plans: precision {p:.0%} ({tp}/{tp + fp}), recall {rc:.0%} ({tp}/{tp + fn})"
)
print("  " + ", ".join(f"{f} {a}/{b}" for f, (a, b) in fields.items()))
print("\n".join(out))
