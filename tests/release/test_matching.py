"""One person under several spellings, one plan in several filings."""

from __future__ import annotations

from datetime import date

import duckdb
import pytest

from tenb51 import schema as S
from tenb51.release.matching import best_unique, is_entity, is_group, name_score
from tenb51.release.reconcile import ReconcileStats, build_plans, reconcile

RULE, NON_RULE = "rule10b5_1", "non_rule10b5_1"
D = date(2024, 2, 15)
FILED = [date(2024, 5, 1), date(2024, 8, 1), date(2024, 11, 1)]


def _write(con, name, rows):
    import pyarrow as pa

    model = S.ALL_MODELS[name]
    table = [{c: r.model_dump(mode="python").get(c) for c in model.model_fields} for r in rows]
    con.register("tmp_rows", pa.Table.from_pylist(table))
    con.execute(f"CREATE TABLE wh.{name} AS SELECT * FROM tmp_rows")
    con.unregister("tmp_rows")


def warehouse(records, trades=()):
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS wh")
    accs = {(r.accession, r.cik) for r in records}
    _write(
        con,
        "filings",
        [
            S.Filing(accession=a, cik=c, form="10-Q", filed_date=FILED[int(a[-1])], period_of_report=None)
            for a, c in accs
        ],
    )
    _write(con, "plan_records", records)
    if trades:
        _write(con, "trades", trades)
    return con


def rec(quarter=0, name="Jane Q. Doe", day=D, shares=None, end=None, passage="p", **kw):
    base = dict(
        accession=f"0009000001-24-00000{quarter}",
        cik=1,
        insider_name=name,
        action="adopt",
        arrangement_type=RULE,
        plan_date=day,
        plan_end_date=end,
        aggregate_shares=shares,
        extraction_method="llm",
        passage_sha256=f"{passage}{quarter}",
        llm_provider="x",
        llm_model="m",
        llm_prompt_version="1",
    )
    return S.PlanRecord(**{**base, **kw})


def release(*records, trades=()):
    con = warehouse(list(records), trades)
    stats = ReconcileStats()
    tables = {"filings", "plan_records"} | ({"trades"} if trades else set())
    return build_plans(con, tables, stats)[0], stats


def form4(acc, owner, name, key="nonderiv:0", **kw):
    base = dict(
        accession=acc,
        issuer_cik=1,
        owner_cik=owner,
        owner_name=name,
        insider_id=S.make_insider_id(name, 1, owner),
        table="nonderiv",
        row_key=key,
        transaction_date=date(2024, 6, 3),
        transaction_code="S",
        acquired_disposed="D",
        shares=100,
        price=10.5,
        filed_date=date(2024, 6, 4),
        form="4",
        extraction_method="form4_xml",
    )
    return S.Trade(**{**base, **kw})


# ------------------------------------------------------------------ names


@pytest.mark.parametrize(
    "a, b",
    [
        ("Jane Q. Doe", "DOE JANE Q"),
        ("Dr. John Smith Jr.", "SMITH JOHN"),
        ("Robert A. Smith", "Bob Smith"),
        ("Robert J. Smith", "SMITH ROBERT JAMES"),
        ("J. Timothy Cook", "Tim Cook"),
        ("Jeffrey S. Jankowsky", "Jeff Jankowski"),
        ("Catherine A. Gridley", "Katherine Gridley"),
        ("Aart de Geus", "DE GEUS AART"),
    ],
)
def test_same_person(a, b):
    assert name_score(a, b) and name_score(a, b) == name_score(b, a)


@pytest.mark.parametrize(
    "a, b",
    [
        ("John Smith", "SMITH JANE"),
        ("John A. Smith", "John B. Smith"),
        ("John Smith Sr.", "John Smith Jr."),
        ("Smith", "SMITH JOHN"),
        ("Russo Fidelma", "RUSSO PATRICIA F"),  # both filed Form 4s for one issuer in December 2026
        ("Bell John R.", "Ringenbach John"),
        ("Daniel Lee", "Danielle Lee"),
    ],
)
def test_different_people(a, b):
    assert not name_score(a, b) and not name_score(b, a)


