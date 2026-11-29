from datetime import date

from tenb51.fetch.pipeline import process_periodic_document
from tenb51.schema import ALL_MODELS, Filing
from tenb51.store import Store, ddl


def _filing(acc="0001000001-24-000012", form="10-Q"):
    return Filing(accession=acc, cik=1000001, form=form, filed_date=date(2024, 5, 8), source_url="u")


def test_ddl_for_all_models():
    for t, m in ALL_MODELS.items():
        assert ddl(t, m).startswith("CREATE TABLE")


def test_process_and_idempotent_upsert(fixtures, tmp_path):
    html = (fixtures / "acme_10q_2024q1.htm").read_bytes()
    f, recs, queue = process_periodic_document(_filing(), html)
    assert f.has_ecd_408_tags and f.has_item408_passage
    assert len(recs) == 3 and len(queue) == 1 and queue[0].has_xbrl_tags

    with Store(tmp_path / "w.duckdb") as st:
        for _ in range(2):  # re-running must not duplicate rows
            st.upsert("filings", [f])
            st.upsert("plan_records", recs)
            st.upsert("llm_queue", queue)
        assert (st.count("filings"), st.count("plan_records"), st.count("llm_queue")) == (1, 3, 1)
        back = st.read("plan_records", "insider_name = ?", ["Robert Roe"])
        assert back[0].plan_date == date(2024, 3, 3)
        assert st.has_accession("filings", f.accession)
        st.set_state("k", "v")
        assert st.get_state("k") == "v"


def test_trades_roundtrip(insider_zip, tmp_path):
    from tenb51.fetch.form4 import parse_insider_dataset

    trades, _ = parse_insider_dataset(insider_zip)
    with Store() as st:
        st.upsert("trades", trades)
        st.upsert("trades", trades)
        assert st.count("trades") == 2
        assert st.read("trades", "aff10b5one")[0].footnote_ids == ["F1", "F2"]
