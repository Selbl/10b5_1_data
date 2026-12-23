"""Why Haiku missed the plan events that only Item 408 XBRL tags report (validation/xbrl_only/).

Reads a built release, the answer cache and the stored filings; calls no model. Each "XBRL only" row
of ``plans`` (``xbrl_llm_agree`` false: the model read the filing but no reading was paired with the
tags) gets the first cause that applies:

a. paired_elsewhere: an LLM-only row of the same filing has the same date or the same share count,
   so one event was left unpaired because the name or the action differs.
b. surname_not_in_passage: no passage sent to the model has the insider's surname.
c. fewer_readings: the surname is in a passage, but the model gave fewer plans for that person
   than the tags have.
d. no_reading: the surname is in a passage and the model gave nothing for that person.
e. other.

    python scripts/xbrl_only_causes.py --release dist/releases/v2026.12.2 \\
        --cache data/cache/llm_cache.sqlite --raw data/raw --out validation/xbrl_only
"""

from __future__ import annotations

import argparse
import html
import json
import random
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path

import duckdb

from tenb51 import schema as S
from tenb51.extract.llm_schema import build_user_prompt
from tenb51.extract.providers.base import ModelInfo
from tenb51.extract.runner import ResultCache
from tenb51.fetch.passages import MAX_PASSAGE_CHARS

MODEL = ModelInfo(provider="anthropic", model="claude-haiku-5-5")
SUFFIX = {"jr", "sr", "ii", "iii", "iv", "md", "phd", "esq", "cpa"}
HONORIFIC = {"mr", "ms", "mrs", "dr", "miss"}


def surname(name: str) -> str:
    """'griffin' for "Liam Griffin", "Griffin, Liam" and "Mr. Liam Griffin, Jr."."""
    name = name or ""
    if "," in name and not re.search(r",\s*(jr|sr|ii|iii|iv)\b", name, re.I):
        name = name.split(",")[0]
    toks = [t for t in re.findall(r"[a-z][a-z'\-]*", name.lower()) if t not in SUFFIX and t not in HONORIFIC]
    toks = [t for t in toks if len(t) > 1]
    return toks[-1] if toks else ""


def has(text: str, sur: str) -> bool:
    return bool(sur) and re.search(rf"\b{re.escape(sur)}\b", text or "", re.I) is not None


def rows(con, sql: str, params=()) -> list[dict]:
    cur = con.execute(sql, params)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r, strict=True)) for r in cur.fetchall()]


