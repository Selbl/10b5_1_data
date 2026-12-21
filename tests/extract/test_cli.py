import json

import pytest
from click.testing import CliRunner
from fakes import FIXTURES, BilledFakeProvider, FakeProvider

from tenb51.cli import main
from tenb51.extract import cli as extract_cli
from tenb51.extract.gold.labels import GoldLabel
from tenb51.extract.io import read_jsonl
from tenb51.schema import ExtractionRun, PlanRecord, QueueItem
from tenb51.store import Store


@pytest.fixture
def use_fake(monkeypatch):
    made = {}

    def fake_get_provider(name, model=None, **opts):
        made["args"] = (name, model, opts)
        made["provider"] = (BilledFakeProvider if name == "anthropic" else FakeProvider)(model)
        return made["provider"]

    monkeypatch.setattr(extract_cli, "get_provider", fake_get_provider)
    return made


def _json_tail(output):
    return json.loads(output[output.index("{") :])


def test_extract_jsonl_mode_writes_runs_records_and_flags(tmp_path, use_fake):
    out = tmp_path / "out"
    res = CliRunner().invoke(
        main,
        [
            "extract",
            "--queue",
            str(FIXTURES / "queue.jsonl"),
            "--xbrl",
            str(FIXTURES / "xbrl_plan_records.jsonl"),
            "--out-dir",
            str(out),
            "--cache",
            str(tmp_path / "c.sqlite"),
        ],
    )
    assert res.exit_code == 0, res.output
    summary = _json_tail(res.stdout)
    assert summary["passages"] == 4 and summary["plan_records"] == 4
    assert summary["xbrl_check"]["matched"] == 2 and summary["xbrl_check"]["high_severity_flags"] == 1
    run_dir = next(out.iterdir())
    runs = list(read_jsonl(run_dir / "llm_runs.jsonl", ExtractionRun))
    recs = list(read_jsonl(run_dir / "plan_records.jsonl", PlanRecord))
    flags = [json.loads(ln) for ln in (run_dir / "review_flags.jsonl").read_text().splitlines()]
    assert len(runs) == 4 and len(recs) == 4
    assert all(r.llm_provider == "fake" and r.llm_model == "fake-model-1" for r in recs)
    assert [f["field"] for f in flags if f["kind"] == "field_mismatch"] == ["plan_date"]
    assert use_fake["args"][0] == "ollama"  # local model is the default

    res = CliRunner().invoke(
        main,
        [
            "review",
            "--run-dir",
            str(run_dir),
            "--xbrl",
            str(FIXTURES / "xbrl_plan_records.jsonl"),
            "--out",
            str(tmp_path / "f.csv"),
        ],
    )
    assert res.exit_code == 0, res.output
    assert _json_tail(res.stdout)["field_agreement"]["plan_date"] == 0.5
    assert "plan_date" in (tmp_path / "f.csv").read_text()


def test_provider_flag_and_since(tmp_path, use_fake):
    res = CliRunner().invoke(
        main,
        [
            "extract",
            "--provider",
            "anthropic",
            "--model",
            "claude-haiku-5-5",
            "--effort",
            "low",
            "--since",
            "2024-09-01",
            "--queue",
            str(FIXTURES / "queue.jsonl"),
            "--out-dir",
            str(tmp_path),
            "--cache",
            str(tmp_path / "c.sqlite"),
            "--ledger",
            str(tmp_path / "l.sqlite"),
        ],
    )
    assert res.exit_code == 0, res.output
    assert use_fake["args"] == ("anthropic", "claude-haiku-5-5", {"effort": "low"})
    assert sorted(use_fake["provider"].calls) == ["0000000002-24-000002", "0000000003-25-000003"]


def test_dry_run_sends_nothing(tmp_path, use_fake):
    res = CliRunner().invoke(
        main,
        [
            "extract",
            "--dry-run",
            "--queue",
            str(FIXTURES / "queue.jsonl"),
            "--cache",
            str(tmp_path / "c.sqlite"),
        ],
    )
    assert res.exit_code == 0, res.output
    assert "4 passages" in res.stdout and use_fake["provider"].calls == []


