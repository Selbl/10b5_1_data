"""Only Rule 10b5-1 plans are released: which type a row ends up with, and that the others leave no trace."""

from datetime import date

import pytest

from tenb51.release.context import type_marked_in_table
from tenb51.release.corrections import Correction
from tenb51.release.reconcile import ReconcileStats, build_plans

from .test_matching import NON_RULE, D, rec, warehouse
from .test_tags_vs_text import tag

RULE = "rule10b5_1"
# as table_to_text writes it, with the two types on a second header line
TABLE = """Name | Action | Date | Type of Trading Arrangement | | Shares
| | | Rule 10b5-1* | Non-Rule 10b5-1**
Jane Q. Doe, CEO | Adoption | {day} | {rule} | {non} | 900
John Roe, CFO | Adoption | {day} | {non} | {rule} | 900
"""


def table(marked, day="June 3, 2024", x="X"):
    return TABLE.format(day=day, rule=x if marked == RULE else "", non=x if marked == NON_RULE else "")


def build(*records, text=None, fixes=()):
    con = warehouse(list(records))
    tables = {"filings", "plan_records"}
    if text:
        con.execute(
            "CREATE TABLE wh.llm_queue (accession VARCHAR, passage_sha256 VARCHAR, passage_text VARCHAR, section VARCHAR)"
        )
        con.execute("INSERT INTO wh.llm_queue VALUES (?, 'p0', ?, 'item5')", [records[0].accession, text])
        tables.add("llm_queue")
    stats = ReconcileStats()
    return build_plans(con, tables, stats, list(fixes))[0], stats


def fix(key, field, old, new):
    return Correction("C1", "accepted", "plans", key, field, old, new)


@pytest.mark.parametrize("marked", [RULE, NON_RULE])
@pytest.mark.parametrize("x", ["X", "x(2)", "✓"])
def test_type_marked_in_a_table(marked, x):
    day = date(2024, 6, 3)
    other = NON_RULE if marked == RULE else RULE
    assert type_marked_in_table(table(marked, x=x), "Jane Q. Doe", "adopt", day) == marked
    assert type_marked_in_table(table(marked, "6/3/2024", x), "John Roe", "adopt", day) == other
    # another date, action or person is another plan
    assert type_marked_in_table(table(marked, x=x), "Jane Q. Doe", "adopt", date(2024, 6, 4)) is None
    assert type_marked_in_table(table(marked, x=x), "Jane Q. Doe", "terminate", day) is None
    assert type_marked_in_table(table(marked, x=x), "Ann Poe", "adopt", day) is None


def test_non_rule_arrangements_are_left_out_and_unknown_ones_stay():
    events, stats = build(
        rec(0),
        rec(0, name="John Roe", arrangement_type=NON_RULE),
        rec(0, name="Ann Poe", arrangement_type="unknown"),
    )
    assert {e["insider_name"]: e["arrangement_type"] for e in events} == {
        "Jane Q. Doe": RULE,
        "Ann Poe": "unknown",
    }
    assert stats.non_rule_plans_left_out == 1


def test_wrong_non_rule_tag_the_text_settles_stays_in():
    (e,), stats = build(tag(arrangement_type=NON_RULE), rec())
    assert (e["arrangement_type"], e["needs_review"], e["review_reason"]) == (RULE, True, "type_differs")
    assert "tag says a non-Rule" in e["notes"] and stats.types_from_text == 1


def test_the_marked_column_goes_before_the_reading():
    day = D.strftime("%B %-d, %Y")
    assert build(tag(arrangement_type=NON_RULE), rec(), text=table(NON_RULE, day))[0] == []
    assert build(tag(), rec(arrangement_type=NON_RULE), text=table(NON_RULE, day))[0] == []
    (e,), _ = build(tag(), rec(arrangement_type=NON_RULE), text=table(RULE, day))
    assert e["arrangement_type"] == RULE
    # no mark to go by: a Rule tag stays
    (e,), _ = build(tag(), rec(arrangement_type=NON_RULE))
    assert e["arrangement_type"] == RULE


def test_a_plan_tagged_as_both_types_does_not_become_two():
    twice = [tag(shares=9), tag(shares=9, arrangement_type=NON_RULE)]
    events, stats = build(*twice, rec(shares=9), rec(shares=9, passage="q"))
    assert [(e["arrangement_type"], e["aggregate_shares"]) for e in events] == [(RULE, 9)]
    assert (stats.types_from_text, stats.non_rule_plans_left_out) == (0, 1)


def test_a_reviewed_type_decides():
    key = "0009000001-24-000000:01"
    events, stats = build(rec(), fixes=[fix(key, "arrangement_type", RULE, NON_RULE)])
    assert events == [] and stats.corrected_early == {"C1"}
    (e,), _ = build(
        tag(arrangement_type=NON_RULE),
        rec(passage="q"),
        fixes=[fix(key, "arrangement_type", RULE, "unknown")],
    )
    assert (e["arrangement_type"], e["needs_review"]) == ("unknown", False)


def test_nothing_points_to_a_row_left_out():
    maybe = [rec(0, shares=900), rec(1, day=None, shares=900)]  # the second may repeat the first
    events, _ = build(*maybe)
    assert [e["possible_repeat_of"] for e in events if e["possible_repeat_of"]] == [
        events[0]["plan_event_id"]
    ]
    events, _ = build(*maybe, fixes=[fix(events[0]["plan_event_id"], "arrangement_type", RULE, NON_RULE)])
    assert [e["possible_repeat_of"] for e in events] == [None]
