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


def _split_tags(facts):
    """Ann Bee's flags and dates have no arrangement axis; her amounts are on contexts of their own."""

    def ctx(i, arr):
        axis = (
            f'<xbrldi:explicitMember dimension="ecd:TradingArrAxis">x:{arr}</xbrldi:explicitMember>'
            if arr
            else ""
        )
        return f"""<xbrli:context id="{i}"><xbrli:entity><xbrli:segment><xbrldi:explicitMember
            dimension="ecd:IndividualAxis">x:AnnBeeMember</xbrldi:explicitMember>{axis}</xbrli:segment></xbrli:entity></xbrli:context>"""

    body = "".join(
        f'<ix:nonFraction name="ecd:TrdArrSecuritiesAggAvailAmt" contextRef="{c}" {x}>{v}</ix:nonFraction>'
        if n == "amount"
        else f'<ix:nonNumeric name="ecd:{n}" contextRef="{c}">{v}</ix:nonNumeric>'
        for n, c, v, x in (
            *(f if len(f) == 4 else (*f, "") for f in facts),
            ("TrdArrIndName", "p", "Ann Bee", ""),
        )
    )
    html = f"""<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL" xmlns:ecd="http://xbrl.sec.gov/ecd/2024"
      xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi"><body>
      {ctx("p", None)}{ctx("a", "OneMember")}{ctx("b", "TwoMember")}{body}</body></html>"""
    return {str(r.action): r.aggregate_shares for r in extract_item408(html, accession="a", cik=1).records}


ADOPT = [("Rule10b51ArrAdoptedFlag", "p", "true"), ("TrdArrAdoptionDate", "p", "March 14, 2024")]
END = [("Rule10b51ArrTrmntdFlag", "p", "true"), ("TrdArrTerminationDate", "p", "March 13, 2024")]


def test_parts_of_one_plan_are_added_and_a_repeated_tag_counts_once():
    parts = [("amount", "a", "8,058"), ("amount", "b", "8,058")]
    assert _split_tags([*ADOPT, *parts]) == {"adopt": 16116}
    assert _split_tags([*ADOPT, *parts, ("amount", "b", "8,058")]) == {"adopt": 16116}


def test_an_ended_plan_and_its_replacement_are_not_added():
    old, new = ("amount", "a", "127,942"), ("amount", "b", "18,000")
    assert _split_tags([*END, old, *ADOPT, new]) == {"terminate": 127942, "adopt": 18000}
    # both dates first: the text does not say which amount is whose
    assert _split_tags([*END, *ADOPT, old, new]) == {"terminate": 145942, "adopt": 145942}
    # an expiry tagged as a termination date, with no termination flagged, is still one plan
    assert _split_tags([*ADOPT, old, END[1], new]) == {"adopt": 145942}


def test_a_minus_sign_is_not_a_negative_share_count():
    assert _split_tags([*ADOPT, ("amount", "a", "12,000", 'sign="-"')]) == {"adopt": 12000}
