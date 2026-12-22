"""A large upsert is one DELETE and one INSERT; it must leave the same table as row by row."""

from datetime import date

import pytest

from tenb51 import store as store_mod
from tenb51.schema import Filing, PlanRecord, QueueItem, Trade
from tenb51.store import Store


def _trade(i, **kw):
    base = dict(
        accession=f"{i // 2:010d}-20-000001", row_key=f"{i}:o0", table="nonderiv", extraction_method="form4_xml",
        issuer_cik=i, owner_name='O\'Brien "Zoë" \\ Ltd\tx\ny', insider_id=f"cik:{i}", shares=0.1 + i, price=None,
        is_director=i % 2 == 0, footnote_ids=["F1", "F2"] if i % 3 else [], footnote_plan_date=date(2020, 1, 2),
        filed_date=date.min if i == 0 else date(2020, 5, 1),
    )  # fmt: skip
    return Trade(**{**base, **kw})


def _plan(i, **kw):  # keys that are NULL must match NULL
    return PlanRecord(
        accession=f"a{i}", extraction_method="xbrl", cik=i, insider_name="X", action="adopt", **kw
    )


def _queue(i, text):
    return QueueItem(
        accession=f"a{i}", cik=i, form="4", filed_date=date(2020, 1, 1), section="form4_footnote",
        passage_text=text, passage_sha256=f"h{i}",
    )  # fmt: skip


CASES = {
    "trades": ([_trade(i) for i in range(30)], [_trade(i, shares=9.5) for i in range(20, 40)]),
    "plan_records": ([_plan(i) for i in range(10)], [_plan(i, insider_title="CEO") for i in range(5, 15)]),
    "llm_queue": (
        [_queue(i, "a\u2028b\u00a0“c”") for i in range(8)],
        [_queue(i, "new") for i in range(4, 12)],
    ),
    "filings": (
        [Filing(accession=f"a{i}", cik=i, form="10-Q", filed_date=date(2020, 1, 1)) for i in range(5)],
        [Filing(accession="a1", cik=1, form="10-Q/A", filed_date=date(2020, 1, 1), is_amendment=True)] * 2,
    ),
}


@pytest.mark.parametrize("table", CASES)
def test_bulk_upsert_equals_row_by_row(table, monkeypatch):
    out = []
    for bulk_rows in (10**9, 1):
        monkeypatch.setattr(store_mod, "BULK_ROWS", bulk_rows)
        with Store() as st:
            if bulk_rows == 1:  # no silent fall back to row by row
                monkeypatch.setattr(store_mod.log, "warning", lambda *a: pytest.fail(str(a)))
            for rows in CASES[table]:
                assert st.upsert(table, iter(rows)) == len(rows)
            out.append(sorted(r.model_dump_json() for r in st.read(table)))
    assert out[0] == out[1]


def test_failed_bulk_write_falls_back_and_loses_nothing(monkeypatch):
    monkeypatch.setattr(store_mod, "BULK_ROWS", 1)

    def broken(self, table, rows):
        raise store_mod.duckdb.Error("no")

    monkeypatch.setattr(Store, "_upsert_bulk", broken)
    with Store() as st:
        st.upsert("trades", [_trade(i) for i in range(5)])
        assert st.count("trades") == 5


def test_delete_accessions_drops_only_those():
    with Store() as st:
        st.upsert("trades", [_trade(i) for i in range(10)])
        st.delete_accessions("trades", {"0000000001-20-000001", "0000000003-20-000001", "missing"})
        assert sorted(r.issuer_cik for r in st.read("trades")) == [0, 1, 4, 5, 8, 9]
