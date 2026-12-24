"""Isolate the plan passage of a 10-K/10-Q for the LLM.

10-K: Item 9B "Other Information" up to Item 9C (or Part III / Item 10).
10-Q: Part II Item 5 "Other Information" up to Item 6.

Item headings also appear in the table of contents and in cross-references,
so every heading match is a candidate and candidates are scored: real
sections are longer than ToC rows, mention trading arrangements, and sit late
in the document. When no section is found (common before 2023, when Item 408
did not exist yet), fall back to merged windows around "10b5-1" mentions.
"""

from __future__ import annotations

import re
import warnings
from dataclasses import dataclass
from datetime import date

from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

from tenb51.schema import QueueItem, Section, sha256_text

MAX_PASSAGE_CHARS = 20_000
# Item 408(a) covers fiscal periods from April 1, 2023, so 10-Qs filed from mid-2023 on
ITEM408_IN_FORCE = date(2023, 7, 1)
WINDOW = 1_500

_BLOCK_TAGS = ("p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "td", "th")

_ITEM = r"item[\s ]*"
_10K_START = re.compile(rf"(?im)^\s*{_ITEM}9\s*b\b[\s\.:\-–—|]*(other\s+information)?")
_10K_END = re.compile(rf"(?im)^\s*({_ITEM}9\s*c\b|{_ITEM}10\s*[\.:\-–—]|part\s+iii\b)")
# Seen live: "ITEM 5. – OTHER INFORMATION", "ITEM 5. OTHER", "ITEM 5. OTHER ITEMS",
# "Item 5. Other Events", "ITEM 5. I Other Information", "Other Information (Item 5)"
_10Q_START = re.compile(
    rf"(?im)^\s*({_ITEM}5\b[\s\.:\-–—|]*(?:[a-z]\s+)?other\b|other\s+information\s*\(\s*{_ITEM}5\s*\))"
)
_10Q_END = re.compile(rf"(?im)^\s*({_ITEM}6\s*[\.:\-–—]?\s*exhibits|{_ITEM}6\b|signatures?\s*$)")

# 10b5-1, and as some companies write it: 10b-5-1, 10b-5(1), 10b(5)-1, 10b 5-1
KEYWORDS = re.compile(
    r"(?i)10b5[\s\-‑–]*1|10b[\s\-‑–(]{0,3}5[\s\-‑–()]{1,3}1(?!\d)|trading\s+arrangement|rule\s+10b5|408\s*\(a\)"
)


@dataclass
class Passage:
    section: Section
    text: str
    char_start: int
    char_end: int


def _cell_text(cell) -> str:
    # inline spans join without a space ("David R" + ". Epstein"); block children get one
    for b in cell.find_all(["p", "div", "br", "li"]):
        b.insert_before(" ")
        b.insert_after(" ")
    return re.sub(r"\s+", " ", cell.get_text("").replace("\u00a0", " ").replace("\u200b", "")).strip()


def _span(cell, attr: str) -> int:
    try:
        return max(1, min(int(cell.get(attr) or 1), 50))
    except ValueError:
        return 1


def table_to_text(table) -> str:
    """One line per row, cells joined by " | ", so column positions survive.

    Plan tables mark Rule vs non-Rule 10b5-1 with an "X" in one of two columns; flattened
    to one cell per line, the model cannot tell which column the X is in (seen live:
    IDEAYA's Nov 2024 10-Q). Row and column spans are expanded (a spanning cell's text goes
    to every spanned column), then neighbouring columns that never conflict are merged, which
    drops padding columns and puts a value under the header that spans it.
    """
    grid: list[list[str]] = []
    pending: dict[int, int] = {}  # column -> rows still covered by a rowspan from above
    for tr in table.find_all("tr"):
        if tr.find_parent("table") is not table:
            continue
        row: list[str] = []
        col = 0
        for cell in tr.find_all(["td", "th"], recursive=False):
            while pending.get(col, 0) > 0:
                pending[col] -= 1
                row.append("")
                col += 1
            colspan, rowspan = _span(cell, "colspan"), _span(cell, "rowspan")
            row.extend([_cell_text(cell)] * colspan)
            if rowspan > 1:
                for c in range(col, col + colspan):
                    pending[c] = rowspan - 1
            col += colspan
        while pending.get(col, 0) > 0:
            pending[col] -= 1
            row.append("")
            col += 1
        grid.append(row)
    width = max((len(r) for r in grid), default=0)
    grid = [r + [""] * (width - len(r)) for r in grid if any(r)]
    # Merge neighbouring columns that never conflict (in every row the cells are equal or
    # one is empty). A header spanning two columns ("Total Shares to be Sold", colspan 2)
    # over a value that sits in the second one then becomes one column with both.
    cols: list[list[str]] = []
    for c in range(width):
        col = [r[c] for r in grid]
        if cols and all(a == b or not a or not b for a, b in zip(cols[-1], col, strict=True)):
            cols[-1] = [a or b for a, b in zip(cols[-1], col, strict=True)]
        else:
            cols.append(col)
    cols = [col for col in cols if any(col)]
    lines = []
    for i in range(len(grid)):
        cells = [col[i] for col in cols]
        # a spanning cell is shown once, in its first column, so later columns keep their place
        cells = [c if k == 0 or c != cells[k - 1] else "" for k, c in enumerate(cells)]
        while cells and not cells[-1]:
            cells.pop()
        lines.append(" | ".join(cells))
    return "\n".join(lines)


def html_to_text(html: bytes | str) -> str:
    with warnings.catch_warnings():
        warnings.simplefilter(
            "ignore", XMLParsedAsHTMLWarning
        )  # iXBRL is XHTML; the HTML parser is more lenient
        soup = BeautifulSoup(html, "lxml")
    for t in soup(["script", "style", "head"]):
        t.decompose()
    for hidden in soup.select('[style*="display:none"], [style*="display: none"]'):
        hidden.decompose()  # ix:hidden facts and other hidden blocks
    for table in reversed(soup.find_all("table")):  # innermost first
        table.replace_with(soup.new_string("\n" + table_to_text(table) + "\n"))
    for t in soup.find_all(_BLOCK_TAGS):
        t.insert_before("\n")
        t.insert_after("\n")
    text = soup.get_text()
    text = text.replace(" ", " ").replace("​", "")
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return re.sub(r"\n{2,}", "\n", text).strip()


def _score(body: str, pos: int, total: int) -> float:
    n = len(body.strip())
    if n < 40:
        return -1  # table-of-contents row
    s = min(n, 4000) / 4000
    s += 2.0 * bool(KEYWORDS.search(body))
    s += 0.5 * (pos / max(total, 1))
    if n > MAX_PASSAGE_CHARS:
        s -= 1.0
    return s


def find_section(text: str, form: str) -> Passage | None:
    is_10k = form.upper().startswith("10-K")
    start_re, end_re = (_10K_START, _10K_END) if is_10k else (_10Q_START, _10Q_END)
    best: tuple[float, int, int] | None = None
    for m in start_re.finditer(text):
        e = end_re.search(text, m.end())
        end = e.start() if e else min(len(text), m.end() + MAX_PASSAGE_CHARS)
        sc = _score(text[m.end() : end], m.start(), len(text))
        if sc > 0 and (best is None or sc > best[0]):
            best = (sc, m.start(), end)
    if not best:
        return None
    _, s, e = best
    e = min(e, s + MAX_PASSAGE_CHARS)
    return Passage(Section.item408, text[s:e].strip(), s, e)


_NONE_BODY = re.compile(
    r"(?is)^[\s\.:\-–—|]*(information\.?)?\s*((\([a-c]\)\s*)?(none|not\s+applicable)\.?\s*)+"
    r"(\d{1,3}|-\d{1,3}-)?\s*(table\s+of\s+contents)?\s*$"
)


def section_says_none(text: str, form: str) -> bool:
    """True if the filing has the Item 9B / Part II Item 5 section and it only says "None."."""
    is_10k = form.upper().startswith("10-K")
    start_re, end_re = (_10K_START, _10K_END) if is_10k else (_10Q_START, _10Q_END)
    for m in start_re.finditer(text):
        e = end_re.search(text, m.end())
        if e and _NONE_BODY.match(text[m.end() : e.start()]):
            return True
    return False


def keyword_windows(text: str, window: int = WINDOW) -> list[Passage]:
    spans: list[list[int]] = []
    for m in KEYWORDS.finditer(text):
        a, b = max(0, m.start() - window), min(len(text), m.end() + window)
        if spans and a <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], b)
        else:
            spans.append([a, b])
    return [Passage(Section.keyword_window, text[a:b].strip(), a, b) for a, b in spans]


