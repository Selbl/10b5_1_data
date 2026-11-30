from datetime import date

from tenb51.fetch.index import filing_from_submission, parse_master_index, quarters_between


def test_parse_master_index(fixtures):
    rows = list(parse_master_index((fixtures / "master_sample.idx").read_text()))
    assert len(rows) == 5
    assert rows[0].accession == "0001000001-24-000012" and rows[0].form == "10-Q"
    assert rows[4].filed_date == date(2024, 4, 15)  # undashed date variant


def test_quarters_between():
    assert list(quarters_between(date(2023, 11, 1), date(2024, 5, 1))) == [(2023, 4), (2024, 1), (2024, 2)]


def test_filing_from_submission():
    row = {
        "accessionNumber": "0001000001-24-000012",
        "filingDate": "2024-05-08",
        "reportDate": "2024-03-31",
        "form": "10-Q",
        "primaryDocument": "acme-20240331.htm",
        "isInlineXBRL": 1,
    }
    f = filing_from_submission(1000001, row, "Acme", "ACMW")
    assert f.is_inline_xbrl and not f.is_amendment
    assert f.source_url.endswith("/1000001/000100000124000012/acme-20240331.htm")


def test_parse_date_inside_phrase():
    from datetime import date

    from tenb51.fetch.dates import parse_date

    assert parse_date("On August 9, 2024") == date(2024, 8, 9)
    assert parse_date("Sept. 3, 2024") == date(2024, 9, 3)
    assert parse_date("between May 1, 2024 and June 2, 2024") is None  # two dates: ambiguous
    assert parse_date("marks 5 2024") is None
