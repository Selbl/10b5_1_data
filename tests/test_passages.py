from datetime import date

from tenb51.fetch.passages import KEYWORDS, find_section, html_to_text, isolate


def test_10q_section_skips_toc(fixtures):
    (p,) = isolate((fixtures / "acme_10q_2024q1.htm").read_bytes(), "10-Q")
    assert p.section == "item408"
    assert p.text.startswith("Item 5. Other Information")
    assert "Jane Q. Doe" in p.text and "Robert Roe" in p.text
    assert "Exhibits" not in p.text and "Certification" not in p.text
    assert "false" not in p.text  # hidden ix facts are not part of the text


def test_10k_untagged_section(fixtures):
    (p,) = isolate((fixtures / "beta_10k_untagged.htm").read_bytes(), "10-K")
    assert p.section == "item408"
    assert "Alan Smithee" in p.text and "November 15, 2023" in p.text
    assert "FOREIGN JURISDICTIONS" not in p.text


def test_keyword_fallback_when_section_empty(fixtures):
    ps = isolate((fixtures / "gamma_10q_2021_keyword.htm").read_bytes(), "10-Q")
    assert [p.section for p in ps] == ["keyword_window"]
    assert "Rule 10b5-1" in ps[0].text


def test_no_mentions_gives_nothing():
    assert isolate("<p>Item 5. Other Information</p><p>None.</p><p>Item 6. Exhibits</p>", "10-Q") == []


def test_html_to_text_blocks():
    t = html_to_text("<p>a</p><div>b<br/>c</div>")
    assert t.split("\n") == ["a", "b", "c"]
    assert find_section("nothing here", "10-K") is None


_PLAN = (
    "<p>During the quarter ended September 30, 2024, no director or officer adopted or terminated "
    "a Rule 10b5-1 trading arrangement or non-Rule 10b5-1 trading arrangement.</p>"
)


def test_10q_heading_variants_seen_on_edgar():
    for heading in (
        "ITEM 5. – OTHER INFORMATION",  # Synovus
        "ITEM 5. OTHER",  # Euronet
        "ITEM 5. OTHER ITEMS",  # AbbVie
        "Item 5. Other Events",  # NVR
        "ITEM 5. I Other Information",  # Horace Mann
        "Item 5. Other Information",  # thin space, Pershing Square
        "Other Information (Item 5)",  # Fifth Third
    ):
        html = f"<p>{heading}</p>{_PLAN}<p>Item 6. Exhibits</p><p>31.1 Certification</p>"
        ps = isolate(html, "10-Q")
        assert [p.section for p in ps] == ["item408"], heading
        assert "no director or officer" in ps[0].text and "Certification" not in ps[0].text


def test_section_saying_none_suppresses_buyback_windows():
    buyback = "<p>Repurchases may be made in the open market or under a Rule 10b5-1 plan.</p>"
    filed = date(2024, 11, 5)
    for none in ("None.", "Not applicable.", "None 22 Table of Contents"):
        html = f"<p>Item 2. Unregistered Sales</p>{buyback}<p>Item 5. Other Information</p><p>{none}</p><p>Item 6. Exhibits</p>"
        assert isolate(html, "10-Q", filed) == [], none
        # before Item 408 existed, "None." says nothing about insider plans: keep the windows
        assert [p.section for p in isolate(html, "10-Q", date(2021, 5, 1))] == ["keyword_window"]
    # no Item 5 at all: the windows stay, the model decides
    assert [p.section for p in isolate(f"<p>Item 2.</p>{buyback}", "10-Q", filed)] == ["keyword_window"]


def test_table_rows_keep_columns():
    html = """<p>Item 5. Other Information</p><p>The following officers adopted plans:</p>
    <table>
      <tr><td rowspan="2">Name</td><td></td><td colspan="2">Type</td><td>Shares</td></tr>
      <tr><td></td><td>Rule 10b5-1</td><td>Non-Rule</td><td></td></tr>
      <tr><td><span>Jane Q</span><span>. Doe</span></td><td></td><td></td><td>X</td><td>1,000</td></tr>
    </table><p>Item 6. Exhibits</p>"""
    (p,) = isolate(html, "10-Q")
    assert p.text.splitlines()[-3:] == [
        "Name | Type | | Shares",
        "| Rule 10b5-1 | Non-Rule",
        "Jane Q. Doe | | X | 1,000",
    ]


def test_value_under_a_two_column_header_lines_up():
    # Seen live (a Nov 2024 10-Q): each header spans two cells and the value sits in the
    # second, so with the text only in the first cell "49,638" looked like a purchase.
    html = """<p>Item 5. Other Information</p><table>
      <tr><td>Name</td><td></td><td>Rule</td><td colspan="2">Non-Rule</td><td></td>
          <td colspan="2">Shares to be Sold</td><td></td><td colspan="2">Shares to be Purchased</td></tr>
      <tr><td>James Doe, CFO</td><td></td><td>X</td><td></td><td>-</td><td></td>
          <td></td><td>49,638</td><td></td><td></td><td>-</td></tr>
    </table><p>Item 6. Exhibits</p>"""
    (p,) = isolate(html, "10-Q")
    assert p.text.splitlines()[-2:] == [
        "Name | Rule | Non-Rule | Shares to be Sold | Shares to be Purchased",
        "James Doe, CFO | X | - | 49,638 | -",
    ]


def test_before_item408_windows_outside_the_section_are_kept():
    # 2020-2022: an Item 5 with other news, and an insider's plan reported in MD&A
    html = (
        "<p>Item 2. Management's Discussion</p><p>Other Information</p>"
        "<p>On November 4, 2020, Steve Downing, our CEO, entered into a stock trading plan under Rule 10b5-1."
        + " Filler sentence about results."
        * 20
        + "</p><p>Item 5. Other Information</p>"
        "<p>On April 28, 2021, we amended our credit agreement with our lenders to add covenant flexibility.</p>"
        "<p>Item 6. Exhibits</p>"
    )
    ps = isolate(html, "10-Q", date(2021, 5, 1))
    assert [p.section for p in ps] == ["item408", "keyword_window"]
    assert "Steve Downing" in ps[1].text and "credit agreement" not in ps[1].text
    # once Item 408 applies, the section is the place to look
    assert [p.section for p in isolate(html, "10-Q", date(2024, 5, 1))] == ["item408"]


def test_other_spellings_of_the_rule_are_found():
    for name in ("10b5-1", "10b-5-1", "10b-5(1)", "10b(5)-1", "10b 5-1", "10b5 1"):
        assert KEYWORDS.search(f"sold under a Rule {name} plan"), name
    for other in ("Rule 10b-5 of the Exchange Act", "Rules 10b-5, 14e-3", "Rule 10b-5 1934"):
        assert not KEYWORDS.search(other), other
