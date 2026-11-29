"""Regenerate the fixture files: python tests/extract/make_fixtures.py

Passages are invented for testing; names, companies and accessions are fake.
"""

import json
from pathlib import Path

from tenb51.schema import sha256_text

HERE = Path(__file__).parent / "fixtures"

PASSAGES = [
    dict(
        accession="0000000001-24-000001",
        cik=1,
        form="10-Q",
        filed_date="2024-08-02",
        section="item408",
        has_xbrl_tags=True,
        passage_text=(
            "Item 5. Other Information. Rule 10b5-1 Trading Arrangements. On May 14, 2024, "
            "Jane Q. Doe, our Chief Financial Officer, adopted a Rule 10b5-1 trading arrangement "
            "providing for the sale of up to 40,000 shares of our common stock until May 30, 2025. "
            "On June 3, 2024, Robert Roe, a member of our Board of Directors, terminated a Rule 10b5-1 "
            "trading arrangement that was adopted on November 20, 2023."
        ),
    ),
    dict(
        accession="0000000002-24-000002",
        cik=2,
        form="10-Q",
        filed_date="2024-11-12",
        section="item408",
        has_xbrl_tags=False,
        passage_text=(
            "Item 5. Other Information. On September 9, 2024, Dr. Alan Smithee, our Chief Medical "
            "Officer, adopted a trading plan intended to satisfy the affirmative defense of "
            "Rule 10b5-1(c) for the sale of up to 12,500 shares, expiring on September 30, 2025."
        ),
    ),
    dict(
        accession="0000000003-25-000003",
        cik=3,
        form="10-K",
        filed_date="2025-02-20",
        section="item408",
        has_xbrl_tags=True,
        passage_text=(
            "Item 9B. Other Information. During the three months ended December 31, 2024, none of "
            "our directors or officers adopted or terminated a Rule 10b5-1 trading arrangement or "
            "non-Rule 10b5-1 trading arrangement."
        ),
    ),
    dict(
        accession="0000000004-22-000004",
        cik=4,
        form="10-Q",
        filed_date="2022-05-06",
        section="keyword_window",
        has_xbrl_tags=False,
        passage_text=(
            "In March 2022, our Chief Executive Officer, Maria Example, entered into a stock trading "
            "plan in accordance with Rule 10b5-1 under the Exchange Act."
        ),
    ),
]

# Canned answers a fake model gives for each passage (keyed by accession).
ANSWERS = {
    "0000000001-24-000001": {
        "states_no_plans": False,
        "plans": [
            {
                "insider_name": "Jane Q. Doe",
                "insider_title": "Chief Financial Officer",
                "action": "adopt",
                "arrangement_type": "rule10b5_1",
                "direction": "sale",
                "plan_date": "2024-05-14",
                "plan_end_date": "2025-05-30",
                "duration_text": "until May 30, 2025",
                "aggregate_shares": 40000,
                "evidence": "On May 14, 2024, Jane Q. Doe, our Chief Financial Officer, adopted a Rule 10b5-1 trading arrangement",
            },
            {
                "insider_name": "Robert Roe",
                "insider_title": "Director",
                "action": "terminate",
                "arrangement_type": "rule10b5_1",
                "direction": "unknown",
                "plan_date": "2024-06-03",
                "plan_end_date": None,
                "duration_text": None,
                "aggregate_shares": None,
                "evidence": "On June 3, 2024, Robert Roe, a member of our Board of Directors, terminated a Rule 10b5-1 trading arrangement",
            },
        ],
    },
    "0000000002-24-000002": {
        "states_no_plans": False,
        "plans": [
            {
                "insider_name": "Alan Smithee",
                "insider_title": "Chief Medical Officer",
                "action": "adopt",
                "arrangement_type": "rule10b5_1",
                "direction": "sale",
                "plan_date": "2024-09-09",
                "plan_end_date": "2025-09-30",
                "duration_text": "expiring on September 30, 2025",
                "aggregate_shares": 12500,
                "evidence": "On September 9, 2024, Dr. Alan Smithee, our Chief Medical Officer, adopted a trading plan",
            }
        ],
    },
    "0000000003-25-000003": {"states_no_plans": True, "plans": []},
    "0000000004-22-000004": {
        "states_no_plans": False,
        "plans": [
            {
                "insider_name": "Maria Example",
                "insider_title": "Chief Executive Officer",
                "action": "adopt",
                "arrangement_type": "rule10b5_1",
                "direction": "unknown",
                "plan_date": None,
                "plan_end_date": None,
                "duration_text": "In March 2022",
                "aggregate_shares": None,
                "evidence": "our Chief Executive Officer, Maria Example, entered into a stock trading plan",
            }
        ],
    },
}

# XBRL rows for the tagged filing. Robert Roe's termination date is tagged as
# June 4 (the text says June 3), so the comparison must flag it.
XBRL = [
    {
        "accession": "0000000001-24-000001",
        "extraction_method": "xbrl",
        "cik": 1,
        "insider_name": "Doe, Jane Q.",
        "insider_title": "CFO",
        "action": "adopt",
        "arrangement_type": "rule10b5_1",
        "plan_date": "2024-05-14",
        "aggregate_shares": 40000,
    },
    {
        "accession": "0000000001-24-000001",
        "extraction_method": "xbrl",
        "cik": 1,
        "insider_name": "Robert Roe",
        "insider_title": "Director",
        "action": "terminate",
        "arrangement_type": "rule10b5_1",
        "plan_date": "2024-06-04",
    },
]


def main() -> None:
    HERE.mkdir(exist_ok=True)
    queue = []
    for p in PASSAGES:
        queue.append({**p, "passage_sha256": sha256_text(p["passage_text"])})
    (HERE / "queue.jsonl").write_text("".join(json.dumps(q) + "\n" for q in queue))
    (HERE / "answers.json").write_text(json.dumps(ANSWERS, indent=2) + "\n")
    (HERE / "xbrl_plan_records.jsonl").write_text("".join(json.dumps(x) + "\n" for x in XBRL))
    # A tiny gold set: the true answers, except the gold label for passage 4
    # knows the plan is a sale (the model said unknown).
    gold = []
    for q in queue:
        plans = [
            {k: v for k, v in pl.items() if k not in ("evidence", "duration_text")}
            for pl in ANSWERS[q["accession"]]["plans"]
        ]
        if q["accession"] == "0000000004-22-000004":
            plans[0]["direction"] = "sale"
        gold.append(
            {
                "accession": q["accession"],
                "cik": q["cik"],
                "passage_sha256": q["passage_sha256"],
                "section": q["section"],
                "form": q["form"],
                "filed_date": q["filed_date"],
                "stratum": "fixture",
                "passage_text": q["passage_text"],
                "status": "done",
                "labeler": "test",
                "states_no_plans": ANSWERS[q["accession"]]["states_no_plans"],
                "plans": plans,
            }
        )
    (HERE / "gold_small.jsonl").write_text("".join(json.dumps(g) + "\n" for g in gold))


if __name__ == "__main__":
    main()
