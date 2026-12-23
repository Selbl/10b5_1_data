"""Announcement dates and notes read from the passage text."""

from __future__ import annotations

import json
from datetime import date

import pytest

from tenb51 import schema as S
from tenb51.release.context import notes, read_context, says_when

from . import sample_warehouse as W
from .test_forms_and_outcomes import REPO, build, rows

FILED = date(2008, 6, 30)


def note(text, name="Jane Q. Doe", action="adopt", *, action_date=None, others=(), filed=FILED):
    c = read_context(text, name, action, filed=filed, action_date=action_date, others=others)
    return notes({"action": action, "action_date": action_date, **vars(c)})


def test_the_passage_that_asked_for_it():
    row = next(
        r
        for r in map(json.loads, (REPO / "validation/manual_check/sample.jsonl").read_text().splitlines())
        if r["id"] == 9
    )
    names = [a["insider_name"] for a in row["answer"]]
    for name in names:
        c = read_context(
            row["passage_text"], name, "adopt", filed=date.fromisoformat(row["filed_date"]), others=names
        )
        assert c.announced_date == date(2002, 5, 13)
        assert notes({"action": "adopt", **vars(c)}) == "Announced by the company on 2002-05-13."


@pytest.mark.parametrize(
    "text, expected",
    [
        (
            "On May 1, 2008, Acme Inc. issued a press release announcing that Jane Doe has adopted a 10b5-1 plan.",
            "Announced by the company on 2008-05-01.",
        ),
        (
            "DENVER, May 1, 2008 -- Acme Inc. (NYSE: ACM) today announced that Jane Doe adopted a trading plan.",
            "Announced by the company on 2008-05-01.",
        ),
        (
            "On May 1, 2008, Ms. Doe informed the Company that she had entered into a Rule 10b5-1 plan.",
            "The company was told of it on 2008-05-01.",
        ),
        (
            "In February 2008, Jane Doe entered into a Rule 10b5-1 trading plan.",
            "Adopted in 2008-02, exact day not given.",
        ),
        (
            "Jane Doe adopted a Rule 10b5-1 plan in the first quarter of fiscal 2008.",
            "Adopted in the first quarter of fiscal 2008, exact day not given.",
        ),
        (
            "Sales under Ms. Doe's plan will commence no earlier than July 15, 2008.",
            "Trading under the plan starts on or after 2008-07-15.",
        ),
    ],
)
def test_what_is_read(text, expected):
    assert note(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        # the company's own buyback
        "On May 1, 2008, the Company announced a share repurchase program under a Rule 10b5-1 plan.",
        # the date of a sale, of the rule, of an option, of an earlier plan
        "On May 1, 2008 Ms. Doe filed a Form 4 which disclosed sales under her 10b5-1 plan.",
        "Ms. Doe's plan complies with Rule 10b5-1 adopted by the SEC in October 2000.",
        "Ms. Doe adopted a trading plan to exercise options expiring in March 2009.",
        "The new plan replaces Ms. Doe's trading plan established in December 2006.",
        "Acme announced that the Doe Trust dated April 19, 2002 (Jane Doe, trustee) has a 10b5-1 plan.",
        "Ms. Doe bought shares under a previously announced trading plan as of May 8, 2008.",
        "As previously disclosed, on May 1, 2008, Jane Doe adopted a stock trading plan.",
        "On May 1, 2008, we announced an Agreement and Plan of Merger, under which Ms. Doe's options vest.",
        # two dates: no telling which
        "Ms. Doe's 10b5-1 plans were disclosed in reports on Form 8-K filed on March 3, 2008 and May 6, 2008.",
        "In December 2007 and January 2008, Jane Doe and John Roe adopted trading plans.",
        # after the filing
        "In March 2009, Jane Doe adopted a trading plan.",
    ],
)
def test_what_is_left_out(text):
    assert note(text) is None


