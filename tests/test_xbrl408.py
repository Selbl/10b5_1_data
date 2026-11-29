from datetime import date

from tenb51.fetch.xbrl408 import extract_item408


def _records(fixtures):
    html = (fixtures / "acme_10q_2024q1.htm").read_bytes()
    return extract_item408(html, accession="0001000001-24-000012", cik=1000001)


def test_tags_found_and_text_block(fixtures):
    res = _records(fixtures)
    assert res.has_tags
    assert "Securities Trading Plans" in res.text_block
    assert res.unresolved_groups == []


def test_records(fixtures):
    recs = {(r.insider_name, r.action): r for r in _records(fixtures).records}
    assert set(recs) == {("Jane Q. Doe", "adopt"), ("Jane Q. Doe", "terminate"), ("Robert Roe", "adopt")}

    a = recs[("Jane Q. Doe", "adopt")]
    assert a.insider_title == "Chief Financial Officer"  # inherited from the individual-only context
    assert a.arrangement_type == "rule10b5_1"
    assert a.plan_date == date(2024, 2, 14)
    assert a.plan_end_date == date(2025, 3, 31)
    assert a.aggregate_shares == 45000
    assert a.extraction_method == "xbrl"
    assert "TradingArrAxis=JaneDoePlanOneMember" in a.xbrl_member

    t = recs[("Jane Q. Doe", "terminate")]
    assert t.plan_date == date(2024, 2, 10)

    r = recs[("Robert Roe", "adopt")]
    assert r.insider_title == "Director"
    assert r.duration_text == "395 days"
    # tagged on an instant context with the same member: still the same arrangement; scale=3 applied
    assert r.aggregate_shares == 12000


def test_false_flags_produce_nothing():
    html = """<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL" xmlns:ecd="http://xbrl.sec.gov/ecd/2024"
      xmlns:xbrli="http://www.xbrl.org/2003/instance"><body>
      <ix:nonNumeric name="ecd:Rule10b51ArrAdoptedFlag" contextRef="c1">false</ix:nonNumeric>
      <ix:nonNumeric name="ecd:Rule10b51ArrTrmntdFlag" contextRef="c1">false</ix:nonNumeric></body></html>"""
    res = extract_item408(html, accession="a", cik=1)
    assert res.has_tags and res.records == []


def test_no_tags_and_garbage():
    assert not extract_item408("<html><body>hi</body></html>", accession="a", cik=1).has_tags
    assert not extract_item408(b"\x00\x01", accession="a", cik=1).has_tags


def test_member_name_fallback():
    html = """<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL" xmlns:ecd="http://xbrl.sec.gov/ecd/2024"
      xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi"><body>
      <xbrli:context id="c1"><xbrli:entity><xbrli:segment>
        <xbrldi:explicitMember dimension="ecd:IndividualAxis">x:MaryMajorMember</xbrldi:explicitMember>
      </xbrli:segment></xbrli:entity></xbrli:context>
      <ix:nonNumeric name="ecd:Rule10b51ArrAdoptedFlag" contextRef="c1">true</ix:nonNumeric>
      <ix:nonNumeric name="ecd:TrdArrAdoptionDate" contextRef="c1">06/03/2024</ix:nonNumeric></body></html>"""
    (r,) = extract_item408(html, accession="a", cik=1).records
    assert r.insider_name == "Mary Major" and r.needs_review and r.plan_date == date(2024, 6, 3)