def test_a_name_that_fits_two_people_fits_none():
    people = {1: {"SMITH JOHN A"}, 2: {"SMITH JOHN B"}, 3: {"HOUSTON ANDREW"}}
    assert best_unique("John Smith", people) == (None, True)
    assert best_unique("John A. Smith", people) == (1, False)
    assert best_unique("Mr. Houston", people, surname_first=True) == (3, False)
    assert best_unique("Mr. Smith", people, surname_first=True) == (None, True)
    assert best_unique("Mr. Andrew", people, surname_first=True) == (None, False)  # a first name
    assert best_unique("Mr. Horn", {4: {"VAN HORN RICHARD"}}, surname_first=True) == (4, False)
    assert best_unique("Mr. Houston", {5: {"Andrew Houston"}}) == (5, False)


def test_a_trust_is_not_the_person():
    assert is_entity("Jane Doe Revocable Trust") and not is_entity("DOE JANE")
    trades = (form4("t1", 7, "DOE JANE"), form4("t1", 8, "Jane Doe Revocable Trust", "nonderiv:0:o1"))
    events, _ = release(rec(name="Jane Doe"), trades=trades)
    assert events[0]["insider_cik"] == 7


# ------------------------------------------------------------------ repeated plans


def test_plan_disclosed_in_three_quarters_is_one_row():
    events, stats = release(
        rec(0, "Robert A. Smith"), rec(1, "Bob Smith"), rec(2, "Mr. Smith", arrangement_type="unknown")
    )
    assert len(events) == 1 and stats.duplicate_events_dropped == 2
    e = events[0]
    assert e["filing_date"] == e["first_disclosed_date"] == FILED[0]
    assert e["last_disclosed_date"] == FILED[2] and e["n_filings_disclosing"] == 3
    assert e["repeat_accessions"] == "0009000001-24-000001;0009000001-24-000002"
    assert e["possible_repeat_of"] is None


def test_near_dates_need_support():
    off = date(2024, 2, 16)
    assert len(release(rec(0, shares=100), rec(1, day=off, shares=100))[0]) == 1
    events, stats = release(rec(0), rec(1, day=off))
    assert len(events) == 2 and stats.possible_repeats == 1
    events, stats = release(rec(0, shares=100), rec(1, day=off, shares=900))
    assert len(events) == 2 and stats.possible_repeats == 0


def test_undated_repeats_are_marked_unless_terms_settle_it():
    end = date(2025, 2, 15)
    events, _ = release(rec(0, day=None), rec(1, day=None))
    assert [e["possible_repeat_of"] for e in events].count(None) == 1
    assert len({e["plan_id"] for e in events}) == 2
    # Same shares and same end date: one plan, and the row with the date is kept.
    events, _ = release(rec(0, day=None, shares=500, end=end), rec(1, shares=500, end=end))
    assert len(events) == 1 and events[0]["action_date"] == D
    assert events[0]["first_disclosed_date"] == FILED[0]
    # Different sizes, or adopted after the first filing: another plan.
    for second in (rec(1, day=None, shares=900), rec(1, day=date(2024, 6, 1))):
        events, stats = release(rec(0, day=None, shares=500), second)
        assert len(events) == 2 and stats.possible_repeats == 0


def test_two_plans_adopted_the_same_day():
    end1, end2 = date(2025, 11, 28), date(2025, 7, 31)
    two = [rec(0, shares=10000, end=end1), rec(0, end=end2)]
    events, _ = release(*two)
    assert len({e["plan_id"] for e in events}) == 2
    # Repeated next quarter: still two, each matched to its own.
    events, stats = release(*two, rec(1, end=end2), rec(1, shares=10000, end=end1))
    assert len(events) == 2 and stats.duplicate_events_dropped == 2
    assert all(e["n_filings_disclosing"] == 2 for e in events)


def test_one_plan_read_from_two_passages_of_a_filing():
    events, _ = release(rec(0, passage="a", shares=100), rec(0, passage="b"))
    assert len(events) == 1 and events[0]["n_filings_disclosing"] == 1


def test_different_type_company_or_person_is_not_a_repeat():
    for other in (rec(1, cik=2), rec(1, name="John Roe")):
        assert len(release(rec(0), other)[0]) == 2
    events, stats = release(
        rec(0), rec(1, arrangement_type=NON_RULE)
    )  # another plan, and not a Rule 10b5-1 one
    assert len(events) == 1 and (stats.duplicate_events_dropped, stats.non_rule_plans_left_out) == (0, 1)