def isolate(html: bytes | str, form: str, filed_date: date | None = None) -> list[Passage]:
    """The Item 408 section if found, else keyword windows (possibly empty).

    Once Item 408 applies, a section that just says "None." means nothing to report:
    other "10b5-1" mentions in such a filing are almost always the company's own buyback
    plans, so no windows. Before that, plans were disclosed anywhere, so windows are kept.
    """
    text = html_to_text(html)
    sec = find_section(text, form)
    in_force = filed_date is not None and filed_date >= ITEM408_IN_FORCE
    if sec and (in_force or filed_date is None):
        return [sec]
    if not sec and in_force and section_says_none(text, form):
        return []
    windows = keyword_windows(text)
    if not sec:
        return windows
    # Before Item 408, Item 9B / Part II Item 5 was not where insiders' plans had to be
    # reported: they turn up in MD&A, Part II Item 2 or the notes. Keep the section and
    # every keyword window outside it (seen in 23 of 76 2020-2022 filings with mentions).
    outside = []
    for w in windows:
        a, b = w.char_start, w.char_end
        if a < sec.char_end and b > sec.char_start:  # overlaps: keep the larger part outside
            a, b = (a, sec.char_start) if sec.char_start - a >= b - sec.char_end else (sec.char_end, b)
        if b - a >= 200 and KEYWORDS.search(text, a, b):
            outside.append(Passage(Section.keyword_window, text[a:b].strip(), a, b))
    return [sec, *outside]


def to_queue_items(
    passages: list[Passage],
    *,
    accession: str,
    cik: int,
    form: str,
    filed_date,
    has_xbrl_tags: bool,
    source_url: str | None,
) -> list[QueueItem]:
    return [
        QueueItem(
            accession=accession,
            cik=cik,
            form=form,
            filed_date=filed_date,
            section=p.section,
            passage_text=p.text,
            passage_sha256=sha256_text(p.text),
            char_start=p.char_start,
            char_end=p.char_end,
            has_xbrl_tags=has_xbrl_tags,
            source_url=source_url,
        )
        for p in passages
    ]