def test_config_file_cannot_hold_keys(tmp_path, use_fake):
    cfg = tmp_path / "extract.toml"
    cfg.write_text('provider = "anthropic"\n[options]\napi_key = "sk-oops"\n')
    res = CliRunner().invoke(
        main, ["extract", "--config", str(cfg), "--queue", str(FIXTURES / "queue.jsonl")]
    )
    assert res.exit_code != 0 and "environment variables" in res.output
    cfg.write_text('provider = "anthropic"\nmodel = "claude-haiku-5-5"\n[options]\neffort = "low"\n')
    res = CliRunner().invoke(
        main,
        [
            "extract",
            "--config",
            str(cfg),
            "--dry-run",
            "--queue",
            str(FIXTURES / "queue.jsonl"),
            "--cache",
            str(tmp_path / "c.sqlite"),
        ],
    )
    assert res.exit_code == 0 and use_fake["args"] == ("anthropic", "claude-haiku-5-5", {"effort": "low"})


def test_warehouse_mode_is_idempotent(tmp_path, use_fake):
    db = tmp_path / "w.duckdb"
    with Store(db) as st:
        st.upsert("llm_queue", read_jsonl(FIXTURES / "queue.jsonl", QueueItem))
        st.upsert("plan_records", read_jsonl(FIXTURES / "xbrl_plan_records.jsonl", PlanRecord))
    args = ["extract", "--db", str(db), "--cache", str(tmp_path / "c.sqlite")]
    for _ in range(2):
        res = CliRunner().invoke(main, args)
        assert res.exit_code == 0, res.output
    with Store(db) as st:
        assert st.count("llm_runs") == 4
        llm = st.read("plan_records", "extraction_method = 'llm'")
        assert len(llm) == 4 and st.count("plan_records") == 6
        assert {r.insider_name for r in llm if r.needs_review} == {"Robert Roe"}
        flags = st.con.execute("SELECT kind, field FROM review_flags").fetchall()
        assert flags == [("field_mismatch", "plan_date")]
    res = CliRunner().invoke(main, ["review", "--db", str(db)])
    assert res.exit_code == 0 and _json_tail(res.stdout)["matched"] == 2


def test_gold_sample_score_and_gate(tmp_path, use_fake):
    gold_path = tmp_path / "gold.jsonl"
    res = CliRunner().invoke(
        main, ["gold", "sample", "--queue", str(FIXTURES / "queue.jsonl"), "-n", "3", "--out", str(gold_path)]
    )
    assert res.exit_code == 0, res.output
    assert len(list(read_jsonl(gold_path, GoldLabel))) == 3
    res = CliRunner().invoke(
        main, ["gold", "sample", "--queue", str(FIXTURES / "queue.jsonl"), "--out", str(gold_path)]
    )
    assert res.exit_code != 0 and "never overwritten" in res.output

    out = tmp_path / "out"
    CliRunner().invoke(
        main,
        [
            "extract",
            "--queue",
            str(FIXTURES / "queue.jsonl"),
            "--out-dir",
            str(out),
            "--cache",
            str(tmp_path / "c.sqlite"),
        ],
    )
    run_dir = next(out.iterdir())
    md = tmp_path / "board.md"
    res = CliRunner().invoke(
        main,
        [
            "gold",
            "score",
            str(FIXTURES / "gold_small.jsonl"),
            "--run-dir",
            str(run_dir),
            "--markdown",
            str(md),
            "--min-recall",
            "0.9",
            "--min-field",
            "plan_date=0.9",
        ],
    )
    assert res.exit_code == 0, res.output
    assert "| fake | fake-model-1 |" in md.read_text()
    res = CliRunner().invoke(
        main,
        [
            "gold",
            "score",
            str(FIXTURES / "gold_small.jsonl"),
            "--run-dir",
            str(run_dir),
            "--min-field",
            "direction=0.9",
        ],
    )
    assert res.exit_code == 1 and "GATE FAILED" in res.output


def test_gold_label_saves_edits(tmp_path, monkeypatch):
    gold_path = tmp_path / "gold.jsonl"
    CliRunner().invoke(
        main, ["gold", "sample", "--queue", str(FIXTURES / "queue.jsonl"), "-n", "4", "--out", str(gold_path)]
    )
    answer = {"status": "done", "states_no_plans": True, "plans": [], "notes": "checked"}
    monkeypatch.setattr("click.edit", lambda text, extension=None: "# comment\n" + json.dumps(answer))
    monkeypatch.setattr("click.clear", lambda: None)
    res = CliRunner().invoke(main, ["gold", "label", str(gold_path), "--labeler", "AB"], input="y\ny\ny\ny\n")
    assert res.exit_code == 0, res.output
    labels = list(read_jsonl(gold_path, GoldLabel))
    assert all(g.status == "done" and g.labeler == "AB" and g.labeled_at for g in labels)