def test_same_day_plans_terminated_separately():
    ends = [
        rec(1, action="terminate", day=date(2024, 7, 1), shares=900),
        rec(1, action="terminate", day=date(2024, 7, 1), shares=100),
    ]
    events, _ = release(rec(0, shares=100), rec(0, shares=900), *ends)
    ids = {(e["action"], e["aggregate_shares"]): e["plan_id"] for e in events}
    assert ids["terminate", 900] == ids["adopt", 900] != ids["adopt", 100] == ids["terminate", 100]


# ------------------------------------------------------------------ repeated trades


def _trades(*trades):
    con = warehouse([rec()], trades)
    stats = reconcile(con)
    cols = "trade_id, superseded_by, is_joint_filer_copy, needs_review"
    return {r[0]: r[1:] for r in con.execute(f"SELECT {cols} FROM trades").fetchall()}, stats


def test_amended_form4_supersedes_the_rows_it_repeats():
    a = dict(form="4/A", filed_date=date(2024, 6, 10))
    rows, stats = _trades(
        form4("o", 7, "DOE JANE", "nonderiv:0"),
        form4("o", 7, "DOE JANE", "nonderiv:1", shares=200, price=11),
        form4("o", 7, "DOE JANE", "nonderiv:2", shares=300, price=12),  # price corrected
        form4("o", 7, "DOE JANE", "nonderiv:3", shares=400, price=13),  # shares corrected
        form4("o", 7, "DOE JANE", "nonderiv:4", transaction_code="G"),  # not in the amendment
        form4("x", 7, "DOE JANE", "nonderiv:0", **a),
        form4("x", 7, "DOE JANE", "nonderiv:1", shares=200, price=11, **a),
        form4("x", 7, "DOE JANE", "nonderiv:2", shares=300, price=12.5, **a),
        form4("x", 7, "DOE JANE", "nonderiv:3", shares=450, price=13, **a),
        form4("z", 9, "ROE JOHN", "nonderiv:0"),  # another insider, same terms
    )
    assert {k for k, v in rows.items() if v[0] == "x"} == {f"o:nonderiv:{i}" for i in range(4)}
    assert stats.trades_superseded == 4


def test_amendment_of_an_amendment_and_unclear_rows():
    rows, _ = _trades(
        form4("o", 7, "DOE JANE"),
        form4("x", 7, "DOE JANE", form="4/A", filed_date=date(2024, 6, 10)),
        form4("y", 7, "DOE JANE", form="4/A", filed_date=date(2024, 6, 20)),
    )
    assert [rows[f"{k}:nonderiv:0"][0] for k in "oxy"] == ["y", "y", None]
    rows, _ = _trades(
        form4("o", 7, "DOE JANE"),
        form4("x", 7, "DOE JANE", form="4/A", filed_date=date(2024, 6, 10), shares=5, price=3),
    )
    assert rows["o:nonderiv:0"][0] is None and rows["o:nonderiv:0"][2] is True


def test_joint_filer_rows_are_marked():
    rows, _ = _trades(
        form4("o", 7, "DOE JANE", "nonderiv:0:o0"), form4("o", 8, "Doe Family Trust", "nonderiv:0:o1")
    )
    assert rows["o:nonderiv:0:o0"][1] is False and rows["o:nonderiv:0:o1"][1] is True


def test_group_names_and_unnamed_roles_are_told_apart_from_people():
    for name in (
        "certain of our executive officers",
        "one director",
        "President and Chief Executive Officer",
        "General Counsel",
        "Board of Directors",
        "Unnamed board member",
        "Two of our officers",
        "The Chief Executive Officer",
    ):
        assert is_group(name), name
    for name in (
        "A. Clay Holder",
        "Jane Doe",
        "The Rt. Hon. the Lord Hague of Richmond",
        "OFFICER JOHN",
        "Mark Director",
    ):
        assert not is_group(name), name


def test_a_relative_is_not_taken_for_the_insider():
    from tenb51.release.matching import is_relative

    assert is_relative("Mr. Paradis'", "Mr. Paradis' spouse") and is_relative("Mr. Doe’s")
    assert is_relative("Mr. Doe", "his wife") and not is_relative("Mr. Doe", "Chief Executive Officer")
    assert not is_relative("Jane Sonnenberg") and not is_relative("Paul Paradis", "Director")
