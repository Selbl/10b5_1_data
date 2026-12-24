"""Where a filing's tags are wrong and its text settles it, and plans held by an insider's trust."""

from __future__ import annotations

from datetime import date

import duckdb
import pytest

from tenb51.extract.trusts import display_name, owner_of, owner_on_form4
from tenb51.fetch.form4 import footnote_plan_date, not_adoption_dates
from tenb51.release.reconcile import ReconcileStats, _create_links, _match_filing, build_plans

from .test_matching import NON_RULE, D, rec, warehouse

END = date(2025, 3, 31)


def tag(name="Jane Q. Doe", **kw):
    empty = dict(passage_sha256=None, llm_provider=None, llm_model=None, llm_prompt_version=None)
    return rec(name=name, extraction_method="xbrl", **(empty | kw))


def match(*records):
    stats = ReconcileStats()
    return _match_filing([r if isinstance(r, dict) else r.model_dump() for r in records], True, stats), stats


@pytest.mark.parametrize("k", [1_000, 1_000_000])
def test_share_count_tagged_with_the_wrong_scale(k):
    (row,), _ = match(tag(shares=48_700 * k), rec(shares=48_700))
    assert (row["aggregate_shares"], row["tagged_shares"], row["needs_review"]) == (48_700, 48_700 * k, True)


def test_share_counts_that_differ_otherwise_keep_the_tag():
    (row,), _ = match(tag(shares=5_000), rec(shares=4_000))
    assert row["aggregate_shares"] == 5_000 and "tagged_shares" not in row


def test_scheduled_end_tagged_as_a_termination():
    (row,), stats = match(tag(end=END), tag(action="terminate", day=END), rec(end=END))
    assert (row["action"], row["end_tagged_as_termination"]) == ("adopt", END)
    assert stats.scheduled_ends_tagged_as_terminations == 1
    # the old plan's real termination in the text stays, with its own date
    rows, _ = match(tag(end=END), tag(action="terminate", day=END), rec(end=END), rec(action="terminate"))
    assert [(r["action"], r["plan_date"]) for r in rows] == [("adopt", D), ("terminate", D)]


def test_a_termination_the_text_reports_on_that_day_stays():
    rows, _ = match(tag(action="terminate", day=END), rec(end=END), rec(action="terminate", day=END))
    assert "terminate" in [r["action"] for r in rows]


def test_modification_tagged_as_a_termination_and_an_adoption():
    (row,), _ = match(
        tag(shares=None, end=date(2026, 1, 1)), tag(shares=900, end=END), rec(action="modify", shares=900, end=END)
    )[0][:1], None  # fmt: skip
    assert (row["action"], row["plan_end_date"]) == ("modify", END)
    rows, _ = match(tag(shares=900), tag(action="terminate"), rec(action="modify", shares=900))
    assert [(r["action"], r["aggregate_shares"]) for r in rows] == [("modify", 900)]


def test_plan_tagged_as_rule_and_non_rule_is_kept_once_with_the_type_read():
    (row,), _ = match(tag(shares=9), tag(shares=9, arrangement_type=NON_RULE), rec(shares=9))
    assert row["arrangement_type"] == "rule10b5_1"
    # two readings: two plans
    rows, _ = match(
        tag(shares=9), tag(shares=9, arrangement_type=NON_RULE), rec(shares=9), rec(shares=9, arrangement_type=NON_RULE)
    )  # fmt: skip
    assert len(rows) == 2


def test_name_comes_from_the_text_when_date_and_shares_match():
    (row,), _ = match(tag("Kirk Lusk", shares=700), rec(name="Ernie Garateix", shares=700))
    assert (row["insider_name"], row["needs_review"]) == ("Ernie Garateix", True)
    (row,), _ = match(tag("Seth Krauss", shares=700), rec(name="Mr. Krauss", shares=700))
    assert row["insider_name"] == "Seth Krauss"


def test_renamed_row_keeps_the_form4_match_of_the_tags_spelling():
    from tenb51.release.reconcile import _assign_insiders, _spelling_of

    e = {"issuer_cik": 1, "insider_name": "Joseph F. Doe", "tagged_name": "Mr. Doe"}
    other = {"issuer_cik": 1, "insider_name": "Ann Lee", "tagged_name": "Sam Roe"}
    _assign_insiders([e, other], {1: [(7, "DOE JOSEPH M"), (8, "ROE SAM")]}, ReconcileStats())
    assert (e["insider_cik"], e["insider_name"], other["insider_cik"]) == (7, "Joseph F. Doe", None)
    assert _spelling_of("Daniel O’Connell", "Daniel O'Connell") and not _spelling_of("Cindy Lee", "John Lee")
    # "Dr. Doe's children" is not a way to write Dr. Doe
    (row,), _ = match(tag("Dr. Doe’s children", shares=700), rec(name="Dr. Doe", shares=700))
    assert row["insider_name"] == "Dr. Doe"


