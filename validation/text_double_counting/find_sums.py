"""Plans read only from text whose share count is a sum of several amounts, sorted by signs of double counting.

    python validation/text_double_counting/find_sums.py <release dir> <out.csv>

Free: it reads the model's stored answers (data/cache and data/8k, not in git) and changes nothing.
"""

import csv
import re
import sqlite3
import sys
from collections import Counter

import duckdb

from tenb51.extract.llm_schema import LlmExtraction, build_user_prompt
from tenb51.extract.providers import ModelInfo
from tenb51.extract.runner import ResultCache
from tenb51.schema import QueueItem

PERIOD = r"each|per |month|week|quarter|dai|day|aggregate|maximum|total"
PART = (
    r"of which|of (?:those|these|such)|includ\w+ (?:up to )?[\d,]{4,}|not (?:to )?exceed|in (?:the )?aggregate|"
    r"maximum (?:aggregate )?(?:number|total|of)|total of"
)


def sign(a: list[float], passage: str) -> str:
    text = " ".join(passage.split())
    at = [i for i in (text.find(f"{int(v):,}") for v in a) if i >= 0] or [0]
    near, top, low = text[max(0, min(at) - 110) : max(at) + 130], max(a), min(a)
    if f"{int(sum(a)):,}" in text:
        return "total is printed"
    if len(a) > 2 and abs(2 * top - sum(a)) < 1:
        return "one amount is the sum of the others"
    if len(a) == 2 and top == low and re.search("exercis|option", near, re.I):
        return "same amount twice, with options"
    if len(a) == 2 and top / low >= 2 and top % low == 0 and re.search(PERIOD, near, re.I):
        return "one amount is a multiple of the other"
    return "wording of a part or a ceiling" if re.search(PART, near, re.I) else "no sign"


def main(release: str, out: str) -> None:
    con, info, n = duckdb.connect(), ModelInfo("anthropic", "claude-haiku-5-5"), Counter()
    cache = {
        k: sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        for k, p in (("8-K", "data/8k/llm_cache.sqlite"), ("10-", "data/cache/llm_cache.sqlite"))
    }
    fields = ", ".join(f"q.{f}" for f in QueueItem.model_fields)
    rows = con.execute(f"""SELECT p.plan_event_id, p.insider_name, p.action, p.aggregate_shares, p.source_url, {fields}
        FROM '{release}/plans.parquet' p JOIN '{release}/extraction_passages.parquet' q
          ON q.accession = p.filing_accession AND q.passage_sha256 = p.passage_sha256
        WHERE p.extraction_method = 'llm' AND p.aggregate_shares > 0 AND NOT p.corrected
        QUALIFY row_number() OVER (PARTITION BY p.plan_event_id ORDER BY q.section) = 1 ORDER BY 1""").fetchall()
    with open(out, "w", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(
            ["sign", "plan_event_id", "insider_name", "action", "aggregate_shares", "amounts", "source_url"]
        )
        for event, name, action, shares, url, *q in rows:
            item = QueueItem(**dict(zip(QueueItem.model_fields, q, strict=True)))
            key = ResultCache.key(info, build_user_prompt(item))
            got = cache[item.form[:3]].execute("SELECT text FROM llm_cache WHERE key = ?", (key,)).fetchone()
            lists = [[x for x in p.share_amounts if x and x > 0] for p in LlmExtraction.model_validate_json(got[0]).plans] if got else []  # fmt: skip
            a = next((x for x in lists if x and abs(sum(x) - shares) < 0.5), None)
            n["share counts read from text"] += 1
            if a is None:
                n["amounts not found"] += 1
            elif len(a) > 1:
                n[s := sign(a, item.passage_text)] += 1
                w.writerow([s, event, name, action, f"{shares:g}", "; ".join(f"{x:.0f}" for x in a), url])
    print(*(f"{v:6,} {k}" for k, v in n.most_common()), sep="\n")


if __name__ == "__main__":
    main(*sys.argv[1:])
