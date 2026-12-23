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


def test_a_plan_split_over_two_rows_is_left_for_a_person(folder, monkeypatch):
    rows = json.loads((folder / "rows.json").read_text())
    items = [json.loads(x) for x in (folder / "queue.jsonl").read_text().splitlines()]
    for it in items:
        it["passage_text"] += " Up to 24,000 shares."
    rows[0]["twins"] = 1
    (folder / "rows.json").write_text(json.dumps(rows))
    (folder / "queue.jsonl").write_text("".join(json.dumps(i) + "\n" for i in items))
    monkeypatch.setattr(sr, "provider_for", lambda m: Fake())
    call(folder, "run", "--max-usd", "5", "--yes")
    assert "Plain in the text: 59 share counts" in call(folder, "score").output


@pytest.mark.parametrize(
    "amounts,tag,text,advice",
    [
        ([1000.0, 500.0], 1000.0, "sale of (i) up to 1,000 shares and (ii) up to 500 shares", "apply"),
        ([1000.0, 500.0], 1000.0, "sale of up to 1,000 shares, including up to 500 RSUs", "look"),
        ([1000.0, 500.0], 1000.0, "sale of up to 1,000 shares and the gift of 500 shares", "look"),
        (
            [700.0, 8400.0],
            8400.0,
            "monthly sale of up to 700 shares, for a total of up to 8,400 shares",
            "look",
        ),
        ([200.0, 300.0], 900.0, "up to 500 shares, consisting of 200 shares and 300 shares", "apply"),
        ([500.0], 700.0, "sale of up to 500 shares", "apply"),
        ([500.0], 700.0, "sale of some shares", "look"),
        ([6761.0], 40.0, "40.0% of net shares from the vesting of 6,761 RSUs", "look"),
        ([49730.0], 49.73, "sale of up to 49,730 shares", "apply"),
        ([200.0, 300.0, 500.0], 500.0, "covering 200 shares, 300 shares and 500 shares", "look"),
        ([200.0, 300.0], 300.0, "to be purchased | to be sold Jane Roe | 200 | 300", "look"),
        ([], 700.0, "a plan", "look"),
    ],
)
def test_advise_shares(amounts, tag, text, advice):
    assert sr.advise_shares(amounts, tag, text) == advice
