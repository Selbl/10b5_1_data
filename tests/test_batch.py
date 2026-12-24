from datetime import UTC, date, datetime

from tenb51 import batch, guard
from tenb51.extract import io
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
        assert batch.save_results(bdir, runs, [rec], "ollama", "m") == {
            "llm_runs": len(runs), "plan_records": 1, "review_flags": 0,
        }  # fmt: skip
    m2 = batch.read_manifest(bdir)
    assert m2["status"] == "done" and m2["results"]["ollama__m"]["passages_ok"] == len(runs)

    # fetching the week again keeps the answers, so nothing waits to be read
    again = batch.build_batch(None, "2026-W51", root)
    assert again["status"] == "done" and "ollama__m" in again["results"]

    # a fresh warehouse (another machine, or a rebuild) gets inputs and results from the repo alone
    with Store(tmp_path / "other.duckdb") as st:
        batch.import_batch(st, bdir)
        assert st.read("plan_records", "extraction_method = 'llm'")[0].insider_name == "Jane Doe"
        assert st.count("trades") == len(trades)


def _run(accession, sha, provider="ollama", prompt="p2", status="ok", error=None):
    return ExtractionRun(
        accession=accession, passage_sha256=sha, llm_provider=provider, llm_model=f"{provider}-m",
        llm_prompt_version=prompt, schema_version="0.1.0", status=status, n_records=1, error=error,
        ran_at=datetime.now(UTC),
    )  # fmt: skip


def _rec(accession, sha, provider="ollama", prompt="p2", name="Jane Doe"):
    return PlanRecord(
        accession=accession, extraction_method="llm", passage_sha256=sha, llm_provider=provider,
        llm_model=f"{provider}-m", llm_prompt_version=prompt, cik=1, insider_name=name, action="adopt",
    )  # fmt: skip


def test_same_footnote_in_a_later_filing_keeps_the_earlier_answer():
    with Store() as st:
        io.replace_llm_output(st, [_run("a-1", "s")], [_rec("a-1", "s")])
        io.replace_llm_output(st, [_run("a-2", "s")], [_rec("a-2", "s")])
        assert {r.accession for r in st.read("plan_records")} == {"a-1", "a-2"}
        assert st.count("llm_runs") == 2


def test_claude_answer_stands_over_the_local_one():
    with Store() as st:
        io.replace_llm_output(
            st,
            [_run("a", "s", "anthropic", "p1"), _run("a", "s"), _run("b", "s", prompt="p1"), _run("b", "s")],
            [_rec("a", "s", "anthropic", "p1"), _rec("a", "s"), _rec("b", "s", prompt="p1"), _rec("b", "s")],
        )
        before = guard.snapshot(st.con)
        assert io.drop_second_answers(st) == 2
        left = {(r.accession, r.llm_provider, r.llm_prompt_version) for r in st.read("plan_records")}
        assert left == {("a", "anthropic", "p1"), ("b", "ollama", "p2")}
        assert guard.compare(before, guard.snapshot(st.con)) == []


def test_guard_sees_a_changed_or_lost_paid_answer():
    with Store() as st:
        io.replace_llm_output(st, [_run("a", "s", "anthropic")], [_rec("a", "s", "anthropic")])
        before = guard.snapshot(st.con)
        io.replace_llm_output(st, [_run("b", "s")], [_rec("b", "s")])
        assert guard.compare(before, guard.snapshot(st.con)) == []
        st.con.execute("UPDATE plan_records SET insider_name = 'X' WHERE llm_provider = 'anthropic'")
        assert len(guard.compare(before, guard.snapshot(st.con))) == 1
        st.con.execute("DELETE FROM llm_runs WHERE llm_provider = 'anthropic'")
        assert len(guard.compare(before, guard.snapshot(st.con))) == 2


