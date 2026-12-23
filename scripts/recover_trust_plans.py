"""Recover the plans of insiders' own trusts and companies from answers already in the cache.

    python scripts/recover_trust_plans.py                     # writes pipeline/trusts/<provider>__<model>.jsonl.gz
    python scripts/recover_trust_plans.py --provider ollama   # the local model's answers (the quarterly job)

``llm_schema.check_plan`` drops an answer named after a trust or company. This reads those answers back
from the answer caches, calls no model, and keeps the ones ``extract/trusts.py`` ties to one director or
officer. ``10b5 release build --trusts <file>`` adds them. Run it again after a new extraction. For a local
model, passages Claude has answered are left to Claude's file.
"""

import argparse
import gzip
import json
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

import duckdb

from tenb51.batch import model_slug
from tenb51.extract.llm_schema import (
    LlmExtraction,
    build_user_prompt,
    check_plan,
    to_plan_record,
)
from tenb51.extract.providers import ModelInfo, get_provider
from tenb51.extract.runner import ResultCache
from tenb51.extract.trusts import display_name, owner_of, owner_on_form4
from tenb51.release.matching import is_entity
from tenb51.schema import QueueItem

ap = argparse.ArgumentParser()
ap.add_argument("--db", default="data/warehouse.duckdb")
ap.add_argument("--cache", default="data/cache/llm_cache.sqlite")
ap.add_argument("--eightk-cache", default="data/8k/llm_cache.sqlite")
ap.add_argument("--provider", default="anthropic")
ap.add_argument("--model", default=None, help="default: Haiku on Claude, or the provider's default")
ap.add_argument("--eightk-results", default="pipeline/8k/results")
ap.add_argument("--out", default="pipeline/trusts")
a = ap.parse_args()

if a.provider == "anthropic":
    info = ModelInfo(provider="anthropic", model=a.model or "claude-haiku-5-5")
else:
    info = get_provider(a.provider, a.model).info()  # a local model's cache key has its digest
    if not info.model_digest:
        raise SystemExit(f"cannot reach {a.provider} for {info.model}: start it first")
wh = duckdb.connect(a.db, read_only=True)


def answers(path):
    if not Path(path).exists():
        return {}
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    return dict(con.execute("SELECT key, text FROM llm_cache").fetchall())


cur = wh.execute("SELECT * FROM llm_queue ORDER BY accession, passage_sha256")
cols = [d[0] for d in cur.description]
queued = [QueueItem(**dict(zip(cols, r, strict=True))) for r in cur.fetchall()]
eightk = [
    QueueItem(**json.loads(line))
    for p in sorted(Path("pipeline/8k").glob("*q*/queue.jsonl.gz"))
    for line in gzip.open(p, "rt")
]

if a.provider != "anthropic":
    paid = set(
        wh.execute(
            "SELECT accession, passage_sha256 FROM llm_runs WHERE llm_provider = 'anthropic' AND status = 'ok'"
        ).fetchall()
    )
    for p in Path(a.eightk_results).glob("anthropic__*/llm_runs.jsonl.gz"):
        runs = [json.loads(line) for line in gzip.open(p, "rt")]
        paid |= {(r["accession"], r["passage_sha256"]) for r in runs if r["status"] == "ok"}
    queued = [q for q in queued if (q.accession, q.passage_sha256) not in paid]
    eightk = [q for q in eightk if (q.accession, q.passage_sha256) not in paid]

insiders = defaultdict(lambda: defaultdict(set))  # issuer -> SEC number -> names, directors and officers only
for cik, owner, name in wh.execute(
    "SELECT DISTINCT issuer_cik, owner_cik, owner_name FROM trades WHERE owner_cik IS NOT NULL AND (is_director OR is_officer)"
).fetchall():
    if not is_entity(name):
        insiders[cik][owner].add(name)
on_form4 = defaultdict(dict)  # a Form 4 filed by the trust together with the insider
for acc, owner, name in wh.execute("""
    SELECT DISTINCT accession, owner_cik, owner_name FROM trades WHERE owner_cik IS NOT NULL
    AND (is_director OR is_officer) AND footnote_mentions_plan""").fetchall():
    if not is_entity(name):
        on_form4[acc][owner] = name
issuers = dict(wh.execute("SELECT cik, any_value(company_name) FROM filings GROUP BY 1").fetchall())

counts, rows = Counter(), []
for items, cache in ((queued, answers(a.cache)), (eightk, answers(a.eightk_cache))):
    for it in items:
        text = cache.get(ResultCache.key(info, build_user_prompt(it)))
        if not text:
            continue
        for plan in LlmExtraction.model_validate_json(text).plans:
            problems = check_plan(plan, it)
            if "name_looks_like_entity" not in problems:
                continue
            source = (
                "Form 4 footnote"
                if it.section == "form4_footnote"
                else "8-K"
                if it.form.startswith("8-K")
                else "10-K/10-Q"
            )
            counts[source, "dropped"] += 1
            if it.section == "form4_footnote":
                # the plan is tied to the insider when they filed the Form 4 with it
                owner = owner_on_form4(plan.insider_name, on_form4[it.accession])
                name = on_form4[it.accession].get(owner)
            else:
                owner = owner_of(
                    plan.insider_name,
                    plan.insider_title,
                    plan.evidence,
                    it.passage_text,
                    insiders[it.cik],
                    issuers.get(it.cik),
                )
                name = max(insiders[it.cik][owner], key=len) if owner else None
            if not owner:
                continue
            counts[source, "recovered"] += 1
            problems = [p for p in problems if p != "name_looks_like_entity"]
            r = to_plan_record(
                plan, it, provider=info.provider, model=info.model, quantization=None, problems=problems
            )
            rows.append(
                r.model_dump(mode="json")
                | {
                    "insider_name": display_name(name),
                    "held_by": " ".join(plan.insider_name.split()),
                    "owner_cik": owner,
                    "section": str(it.section),
                    "evidence": plan.evidence[:600],
                }
            )

out = Path(a.out)
out.mkdir(parents=True, exist_ok=True)
path = out / f"{model_slug(info.provider, info.model)}.jsonl.gz"
rows.sort(key=lambda r: json.dumps(r, sort_keys=True))
path.write_bytes(gzip.compress("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows).encode(), mtime=0))
for k, n in sorted(counts.items()):
    print(*k, n)
print(path)
