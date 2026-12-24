"""Names in tags that also hold a job title, a footnote mark or stray punctuation."""

import pytest

from tenb51.release.matching import clean_tagged_name


@pytest.mark.parametrize(
    ("tagged", "name"),
    [
        ("Ann Mather(5)", "Ann Mather"),
        ("Andrew Woods (1),(3)", "Andrew Woods"),
        ("Mark Papermaster,", "Mark Papermaster"),
        ("John D. Markley, Jr.(1)", "John D. Markley, Jr."),
        ("Dan Arnold, President and Chief Executive Officer", "Dan Arnold"),
        ("James H. Roth - Vice Chairman, Client Relations", "James H. Roth"),
        ("Joseph R. MassaroVice Chairman, Engineered Components Group", "Joseph R. Massaro"),
        ("Ed Fenster, our Co-Executive Chair", "Ed Fenster"),
        ("Sarah (Sally) Gilligan", "Sarah (Sally) Gilligan"),
        ("Chief Executive Officer", "Chief Executive Officer"),
        ("President And Chief Operating Officer", "President And Chief Operating Officer"),
        ("Board Of Director", "Board Of Director"),
        ("Spouse of Director", "Spouse of Director"),
        ("The Ira Liran 2012 Family Trust", "The Ira Liran 2012 Family Trust"),
        ("Hadi Partovi Investments LLC, an affiliate of Hadi Partovi",) * 2,
    ],
)
def test_clean_tagged_name(tagged, name):
    assert clean_tagged_name(tagged) == name