def test_a_termination_does_not_take_the_plans_own_announcement():
    old = "Ms. Doe's plan, as announced in a Form 8-K dated May 1, 2008, has been terminated."
    assert note(old, action="terminate") is None
    new = "On May 1, 2008, Acme Inc. announced that Jane Doe has cancelled her trading plan."
    assert note(new, action="terminate") == "Announced by the company on 2008-05-01."


def test_another_insiders_date_is_not_used():
    text = "In May 2008, John Roe adopted a trading plan. Jane Doe also adopted a trading plan."
    assert note(text, others=["Jane Q. Doe", "John Roe"]) is None
    assert note(text, "John Roe", others=["Jane Q. Doe", "John Roe"]).startswith("Adopted in 2008-05")


def test_an_announcement_before_the_adoption_is_of_another_plan():
    text = "On May 1, 2008, the Company announced that Jane Doe adopted a trading plan."
    assert note(text, action_date=date(2008, 6, 1)) is None


def test_release_has_the_columns_and_repeats_share_them(tmp_path):
    def disclosure(acc, sha, text, form, filed, **kw):
        q = S.QueueItem(
            accession=acc, cik=W.ALPHA, form=form, filed_date=filed, section="item408", passage_text=text,
            passage_sha256=sha * 64,
        )  # fmt: skip
        r = S.PlanRecord(
            accession=acc, cik=W.ALPHA, insider_name="Ann Ray", action="adopt", extraction_method="llm",
            plan_end_date=date(2025, 12, 31), aggregate_shares=700, passage_sha256=sha * 64, **W.LLM, **kw,
        )  # fmt: skip
        return q, r

    first = disclosure(W.A_10Q, "7", "Ann Ray adopted a trading plan.", "10-Q", date(2024, 5, 2))
    second = disclosure(
        W.A_10K, "8", "On April 9, 2024, the Company announced that Ann Ray had entered into a trading plan.",
        "10-K", date(2025, 2, 10),
    )  # fmt: skip
    res = build(tmp_path, extra_records=[first[1], second[1]], queue=[first[0], second[0]])
    (ann,) = rows(res, "plans", "insider_name = 'Ann Ray'")
    assert ann["filing_accession"] == W.A_10Q and ann["repeat_accessions"] == W.A_10K
    assert ann["announced_date"] == date(2024, 4, 9) and ann["action_date"] is None
    assert ann["notes"] == "Announced by the company on 2024-04-09."
    assert all(p["notes"] is None for p in rows(res, "plans", "insider_name <> 'Ann Ray'"))


def sample(i):
    lines = (REPO / "validation/manual_check/sample.jsonl").read_text().splitlines()
    return next(r for r in map(json.loads, lines) if r["id"] == i)


def test_the_announcement_may_come_a_sentence_before_the_plan():
    row = sample(43)
    c = read_context(
        row["passage_text"], "Peter Gassner", "adopt", filed=date.fromisoformat(row["filed_date"])
    )
    assert notes({"action": "adopt", "plan_end_date": date(2023, 3, 8), **vars(c)}) == (
        "Announced by the company on 2022-09-26. "
        "Trading under the plan starts on or after 2022-12-05 and ends by 2023-03-08."
    )


@pytest.mark.parametrize(
    "text, expected",
    [
        ("On May 1, 2008, Acme Inc. announced that Jane Doe has adopted a trading plan.", False),
        ("DENVER, May 1, 2008 -- Acme Inc. today announced that Jane Doe adopted a trading plan.", False),
        ("CONTACT: May 1, 2008 | Bo Lee | Jane Doe Adopts Trading Plan. Exhibit 99.1", False),
        ("A press release dated May 1, 2008 on the adoption of a trading plan is attached.", False),
        ("On May 1, 2008, Jane Doe adopted a trading plan.", True),
        ("Acme announced the trading plan entered into by Ms. Doe on May 1, 2008.", True),
        ("Acme announced a new trading plan. The plan was entered into on May 1, 2008.", True),
        ("Ms. Doe's Sales Plan dated May 1, 2008.", True),
    ],
)
def test_whether_a_date_is_that_of_the_adoption(text, expected):
    assert says_when(text, "adopt", date(2008, 5, 1)) is expected


