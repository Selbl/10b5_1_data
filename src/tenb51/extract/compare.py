"""Cross-check LLM plan records against XBRL-tagged ones and flag disagreements.

For 2024+ filings with ECD Item 408 tags, the tags are a free second reading of
the same passage. Every disagreement becomes a ``ReviewFlag``; the matching LLM
record gets ``needs_review = True``. Filings without tags get flags only for
business-rule problems the runner found.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from tenb51.schema import PlanRecord, normalize_name

# Fields compared on matched pairs, with their severity when they disagree.
COMPARED_FIELDS: dict[str, str] = {
    "action": "high",
    "arrangement_type": "high",
    "plan_date": "high",
    "plan_end_date": "low",
    "aggregate_shares": "low",
    "insider_title": "low",
}


class ReviewFlag(BaseModel):
    """One row of the ``review_flags`` table."""

    model_config = ConfigDict(extra="forbid")

    accession: str
    cik: int | None = None
    insider_name: str | None = None
    kind: str = Field(
        description="llm_missed_tagged_plan | llm_only_plan | field_mismatch | llm_problem | llm_failed"
    )
    field: str | None = None
    xbrl_value: str | None = None
    llm_value: str | None = None
    severity: str = Field(default="high", description="high | low")
    llm_provider: str | None = None
    llm_model: str | None = None
    llm_prompt_version: str | None = None
    note: str | None = None


# ------------------------------------------------------------------ names

_SUFFIX = re.compile(r"\b(jr|sr|ii|iii|iv|phd|md|cpa|esq)\b\.?", re.I)
# dotted degrees after a comma: "Mark Eisner, M.D., M.P.H." -> "Mark Eisner"
_DEGREES = re.compile(
    r",?\s*\b(m\.\s?d|m\.\s?p\.\s?h|ph\.\s?d|j\.\s?d|m\.\s?b\.\s?a|d\.\s?v\.\s?m|r\.\s?n|c\.\s?p\.\s?a)\.?(?=[\s,]|$)",
    re.I,
)


def canonical_name(name: str) -> str:
    """'Smith, John A.' and 'John A. Smith, Jr.' both become 'john a smith'."""
    name = _SUFFIX.sub(" ", _DEGREES.sub(" ", name)).strip().rstrip(",").strip()
    if "," in name:
        last, _, rest = name.partition(",")
        if rest.strip() and len(last.split()) <= 2:
            name = f"{rest} {last}"
    return normalize_name(name)


def name_score(a: str, b: str) -> float:
    ca, cb = canonical_name(a), canonical_name(b)
    if not ca or not cb:
        return 0.0
    if ca == cb:
        return 1.0
    ta, tb = ca.split(), cb.split()
    if ta[-1] == tb[-1] and ta[0][0] == tb[0][0]:
        return 0.95  # same last name and first initial: "J. Smith" vs "John Smith"
    if ta[-1] == tb[-1] and (set(ta[:-1]) & set(tb[:-1])):
        return 0.9
    short, long_ = sorted((ta, tb), key=len)
    if len(short) >= 2 and long_[: len(short)] == short:
        return 0.9  # a tag cut short: "David R" vs "David R. Epstein"
    if len(short) == 1 and short[0] == long_[-1]:
        return 0.86  # surname only: "Dr. Eisner" vs "Mark Eisner"
    return SequenceMatcher(None, ca, cb).ratio()


NAME_MATCH = 0.85

# ----------------------------------------------------------------- titles

_TITLE_ABBR = {
    "ceo": "chief executive officer",
    "cfo": "chief financial officer",
    "coo": "chief operating officer",
    "cto": "chief technology officer",
    "cao": "chief accounting officer",
    "clo": "chief legal officer",
    "cmo": "chief medical officer",
    "gc": "general counsel",
    "evp": "executive vice president",
    "svp": "senior vice president",
    "vp": "vice president",
}
_TITLE_STOP = {"and", "of", "the", "our", "company", "s", "&", "former"}


def title_tokens(title: str | None) -> set[str]:
    if not title:
        return set()
    text = re.sub(r"[^a-z& ]+", " ", title.lower())
    words = []
    for w in text.split():
        words.extend(_TITLE_ABBR.get(w, w).split())
    return {w for w in words if w not in _TITLE_STOP}


def titles_agree(a: str | None, b: str | None) -> bool:
    ta, tb = title_tokens(a), title_tokens(b)
    if not ta or not tb:
        return True  # one side silent is not a disagreement
    return bool(ta & tb)


# ------------------------------------------------------------- comparison


def _fmt(v: Any) -> str | None:
    if v is None:
        return None
    return v.isoformat() if hasattr(v, "isoformat") else str(v)


def _field_disagrees(name: str, xv: Any, lv: Any) -> bool:
    if name == "insider_title":
        return not titles_agree(xv, lv)
    if xv is None or lv is None:
        return False  # only a disagreement when both sides state a value
    if name == "aggregate_shares":
        return abs(float(xv) - float(lv)) > max(1.0, 0.01 * abs(float(xv)))
    if name == "arrangement_type" and "unknown" in (xv, lv):
        return False
    if name == "action" and "modify" in (xv, lv):
        return False  # the ECD tags have no modify flag: filers tag a change as terminate + adopt
    return xv != lv


def _pair(
    xbrl: list[PlanRecord], llm: list[PlanRecord]
) -> tuple[list[tuple[PlanRecord, PlanRecord]], list[PlanRecord], list[PlanRecord]]:
    """Greedy one-to-one matching by name, preferring the same action."""
    candidates = []
    for i, x in enumerate(xbrl):
        for j, y in enumerate(llm):
            s = name_score(x.insider_name, y.insider_name)
            if s >= NAME_MATCH:
                # one person with several plans: the dates, size and type tell them apart
                tie = 0.05 * (x.action == y.action)
                tie += 0.02 * sum(
                    getattr(x, f) is not None and getattr(x, f) == getattr(y, f)
                    for f in ("plan_date", "plan_end_date", "aggregate_shares", "arrangement_type")
                )
                candidates.append((s + tie, i, j))
    candidates.sort(reverse=True)
    used_x, used_l, pairs = set(), set(), []
    for _, i, j in candidates:
        if i in used_x or j in used_l:
            continue
        used_x.add(i)
        used_l.add(j)
        pairs.append((xbrl[i], llm[j]))
    return (
        pairs,
        [x for i, x in enumerate(xbrl) if i not in used_x],
        [y for j, y in enumerate(llm) if j not in used_l],
    )


@dataclass
class ComparisonResult:
    flags: list[ReviewFlag]
    llm_records: list[PlanRecord]  # copies with needs_review set
    matched: int = 0
    xbrl_only: int = 0
    llm_only: int = 0
    field_agreement: dict[str, list[int]] = field(default_factory=dict)  # field -> [agree, compared]

    def summary(self) -> dict[str, Any]:
        recall = self.matched / (self.matched + self.xbrl_only) if (self.matched + self.xbrl_only) else None
        return {
            "matched": self.matched,
            "xbrl_only": self.xbrl_only,
            "llm_only_on_tagged_filings": self.llm_only,
            "recall_vs_xbrl": recall,
            "field_agreement": {
                f: (a / n if n else None) for f, (a, n) in sorted(self.field_agreement.items())
            },
            "flags": len(self.flags),
            "high_severity_flags": sum(f.severity == "high" for f in self.flags),
        }


def compare(
    xbrl_records: Iterable[PlanRecord],
    llm_records: Iterable[PlanRecord],
    *,
    runs: Iterable[Any] = (),
    tagged_accessions: Iterable[str] = (),
) -> ComparisonResult:
    """Compare per accession.

    ``runs`` are ``ExtractionResult`` (or ``ExtractionRun``-like) rows; failed
    runs and business-rule problems become flags. ``tagged_accessions`` lists
    filings known to carry ECD tags even if they tag no plans (a "none"
    filing), so an LLM plan there is a disagreement too.
    """
    by_acc_x: dict[str, list[PlanRecord]] = defaultdict(list)
    by_acc_l: dict[str, list[PlanRecord]] = defaultdict(list)
    for r in xbrl_records:
        by_acc_x[r.accession].append(r)
    for r in llm_records:
        by_acc_l[r.accession].append(r)
    tagged = set(tagged_accessions) | set(by_acc_x)

    flags: list[ReviewFlag] = []
    out_llm: list[PlanRecord] = []
    agreement: dict[str, list[int]] = {f: [0, 0] for f in COMPARED_FIELDS}
    matched = xbrl_only = llm_only = 0

    ok_runs: set[str] = set()
    ran: set[str] = set()
    for run in runs:
        acc = run.accession
        ran.add(acc)
        status = getattr(run, "status", "ok")
        provider = getattr(run, "provider", None) or getattr(run, "llm_provider", None)
        model = getattr(run, "model", None) or getattr(run, "llm_model", None)
        pv = getattr(run, "prompt_version", None) or getattr(run, "llm_prompt_version", None)
        if status == "ok":
            ok_runs.add(acc)
        else:
            flags.append(
                ReviewFlag(
                    accession=acc,
                    cik=getattr(run, "cik", None),
                    kind="llm_failed",
                    llm_provider=provider,
                    llm_model=model,
                    llm_prompt_version=pv,
                    severity="high" if acc in tagged else "low",
                    note=f"{status}: {getattr(run, 'error', '')}"[:300],
                )
            )
        for problem in getattr(run, "problems", []) or []:
            flags.append(
                ReviewFlag(
                    accession=acc,
                    cik=getattr(run, "cik", None),
                    kind="llm_problem",
                    llm_provider=provider,
                    llm_model=model,
                    llm_prompt_version=pv,
                    severity="low",
                    note=problem,
                )
            )

    for acc in sorted(set(by_acc_x) | set(by_acc_l)):
        xs, ls = by_acc_x.get(acc, []), by_acc_l.get(acc, [])
        flagged_ids: set[int] = set()
        if acc not in tagged:
            out_llm.extend(ls)
            continue
        if ran and acc not in ok_runs and not ls:
            # The LLM never produced a usable answer; llm_failed already says so.
            xbrl_only += len(xs)
            continue
        pairs, x_only, l_only = _pair(xs, ls)
        # An LLM "modify" stands for the terminate + adopt the filer tagged for the same
        # change: the second of those tagged rows is covered by it, not missed.
        modifies = [y for _, y in pairs if y.action == "modify"] + [y for y in l_only if y.action == "modify"]
        covered = [
            x
            for x in x_only
            if x.action in ("adopt", "terminate")
            and any(
                name_score(x.insider_name, y.insider_name) >= NAME_MATCH
                and (x.plan_date is None or y.plan_date is None or x.plan_date == y.plan_date)
                for y in modifies
            )
        ]
        x_only = [x for x in x_only if x not in covered]
        matched += len(covered)
        matched += len(pairs)
        xbrl_only += len(x_only)
        llm_only += len(l_only)
        meta = ls[0] if ls else None
        for x in x_only:
            flags.append(
                ReviewFlag(
                    accession=acc,
                    cik=x.cik,
                    insider_name=x.insider_name,
                    kind="llm_missed_tagged_plan",
                    xbrl_value=f"{x.action} {_fmt(x.plan_date) or ''}".strip(),
                    llm_provider=meta.llm_provider if meta else None,
                    llm_model=meta.llm_model if meta else None,
                    llm_prompt_version=meta.llm_prompt_version if meta else None,
                )
            )
        for y in l_only:
            flagged_ids.add(id(y))
            flags.append(
                ReviewFlag(
                    accession=acc,
                    cik=y.cik,
                    insider_name=y.insider_name,
                    kind="llm_only_plan",
                    llm_value=f"{y.action} {_fmt(y.plan_date) or ''}".strip(),
                    llm_provider=y.llm_provider,
                    llm_model=y.llm_model,
                    llm_prompt_version=y.llm_prompt_version,
                    severity="low" if y.action == "modify" else "high",
                    note=(
                        "the ECD tags have no flag for a modification"
                        if y.action == "modify"
                        else "filing has ECD tags but none for this person"
                    ),
                )
            )
        for x, y in pairs:
            for fname, severity in COMPARED_FIELDS.items():
                xv, lv = getattr(x, fname), getattr(y, fname)
                if xv is None or lv is None:
                    continue
                agreement[fname][1] += 1
                if _field_disagrees(fname, xv, lv):
                    flagged_ids.add(id(y))
                    flags.append(
                        ReviewFlag(
                            accession=acc,
                            cik=y.cik,
                            insider_name=y.insider_name,
                            kind="field_mismatch",
                            field=fname,
                            xbrl_value=_fmt(xv),
                            llm_value=_fmt(lv),
                            severity=severity,
                            llm_provider=y.llm_provider,
                            llm_model=y.llm_model,
                            llm_prompt_version=y.llm_prompt_version,
                        )
                    )
                else:
                    agreement[fname][0] += 1
        for y in ls:
            out_llm.append(y.model_copy(update={"needs_review": True}) if id(y) in flagged_ids else y)

    return ComparisonResult(flags, out_llm, matched, xbrl_only, llm_only, agreement)
