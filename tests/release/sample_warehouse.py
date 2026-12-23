"""A small, fictional warehouse for release tests.

Companies, people and CIKs are invented (CIKs in the 9,000,000 range are not
assigned to real filers in this sample). Rows are built through the shared
pydantic models so the fixture breaks if the warehouse contract changes.

Scenarios covered:

* Alpha Widgets 10-Q: Jane Q. Doe adoption found by XBRL and the LLM, agreeing
  (the LLM adds direction); John Smith adoption where the two disagree on the date.
* Alpha Widgets 10-K: Jane's termination, read by the LLM only (no tags).
* Beta Labs 10-Q and its 10-Q/A: the amendment restates the Item 408 passage.
* Beta Labs later 10-Q: an XBRL-tagged adoption the LLM read but did not find.
* Form 4 trades for Jane and John: checkbox, footnote and out-of-window cases.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import duckdb

from tenb51 import schema as S

ALPHA, BETA = 9000001, 9000002
JANE_CIK, JOHN_CIK, ALEX_CIK = 1800001, 1800002, 1800003

A_10Q = "0009000001-24-000010"
A_10K = "0009000001-25-000005"
B_10Q = "0009000002-23-000020"
B_10QA = "0009000002-23-000031"
B_10Q_2 = "0009000002-24-000044"

LLM = dict(
    llm_provider="ollama", llm_model="qwen3.6:35b-a3b-q8_0", llm_quantization="8bit", llm_prompt_version="p1"
)


def _url(cik: int, acc: str) -> str:
    return f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{acc}-index.htm"


def filings() -> list[S.Filing]:
    return [
        S.Filing(
            accession=A_10Q,
            cik=ALPHA,
            company_name="Alpha Widgets Inc",
            ticker="ALPW",
            form="10-Q",
            filed_date=date(2024, 5, 2),
            period_of_report=date(2024, 3, 31),
            is_inline_xbrl=True,
            has_ecd_408_tags=True,
            has_item408_passage=True,
            source_url=_url(ALPHA, A_10Q),
        ),
        S.Filing(
            accession=A_10K,
            cik=ALPHA,
            company_name="Alpha Widgets Inc",
            ticker="ALPW",
            form="10-K",
            filed_date=date(2025, 2, 10),
            period_of_report=date(2024, 12, 31),
            is_inline_xbrl=True,
            has_ecd_408_tags=False,
            has_item408_passage=True,
        ),  # no source_url: builder derives it
        S.Filing(
            accession=B_10Q,
            cik=BETA,
            company_name="Beta Labs Corp",
            form="10-Q",
            filed_date=date(2023, 8, 1),
            period_of_report=date(2023, 6, 30),
            has_item408_passage=True,
            source_url=_url(BETA, B_10Q),
        ),
        S.Filing(
            accession=B_10QA,
            cik=BETA,
            company_name="Beta Labs Corp",
            form="10-Q/A",
            is_amendment=True,
            filed_date=date(2023, 9, 1),
            period_of_report=date(2023, 6, 30),
            has_item408_passage=True,
            source_url=_url(BETA, B_10QA),
        ),
        S.Filing(
            accession=B_10Q_2,
            cik=BETA,
            company_name="Beta Labs Corp",
            form="10-Q",
            filed_date=date(2024, 8, 5),
            period_of_report=date(2024, 6, 30),
            is_inline_xbrl=True,
            has_ecd_408_tags=True,
            has_item408_passage=True,
            source_url=_url(BETA, B_10Q_2),
        ),
        S.Filing(
            accession="0009000003-24-000001",
            cik=9000003,
            company_name="Gamma Funds Trust",
            form="10-Q",
            filed_date=date(2024, 5, 10),
            has_item408_passage=False,
        ),
    ]


def plan_records() -> list[S.PlanRecord]:
    jane_x = dict(
        accession=A_10Q,
        cik=ALPHA,
        insider_name="Jane Q. Doe",
        insider_title="Chief Financial Officer",
        action="adopt",
        plan_date=date(2024, 3, 1),
        plan_end_date=date(2025, 3, 1),
        aggregate_shares=50000,
    )
    return [
        S.PlanRecord(
            **jane_x, extraction_method="xbrl", xbrl_member="JaneQDoeMember", source_url=_url(ALPHA, A_10Q)
        ),
        S.PlanRecord(
            **{**jane_x, "insider_name": "Jane Doe", "insider_title": "CFO"},
            direction="sale",
            extraction_method="llm",
            confidence=0.93,
            passage_sha256="a" * 64,
            **LLM,
        ),
        S.PlanRecord(
            accession=A_10Q,
            cik=ALPHA,
            insider_name="John Smith",
            insider_title="Director",
            action="adopt",
            plan_date=date(2024, 2, 15),
            extraction_method="xbrl",
            source_url=_url(ALPHA, A_10Q),
        ),
        S.PlanRecord(
            accession=A_10Q,
            cik=ALPHA,
            insider_name="John Smith",
            insider_title="Director",
            action="adopt",
            plan_date=date(2024, 2, 16),
            direction="sale",
            extraction_method="llm",
            confidence=0.88,
            passage_sha256="a" * 64,
            **LLM,
        ),
        S.PlanRecord(
            accession=A_10K,
            cik=ALPHA,
            insider_name="Jane Doe",
            insider_title="Chief Financial Officer",
            action="terminate",
            plan_date=date(2024, 11, 30),
            extraction_method="llm",
            confidence=0.9,
            passage_sha256="b" * 64,
            **LLM,
        ),
        S.PlanRecord(
            accession=B_10Q,
            cik=BETA,
            insider_name="Alex Roe",
            insider_title="CEO",
            action="adopt",
            plan_date=date(2023, 6, 1),
            aggregate_shares=1000,
            extraction_method="llm",
            confidence=0.8,
            passage_sha256="c" * 64,
            **LLM,
        ),
        S.PlanRecord(
            accession=B_10QA,
            cik=BETA,
            insider_name="Alex Roe",
            insider_title="CEO",
            action="adopt",
            plan_date=date(2023, 6, 1),
            aggregate_shares=10000,
            extraction_method="llm",
            confidence=0.85,
            passage_sha256="d" * 64,
            **LLM,
        ),
        S.PlanRecord(
            accession=B_10Q_2,
            cik=BETA,
            insider_name="Pat Lee",
            insider_title="General Counsel",
            action="adopt",
            plan_date=date(2024, 5, 20),
            extraction_method="xbrl",
            source_url=_url(BETA, B_10Q_2),
        ),
    ]


def llm_runs() -> list[S.ExtractionRun]:
    runs = [(A_10Q, "a", 2), (A_10K, "b", 1), (B_10Q, "c", 1), (B_10QA, "d", 1), (B_10Q_2, "e", 0)]
    return [
        S.ExtractionRun(
            accession=acc, passage_sha256=h * 64, status="ok", n_records=n, **{k: v for k, v in LLM.items()}
        )
        for acc, h, n in runs
    ]


def trades() -> list[S.Trade]:
    def t(acc, key, owner_cik, name, tdate, **kw):
        base = dict(
            accession=acc,
            issuer_cik=ALPHA,
            issuer_ticker="ALPW",
            owner_cik=owner_cik,
            owner_name=name,
            insider_id=S.make_insider_id(name, ALPHA, owner_cik),
            table="nonderiv",
            row_key=key,
            security_title="Common Stock",
            transaction_date=tdate,
            filed_date=tdate,
            transaction_code="S",
            shares=1000,
            price=25.5,
            acquired_disposed="D",
            shares_owned_after=40000,
            direct_indirect="D",
            extraction_method="form4_xml",
            source_url=_url(owner_cik, acc),
        )
        base.update(kw)
        return S.Trade(**base)

    return [
        t(
            "0001800001-24-000101",
            "nd1",
            JANE_CIK,
            "DOE JANE Q",
            date(2024, 6, 10),
            is_officer=True,
            officer_title="CFO",
            aff10b5one=True,
        ),
        t(
            "0001800001-24-000102",
            "nd1",
            JANE_CIK,
            "DOE JANE Q",
            date(2024, 7, 10),
            is_officer=True,
            officer_title="CFO",
            aff10b5one=True,
            footnote_ids=["F1"],
            footnote_mentions_plan=True,
            footnote_plan_date=date(2024, 3, 1),
            passage_sha256="f" * 64,
            **LLM,
        ),
        t(
            "0001800001-24-000103",
            "nd1",
            JANE_CIK,
            "DOE JANE Q",
            date(2024, 12, 15),
            is_officer=True,
            officer_title="CFO",
            aff10b5one=True,
        ),  # after termination: no link
        t(
            "0001800002-24-000201",
            "nd1",
            JOHN_CIK,
            "SMITH JOHN",
            date(2024, 6, 17),
            is_director=True,
            aff10b5one=True,
        ),
        t(
            "0001800002-24-000202",
            "nd1",
            JOHN_CIK,
            "SMITH JOHN",
            date(2024, 6, 18),
            is_director=True,
            aff10b5one=False,
        ),  # not a plan trade
    ]


def write_warehouse(
    path: Path,
    *,
    extra_records: list[S.PlanRecord] | None = None,
    with_runs: bool = True,
    extra_trades: list[S.Trade] | None = None,
    queue: list[S.QueueItem] | None = None,
) -> Path:
    """Write the sample warehouse to ``path`` (DuckDB) and return it."""
    tables = {
        "filings": filings(),
        "plan_records": plan_records() + (extra_records or []),
        "trades": trades() + (extra_trades or []),
    }
    if queue is not None:
        tables["llm_queue"] = queue
    if with_runs:
        tables["llm_runs"] = llm_runs()
    con = duckdb.connect(str(path))
    try:
        for name, models in tables.items():
            model_cls = S.ALL_MODELS[name]
            cols = list(model_cls.model_fields)
            rows = [m.model_dump(mode="python") for m in models]
            import pyarrow as pa

            arrow = pa.Table.from_pylist([{c: r.get(c) for c in cols} for r in rows])
            con.register("tmp_rows", arrow)
            con.execute(f'CREATE TABLE "{name}" AS SELECT * FROM tmp_rows')
            con.unregister("tmp_rows")
    finally:
        con.close()
    return path
