"""Real EDGAR filings recorded with scripts/record_fixtures.py (gzipped primary documents)."""

import gzip
from datetime import date

import pytest

from tenb51.fetch import passages
from tenb51.fetch.xbrl408 import extract_item408


@pytest.fixture
def recorded(fixtures):
    def load(name: str) -> bytes:
        return gzip.decompress((fixtures / "recorded" / name).read_bytes())

    return load


def test_marchex_conflicting_flags_need_review(recorded):
    html = recorded("0000950170-24-038807_mchx-20231231.htm.gz")
    res = extract_item408(html, accession="0000950170-24-038807", cik=1224133)
    recs = sorted(res.records, key=lambda r: r.arrangement_type)
    # the filer tagged the one CEO adoption with both flags; keep both, send both to review
    assert [(r.insider_name, r.action, r.arrangement_type) for r in recs] == [
        ("Edwin Miller", "adopt", "non_rule10b5_1"),
        ("Edwin Miller", "adopt", "rule10b5_1"),
    ]
    assert all(r.needs_review for r in recs)
    r = recs[1]
    assert r.insider_title == "Chief Executive Officer"
    assert r.plan_date == date(2023, 11, 15)
    assert r.aggregate_shares == 50000  # tagged on an instant context with the same member
    sec = passages.isolate(html, "10-K")
    assert sec[0].section == "item408" and "Edwin Miller" in sec[0].text


def test_abercrombie_clean_adoption(recorded):
    html = recorded("0001018840-24-000019_anf-20240203.htm.gz")
    res = extract_item408(html, accession="0001018840-24-000019", cik=1018840)
    assert [(r.insider_name, r.action, r.arrangement_type, r.needs_review) for r in res.records] == [
        ("Fran Horowitz", "adopt", "rule10b5_1", False)
    ]
    assert res.records[0].plan_date == date(2023, 11, 22)
    assert res.records[0].aggregate_shares == 400000


def test_sunation_booleanfalse_flags_mean_none(recorded):
    html = recorded("0000022701-24-000002_pegy-20231231x10k.htm.gz")
    res = extract_item408(html, accession="0000022701-24-000002", cik=22701)
    assert res.has_tags
    assert res.records == [] and res.unresolved_groups == []
    sec = passages.isolate(html, "10-K")
    assert sec[0].section == "item408" and "none of our directors or officers" in sec[0].text


def test_booleantrue_format_counts_as_true(fixtures):
    html = (fixtures / "acme_10q_2024q1.htm").read_text().replace("ixt:fixed-true", "ixt:booleantrue")
    res = extract_item408(html, accession="0001000001-24-000012", cik=1000001)
    assert {(r.insider_name, r.action) for r in res.records} == {
        ("Jane Q. Doe", "adopt"),
        ("Jane Q. Doe", "terminate"),
        ("Robert Roe", "adopt"),
    }


def test_veritone_untagged_item9b_none(recorded):
    html = recorded("0000950170-24-038819_veri-20231231.htm.gz")
    res = extract_item408(html, accession="0000950170-24-038819", cik=1615165)
    assert not res.has_tags and res.records == []
    assert passages.isolate(html, "10-K") == []  # "Item 9B. Other Information. None."


def test_untagged_10q_text_only_adoption_is_queued(recorded):
    html = recorded("0001493152-24-043100_form10-q.htm.gz")
    res = extract_item408(html, accession="0001493152-24-043100", cik=1661053)
    assert res.records == []
    sec = passages.isolate(html, "10-Q")
    assert sec[0].section == "item408"
    assert "Marc Glickman" in sec[0].text and "10b5-1" in sec[0].text


def test_loews_tranches_fold_into_one_plan_per_director(recorded):
    html = recorded("0000060086-24-000196_l-20240930.htm.gz")
    recs = {r.insider_name: r for r in extract_item408(html, accession="a", cik=60086).records}
    assert set(recs) == {
        "Ann E. Berman",
        "Charles M. Diker",
        "Paul J. Fribourg",
        "Walter L. Harris",
        "Anthony Welters",
        "Andrew H. Tisch",
    }
    assert recs["Ann E. Berman"].plan_date == date(2024, 8, 7)
    assert recs["Ann E. Berman"].plan_end_date == date(2025, 12, 31)  # the last SAR tranche
    assert recs["Andrew H. Tisch"].aggregate_shares == 60000  # his own tag, not the tranches


def test_tempus_cut_off_name_is_completed(recorded):
    html = recorded("0000950170-24-120677_tem-20240930.htm.gz")
    names = {r.insider_name for r in extract_item408(html, accession="a", cik=1717115).records}
    assert {"David R. Epstein", "Jennifer A. Doudna", "Wayne A.I. Frederick"} <= names


def test_ideaya_table_keeps_the_rule_column(recorded):
    html = recorded("0000950170-24-120675_idya-20240930.htm.gz")
    (p,) = passages.isolate(html, "10-Q", date(2024, 11, 5))
    lines = p.text.splitlines()
    assert "| | | Rule 10b5-1* | Non-Rule 10b5‑1**" in lines
    row = next(line for line in lines if line.startswith("Andres Ruiz Briseno"))
    assert row.endswith("| Adopt | August 16, 2024 | X | | 24,531 | August 18, 2025")


def test_targa_date_inside_tagged_phrase(recorded):
    html = recorded("0000950170-24-121370_trgp-20240930.htm.gz")
    recs = extract_item408(html, accession="a", cik=1389170).records
    adopt = next(r for r in recs if r.action == "adopt")
    assert adopt.insider_name == "Julie H. Boushka" and adopt.plan_date == date(2024, 8, 9)


def test_synovus_dash_heading(recorded):
    html = recorded("0000018349-24-000140_syn-20240930.htm.gz")
    (p,) = passages.isolate(html, "10-Q", date(2024, 11, 5))
    assert p.section == "item408" and "Item 408(a)" in p.text and "repurchases" not in p.text
