"""What the LLM is asked to return, the prompt, and the business-rule checks.

The model fills ``LlmExtraction`` under JSON-schema constrained decoding. The
schema is deliberately flat and string-typed (dates are ``YYYY-MM-DD`` strings)
so every runtime's grammar compiler accepts it: Ollama ``format``, llama.cpp
``json_schema``, Outlines and the Anthropic / OpenAI structured-output modes.
Pydantic then checks the business rules and converts each plan into the shared
``PlanRecord`` so it can be compared with the XBRL rows.
"""

from __future__ import annotations

import copy
import re
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from tenb51.schema import SCHEMA_VERSION, PlanRecord, QueueItem

# Bump whenever SYSTEM_PROMPT, build_user_prompt or LlmExtraction changes.
# Cached results are keyed by it, so a bump re-extracts everything.
PROMPT_VERSION = "2026-12-22.1"  # .1: footnote prompts carry no filing date


class LlmPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    insider_name: str = Field(description="Full name of the officer or director, as written.")
    insider_title: str | None = Field(
        description="Title as written, e.g. 'Chief Financial Officer'; null if not stated."
    )
    action: Literal["adopt", "terminate", "modify"]
    arrangement_type: Literal["rule10b5_1", "non_rule10b5_1", "unknown"]
    direction: Literal["sale", "purchase", "both", "unknown"]
    plan_date: str | None = Field(
        description="YYYY-MM-DD date of the adoption, termination or modification; null if not stated."
    )
    plan_end_date: str | None = Field(
        description="YYYY-MM-DD scheduled end or expiration of the plan; null if not stated."
    )
    duration_text: str | None = Field(
        description="Duration as written, e.g. 'until December 31, 2025 or earlier if all shares are sold'."
    )
    share_amounts: list[float] = Field(
        description="Every number of shares the plan may trade, one entry per amount as written "
        "(tranches, awards, option grants); empty if no share amount is stated."
    )
    evidence: str = Field(
        description="The sentence(s) from the passage that report this plan, copied verbatim."
    )

    @property
    def aggregate_shares(self) -> float | None:
        """The plan's total, added up here: models add long lists of numbers badly."""
        total = sum(a for a in self.share_amounts if a and a > 0)
        return total or None


class LlmExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plans: list[LlmPlan]
    states_no_plans: bool = Field(
        description="True if the passage says no director or officer adopted or terminated a plan."
    )


# ---------------------------------------------------------------- JSON schema


def _inline_refs(node: Any, defs: dict[str, Any]) -> Any:
    if isinstance(node, dict):
        if "$ref" in node:
            name = node["$ref"].split("/")[-1]
            return _inline_refs(copy.deepcopy(defs[name]), defs)
        return {k: _inline_refs(v, defs) for k, v in node.items()}
    if isinstance(node, list):
        return [_inline_refs(v, defs) for v in node]
    return node


def _strictify(node: Any) -> Any:
    if isinstance(node, dict):
        node = {
            k: ({name: _strictify(sub) for name, sub in v.items()} if k == "properties" else _strictify(v))
            for k, v in node.items()
            if k not in ("title", "default")
        }
        if node.get("type") == "object" and "properties" in node:
            node["additionalProperties"] = False
            node["required"] = list(node["properties"])
        return node
    if isinstance(node, list):
        return [_strictify(v) for v in node]
    return node


def json_schema() -> dict[str, Any]:
    """A self-contained strict schema: no $refs, every field required, no extras."""
    raw = LlmExtraction.model_json_schema()
    defs = raw.pop("$defs", {})
    return _strictify(_inline_refs(raw, defs))


# --------------------------------------------------------------------- prompt