def test_tag_with_only_a_name_is_dropped_when_the_plan_is_there():
    rows, stats = match(tag(shares=7), tag(day=None), rec(shares=7))
    assert len(rows) == 1 and stats.empty_tags_dropped == 1
    assert len(match(tag(day=None))[0]) == 1


def test_termination_after_the_filing_does_not_end_the_plan():
    con = warehouse([tag(), tag(action="terminate", day=date(2025, 6, 1))])
    events, _ = build_plans(con, {"filings", "plan_records"}, ReconcileStats())
    end = next(e for e in events if e["action"] == "terminate")
    assert end["needs_review"] and "probably the scheduled end" in end["notes"]


# ------------------------------------------------------------------ trusts

OWNERS = {1: {"GILES JEFFREY D"}, 2: {"HANSON JOHN V"}, 3: {"ROPER MARTIN F", "Roper Martin"}}


@pytest.mark.parametrize(
    "entity, sentence, owner",
    [
        ("Jeffrey D. Giles Revocable Trust", "The Jeffrey D. Giles Revocable Trust adopted a plan.", 1),
        (
            "AFF Services, Inc.",
            "AFF Services, Inc., controlled by Jeffrey Giles, a director, adopted a plan.",
            1,
        ),
        (
            "P.S. Roper Family Trust",
            "P.S. Roper Family Trust, a trust controlled by Martin Roper, adopted a plan.",
            3,
        ),
        (
            "Hanson Partners, LLC",
            "Hanson Partners, LLC, owned by the family of John K. Hanson, adopted a plan.",
            None,
        ),
        ("Acme Corporation", "Acme Corporation and Jeffrey Giles adopted a plan through his broker.", None),
        (
            "Big Capital Fund, L.P.",
            "Big Capital Fund, L.P., an affiliate of Jeffrey Giles, adopted a plan.",
            None,
        ),
        ("GH LLC", "GH LLC, controlled by Jeffrey Giles and Martin Roper, adopted a plan.", None),
        ("Company officers", "Company officers, among them Jeffrey Giles, adopted plans.", None),
    ],
)
def test_owner_of(entity, sentence, owner):
    assert owner_of(entity, None, sentence, sentence, OWNERS, "Acme Corp") == owner


def test_owner_on_form4_and_display_name():
    assert owner_on_form4("Doe Family Trust", {5: "DOE JANE Q"}) == 5
    assert owner_on_form4("Third Rock Ventures III, L.P.", {5: "TEPPER ROBERT I"}) is None
    assert display_name("ROPER MARTIN F") == "Martin F. Roper"
    assert display_name("O HANLEY RONALD P") == "Ronald P. O'Hanley"


def test_plans_of_two_trusts_of_one_insider_stay_apart():
    from tenb51.release.matching import compare_events

    base = dict(arrangement_type="rule10b5_1", action_date=D, aggregate_shares=5, plan_end_date=END,
                filing_accession="a", extraction_method="llm", passage_sha256="p")  # fmt: skip
    assert compare_events(base | {"held_by": "A Trust"}, base | {"held_by": "B Trust"})[0] == "different"
    assert compare_events(base | {"held_by": "A Trust"}, base | {"held_by": "A Trust"})[0] == "same"


# ------------------------------------------------------------------ footnotes and links


def test_limits_and_ends_are_not_adoption_dates():
    prior = "Sold under a Rule 10b5-1 plan adopted by the reporting person prior to February 27, 2023."
    assert footnote_plan_date(prior) is None and not_adoption_dates(prior) == {date(2023, 2, 27)}
    assert footnote_plan_date("Rule 10b5-1 plan adopted for options that expire on March 3, 2024") is None
    both = "A Rule 10b5-1 plan adopted on May 3, 2023, which expires on May 3, 2024."
    assert footnote_plan_date(both) == date(2023, 5, 3)


def test_checkbox_trade_whose_footnote_dates_another_plan_is_not_linked():
    con = duckdb.connect()
    con.execute("""CREATE TABLE plans AS SELECT 'P' plan_id, 1 issuer_cik, 'i' insider_id, 'adopt' AS action,
        DATE '2024-01-10' action_date, DATE '2024-02-01' filing_date, NULL::DATE plan_end_date, FALSE intended_only""")
    con.execute("""CREATE TABLE trades AS SELECT id trade_id, id accession, 1 issuer_cik, 'i' insider_id, d::DATE footnote_plan_adoption_date,
        DATE '2024-05-01' transaction_date, 'S' transaction_code, TRUE rule_10b5_1_checkbox, NULL superseded_by
        FROM (VALUES ('undated', NULL), ('other', '2023-09-01'), ('typo', '2024-01-11'), ('this', '2024-01-10')) v(id, d)""")
    _create_links(con)
    got = dict(con.execute("SELECT trade_id, link_method FROM plan_trade_links").fetchall())
    assert got == {"undated": "checkbox_window", "typo": "checkbox_window", "this": "footnote_date"}
