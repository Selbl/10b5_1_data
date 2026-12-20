from datetime import date

from tenb51.fetch.form4 import footnote_plan_date, parse_form4_xml, parse_insider_dataset, plan_trades


def test_footnote_plan_date():
    assert footnote_plan_date("pursuant to a Rule 10b5-1 trading plan adopted on May 3, 2024.") == date(
        2024, 5, 3
    )
    assert footnote_plan_date("a 10b5-1 plan entered into on 11/15/2023") == date(2023, 11, 15)
    assert footnote_plan_date("adopted on May 3, 2024") is None  # no plan mention
    assert footnote_plan_date("Rule 10b5-1 plan") is None


def test_insider_dataset(insider_zip):
    trades, queue = parse_insider_dataset(insider_zip, source_url="u")
    assert len(trades) == 2  # the Form 3 submission is skipped
    acme = next(t for t in trades if t.issuer_cik == 1000001)
    assert acme.aff10b5one is True and acme.footnote_mentions_plan
    assert acme.footnote_plan_date == date(2024, 2, 14)
    assert acme.transaction_date == date(2024, 5, 8) and acme.shares == 5000 and acme.price == 42.17
    assert acme.footnote_ids == ["F1", "F2"]
    assert acme.insider_id == "cik:2000001" and acme.is_officer and not acme.is_director
    beta = next(t for t in trades if t.issuer_cik == 1000002)
    assert beta.aff10b5one is False and not beta.footnote_mentions_plan
    assert [q.footnote_id for q in queue] == ["F1"] and queue[0].section == "form4_footnote"
    # the footnote says "the reporting person": the queued passage names who that is
    assert queue[0].passage_text.startswith("Reporting person: ") and "\nFootnote: " in queue[0].passage_text
    assert plan_trades(trades) == [acme]


def test_form4_xml(fixtures):
    trades, queue = parse_form4_xml(
        (fixtures / "form4_acme.xml").read_bytes(),
        accession="0001000001-24-000015",
        filed_date=date(2024, 5, 10),
    )
    assert len(trades) == 2
    s, m = trades
    assert s.transaction_code == "S" and s.aff10b5one and s.footnote_plan_date == date(2024, 2, 14)
    assert s.officer_title == "Chief Financial Officer" and s.issuer_ticker == "ACMW"
    assert m.transaction_code == "M" and not m.footnote_mentions_plan
    assert len(queue) == 1 and queue[0].cik == 1000001
    assert queue[0].passage_text.startswith("Reporting person: ") and "unknown" not in queue[0].passage_text


def test_joint_filing_rows_have_distinct_keys(fixtures):
    """A Form 4 filed by two reporting owners repeats each transaction per owner."""
    xml = (fixtures / "form4_acme.xml").read_text()
    start, end = xml.index("<reportingOwner>"), xml.index("</reportingOwner>") + len("</reportingOwner>")
    owner = xml[start:end]
    second = owner.replace("<rptOwnerCik>", "<rptOwnerCik>9", 1)
    trades, _ = parse_form4_xml(
        (xml[:end] + second + xml[end:]).encode(),
        accession="0001000001-24-000015",
        filed_date=date(2024, 5, 10),
    )
    assert len(trades) == 4
    assert len({t.row_key for t in trades}) == 4
    assert sorted({t.row_key.rsplit(":", 1)[-1] for t in trades}) == ["o0", "o1"]