SYSTEM_PROMPT = """\
You read passages from SEC filings and extract Rule 10b5-1 and non-Rule 10b5-1 \
trading arrangements reported under Item 408(a) of Regulation S-K (10-K Item 9B, \
10-Q Part II Item 5), in other parts of a 10-K or 10-Q (before Item 408 applied in \
2023, companies reported insiders' plans anywhere: MD&A, Part II, the notes), or in \
Form 4 footnotes.

Return one entry in "plans" for each reported adoption, termination or \
modification by a director or officer. If one person adopted one plan and \
terminated another, return two entries. If one person adopted two plans (for \
example two table rows), return two entries. Rules:
- Use only what the passage states. Never guess a date, title or share count; use null.
- Dates are YYYY-MM-DD. If only a month and year are given, use null and keep the text in duration_text.
- plan_date is the date of the action itself: the adoption date for "adopt", the date \
the plan was terminated for "terminate", the date of the change for "modify". For a \
termination it is never the date the plan was originally adopted.
- plan_end_date is the date the plan is scheduled to expire or end. A termination \
date is not a plan_end_date.
- If the passage says a plan was modified or amended, return one "modify" entry for \
that change (not an extra adopt and terminate), with the new plan's end date and shares.
- Report only actions taken during the period the passage covers. A plan mentioned \
only as "previously adopted" or "adopted on [earlier date]" while describing a \
termination is not a separate adoption.
- arrangement_type is "rule10b5_1" for a plan intended to satisfy Rule 10b5-1(c), \
"non_rule10b5_1" for a non-Rule 10b5-1 trading arrangement, "unknown" if unclear.
- Tables are shown one row per line with cells separated by " | ". Header rows come \
first, and a mark such as "X" or a check belongs to the column whose header is in \
the same position. Count the cells to see whether a mark is under "Rule 10b5-1" or \
"Non-Rule 10b5-1".
- direction is "sale" or "purchase" if the passage says what the plan trades, \
"both" if both, otherwise "unknown".
- share_amounts lists the numbers of shares the plan may trade. If the passage gives \
several amounts for one plan (tranches, several awards or option grants), list each \
one; do not add them up yourself. Shares already sold, shares owned and dollar \
amounts are not share_amounts.
- A plan adopted by a trust or entity on behalf of an insider belongs to that insider.
- insider_name is the person's full name as first written in the passage, even if \
later sentences say "Mr. Smith" or "Dr. Smith". Never list the same plan twice.
- evidence must be copied verbatim from the passage: the sentence or table row that reports the plan.
- If the passage says no director or officer adopted or terminated an arrangement, \
return an empty "plans" list and states_no_plans true. Otherwise states_no_plans is false.
- Section "keyword_window" is text cut around a mention of Rule 10b5-1; it may \
start or end mid-sentence. Most such mentions are the company's own buyback plans \
or general policy, which are not included.
- Section "form4_footnote" is one Form 4 footnote, headed by the reporting person's \
name. If it says the reported trades were made under a trading plan, return one \
"adopt" entry for that plan: insider_name is the reporting person from the header \
(also when the plan was adopted by a trust or entity for them), plan_date is the \
adoption date if the footnote states one (else null), plan_end_date the stated \
expiration, direction from the trades ("sales" means sale). The shares bought or \
sold in the reported transactions are not share_amounts: list a number only if the \
footnote states how many shares the whole plan covers. Here the rule about \
"previously adopted" plans does not apply: a plan "previously established" or \
"pre-existing" still gets its "adopt" entry. If the footnote only says the person may \
trade under a plan in future, or the plan is the company's, return no plans. \
states_no_plans is false for footnotes.
- A plan that completed or expired by its own terms was not terminated: do not \
return a "terminate" entry for it.
- A list of exhibits (for example "10.2 Rule 10b5-1 Sales Plan - Smith, incorporated \
by reference") does not report an adoption: return no plans for it.
- A table of plans "in effect" lists each plan with its own date: return one "adopt" \
entry per row, with that row's plan date.
- A passage that names directors or officers who have entered into or adopted plans \
reports those plans, one "adopt" entry per person, even when it gives no dates.
- Not included: a plan entered into in its own name by an investment fund, investment \
firm or other large shareholder that is not itself a director or officer, the company's own share repurchase plans, plans of people who are \
not directors or officers, and general statements that directors or officers may \
adopt plans.
"""


def build_user_prompt(item: QueueItem) -> str:
    # A Form 4 footnote is often repeated word for word on an insider's later filings. Without
    # the filing date those prompts are identical and sent once (a third as many requests in
    # the backfill). The date checks use the item's filed_date, not the prompt.
    filed = "" if item.section == "form4_footnote" else f"Filed: {item.filed_date.isoformat()}\n"
    return (
        f"Form: {item.form}\n"
        f"{filed}"
        f"Section: {item.section}\n"
        "Passage:\n"
        "<<<\n"
        f"{item.passage_text.strip()}\n"
        ">>>"
    )


# ----------------------------------------------------------- business rules

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# words that name a company, fund or trust, not a person. Item 408 covers directors and
# officers, so a plan in such a name (a buyback, a fund's own plan) is not a plan record.
# None of the 296 names in the validation sets that belong to a person matches.
_ENTITY_RE = re.compile(
    r"\b(inc|incorporated|llc|l\.l\.c|lp|l\.p|llp|ltd|limited|plc|corp|corporation|company|co|"
    r"fund|funds|partners|partnership|bancorp|bancshares|banc|bank|financial|holdings?|group|global|"
    r"capital|investors?|investments?|management|advisors|advisers|associates|ventures|equity|"
    r"trust|foundation|s\.a|n\.v|ag|gmbh)\b\.?",
    re.I,
)
_EARLIEST = date(2000, 1, 1)
# what a model writes when a passage only describes plans in general ("our directors may adopt...")
_PLACEHOLDER_RE = re.compile(
    r"^(unknown|n/?a|none|not (stated|disclosed|named|specified)|unnamed|(the )?(company|issuer|registrant)|"
    r"(an? |the |our |certain )?(directors?|officers?|executive officers?|insiders?)"
    r"( (and|or) (directors?|officers?|executive officers?))?)\.?$",
    re.I,
)
_HONORIFIC_RE = re.compile(r"\b(mr|mrs|ms|miss|dr|prof|sir)\b\.?", re.I)
# problems that mean there is no real person, so no plan record is written
UNUSABLE_NAME = {"name_empty", "name_placeholder", "name_looks_like_entity"}