def test_an_announcement_date_is_not_kept_as_the_adoption_date(tmp_path):
    row = sample(22)
    day = date(2015, 2, 26)
    q = S.QueueItem(
        accession=W.A_10K, cik=W.ALPHA, form="10-K", filed_date=date(2025, 2, 10), section="item408",
        passage_text=row["passage_text"], passage_sha256="8" * 64,
    )  # fmt: skip
    r = S.PlanRecord(
        accession=W.A_10K, cik=W.ALPHA, insider_name="Todd J. Teske", action="adopt", plan_date=day,
        extraction_method="llm", passage_sha256="8" * 64, **W.LLM,
    )  # fmt: skip
    res = build(tmp_path, extra_records=[r], queue=[q])
    (p,) = rows(res, "plans", "insider_name = 'Todd J. Teske'")
    assert p["action_date"] is None and p["adoption_date"] is None and p["announced_date"] == day


def test_a_plan_announced_today_that_takes_effect_later():
    row = sample(7)
    c = read_context(row["passage_text"], "Kurt Hall", "adopt", filed=date.fromisoformat(row["filed_date"]))
    assert (c.announced_date, c.start_date) == (date(2012, 8, 23), date(2012, 12, 3))


def _teske(tmp_path, footnote_day):
    row = sample(22)
    day = date(2015, 2, 26)
    q = S.QueueItem(
        accession=W.A_10K, cik=W.ALPHA, form="10-K", filed_date=date(2025, 2, 10), section="item408",
        passage_text=row["passage_text"], passage_sha256="8" * 64,
    )  # fmt: skip
    r = S.PlanRecord(
        accession=W.A_10K, cik=W.ALPHA, insider_name="Todd J. Teske", action="adopt", plan_date=day,
        extraction_method="llm", passage_sha256="8" * 64, **W.LLM,
    )  # fmt: skip
    owner = 1800099
    t = S.Trade(
        accession="0001800099-15-000001", issuer_cik=W.ALPHA, owner_cik=owner, owner_name="TESKE TODD J",
        insider_id=S.make_insider_id("TESKE TODD J", W.ALPHA, owner), table="nonderiv", row_key="nd1",
        security_title="Common Stock", transaction_date=date(2015, 4, 1), filed_date=date(2015, 4, 2),
        transaction_code="S", shares=500, price=10.0, acquired_disposed="D", is_officer=True,
        footnote_mentions_plan=True, footnote_plan_date=footnote_day, extraction_method="form4_xml",
    )  # fmt: skip
    res = build(tmp_path, extra_records=[r], queue=[q], extra_trades=[t])
    (p,) = rows(res, "plans", "insider_name = 'Todd J. Teske'")
    return res, p, day


def test_an_announcement_date_that_form4_footnotes_give_as_the_adoption_date_is_kept(tmp_path):
    res, p, day = _teske(tmp_path, footnote_day=date(2015, 2, 26))
    assert p["action_date"] == day and p["adoption_date"] == day and p["announced_date"] == day
    assert "confirmed by the insider's Form 4 footnotes" in p["notes"]
    assert rows(res, "plan_trade_links", f"plan_id = '{p['plan_id']}'")
    (f,) = rows(res, "footnote_plans", "adoption_date = DATE '2015-02-26'")
    assert f["plan_id"] == p["plan_id"]


def test_a_footnote_with_another_adoption_date_does_not_confirm_the_announcement(tmp_path):
    _, p, day = _teske(tmp_path, footnote_day=date(2015, 1, 5))
    assert p["action_date"] is None and p["announced_date"] == day
    assert "confirmed" not in (p["notes"] or "")
