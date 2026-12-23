import json
import sqlite3
from datetime import UTC, datetime, timedelta

from tenb51 import progress
from tenb51.extract.budget import Ledger, Usage


def test_progress_reads_the_ledger_and_state_and_notifies(tmp_path, monkeypatch):
    home = tmp_path / "cache"
    started = datetime.now(UTC) - timedelta(hours=2)
    home.mkdir()
    (home / "run_state.json").write_text(json.dumps({"started_at": started.isoformat(), "total": 10_000}))
    ledger = Ledger(home / "llm_spend.sqlite")
    ledger.add("claude-haiku-5-5", Usage(output=10, requests=5000), 1.25, batch=True, batch_id="b1")
    run = progress.Run("Main run", "10b5 backfill run", home)
    procs = [(42, started, "python .venv/bin/10b5 backfill run --provider anthropic")]
    monkeypatch.setattr(progress, "_processes", lambda: procs)
    s = progress.status(run, tmp_path)
    assert (s.pid, s.total, s.answered, s.batches) == (42, 10_000, 5000, 1) and s.usd == 1.25
    lines = progress.describe(s, datetime.now(UTC))
    assert "5,000 of 10,000 requests answered (50%)" in lines[1] and "about 2 h left" in lines[2]
    # once the process is gone the last run is still reported, from run_state.json
    monkeypatch.setattr(progress, "_processes", lambda: [])
    gone = progress.status(run, tmp_path)
    assert gone.pid is None and gone.total == 10_000 and gone.answered == 5000
    assert sqlite3.connect(home / "llm_spend.sqlite").execute(
        "SELECT COUNT(*) FROM llm_spend"
    ).fetchone() == (1,)