def _whitespace(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def parse_date(value: str | None) -> date | None:
    if value is None or not _DATE_RE.match(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


_MONTHS = "january february march april may june july august september october november december".split()


def date_in_text(d: date, text: str) -> bool:
    """The passage states this day: "May 3, 2024", "May 3rd, 2024", "3 May 2024", "5/3/2024", "5/3/24", "2024-05-03".

    A model told to leave month-only dates empty still writes "March 2020" as 2020-03-01.
    """
    t = re.sub(r"\s+", " ", text.lower())
    m = _MONTHS[d.month - 1]
    mon = rf"(?:{m}|{m[:3]}\.?|sept\.?)" if d.month == 9 else rf"(?:{m}|{m[:3]}\.?)"
    day = rf"0?{d.day}(?:st|nd|rd|th)?"
    pats = [
        rf"\b{mon} {day},? {d.year}\b",
        rf"\b{day} {mon},? {d.year}\b",
        rf"\b0?{d.month}/0?{d.day}/(?:{d.year}|{d.year % 100:02d})\b",
        rf"\b0?{d.month}-0?{d.day}-(?:{d.year}|{d.year % 100:02d})\b",
        rf"\b{d.isoformat()}\b",
    ]
    return any(re.search(p, t) for p in pats)


_PIECES = re.compile(r"(?<=[.;:])\s+|\s*(?:\.\.\.|…|\n| \| )\s*")


def evidence_in_passage(evidence: str, passage: str) -> bool:
    """Every sentence or table cell of the evidence appears in the passage.

    Models often quote two sentences that are not adjacent (an intro sentence and the
    table row), so the evidence is checked piece by piece, not as one string.
    """
    text = _whitespace(passage).replace(" | ", " ")
    pieces = [_whitespace(p) for p in _PIECES.split(evidence) if p and len(p.strip()) >= 12]
    if not pieces:
        return _whitespace(evidence) in _whitespace(passage)
    return all(p.rstrip(".;:") in text or p in _whitespace(passage) for p in pieces)


def check_plan(plan: LlmPlan, item: QueueItem) -> list[str]:
    """Business-rule problems with one extracted plan. Empty means clean."""
    problems: list[str] = []
    name = plan.insider_name.strip()
    if len(name) < 3 or not re.search(r"[A-Za-z]", name):
        problems.append("name_empty")
    elif _PLACEHOLDER_RE.match(name):
        problems.append("name_placeholder")
    elif len(_HONORIFIC_RE.sub("", name).split()) < 2:
        problems.append("name_single_token")  # also "Mr. Houston" when no first name is given
    elif _ENTITY_RE.search(name):
        problems.append("name_looks_like_entity")

    latest = item.filed_date
    for field in ("plan_date", "plan_end_date"):
        raw = getattr(plan, field)
        if raw is None:
            continue
        parsed = parse_date(raw)
        if parsed is None:
            problems.append(f"{field}_invalid")
        elif parsed < _EARLIEST:
            problems.append(f"{field}_too_early")
        elif field == "plan_date" and parsed > latest:
            problems.append("plan_date_after_filing")

    start, end = parse_date(plan.plan_date), parse_date(plan.plan_end_date)
    if start and end and end < start:
        problems.append("end_before_start")
    if any(a <= 0 for a in plan.share_amounts):
        problems.append("shares_not_positive")
    for field in ("plan_date", "plan_end_date"):
        parsed = parse_date(getattr(plan, field))
        if parsed and not date_in_text(parsed, item.passage_text):
            problems.append(f"{field}_not_in_passage")
    if plan.evidence.strip() and not evidence_in_passage(plan.evidence, item.passage_text):
        problems.append("evidence_not_in_passage")
    if not plan.evidence.strip():
        problems.append("evidence_missing")
    return problems


def check_extraction(extraction: LlmExtraction) -> list[str]:
    if extraction.states_no_plans and extraction.plans:
        return ["states_no_plans_but_plans_listed"]
    return []


def to_plan_record(
    plan: LlmPlan,
    item: QueueItem,
    *,
    provider: str,
    model: str,
    quantization: str | None,
    problems: list[str],
) -> PlanRecord:
    return PlanRecord(
        accession=item.accession,
        source_url=item.source_url,
        extraction_method="llm",
        passage_sha256=item.passage_sha256,
        llm_provider=provider,
        llm_model=model,
        llm_quantization=quantization,
        llm_prompt_version=PROMPT_VERSION,
        schema_version=SCHEMA_VERSION,
        needs_review=bool(problems),
        cik=item.cik,
        insider_name=plan.insider_name.strip(),
        insider_title=(plan.insider_title or None),
        action=plan.action,
        arrangement_type=plan.arrangement_type,
        plan_date=None if "plan_date_not_in_passage" in problems else parse_date(plan.plan_date),
        plan_end_date=None if "plan_end_date_not_in_passage" in problems else parse_date(plan.plan_end_date),
        duration_text=plan.duration_text,
        aggregate_shares=plan.aggregate_shares if (plan.aggregate_shares or 0) > 0 else None,
        direction=plan.direction,
    )
