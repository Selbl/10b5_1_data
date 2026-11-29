"""The hand-labelled gold set: file format, stratified sampling, and labelling.

There are no surviving dissertation labels, so the gold set starts from
scratch. The flow is:

1. ``10b5 gold sample`` draws a stratified sample from the LLM queue and writes
   a label file (JSONL, one passage per line, ``status = "todo"``). About 20%
   of passages are marked for a second labeller.
2. ``10b5 gold label`` walks the todo passages: it shows the passage and opens
   your editor on a JSON list of plans (optionally prefilled from a model run,
   clearly marked), then saves your answer back to the file.
3. ``10b5 gold score`` compares any model run with the labels.
"""

from __future__ import annotations

import random
import re
from collections import defaultdict
from collections.abc import Iterable
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from tenb51.schema import QueueItem

GOLD_FORMAT_VERSION = "1"


class GoldPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    insider_name: str
    insider_title: str | None = None
    action: Literal["adopt", "terminate", "modify"]
    arrangement_type: Literal["rule10b5_1", "non_rule10b5_1", "unknown"] = "rule10b5_1"
    direction: Literal["sale", "purchase", "both", "unknown"] = "unknown"
    plan_date: date | None = None
    plan_end_date: date | None = None
    aggregate_shares: float | None = None


class GoldLabel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format_version: str = GOLD_FORMAT_VERSION
    accession: str
    cik: int
    passage_sha256: str
    section: str
    form: str
    filed_date: date
    stratum: str
    hard_case: bool = False
    double_label: bool = Field(default=False, description="Also labelled by a second person, for agreement")
    passage_text: str
    status: Literal["todo", "done", "skip"] = "todo"
    labeler: str | None = None
    labeled_at: datetime | None = None
    states_no_plans: bool | None = None
    plans: list[GoldPlan] = Field(default_factory=list)
    notes: str | None = None


# --------------------------------------------------------------- sampling

_HARD_PATTERNS = [
    re.compile(r"\bamend|\bmodif", re.I),
    re.compile(r"\btrust\b|on behalf of|spouse", re.I),
    re.compile(r"non-rule\s*10b5-1", re.I),
]
_EVENT = re.compile(r"\b(adopt|terminat)", re.I)


def is_hard_case(text: str) -> bool:
    """Several insiders in one passage, amendments, entities, non-Rule plans."""
    return len(_EVENT.findall(text)) >= 3 or any(p.search(text) for p in _HARD_PATTERNS)


def stratum_of(item: QueueItem) -> str:
    period = "2024on" if item.filed_date >= date(2024, 1, 1) else "pre2024"
    if str(item.section) == "form4_footnote":
        form = "form4"
    else:
        form = "10k" if item.form.upper().startswith("10-K") else "10q"
    tags = "tagged" if item.has_xbrl_tags else "untagged"
    return f"{period}|{form}|{tags}"


def stratified_sample(
    items: Iterable[QueueItem],
    n: int,
    *,
    seed: int = 20261129,
    min_per_stratum: int = 10,
    hard_share: float = 0.2,
    double_share: float = 0.2,
) -> list[GoldLabel]:
    """Proportional allocation with a floor per stratum, plus oversampled hard cases."""
    rng = random.Random(seed)
    seen: set[str] = set()
    pool: dict[str, list[QueueItem]] = defaultdict(list)
    for it in items:
        if it.passage_sha256 in seen:
            continue
        seen.add(it.passage_sha256)
        pool[stratum_of(it)].append(it)
    for v in pool.values():
        v.sort(key=lambda it: (it.accession, it.passage_sha256))
        rng.shuffle(v)
    total = sum(len(v) for v in pool.values())
    if total == 0 or n <= 0:
        return []
    n = min(n, total)

    # 1. Hard cases first, so the floors below cannot crowd them out.
    hard = [it for s in sorted(pool) for it in pool[s] if is_hard_case(it.passage_text)]
    rng.shuffle(hard)
    sample = hard[: round(n * hard_share)]
    taken = {it.passage_sha256 for it in sample}

    # 2. Proportional allocation of the rest, with a floor per stratum.
    rest = {s: [it for it in v if it.passage_sha256 not in taken] for s, v in sorted(pool.items())}
    budget = n - len(sample)
    left = sum(len(v) for v in rest.values())
    floor = min(min_per_stratum, budget // max(1, len(rest)))
    quota = {
        s: min(len(v), max(floor, round(budget * len(v) / left))) if left else 0 for s, v in rest.items()
    }
    while sum(quota.values()) > budget:  # trim the biggest strata, never below the floor
        s = max(quota, key=lambda k: (quota[k] - floor, quota[k]))
        quota[s] -= 1
    for s in sorted(rest, key=lambda k: -len(rest[k])):  # top up where items remain
        while sum(quota.values()) < budget and quota[s] < len(rest[s]):
            quota[s] += 1
    for s, v in rest.items():
        sample += v[: quota[s]]
    rng.shuffle(sample)

    n_double = round(len(sample) * double_share)
    labels = []
    for k, it in enumerate(sample):
        labels.append(
            GoldLabel(
                accession=it.accession,
                cik=it.cik,
                passage_sha256=it.passage_sha256,
                section=str(it.section),
                form=it.form,
                filed_date=it.filed_date,
                stratum=stratum_of(it),
                hard_case=is_hard_case(it.passage_text),
                double_label=k < n_double,
                passage_text=it.passage_text,
            )
        )
    labels.sort(key=lambda g: (g.stratum, g.accession, g.passage_sha256))
    return labels
