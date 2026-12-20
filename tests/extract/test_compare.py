from datetime import date

from fakes import FakeProvider

from tenb51.extract.compare import canonical_name, compare, name_score, titles_agree
from tenb51.extract.runner import Extractor


def _run(queue, provider=None):
    results = Extractor(provider or FakeProvider()).run(queue)
    return results, [p for r in results for p in r.plans]


def test_name_and_title_normalisation():
    assert canonical_name("Doe, Jane Q.") == canonical_name("Jane Q. Doe") == "jane q doe"
    assert canonical_name("John Smith, Jr.") == "john smith"
    assert name_score("J. Smith", "John Smith") >= 0.9
    assert name_score("Jane Doe", "Robert Roe") < 0.85
    assert titles_agree("CFO", "Chief Financial Officer")
    assert not titles_agree("Chief Executive Officer", "Director")
    assert titles_agree(None, "Director")


def test_tagged_filing_disagreement_is_flagged(queue, xbrl):
    results, llm = _run(queue)
    tagged = {q.accession for q in queue if q.has_xbrl_tags}
    res = compare(xbrl, llm, runs=results, tagged_accessions=tagged)
    mism = [f for f in res.flags if f.kind == "field_mismatch"]
    assert len(mism) == 1
    f = mism[0]
    assert (f.insider_name, f.field, f.xbrl_value, f.llm_value) == (
        "Robert Roe",
        "plan_date",
        "2024-06-04",
        "2024-06-03",
    )
    assert f.severity == "high" and f.llm_model == "fake-model-1"
    assert res.matched == 2 and res.xbrl_only == 0 and res.llm_only == 0
    flagged = {r.insider_name: r.needs_review for r in res.llm_records}
    assert flagged["Robert Roe"] is True and flagged["Jane Q. Doe"] is False
    s = res.summary()
    assert s["recall_vs_xbrl"] == 1.0 and s["field_agreement"]["plan_date"] == 0.5
    assert s["field_agreement"]["insider_title"] == 1.0  # CFO == Chief Financial Officer


def test_untagged_filings_are_not_compared(queue, xbrl):
    results, llm = _run(queue)
    res = compare(xbrl, llm, runs=results, tagged_accessions={q.accession for q in queue if q.has_xbrl_tags})
    assert not [f for f in res.flags if f.accession == "0000000002-24-000002"]
    assert any(r.accession == "0000000002-24-000002" for r in res.llm_records)


def test_missed_and_extra_plans(queue, xbrl):
    answers = FakeProvider().answers
    answers["0000000001-24-000001"]["plans"] = answers["0000000001-24-000001"]["plans"][:1]  # drop Robert Roe
    answers["0000000003-25-000003"] = {
        "states_no_plans": False,
        "plans": [
            {
                "insider_name": "Ghost Person",
                "insider_title": None,
                "action": "adopt",
                "arrangement_type": "rule10b5_1",
                "direction": "unknown",
                "plan_date": None,
                "plan_end_date": None,
                "duration_text": None,
                "share_amounts": [],
                "evidence": "none of our directors or officers adopted",
            }
        ],
    }
    results, llm = _run(queue, FakeProvider(answers=answers))
    res = compare(xbrl, llm, runs=results, tagged_accessions={q.accession for q in queue if q.has_xbrl_tags})
    kinds = sorted(f.kind for f in res.flags if f.kind != "llm_problem")
    assert kinds == ["llm_missed_tagged_plan", "llm_only_plan"]
    assert res.summary()["recall_vs_xbrl"] == 0.5


def test_failed_run_on_tagged_filing(queue, xbrl):
    results, llm = _run(queue, FakeProvider(fail={"0000000001-24-000001"}))
    res = compare(xbrl, llm, runs=results, tagged_accessions={q.accession for q in queue if q.has_xbrl_tags})
    failed = [f for f in res.flags if f.kind == "llm_failed"]
    assert len(failed) == 1 and failed[0].severity == "high"
    assert not [f for f in res.flags if f.kind == "llm_missed_tagged_plan"]


def test_business_rule_problems_become_low_flags(queue):
    answers = FakeProvider().answers
    answers["0000000002-24-000002"]["plans"][0]["plan_end_date"] = "2020-01-01"
    results, llm = _run(queue, FakeProvider(answers=answers))
    res = compare([], llm, runs=results)
    probs = [f for f in res.flags if f.kind == "llm_problem"]
    assert [p.note for p in probs] == ["p0:end_before_start", "p0:plan_end_date_not_in_passage"] and probs[
        0
    ].severity == "low"
    assert next(r for r in res.llm_records if r.accession == "0000000002-24-000002").needs_review is True
    assert next(r for r in res.llm_records if r.accession == "0000000002-24-000002").plan_date == date(
        2024, 9, 9
    )


def test_names_seen_on_live_filings():
    assert canonical_name("Mark Eisner, M.D., M.P.H.") == "mark eisner"
    assert name_score("David R", "David R. Epstein") >= 0.85  # tag cut short by the filer
    assert name_score("Dr. Eisner", "Mark Eisner, M.D., M.P.H.") >= 0.85
    assert name_score("Andrew H. Tisch", "James S. Tisch") < 0.85  # relatives stay apart


def test_two_plans_of_one_person_pair_by_end_date():
    from tenb51.schema import PlanRecord

    def rec(method, end, shares):
        return PlanRecord(
            accession="0000950170-24-121449",
            cik=1116942,
            extraction_method=method,
            insider_name="Shawn Powers",
            action="adopt",
            arrangement_type="rule10b5_1",
            plan_date=date(2024, 8, 16),
            plan_end_date=end,
            aggregate_shares=shares,
        )

    xbrl = [rec("xbrl", date(2025, 11, 28), 12400), rec("xbrl", date(2025, 7, 31), None)]
    llm = [rec("llm", date(2025, 7, 31), None), rec("llm", date(2025, 11, 28), 12400)]
    res = compare(xbrl, llm, tagged_accessions=["0000950170-24-121449"])
    assert res.matched == 2 and not [f for f in res.flags if f.kind == "field_mismatch"]


def test_llm_modify_covers_tagged_terminate_and_adopt():
    from tenb51.schema import PlanRecord

    def rec(method, action):
        return PlanRecord(
            accession="0001107843-24-000038",
            cik=1107843,
            extraction_method=method,
            insider_name="Jeffrey P. Hank",
            action=action,
            arrangement_type="rule10b5_1",
            plan_date=date(2024, 8, 16),
        )

    res = compare(
        [rec("xbrl", "terminate"), rec("xbrl", "adopt")],
        [rec("llm", "modify")],
        tagged_accessions=["0001107843-24-000038"],
    )
    assert res.matched == 2 and res.xbrl_only == 0
    assert not [f for f in res.flags if f.severity == "high"]
