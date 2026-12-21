"""Measure what a full backfill would send to the LLM, without calling any model.

    python scripts/backfill_scope.py fts            # 10-K/10-Q filings mentioning 10b5-1, per quarter
    python scripts/backfill_scope.py footnotes      # plan footnotes in sampled insider data sets
    python scripts/backfill_scope.py filings        # 10-K/10-Qs per quarter after Item 408
    python scripts/backfill_scope.py summary        # passages, tokens and price per model

Needs TENB51_USER_AGENT (EDGAR only). Writes validation/backfill/scope_*.json.
"""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path
from urllib.parse import urlencode

OUT = Path("validation/backfill")
FTS = "https://efts.sec.gov/LATEST/search-index"
FORMS = "10-K,10-Q"  # listing the /A forms too makes EDGAR return almost nothing
# EDGAR full-text search covers 2001 onwards; Rule 10b5-1 took effect in October 2000
FIRST_YEAR, LAST = 2001, date(2026, 12, 20)
FOOTNOTE_QUARTERS = [
    (2006, 1), (2008, 3), (2010, 1), (2012, 3), (2014, 1), (2016, 3), (2018, 1),
    (2020, 3), (2022, 1), (2023, 3), (2025, 1), (2026, 3),
]  # fmt: skip


def _client():
    from tenb51.cli import _client

    return _client()


def quarter_bounds(y: int, q: int) -> tuple[date, date]:
    start = date(y, 3 * q - 2, 1)
    end = date(y + (q == 4), 1 if q == 4 else 3 * q + 1, 1)
    return start, min(date.fromordinal(end.toordinal() - 1), LAST)


PRIMARY = {"10-K", "10-Q", "10-K/A", "10-Q/A", "10-KT", "10-QT"}


def fts_page(client, phrase: str, start: date, end: date, offset: int = 0) -> dict:
    q = urlencode(
        {"q": phrase, "forms": FORMS, "dateRange": "custom", "startdt": start, "enddt": end, "from": offset}
    )
    return client.get_json(f"{FTS}?{q}").get("hits", {})


def primary_mentions(client, phrase: str, start: date, end: date) -> dict:
    """Filings whose main document (not an exhibit) mentions the phrase: only those give passages.

    FTS hits are files, exhibits included, at most 100 a page and 10,000 a query.
    """
    first = fts_page(client, phrase, start, end)
    total = first.get("total", {})
    hits, offset = list(first.get("hits", [])), 100
    capped = total.get("relation") not in (None, "eq")
    while not capped and offset < int(total.get("value", 0)):
        hits += fts_page(client, phrase, start, end, offset).get("hits", [])
        offset += 100
    primary = {h["_source"]["adsh"] for h in hits if h["_source"].get("file_type") in PRIMARY}
    return {
        "hits": int(total.get("value", 0)),
        "capped": capped,
        "hits_read": len(hits),
        "filings": len({h["_source"]["adsh"] for h in hits}),
        "primary_filings": len(primary),
    }


def cmd_fts() -> None:
    client = _client()
    rows = []
    for y in range(FIRST_YEAR, LAST.year + 1):
        for q in range(1, 5):
            start, end = quarter_bounds(y, q)
            if start > LAST:
                break
            row = {"year": y, "quarter": q, **primary_mentions(client, '"10b5-1"', start, end)}
            rows.append(row)
            print(row, flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "scope_fts.json").write_text(json.dumps(rows, indent=1) + "\n")


def cmd_footnotes() -> None:
    from tenb51.extract.llm_schema import build_user_prompt
    from tenb51.fetch import form4
    from tenb51.fetch.edgar import insider_dataset_url

    client = _client()
    rows = []
    for y, q in FOOTNOTE_QUARTERS:
        try:
            data = client.get_bytes(insider_dataset_url(y, q))
        except FileNotFoundError:
            print(y, q, "not published")
            continue
        trades, queue = form4.parse_insider_dataset(data)
        prompts = {build_user_prompt(it) for it in queue}
        row = {
            "year": y,
            "quarter": q,
            "trades": len(trades),
            "footnote_passages": len(queue),
            "distinct_prompts": len(prompts),
            "avg_prompt_chars": round(sum(map(len, prompts)) / max(len(prompts), 1)),
        }
        rows.append(row)
        print(row, flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "scope_footnotes.json").write_text(json.dumps(rows, indent=1) + "\n")


