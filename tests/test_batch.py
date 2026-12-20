from datetime import UTC, date, datetime

from tenb51 import batch
from tenb51.extract.llm_schema import PROMPT_VERSION
from tenb51.fetch import pipeline
from tenb51.fetch.form4 import parse_form4_xml
from tenb51.fetch.pipeline import Counts, process_periodic_document
from tenb51.schema import ExtractionRun, Filing, PlanRecord
from tenb51.store import Store


def test_weeks():
    assert batch.week_bounds("2026-W51") == (date(2026, 12, 14), date(2026, 12, 20))
    assert batch.week_id(date(2026, 12, 20)) == "2026-W51"
    assert batch.last_full_week(date(2026, 12, 21)) == "2026-W51"  # Monday run: the week just ended
    assert batch.last_full_week(date(2026, 12, 20)) == "2026-W50"  # on Sunday the week is not over


def _week(fixtures):
    tagged = Filing(
        accession="0001000001-24-000012",
        cik=1000001,
        form="10-Q",
        filed_date=date(2026, 12, 15),
        source_url="u1",
    )
    untagged = Filing(
        accession="0001000002-24-000003",
        cik=1000002,
        form="10-K",
        filed_date=date(2026, 12, 16),
        source_url="u2",
    )
    a = process_periodic_document(tagged, (fixtures / "acme_10q_2024q1.htm").read_bytes())
    b = process_periodic_document(untagged, (fixtures / "beta_10k_untagged.htm").read_bytes())
    trades, fn = parse_form4_xml(
        (fixtures / "form4_acme.xml").read_bytes(),
        accession="0001000001-26-000015",
        filed_date=date(2026, 12, 17),
    )
    return a, b, trades, fn


def test_fetch_then_drain_roundtrip(fixtures, tmp_path, monkeypatch):
    a, b, trades, fn = _week(fixtures)

    def fake_periodic(client, store, start, end, **kw):
        assert (start, end) == (date(2026, 12, 14), date(2026, 12, 20))
        for f, recs, q in (a, b):
            store.upsert("filings", [f])
            store.upsert("plan_records", recs)
            store.upsert("llm_queue", q)
        return Counts(filings=2)

    def fake_form4(client, store, start, end, **kw):
        store.upsert("trades", trades)
        store.upsert("llm_queue", fn)
        return Counts(trades=len(trades))

    monkeypatch.setattr(pipeline, "ingest_periodic", fake_periodic)
    monkeypatch.setattr(pipeline, "ingest_form4_recent", fake_form4)
    root = tmp_path / "batches"
    m = batch.build_batch(None, "2026-W51", root)
    # the tagged 10-Q is read from XBRL; the untagged 10-K and the footnote go to the LLM
    assert m["counts"] == {
        "filings": 2,
        "xbrl_plan_records": 3,
        "trades": len(trades),
        "queue": len(b[2]) + len(fn),
    }
    assert m["status"] == "queued"
    first = (root / "2026-W51" / "queue.jsonl.gz").read_bytes()
    batch.build_batch(None, "2026-W51", root)
    assert (root / "2026-W51" / "queue.jsonl.gz").read_bytes() == first  # same week, same bytes: no git churn

    # Mac side: load, pretend the model ran, write results back
    bdir = root / "2026-W51"
    with Store(tmp_path / "w.duckdb") as st:
        batch.import_batch(st, bdir)
        assert st.count("filings") == 2 and st.count("llm_queue") == m["counts"]["queue"]
        q = st.read("llm_queue")
        now = datetime.now(UTC)
        runs = [
            ExtractionRun(
                accession=it.accession, passage_sha256=it.passage_sha256, llm_provider="ollama", llm_model="m",
                llm_prompt_version=PROMPT_VERSION, schema_version="0.1.0", status="ok", n_records=0, ran_at=now,
            )
            for it in q
        ]  # fmt: skip
        rec = PlanRecord(
            accession=q[0].accession, extraction_method="llm", passage_sha256=q[0].passage_sha256,
            llm_provider="ollama", llm_model="m", llm_prompt_version=PROMPT_VERSION, cik=q[0].cik,
            insider_name="Jane Doe", action="adopt",
        )  # fmt: skip
        st.upsert("llm_runs", runs)
        st.upsert("plan_records", [rec])
        assert batch.export_results(st, bdir, "ollama", "m") == {"llm_runs": len(runs), "plan_records": 1}
    m2 = batch.read_manifest(bdir)
    assert m2["status"] == "done" and m2["results"]["ollama__m"]["passages_ok"] == len(
        {r.passage_sha256 for r in runs}
    )

    # a fresh warehouse (another machine, or a rebuild) gets inputs and results from the repo alone
    with Store(tmp_path / "other.duckdb") as st:
        batch.import_batch(st, bdir)
        assert st.read("plan_records", "extraction_method = 'llm'")[0].insider_name == "Jane Doe"
        assert st.count("trades") == len(trades)
