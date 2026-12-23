"""Which plan a termination ends, and which trades a plan's links may use."""

from datetime import date

import duckdb
import pytest

from tenb51.fetch.form4 import plan_made_date
from tenb51.release.context import ended_plan_dates, is_buyback
from tenb51.release.reconcile import (
    ReconcileStats,
    _assign_insiders,
    _assign_plan_ids,
    _check_prices,
    _create_links,
    _is_company,
    _review_reason,
)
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


ENDS = "On May 12, 2025, Jane Doe, our CFO, terminated a Rule 10b5-1 trading plan"


@pytest.mark.parametrize(
    "text, want",
    [
        (f"{ENDS} originally adopted on June 3, 2024.", (date(2024, 6, 3), None)),
        (f"{ENDS}. Ms. Doe's plan was originally adopted on June 3, 2024.", (date(2024, 6, 3), None)),
        (f"{ENDS} adopted on June 3, 2024 and amended on July 1, 2024 and August 5, 2024.", (date(2024, 6, 3), date(2024, 8, 5))),
        ("The plan adopted on June 3, 2024 was terminated by Mr. Roe on May 12, 2025.", (None, None)),
        ("Jane Doe and John Roe terminated their plans adopted on June 3, 2024 and July 1, 2024, respectively.", (None, None)),
        (f"{ENDS}. On May 12, 2025, John Roe adopted a plan on June 3, 2024.", (None, None)),
        (f"{ENDS} and adopted a new plan on May 13, 2025.", (None, None)),
    ],
)  # fmt: skip
def test_adoption_date_of_the_plan_ended(text, want):
    assert ended_plan_dates(text, "Jane Doe", D, ["John Roe"]) == want


def test_the_date_in_the_filing_chooses_the_plan():
    first, last = event(1, "adopt", date(2024, 6, 3)), event(2, "adopt", date(2024, 11, 1))
    end, other = event(3, "terminate", D), event(4, "terminate", D)
    end["ended_dates"] = other["ended_dates"] = (date(2024, 6, 5), None)
    _assign_plan_ids([first, last, end, other], ReconcileStats())
    assert end["plan_id"] == first["plan_id"]
    assert other["plan_id"] == last["plan_id"]  # two plans ended that day; the date is of one


def test_a_dated_plan_not_in_the_data_is_not_replaced_by_another():
    last, end = event(1, "adopt", date(2024, 11, 1)), event(2, "terminate", D)
    end["ended_dates"] = (date(2023, 1, 5), None)
    _assign_plan_ids([last, end], ReconcileStats())
    assert end["plan_id"] != last["plan_id"] and end["adoption_date"] == date(2023, 1, 5)


def test_spaces_do_not_make_two_people():
    names = ["Todd Du Chene", "Todd DuChene", "Tod Duchene"]
    events = [dict(event(i, "adopt", D), insider_name=n) for i, n in enumerate(names)]
    _assign_insiders(events, {1: [(7, "DUCHENE TODD")]}, ReconcileStats())
    assert events[0]["insider_id"] == events[1]["insider_id"] == "cik:7"


def test_price_check():
    con = duckdb.connect()
    rows = [("a", "2024-05-01", 50, "Common Stock"), ("b", "2024-05-09", 52, "Common Stock, par value $0.01 per share"),
            ("typo", "2024-05-05", 5100, "Common Stock"), ("fine", "2024-05-05", 60, "Common Stock"),
            ("one side", "2024-05-12", 90, "Common Stock"), ("other class", "2024-05-05", 10, "Preferred Stock"),
            ("last year", "2023-05-05", 51, "Common Stock"),
            ("c", "2023-05-01", 20, "Common Stock"), ("e", "2023-05-08", 21, "Common Stock")]  # fmt: skip
    con.execute("""CREATE TABLE trades (trade_id VARCHAR, transaction_date DATE, price DOUBLE, security_title VARCHAR, issuer_cik INT DEFAULT 1,
        transaction_code VARCHAR DEFAULT 'S', acquired_disposed VARCHAR DEFAULT 'D', is_derivative BOOLEAN DEFAULT FALSE, shares DOUBLE DEFAULT 7,
        superseded_by VARCHAR, is_joint_filer_copy BOOLEAN, filing_date DATE DEFAULT '2024-05-13', accession VARCHAR,
        price_check VARCHAR DEFAULT 'not_checked', price_check_reason VARCHAR)""")
    for r in rows:
        con.execute(
            "INSERT INTO trades (trade_id, transaction_date, price, security_title, accession) VALUES (?, ?, ?, ?, ?)",
            [*r, r[0]],
        )
    unusual = "SELECT trade_id, price_check_reason FROM trades WHERE price_check = 'unusual' ORDER BY 1"
    _check_prices(con)
    assert con.execute(unusual).fetchall() == [
        ("last year", "transaction_year")
    ]  # the others near "typo" disagree
    con.execute("DELETE FROM trades WHERE trade_id = 'one side'")
    _check_prices(con)
    assert con.execute(unusual).fetchall() == [("last year", "transaction_year"), ("typo", "decimal_point")]
    assert con.execute("SELECT price_check FROM trades WHERE trade_id = 'other class'").fetchone() == (
        "not_checked",
    )


