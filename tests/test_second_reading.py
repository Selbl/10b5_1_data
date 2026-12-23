"""scripts/second_reading.py: the paid run stays capped and apart, and the scoring is blind. No API calls."""

import importlib.util
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from tenb51.extract.budget import Usage
from tenb51.extract.providers import Completion, Provider
from tenb51.schema import QueueItem

spec = importlib.util.spec_from_file_location(
    "second_reading", Path(__file__).parents[1] / "scripts" / "second_reading.py"
)
sr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sr)


def answer(shares, day="2024-05-01", name="Jane Roe"):
    return {
        "plans": [
            {
                "insider_name": name, "insider_title": None, "action": "adopt", "arrangement_type": "rule10b5_1",
                "direction": "sale", "plan_date": day, "plan_end_date": None, "duration_text": None,
                "share_amounts": shares, "evidence": "Jane Roe adopted a plan on May 1, 2024",
            }
        ],
        "states_no_plans": False,
    }  # fmt: skip


class Fake(Provider):
    name = "anthropic"
    supports_batch = True
    max_tokens = 4096

    def __init__(self, model="claude-opus-5-5", per_request=None, die_on=None):
        super().__init__(model)
        self.billed, self.sent, self.batches, self.die_on = Usage(), 0, 0, die_on
        self.last_batch_id = None
        self.per_request = per_request or Usage(input=1000, cache_read=2700, output=200, requests=1)

    def complete(self, system, user, schema):
        raise AssertionError("only batches")

    def complete_batch(self, requests, schema):
        self.batches += 1
        self.last_batch_id = f"b{self.batches}"
        if self.die_on == self.batches:
            raise KeyboardInterrupt
        out = {}
        for r in requests:
            self.sent += 1
            self.billed = self.billed + self.per_request
            out[r.custom_id] = Completion(json.dumps(answer([24000.0])), 3700, 200, "end_turn")
        return out


def row(i, kind="target", **kw):
    r = {
        "plan_event_id": f"e{i}", "insider_name": "Jane Roe", "action": "adopt", "action_date": "2024-05-01",
        "released": 26500.0, "tag_shares": 26500.0, "haiku_shares": 24000.0, "tag_date": "2024-05-01",
        "haiku_date": "2024-05-01", "n_trades_linked": 1, "source_url": "https://www.sec.gov/x", "sha": f"s{i}", "kind": kind,
    }  # fmt: skip
    return r | kw


@pytest.fixture
def folder(tmp_path):
    rows = [row(i) for i in range(60)] + [
        row(99, "control", released=24000.0, tag_shares=24000.0, haiku_shares=24000.0)
    ]
    items = [
        QueueItem(accession=f"0000000000-24-{i:06d}", cik=1, form="10-Q", filed_date="2024-08-01", section="item408",
                  passage_text=f"Jane Roe adopted a plan on May 1, 2024 for shares. {r['sha']}", passage_sha256=r["sha"])
        for i, r in enumerate(rows)
    ]  # fmt: skip
    (tmp_path / "rows.json").write_text(json.dumps(rows))
    (tmp_path / "queue.jsonl").write_text("".join(i.model_dump_json() + "\n" for i in items))
    return tmp_path


def call(folder, *args):
    return CliRunner().invoke(sr.cli, ["--dir", str(folder), *args])


def test_needs_yes_and_a_cap(folder, monkeypatch):
    monkeypatch.setattr(sr, "provider_for", lambda m: pytest.fail("no provider without --yes"))
    assert "not started" in call(folder, "run", "--max-usd", "6").output
    assert "--max-usd" in call(folder, "run", "--yes").output


def test_cap_holds_and_a_rerun_sends_only_the_rest(folder, monkeypatch):
    fake = Fake()
    monkeypatch.setattr(sr, "provider_for", lambda m: fake)
    out = call(folder, "run", "--max-usd", "0.2", "--yes").output
    first = fake.sent
    assert 0 < first < 61 and "held back by the cap" in out
    spent = sr.Ledger(folder / "spend.sqlite").total_usd()
    assert spent <= 0.2
    assert call(folder, "run", "--max-usd", "5", "--yes").exit_code == 0
    assert fake.sent == 61  # nothing paid for twice


def test_answers_survive_a_run_that_dies(folder, monkeypatch):
    fake = Fake(die_on=2)
    monkeypatch.setattr(sr, "provider_for", lambda m: fake)
    call(folder, "run", "--max-usd", "0.5", "--yes")
    saved = fake.sent
    assert saved > 0
    again = Fake()
    monkeypatch.setattr(sr, "provider_for", lambda m: again)
    call(folder, "run", "--max-usd", "5", "--yes")
    assert saved + again.sent == 61


def test_score_reads_the_cache_only_and_hides_the_source(folder, monkeypatch):
    fake = Fake()
    monkeypatch.setattr(sr, "provider_for", lambda m: fake)
    call(folder, "run", "--max-usd", "5", "--yes")
    monkeypatch.setattr(sr, "provider_for", lambda m: pytest.fail("score must not call a model"))
    out = call(folder, "score").output
    assert "Would change 60 share counts and 0 dates" in out
    assert "shares: agrees, date: agrees" in out  # the control row
    check = (folder / "hand_check.csv").read_text()
    assert "tag" not in check.splitlines()[0] and "haiku" not in check.lower()


@pytest.mark.parametrize(
    "shares,day,verdict",
    [
        ([24000.0], "2024-05-01", "shares: haiku, date: agrees"),
        ([24000.0, 2500.0], "2024-05-01", "shares: tag, date: agrees"),
        ([1.0], "2024-05-01", "shares: third, date: agrees"),
        ([24000.0], "2024-05-03", "shares: haiku, date: differs"),
    ],
)
def test_judge(shares, day, verdict):
    from types import SimpleNamespace as P

    plan = P(insider_name="Jane Roe", action="adopt", plan_date=day, aggregate_shares=sum(shares))
    assert sr.judge(row(1), [plan])["verdict"] == verdict
    assert sr.judge(row(1), [])["verdict"] == "not found"
    assert sr.judge(row(1), [plan, plan])["verdict"] == "several plans fit"