def _saved_week(fixtures, root):
    """A batch folder on disk, as GitHub Actions leaves it."""
    a, b, trades, fn = _week(fixtures)
    bdir = root / "2026-W51"
    rows = {
        "filings": [a[0], b[0]],
        "xbrl_plan_records": a[1],
        "trades": trades,
        "queue": [*b[2], *fn],
    }
    for table, found in rows.items():
        batch.write_gz(bdir / batch.FILES[table][0], found)
    m = {"batch": "2026-W51", "fetched_at": "2026-12-21", "status": "queued", "results": {}, "counts": {}}
    batch.write_manifest(bdir, m | {"fetch_errors": {"periodic": 0, "form4": 0}})
    return bdir, rows


def test_import_leaves_what_the_backfill_and_the_bulk_data_already_hold(fixtures, tmp_path):
    bdir, rows = _saved_week(fixtures, tmp_path)
    tagged = rows["filings"][0]
    corrected = rows["xbrl_plan_records"][0].model_copy(update={"aggregate_shares": 123})
    bulk = rows["trades"][0].model_copy(update={"row_key": "bulk:1"})
    with Store() as st:
        st.upsert("filings", [tagged])
        st.upsert("plan_records", [corrected])
        st.upsert("trades", [bulk])
        st.set_state(f"{pipeline.LOADED}2026q4", "loaded")
        batch.import_batch(st, bdir)
        assert [r.aggregate_shares for r in st.read("plan_records")] == [123]
        assert [t.row_key for t in st.read("trades")] == ["bulk:1"]
        assert st.count("filings") == 2  # the filing the warehouse did not have is in
        assert batch.import_batch(st, bdir) == {}  # nothing new: not loaded twice

        # fetched again: the batch's rows replace the old ones, except in a bulk quarter
        batch.write_manifest(bdir, batch.read_manifest(bdir) | {"fetched_at": "2026-12-24"})
        batch.import_batch(st, bdir)
        assert len(st.read("plan_records")) == len(rows["xbrl_plan_records"])
        assert [t.row_key for t in st.read("trades")] == ["bulk:1"]


def test_missing_weeks_and_late_steps(fixtures, tmp_path):
    root = tmp_path / "batches"
    bdir, rows = _saved_week(fixtures, root)
    today = date(2026, 12, 28)  # Monday: W52 has just ended
    assert batch.missing_weeks(root, "2026-W51", today) == ["2026-W52"]
    batch.write_manifest(bdir, batch.read_manifest(bdir) | {"fetch_errors": {"periodic": 1, "form4": 0}})
    assert batch.missing_weeks(root, "2026-W51", today) == ["2026-W51", "2026-W52"]
    batch.write_manifest(bdir, batch.read_manifest(bdir) | {"fetch_errors": {"periodic": 0, "form4": 0}})

    def late(day):
        return guard.late_steps(root, tmp_path / "8k", tmp_path / "status", "2026-W51", day)

    assert late(date(2026, 12, 24)) == []
    assert [p.split(":")[0] for p in late(date(2026, 12, 31))] == ["2026-W52", "2026-W51"]
    assert "January 2027" in late(date(2027, 1, 24))[-1]
    assert not any("dataset build" in p for p in late(date(2026, 12, 31)))
    (tmp_path / "status").mkdir()
    (tmp_path / "status/quarterly-2027q1.json").write_text("{}")
    assert not any("January 2027" in p for p in late(date(2027, 1, 24)))


def test_a_server_that_was_down_is_tried_again():
    assert batch.settled(_run("a", "s")) and batch.settled(_run("a", "s", status="invalid_output"))
    assert batch.settled(_run("a", "s", status="error", error="truncated: too long"))
    assert not batch.settled(_run("a", "s", status="error", error="connection refused"))


def test_older_filings_are_a_batch_too(tmp_path):
    for name in ("2026-W51", "2001-2023-other-spelling", "notes"):
        (tmp_path / name).mkdir()
    for name in ("2026-W51", "2001-2023-other-spelling"):
        batch.write_manifest(tmp_path / name, {"status": "done"})
    assert [b.name for b in batch.list_batches(tmp_path)] == ["2001-2023-other-spelling", "2026-W51"]