def filing_text(raw: Path, url: str | None) -> str | None:
    if not url or "://" not in url:
        return None
    p = raw / url.split("://", 1)[1]
    if not p.exists():
        return None
    t = p.read_bytes().decode("utf-8", "replace")
    return html.unescape(re.sub(r"<[^>]+>", " ", t))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--release", type=Path, required=True)
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--raw", type=Path, required=True, help="Stored filings (data/raw).")
    ap.add_argument("--out", type=Path, default=Path("validation/xbrl_only"))
    ap.add_argument("--per-cause", type=int, default=15)
    ap.add_argument("--seed", type=int, default=20261223)
    a = ap.parse_args()

    con = duckdb.connect()
    for t in ("plans", "extraction_passages", "extraction_records", "extraction_runs"):
        con.execute(f"CREATE VIEW {t} AS SELECT * FROM '{a.release / t}.parquet'")
    xbrl_only = rows(
        con,
        "SELECT * FROM plans WHERE extraction_method = 'xbrl' AND llm_model IS NULL AND xbrl_llm_agree = FALSE "
        "ORDER BY plan_event_id",
    )
    accs = sorted({r["filing_accession"] for r in xbrl_only})
    con.execute("CREATE TEMP TABLE accs AS SELECT unnest(?::VARCHAR[]) AS acc", [accs])
    llm_only = defaultdict(list)
    for r in rows(
        con,
        "SELECT * FROM plans SEMI JOIN accs ON acc = filing_accession "
        "WHERE extraction_method = 'llm' AND xbrl_llm_agree = FALSE",
    ):
        llm_only[r["filing_accession"]].append(r)
    tagged = defaultdict(Counter)  # every XBRL row of the filing, paired or not, by surname
    for r in rows(
        con, "SELECT filing_accession, insider_name FROM plans SEMI JOIN accs ON acc = filing_accession "
        "WHERE extraction_method = 'xbrl'"
    ):  # fmt: skip
        tagged[r["filing_accession"]][surname(r["insider_name"])] += 1
    passages = defaultdict(list)
    for r in rows(con, "SELECT * FROM extraction_passages SEMI JOIN accs ON acc = accession"):
        passages[r["accession"]].append(r)
    answers = defaultdict(list)
    for r in rows(
        con,
        "SELECT * FROM extraction_records SEMI JOIN accs ON acc = accession "
        "WHERE extraction_method = 'llm' AND llm_model = ?",
        [MODEL.model],
    ):
        answers[r["accession"]].append(r)

    cache = sqlite3.connect(f"file:{a.cache}?mode=ro", uri=True)

    def states_no_plans(p: dict) -> bool | None:
        qi = S.QueueItem(**{k: p[k] for k in S.QueueItem.model_fields if k in p})
        hit = cache.execute(
            "SELECT text FROM llm_cache WHERE key = ?", (ResultCache.key(MODEL, build_user_prompt(qi)),)
        )
        got = hit.fetchone()
        if not got:
            return None
        try:
            return json.loads(got[0]).get("states_no_plans")
        except (json.JSONDecodeError, AttributeError):
            return None

    text_cache: dict[str, str | None] = {}
    out_rows = []
    for x in xbrl_only:
        acc, sur = x["filing_accession"], surname(x["insider_name"])
        ps, ans, lo = passages[acc], answers[acc], llm_only[acc]
        cause, split = "e_other", None
        same_date = [r for r in lo if x["action_date"] and r["action_date"] == x["action_date"]]
        same_shares = [
            r for r in lo if x["aggregate_shares"] and r["aggregate_shares"] == x["aggregate_shares"]
        ]
        partner = same_date or same_shares
        in_passage = [p for p in ps if has(p["passage_text"], sur)]
        mine = [r for r in ans if surname(r["insider_name"]) == sur]
        if partner:
            cause = "a_paired_elsewhere"
            p = partner[0]
            name_same = surname(p["insider_name"]) == sur
            action_same = p["action"] == x["action"]
            split = (
                "name_differs" if action_same and not name_same
                else "action_differs" if name_same and not action_same
                else "name_and_action_differ" if not name_same
                else "name_and_action_same"  # differs in date or shares only
            )  # fmt: skip
            split += "; same_date" if same_date else "; same_shares"
        elif not in_passage:
            cause = "b_surname_not_in_passage"
            cut = any(len(p["passage_text"] or "") >= MAX_PASSAGE_CHARS for p in ps)
            if not ps:
                split = "no_passage"
            elif cut:
                split = "passage_cut_at_limit"
            else:
                if acc not in text_cache:
                    text_cache[acc] = filing_text(a.raw, x["source_url"])
                t = text_cache[acc]
                split = (
                    "filing_text_not_stored" if t is None
                    else "surname_elsewhere_in_filing" if has(t, sur)
                    else "surname_not_in_filing_text"
                )  # fmt: skip
        elif mine and len(mine) < tagged[acc][sur]:
            cause, split = "c_fewer_readings", f"{len(mine)} of {tagged[acc][sur]}"
        elif not mine:
            cause = "d_no_reading"
            others = bool(ans)
            snp = {states_no_plans(p) for p in in_passage}
            split = ("other_plans_returned" if others else "no_plans_returned") + (
                "; states_no_plans"
                if True in snp
                else "; not_states_no_plans"
                if False in snp
                else "; answer_not_cached"
            )
        out_rows.append(
            {
                "cause": cause,
                "split": split,
                "action": x["action"],
                "date_after_filing": bool(
                    x["action_date"] and x["filing_date"] and x["action_date"] > x["filing_date"]
                ),
                "row": x,
                "haiku_answers": ans,
                "passages": [
                    {k: p[k] for k in ("section", "passage_text", "char_start", "char_end")} for p in ps
                ],
                "source_url": x["source_url"],
            }
        )

    by = defaultdict(list)
    for r in out_rows:
        by[r["cause"]].append(r)
    counts = {
        "release": str(a.release),
        "model": MODEL.model,
        "xbrl_only_rows": len(out_rows),
        "causes": {
            c: {
                "rows": len(rs),
                "by_split": dict(Counter(r["split"] for r in rs).most_common()),
                "by_action": dict(Counter(r["action"] for r in rs).most_common()),
                "date_after_filing": sum(r["date_after_filing"] for r in rs),
            }
            for c, rs in sorted(by.items())
        },
        "definitions": __doc__.split("\n\n")[1],
    }
    rng = random.Random(a.seed)
    sample = []
    for c in sorted(by):
        if c.startswith("e_"):
            continue
        sample += rng.sample(by[c], min(a.per_cause, len(by[c])))
    a.out.mkdir(parents=True, exist_ok=True)

    def enc(v):
        return v.isoformat() if isinstance(v, date | datetime) else str(v)

    (a.out / "causes.json").write_text(json.dumps(counts, indent=1, default=enc) + "\n")
    with (a.out / "sample.jsonl").open("w") as f:
        for i, r in enumerate(sample, 1):
            f.write(json.dumps({"id": i, **r}, default=enc) + "\n")
    print(json.dumps(counts["causes"], indent=1))


if __name__ == "__main__":
    main()
