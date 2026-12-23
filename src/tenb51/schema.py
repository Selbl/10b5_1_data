"""Shared data contract for every stage of the pipeline.

fetch/ writes these records, extract/ reads ``QueueItem`` and writes
``PlanRecord`` (method="llm"), release/ builds the five public tables
(filings, insiders, plans, trades, plan_trade_links) from them.

Change this module only with a SCHEMA_VERSION bump, and tell the other
stages: the release data dictionary is generated from these models.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import date, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = "0.1.0"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", use_enum_values=True)


# --------------------------------------------------------------------------- enums


class Action(StrEnum):
    adopt = "adopt"
    terminate = "terminate"
    modify = "modify"  # not taggable in ECD XBRL; only the LLM can report it


class ArrangementType(StrEnum):
    rule10b5_1 = "rule10b5_1"
    non_rule10b5_1 = "non_rule10b5_1"
    unknown = "unknown"


class Direction(StrEnum):
    sale = "sale"
    purchase = "purchase"
    both = "both"
    unknown = "unknown"


class ExtractionMethod(StrEnum):
    xbrl = "xbrl"
    form4_xml = "form4_xml"  # Form 4 XML or the SEC insider bulk data sets
    llm = "llm"
    manual = "manual"  # corrections / overrides


class Section(StrEnum):
    item408 = "item408"  # 10-K Item 9B or 10-Q Part II Item 5 passage
    keyword_window = "keyword_window"  # fallback: text around "10b5-1" mentions
    form4_footnote = "form4_footnote"


# ------------------------------------------------------------------ provenance


class Provenance(_Model):
    """Columns every derived row carries so readers can check it."""

    accession: str = Field(description="EDGAR accession number, dashed: 0000320193-24-000081")
    source_url: str | None = None
    extraction_method: ExtractionMethod
    passage_sha256: str | None = None
    llm_provider: str | None = None
    llm_model: str | None = None
    llm_quantization: str | None = None
    llm_prompt_version: str | None = None
    schema_version: str = SCHEMA_VERSION
    confidence: float | None = Field(default=None, ge=0, le=1)
    needs_review: bool = False


# ---------------------------------------------------------------------- tables


class Filing(_Model):
    accession: str
    cik: int
    company_name: str | None = None
    ticker: str | None = None
    form: str = Field(description="As in EDGAR: 10-K, 10-Q, 10-K/A, 4, 4/A ...")
    filed_date: date
    period_of_report: date | None = None
    is_amendment: bool = False
    primary_document: str | None = None
    source_url: str | None = None
    is_inline_xbrl: bool | None = None
    has_ecd_408_tags: bool | None = None
    has_item408_passage: bool | None = None


class Insider(_Model):
    insider_id: str = Field(
        description="'cik:<owner cik>' when known, else 'name:<issuer cik>:<normalized name>'"
    )
    owner_cik: int | None = None
    name: str
    normalized_name: str


class QueueItem(_Model):
    """One row of llm_queue: a passage the LLM must read."""

    accession: str
    cik: int
    form: str
    filed_date: date
    section: Section
    passage_text: str
    passage_sha256: str
    char_start: int | None = None
    char_end: int | None = None
    has_xbrl_tags: bool = False
    footnote_id: str | None = None  # Form 4 footnotes only, e.g. "F1"
    source_url: str | None = None


class PlanRecord(Provenance):
    """One trading-arrangement event reported in a filing.

    Produced by the XBRL parser (method="xbrl") and the LLM (method="llm") in
    the same shape so the two can be compared row by row.
    """

    cik: int = Field(description="Issuer CIK")
    insider_name: str
    insider_title: str | None = None
    action: Action
    arrangement_type: ArrangementType = ArrangementType.rule10b5_1
    plan_date: date | None = Field(
        default=None, description="Adoption date (adopt/modify) or termination date (terminate)"
    )
    plan_end_date: date | None = Field(
        default=None, description="Scheduled expiration of the arrangement, if stated"
    )
    duration_text: str | None = None
    aggregate_shares: float | None = None
    direction: Direction = Direction.unknown
    xbrl_member: str | None = Field(
        default=None, description="IndividualAxis/TradingArrAxis member(s), XBRL rows only"
    )


class Plan(PlanRecord):
    """Release row: a PlanRecord after reconciliation, with stable ids."""

    plan_id: str
    insider_id: str


class Trade(Provenance):
    issuer_cik: int
    issuer_ticker: str | None = None
    owner_cik: int | None = None
    owner_name: str
    insider_id: str
    is_director: bool | None = None
    is_officer: bool | None = None
    is_ten_percent_owner: bool | None = None
    officer_title: str | None = None
    table: str = Field(description="'nonderiv' or 'deriv'")
    row_key: str = Field(description="Row id within the filing, stable across re-runs")
    security_title: str | None = None
    transaction_date: date | None = None
    transaction_code: str | None = None
    shares: float | None = None
    price: float | None = None
    acquired_disposed: str | None = None  # "A" or "D"
    shares_owned_after: float | None = None
    direct_indirect: str | None = None  # "D" or "I"
    form: str = "4"
    filed_date: date | None = None
    aff10b5one: bool | None = Field(
        default=None, description="Form 4 Rule 10b5-1 checkbox (filings from 2023-04)"
    )
    footnote_ids: list[str] = Field(default_factory=list)
    footnote_mentions_plan: bool = False
    footnote_plan_date: date | None = None


class ExtractionRun(_Model):
    """One LLM pass over one passage, written even when it finds no plans.

    Lets release/ tell "LLM found nothing" from "LLM never ran".
    """

    accession: str
    passage_sha256: str
    llm_provider: str
    llm_model: str
    llm_quantization: str | None = None
    llm_prompt_version: str
    schema_version: str = SCHEMA_VERSION
    status: str = Field(description="'ok', 'invalid_output' or 'error'")
    n_records: int = 0
    error: str | None = None
    ran_at: datetime | None = None


class PlanTradeLink(_Model):
    plan_id: str
    trade_accession: str
    trade_row_key: str
    link_method: str
    score: float | None = None


# ------------------------------------------------------------------ id helpers


def normalize_name(name: str) -> str:
    # O'Brien, O’Brien and the "O BRIEN" of a Form 4 are one spelling
    name = re.sub(r"(?<=[^\W\d_])['’‘`´](?=[^\W\d_])", "", name)
    name = re.sub(r"^\s*O (?=[^\W\d_]{3})", "O", name)
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    s = re.sub(r"\b(mr|mrs|ms|dr|jr|sr|ii|iii|iv)\b\.?", " ", s.lower())
    return re.sub(r"[^a-z]+", " ", s).strip()


def make_insider_id(name: str, issuer_cik: int, owner_cik: int | None = None) -> str:
    if owner_cik:
        return f"cik:{owner_cik}"
    return f"name:{issuer_cik}:{normalize_name(name)}"


def make_plan_id(issuer_cik: int, insider_id: str, arrangement_type: str, adoption_date: date | None) -> str:
    key = f"{issuer_cik}|{insider_id}|{arrangement_type}|{adoption_date or ''}"
    return hashlib.sha1(key.encode()).hexdigest()[:16]


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


ALL_MODELS: dict[str, type[BaseModel]] = {
    "filings": Filing,
    "insiders": Insider,
    "llm_queue": QueueItem,
    "plan_records": PlanRecord,
    "llm_runs": ExtractionRun,
    "plans": Plan,
    "trades": Trade,
    "plan_trade_links": PlanTradeLink,
}
