"""Which plan a termination ends, and which trades a plan's links may use."""

from datetime import date

import duckdb
import pytest

from tenb51.fetch.form4 import plan_made_date
from tenb51.release.context import ended_plan_dates, ended_plan_end, is_buyback, notes, plan_ran_out
from tenb51.release.corrections import Correction
from tenb51.release.reconcile import (
    ReconcileStats,
    _assign_insiders,
    _assign_plan_ids,
    _check_prices,
    _correct_plans,
    _create_links,
    _drop_plans_that_ended_on_time,
    _is_company,
    _review_reason,
    _set_scheduled_ends,
    _settle_plans_that_ran_out,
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
    con.execute("""CREATE TABLE trades AS SELECT id trade_id, id accession, 1 issuer_cik, 'i' insider_id, fn::DATE footnote_plan_adoption_date,
        d::DATE transaction_date, code transaction_code, TRUE rule_10b5_1_checkbox, NULL superseded_by
        FROM (VALUES ('early', '2024-04-08', 'S', NULL), ('later', '2024-04-09', 'S', NULL), ('early, old rules', '2023-01-20', 'S', NULL),
                     ('grant', '2024-06-01', 'A', NULL), ('tax', '2024-06-01', 'F', '2024-01-10'),
                     ('early, dated', '2024-02-01', 'S', '2024-01-10')) v(id, d, code, fn)""")
    _create_links(con)
    got = con.execute(
        "SELECT trade_id, string_agg(plan_id, ' ' ORDER BY plan_id) FROM plan_trade_links GROUP BY 1"
    ).fetchall()
    assert dict(got) == {"early": "old", "later": "new old", "early, old rules": "old", "early, dated": "new"}


def test_checkbox_links_give_way_to_the_plan_dates_elsewhere_on_the_form():
    con = duckdb.connect()
    con.execute("""CREATE TABLE plans AS SELECT 'p' plan_id, 1 issuer_cik, 'i' insider_id, 'adopt' AS action, DATE '2024-01-10' action_date,
        DATE '2024-02-01' filing_date, NULL::DATE plan_end_date, FALSE intended_only""")
    con.execute("""CREATE TABLE trades AS SELECT id trade_id, f accession, 1 issuer_cik, 'i' insider_id, fn::DATE footnote_plan_adoption_date,
        DATE '2024-06-01' transaction_date, 'S' transaction_code, TRUE rule_10b5_1_checkbox, NULL superseded_by
        FROM (VALUES ('no dates', 'a', NULL), ('other plan', 'b', NULL), ('b2', 'b', '2023-09-01'), ('near', 'c', NULL), ('c2', 'c', '2024-01-20'),
                     ('both', 'd', NULL), ('d2', 'd', '2023-09-01'), ('d3', 'd', '2024-01-10')) v(id, f, fn)""")
    _create_links(con)
    got = con.execute(
        "SELECT trade_id FROM plan_trade_links WHERE link_method = 'checkbox_window'"
    ).fetchall()
    assert {t for (t,) in got} == {"no dates", "near", "both"}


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


def fix(i, key, field, old, new, status="accepted"):
    return Correction(f"C{i}", status, "plans", str(key), field, old, new)


def test_a_corrected_date_decides_which_plan_was_ended():
    events = [event(1, "adopt", date(2024, 6, 3)), event(2, "adopt", D), event(3, "terminate", D)]
    for e in events:
        e.update(possible_repeat_of=None, why=["dates_differ"], needs_review=True, xbrl_llm_agree=False, insider_name="Jane Doe", passage_sha256="p")  # fmt: skip
    later = date(2025, 7, 30)
    fixes = [fix(1, 3, "action_date", str(D), str(later)), fix(2, 3, "adoption_date", "2024-06-03", str(D)),
             fix(3, 1, "action_date", "2020-01-01", "2020-01-02"), fix(4, 1, "aggregate_shares", "", "5", "pending")]  # fmt: skip
    assert _correct_plans(events, fixes) == {"C1", "C2"}  # 3 is stale, 4 waits
    _assign_plan_ids(events, ReconcileStats())
    assert events[2]["plan_id"] == events[1]["plan_id"] != events[0]["plan_id"]
    assert events[2]["adoption_date"] == D and events[2]["action_date"] == later
    assert _review_reason(events[2], set(), {}) is None and not events[2]["needs_review"]
    assert _review_reason(events[0], set(), {}) == "dates_differ" and events[0]["needs_review"]


def test_a_corrected_row_that_repeats_another_is_marked():
    a, b = event(1, "adopt", D, 5), event(2, "adopt", date(2025, 1, 1), 5) | {"filing_accession": "b"}
    for e in (a, b):
        e["possible_repeat_of"] = None
    _correct_plans([a, b], [fix(1, 2, "action_date", "2025-01-01", str(D))])
    assert b["possible_repeat_of"] == "1" and a["possible_repeat_of"] is None


def test_an_undated_termination_ends_a_plan_adopted_before_the_filing():
    old, new, end = (
        event(1, "adopt", date(2024, 6, 3)),
        event(2, "adopt", date(2026, 9, 9)),
        event(3, "terminate", None),
    )
    _assign_plan_ids([old, new, end], ReconcileStats())
    assert end["plan_id"] == old["plan_id"]


def test_a_stated_date_is_not_lost_to_an_earlier_guess():
    old, new = event(1, "adopt", date(2024, 1, 2)), event(2, "adopt", date(2024, 6, 3))
    guess, stated = event(3, "terminate", None), event(4, "terminate", D)
    stated["ended_dates"] = (date(2024, 6, 3), None)
    _assign_plan_ids([old, new, guess, stated], ReconcileStats())
    assert stated["plan_id"] == new["plan_id"] and guess["plan_id"] == old["plan_id"]


def test_ended_date_after_intended_to_satisfy():
    said = "On July 15, 2025, Jane Doe terminated a Rule 10b5-1 trading arrangement intended to satisfy the affirmative defense of Rule 10b5-1(c) that was adopted on May 20, 2022."
    assert ended_plan_dates(said, "Jane Doe", date(2025, 7, 15)) == (date(2022, 5, 20), None)
    said = "Jane Doe terminated a trading plan on July 15, 2025. The plan, which was adopted on August 28, 2024 and was to expire soon, covered shares."
    assert ended_plan_dates(said, "Jane Doe", date(2025, 7, 15)) == (date(2024, 8, 28), None)


def test_a_removed_row_gives_nothing_to_the_others():
    real, false, end = (
        event(1, "adopt", date(2024, 6, 3)),
        event(2, "adopt", date(2025, 1, 1)),
        event(3, "terminate", D),
    )
    copy = event(4, "adopt", date(2024, 6, 3)) | {"possible_repeat_of": "2"}
    for e in (real, false, end):
        e["possible_repeat_of"] = None
    events = [real, false, end, copy]
    assert _correct_plans(events, [fix(1, 2, "__delete__", "", "")]) == {"C1"}
    assert events == [real, end, copy] and copy["possible_repeat_of"] is None
    _assign_plan_ids(events, ReconcileStats())
    assert end["plan_id"] == real["plan_id"]


def test_a_date_can_be_corrected_to_unknown():
    e = event(1, "adopt", D) | {"possible_repeat_of": None}
    fixes = [fix(1, 1, "action_date", str(D), ""), fix(2, 1, "adoption_date", str(D), "")]
    assert "C1" in _correct_plans([e], fixes)
    _assign_plan_ids([e], ReconcileStats())
    assert e["action_date"] is None and e["adoption_date"] is None


def test_a_removed_share_count_is_explained_in_the_notes():
    e = event(1, "adopt", D, 5000) | {"possible_repeat_of": None, "tagged_shares": 5}
    c = Correction("C1", "accepted", "plans", "1", "aggregate_shares", "5000", "", "This is a dollar amount")
    assert _correct_plans([e], [c]) == {"C1"} and e["aggregate_shares"] is None
    assert notes(e) == "A share count of 5,000 was removed. This is a dollar amount."


def test_intended_only_and_direction_can_be_corrected():
    e = {**event(1, "adopt", D), "possible_repeat_of": None, "intended_only": False, "direction": "sale"}
    fixes = [fix(1, 1, "intended_only", "false", "true"), fix(2, 1, "direction", "sale", "unknown")]
    assert _correct_plans([e], fixes) == {"C1", "C2"}
    assert e["intended_only"] is True and e["direction"] == "unknown"


def test_a_corrected_name_drops_what_was_known_about_the_first_person():
    e = event(1, "adopt", D) | {"possible_repeat_of": None, "insider_name": "Jo Signer", "why": []}
    e |= {"insider_id": "cik:5", "insider_cik": 5, "insider_title": "Chief Financial Officer"}
    assert _correct_plans([e], [fix(1, 1, "insider_name", "Jo Signer", "Ann Seller")]) == {"C1"}
    assert e["insider_name"] == "Ann Seller" and e["insider_cik"] is None and e["insider_title"] is None
    assert e["insider_id"].startswith("name:1:")


@pytest.mark.parametrize(
    "text, want",
    [
        (f"{ENDS}. The plan was entered into on June 3, 2024.", date(2024, 6, 3)),
        (f"{ENDS}. The plan covered 5 shares. It was adopted by Ms. Doe on June 3, 2024.", date(2024, 6, 3)),
        ("On June 3, 2024, Jane Doe adopted a trading plan. On May 12, 2025, Ms. Doe terminated that plan.", date(2024, 6, 3)),
        (f"{ENDS}. On May 13, 2025, Ms. Doe entered into a new plan.", None),
    ],
)  # fmt: skip
def test_adoption_date_in_the_sentences_around_the_termination(text, want):
    assert ended_plan_dates(text, "Jane Doe", D, ["John Roe"])[0] == want


ROW = "Jane Doe, CFO | {} | 5/12/2025 | X | {} | {}"


@pytest.mark.parametrize(
    "text, want",
    [
        (f"{ENDS} for the sale of 9 shares until March 7, 2026.", date(2026, 3, 7)),
        (f"{ENDS}. The plan was scheduled to expire on the earlier of March 7, 2026 or the sale of all shares.", date(2026, 3, 7)),
        (f"{ENDS} to sell 9 shares between July 1, 2025 and March 7, 2026.", date(2026, 3, 7)),
        (f"{ENDS}. On May 14, 2025, Ms. Doe adopted a plan that expires on March 7, 2026.", None),
        (f"{ENDS} and entered into a new plan that expires on March 7, 2026.", None),
        (f"{ENDS}. Following the termination of the plan, on June 1, 2025, Ms. Doe adopted another.", None),
        (f"{ENDS}, effective May 14, 2025.", None),
        (f"{ENDS}. Her employment terminated on May 31, 2025.", None),
        ("\n".join([ROW.format("Adoption", "9", "12/31/2026"), ROW.format("Termination", "5", "3/7/2026")]), date(2026, 3, 7)),
        ("\n".join([ROW.format("Termination", "7", "2/28/2028"), "Officer | Termination | 5/12/2025 | X | 5 | 3/7/2026"]), date(2026, 3, 7)),
        ("\n".join([ROW.format("Termination", "7", "2/28/2028"), "Officer | Termination | 5/12/2025 | X | 6 | 3/7/2026"]), None),
    ],
)  # fmt: skip
def test_scheduled_end_of_the_plan_ended(text, want):
    assert ended_plan_end(text, "Jane Doe", D, ["John Roe"], shares=5) == want


def test_a_plan_that_expired_was_not_terminated():
    def ran_out(s):
        return plan_ran_out(s, "Jane Doe", D, ["John Roe"])

    assert ran_out("The plan Jane Doe adopted on June 3, 2024 expired by its terms on May 12, 2025.")
    assert ran_out("On May 12, 2025, the plan of Jane Doe terminated upon the execution of all orders.")
    assert not ran_out(f"{ENDS} before it expired.")
    assert not ran_out("The plan of John Roe expired on May 12, 2025.")
    assert not ran_out(f"{ENDS} that would have expired in 2026.")


def test_the_day_a_plan_expired_becomes_its_end():
    plan, gone, alone = (
        event(1, "adopt", date(2024, 6, 3)),
        event(2, "terminate", D),
        event(3, "terminate", D),
    )
    alone["insider_id"] = "other"
    for e in (gone, alone):
        e["ran_out"], e["ended_dates"] = True, (date(2024, 6, 3), None)
    events = [plan, gone, alone]
    _settle_plans_that_ran_out(events, ReconcileStats())
    assert events == [plan, alone] and plan["plan_end_date"] == D
    # the only record of that plan: kept as the adoption the filing dates
    assert (alone["action"], alone["action_date"], alone["plan_end_date"]) == ("adopt", date(2024, 6, 3), D)


def test_a_guess_skips_plans_that_were_over_or_replace_the_one_ended():
    over = event(1, "adopt", date(2024, 9, 1)) | {"plan_end_date": date(2025, 3, 1)}
    ended, new = event(2, "adopt", date(2024, 6, 3)), event(3, "adopt", date(2025, 5, 9))
    end = event(4, "terminate", D)
    _assign_plan_ids([over, ended, new, end], ReconcileStats())
    assert end["plan_id"] == ended["plan_id"]


def test_scheduled_end_taken_from_the_adoption_only_when_the_plan_is_sure():
    until = {"plan_end_date": date(2026, 3, 7)}
    plan, end = event(1, "adopt", date(2024, 6, 3), 5) | until, event(2, "terminate", D, 5)
    _assign_plan_ids([plan, end], ReconcileStats())
    _set_scheduled_ends([plan, end], ReconcileStats())
    assert end["plan_end_date"] == date(2026, 3, 7) and "from the plan's adoption" in end["notes"]
    plan, end = event(1, "adopt", date(2024, 6, 3), 5) | until, event(2, "terminate", D)
    _assign_plan_ids([plan, end], ReconcileStats())
    _set_scheduled_ends([plan, end], ReconcileStats())
    assert end["plan_end_date"] == date(2026, 3, 7)  # the same filing reports both
    plan, end = event(1, "adopt", date(2024, 6, 3), 5) | until, event(2, "terminate", D)
    plan["filing_accession"] = "b"
    _assign_plan_ids([plan, end], ReconcileStats())
    _set_scheduled_ends([plan, end], ReconcileStats())
    assert end.get("plan_end_date") is None


def test_the_end_of_the_replacing_plan_is_not_the_end_of_the_plan_ended():
    new = event(1, "adopt", D) | {"plan_end_date": date(2027, 1, 1)}
    end = event(2, "terminate", D) | {"plan_end_date": date(2027, 1, 1), "ended_end": date(2026, 3, 7)}
    _set_scheduled_ends([new, end], ReconcileStats())
    assert end["plan_end_date"] == date(2026, 3, 7)


def test_a_plan_that_ended_on_the_day_an_earlier_filing_gave_ran_out():
    plan, end = event(1, "adopt", date(2024, 3, 1)), event(2, "terminate", D)
    plan["plan_end_date"] = D
    for filed, left in (
        (date(2024, 5, 1), 1),
        (date(2025, 6, 1), 2),
    ):  # reported before that day, and after it
        plan["filing_date"] = filed
        events = [dict(plan), dict(end)]
        _assign_plan_ids(events, ReconcileStats())
        _drop_plans_that_ended_on_time(events, ReconcileStats())
        assert len(events) == left


def test_a_plan_adopted_days_before_an_undated_termination_was_filed_replaces_the_plan_ended():
    old, new = event(1, "adopt", date(2024, 3, 1)), event(2, "adopt", date(2024, 9, 2))
    end = event(3, "terminate", None)
    old["filing_date"], end["filing_date"], new["filing_date"] = (
        date(2024, 5, 1),
        date(2024, 9, 5),
        date(2024, 11, 5),
    )
    _assign_plan_ids([old, new, end], ReconcileStats())
    assert end["adoption_date"] == date(2024, 3, 1)


def test_more_ways_to_date_the_plan_that_ended():
    said = [
        ("On July 31, 2003, the plan entered into by Mr. Roe on September 13, 2002 was terminated.", date(2003, 7, 31), date(2002, 9, 13)),
        ("On February 28, 2006, Ann Roe cancelled the Rule 10b5-1 trading plan he established on November 30, 2005.", date(2006, 2, 28), date(2005, 11, 30)),
        ("Dr. Roe’s previous trading arrangement dated January 10, 2023 was cancelled.", date(2024, 5, 9), date(2023, 1, 10)),
    ]  # fmt: skip
    for text, end, adopted in said:
        assert ended_plan_dates(text, "Ann Roe", end)[0] == adopted
    text = "The plan of Ms. Roe would have expired on December 9, 2024 had it not been terminated on August 5, 2024."
    assert ended_plan_end(text, "Ann Roe", date(2024, 8, 5)) == date(2024, 12, 9)
    text = "Ms. Roe's plan terminated on May 1, 2026, as all of the shares under the plan were sold."
    assert plan_ran_out(text, "Ann Roe", date(2026, 5, 1))


def test_a_termination_keeps_the_date_its_filing_gives_when_the_adoption_has_none():
    plan, end = event(1, "adopt", None), event(2, "terminate", D)
    plan["filing_date"], end["ended_dates"] = date(2024, 8, 1), (date(2024, 6, 3), None)
    _assign_plan_ids([plan, end], ReconcileStats())
    assert end["plan_id"] == plan["plan_id"]
    assert end["adoption_date"] == date(2024, 6, 3) and plan["adoption_date"] is None
