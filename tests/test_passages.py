from tenb51.fetch.passages import find_section, html_to_text, isolate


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
