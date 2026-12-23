"""Which plan a termination ends, and which trades a plan's links may use."""

from datetime import date

import duckdb
import pytest

from tenb51.release.reconcile import ReconcileStats, _assign_plan_ids, _create_links
from tenb51.schema import normalize_name

D = date(2025, 5, 12)


def event(i, action, day, shares=None, kind="rule10b5_1"):
    return dict(plan_event_id=str(i), issuer_cik=1, insider_id="i", action=action, action_date=day,
                arrangement_type=kind, filing_accession="a", filing_date=date(2025, 8, 1),
                aggregate_shares=shares, intended_only=False)  # fmt: skip


def test_termination_on_the_day_of_a_new_plan_ends_the_older_plan():
    old, new, end = (
        event(1, "adopt", date(2024, 6, 3), 9),
        event(2, "adopt", D, 5),
        event(3, "terminate", D, 5),
    )
    _assign_plan_ids([old, new, end], ReconcileStats())
    assert end["plan_id"] == old["plan_id"] and end["adoption_date"] == date(2024, 6, 3)


def test_the_replaced_plan_may_be_unknown():
    new, end = event(1, "adopt", D), event(2, "terminate", D)
    _assign_plan_ids([new, end], ReconcileStats())
    assert end["plan_id"] != new["plan_id"] and end["adoption_date"] is None


def test_checkbox_links_skip_the_cooling_off_period_and_grants():
    con = duckdb.connect()
    con.execute("""CREATE TABLE plans AS SELECT * FROM (VALUES ('old', DATE '2023-01-10'), ('new', DATE '2024-01-10')) v(plan_id, action_date),
        (SELECT 1 issuer_cik, 'i' insider_id, 'adopt' AS action, DATE '2024-02-01' filing_date, NULL::DATE plan_end_date, FALSE intended_only)""")
    con.execute("""CREATE TABLE trades AS SELECT id trade_id, 1 issuer_cik, 'i' insider_id, fn::DATE footnote_plan_adoption_date,
        d::DATE transaction_date, code transaction_code, TRUE rule_10b5_1_checkbox, NULL superseded_by
        FROM (VALUES ('early', '2024-04-08', 'S', NULL), ('later', '2024-04-09', 'S', NULL), ('early, old rules', '2023-01-20', 'S', NULL),
                     ('grant', '2024-06-01', 'A', NULL), ('tax', '2024-06-01', 'F', '2024-01-10'),
                     ('early, dated', '2024-02-01', 'S', '2024-01-10')) v(id, d, code, fn)""")
    _create_links(con)
    got = con.execute(
        "SELECT trade_id, string_agg(plan_id, ' ' ORDER BY plan_id) FROM plan_trade_links GROUP BY 1"
    ).fetchall()
    assert dict(got) == {"early": "old", "later": "new old", "early, old rules": "old", "early, dated": "new"}


@pytest.mark.parametrize(
    "a, b",
    [("Morgan O’Brien", "Morgan O'Brien"), ("O'BRIEN MORGAN", "O BRIEN MORGAN"), ("D’Angelo", "D'Angelo")],
)
def test_apostrophes_do_not_make_two_names(a, b):
    assert normalize_name(a) == normalize_name(b)


def test_middle_initial_o_is_kept():
    assert (
        normalize_name("Daniel O. Smith") == "daniel o smith" and normalize_name("DOE JANE O") == "doe jane o"
    )