def test_father_and_son_stay_two_people():
    events = [
        dict(event(i, "adopt", D), insider_name=n)
        for i, n in enumerate(["J. Frank Harrison, Jr.", "J. Frank Harrison, III"])
    ]
    _assign_insiders(events, {1: [(7, "HARRISON J FRANK III")]}, ReconcileStats())
    assert events[1]["insider_id"] == "cik:7" != events[0]["insider_id"]


@pytest.mark.parametrize(
    "text, want",
    [
        (
            "Sold under a Rule 10b5-1 trading plan adopted by the reporting person on August 26,2008.",
            date(2008, 8, 26),
        ),
        ("Sold pursuant to a 10b5-1 plan dated March 8th, 2021.", date(2021, 3, 8)),
        ("Rule 10b5-1 plan adopted by TA Associates, Inc. on Febuary 12, 2010.", date(2010, 2, 12)),
        ("A 10b5-1 Trading Plan, entered into on 11-3-16.", date(2016, 11, 3)),
        ("Rule 10b5-1 plans adopted by TA Associates, L.P. on February 29, 2012 and March 1, 2012.", None),
        ("Rule 10b5-1 plan, which was adopted prior to September 7, 2021.", None),
        ("10b5-1 plan adopted to cover taxes on the vesting on March 2, 2022.", None),
        ("Sold by the Trust dated 5/8/2014 pursuant to its Rule 10b5-1 trading plan.", None),
        ("A 10b5-1 plan. Shares from the 2016 incentive plan dated May 3, 2016.", None),
        ("A 10b5-1 plan adopted on Mary 14, 2011.", None),
    ],
)
def test_loosely_written_footnote_dates(text, want):
    assert plan_made_date(text) == want


def test_the_company_is_not_an_insider():
    ours = "In January 2008, we adopted a 10b5-1 plan to repurchase our common stock."
    theirs = "Our stock repurchase program continues. Members of Cumberland's Board of Directors entered into 10b5-1 plans."
    assert is_buyback(ours) and not is_buyback(theirs)
    row = dict(insider_cik=None, issuer_name="TELEPHONE & DATA SYSTEMS INC /DE/", is_buyback=True)
    assert _is_company(row | {"insider_name": "TDS"})
    assert _is_company(row | {"insider_name": "the Company", "is_buyback": None})
    assert not _is_company(row | {"insider_name": "TDS", "is_buyback": False})
    assert not _is_company(row | {"insider_name": "Carlson"})
    assert not _is_company(
        row | {"insider_name": "Telephone", "insider_cik": 5}
    )  # a Form 4 filer of that name


def test_review_reason():
    row = dict(needs_review=True, xbrl_llm_agree=None, why=["reading_check"], insider_name="Jane Doe", filing_accession="a", passage_sha256="p", action_date=None)  # fmt: skip
    checks = {("a", None): {"quote_not_in_text", "date_not_in_text"}}
    assert _review_reason(row, set(), checks) == "quote_not_in_text;date_not_in_text"
    assert _review_reason(row | {"action_date": D}, set(), checks) == "quote_not_in_text"
    assert _review_reason(row, set(), {}) == "other_check"
    assert _review_reason(row | {"insider_name": "Mr. Doe"}, set(), {}) == "surname_only"
    assert _review_reason(row | {"needs_review": False}, set(), checks) is None