def cmd_filings() -> None:
    """10-K/10-Q filings per quarter after Item 408 (from the full index): all of them are read."""
    from tenb51.fetch import index

    client = _client()
    rows = []
    for y in range(2023, LAST.year + 1):
        for q in range(1, 5):
            if (y, q) < (2023, 3):
                continue
            start, end = quarter_bounds(y, q)
            if start > LAST:
                break
            n = sum(1 for _ in index.discover(client, start, end, index.PERIODIC_FORMS))
            rows.append({"year": y, "quarter": q, "periodic_filings": n})
            print(rows[-1], flush=True)
    (OUT / "scope_filings.json").write_text(json.dumps(rows, indent=1) + "\n")


# ------------------------------------------------------------------ summary
# From the warehouse samples (validation/pre2023 and the 2024 sample):
PRE408_PASSAGES_PER_FILING = 249 / 160  # filings whose main document mentions 10b5-1
PRE408_PROMPT_CHARS = 2_860  # mean of keyword windows (3,444) and Item 9B sections (1,526), + header
POST408_ALL_PER_FILING = 231 / 300  # every Item 408 passage, XBRL-tagged or not (cross-check)
POST408_UNTAGGED_PER_FILING = 27 / 300  # only filings without Item 408 tags
POST408_PROMPT_CHARS = 1_000


def summary() -> dict:
    from tenb51.backfill import CHARS_PER_TOKEN, CLAUDE_TOKENIZER, OUTPUT_TOKENS, measure

    fts = json.loads((OUT / "scope_fts.json").read_text())
    fn = json.loads((OUT / "scope_footnotes.json").read_text())
    filings = json.loads((OUT / "scope_filings.json").read_text())
    pre = sum(r["primary_filings"] for r in fts if (r["year"], r["quarter"]) < (2023, 3))
    post = sum(r["periodic_filings"] for r in filings)
    fn_per_q = sum(r["distinct_prompts"] for r in fn) / len(fn)
    fn_chars = sum(r["avg_prompt_chars"] * r["distinct_prompts"] for r in fn) / sum(
        r["distinct_prompts"] for r in fn
    )
    fn_quarters = (LAST.year - 2006) * 4 + 4  # 2006q1 .. 2026q4 (the last ones from weekly Form 4s)
    tok = CLAUDE_TOKENIZER / CHARS_PER_TOKEN
    system = measure([])["system_tokens"]

    def sec(n, chars, out):
        return {"passages": round(n), "user_tokens": round(chars * tok), "output_tokens": out}

    base = {
        "form4_footnote": sec(fn_per_q * fn_quarters, fn_chars, OUTPUT_TOKENS["form4_footnote"]),
        "pre408_periodic": sec(pre * PRE408_PASSAGES_PER_FILING, PRE408_PROMPT_CHARS, 65),
        "post408_untagged": sec(post * POST408_UNTAGGED_PER_FILING, POST408_PROMPT_CHARS, 80),
    }
    cross = sec(post * (POST408_ALL_PER_FILING - POST408_UNTAGGED_PER_FILING), POST408_PROMPT_CHARS, 80)
    return {
        "inputs": {
            "pre408_filings_mentioning": pre,
            "post408_filings": post,
            "footnote_prompts_per_quarter": round(fn_per_q),
            "footnote_quarters": fn_quarters,
        },
        "needed": {"system_tokens": system, "sections": base},
        "xbrl_cross_check": {"system_tokens": system, "sections": {"post408_tagged": cross}},
    }


def cmd_summary() -> None:
    from tenb51.backfill import price_table

    s = summary()
    s["prices_needed"] = price_table(s["needed"])
    s["prices_cross_check"] = price_table(s["xbrl_cross_check"])
    (OUT / "scope_summary.json").write_text(json.dumps(s, indent=1) + "\n")
    print(json.dumps(s, indent=1))


COMMANDS = {"fts": cmd_fts, "footnotes": cmd_footnotes, "filings": cmd_filings, "summary": cmd_summary}


if __name__ == "__main__":
    COMMANDS[sys.argv[1]]()
