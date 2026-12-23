"""Score the manual check: validation/manual_check/checks.jsonl against sample.jsonl.

``checks.jsonl`` has the person's own answers and, where they differ from the model's, a ruling on
what the difference means under the rules the model was given. The score uses the rulings.

    python scripts/manual_check_score.py
"""

import json
from collections import defaultdict
from pathlib import Path

FOLDER = Path("validation/manual_check")
FIELDS = {"insider_name", "insider_title", "action", "arrangement_type", "direction", "plan_date"}
FIELDS |= {"plan_end_date", "aggregate_shares"}
# The checking page did not ask about these for a Form 4 footnote.
NOT_ASKED = {"form4_footnote": {"insider_title", "action"}}


def lower_bound(right: int, n: int) -> float:
    """One-sided 95% exact (Clopper-Pearson) lower bound on a share, by bisection."""
    from math import comb

    lo, hi = 0.0, 1.0
    for _ in range(60):
        p = (lo + hi) / 2
        at_least = sum(comb(n, k) * p**k * (1 - p) ** (n - k) for k in range(right, n + 1))
        lo, hi = (p, hi) if at_least < 0.05 else (lo, p)
    return lo


def read(name: str) -> list[dict]:
    return [json.loads(line) for line in (FOLDER / name).read_text(encoding="utf-8").splitlines()]


def main() -> None:
    checks = {c["id"]: c for c in read("checks.jsonl")}
    cells: dict[tuple, list] = defaultdict(list)
    plans = extra = fields = field_errors = same_count = 0
    for s in read("sample.jsonl"):
        c = checks[s["id"]]
        assert c["passage_sha256"] == s["passage_sha256"]
        ruling = c["ruling"] or ""
        same_count += c["plans_counted"] == c["plans_found_by_model"]
        right = ruling not in ("extra_plan", "missed_entity")
        cells[(s["source"], s["model_found_plan"])].append((right, s["population"]))
        n = len(s["answer"])
        plans += n
        if ruling == "extra_plan":
            extra += n
            continue
        fields += n * len(FIELDS - NOT_ASKED.get(s["source"], set()))
        field_errors += ruling.startswith("field_error")
    print(f"same number of plans as the person, before rulings: {same_count} of {len(checks)}")
    for (source, found), rows in sorted(cells.items(), key=lambda kv: (not kv[0][1], kv[0][0])):
        right = sum(r for r, _ in rows)
        print(
            f"{source:28} {'plan' if found else 'none'}  {right} of {len(rows)} right "
            f"(95% lower bound {lower_bound(right, len(rows)):.0%}), {rows[0][1]:,} passages"
        )
    for found in (True, False):
        part = [rows for (_, f), rows in cells.items() if f is found]
        total = sum(rows[0][1] for rows in part)
        share = sum(rows[0][1] * sum(r for r, _ in rows) / len(rows) for rows in part) / total
        print(f"weighted by passages, model found {'a plan' if found else 'none'}: {share:.1%} right")
    print(f"plans: {plans - extra} of {plans} real; fields: {fields - field_errors} of {fields} right")


if __name__ == "__main__":
    main()
