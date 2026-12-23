import json
from datetime import UTC, datetime
from types import SimpleNamespace

from fakes import FakeProvider

from tenb51.extract.budget import Ledger
from tenb51.extract.llm_schema import build_user_prompt
from tenb51.extract.providers.anthropic import AnthropicProvider
from tenb51.extract.recover import recover
from tenb51.extract.runner import ResultCache

NOW = datetime(2026, 12, 23, tzinfo=UTC)


def _entry(cid, text, model="claude-haiku-5-5"):
    msg = SimpleNamespace(
        stop_reason="end_turn", model=model, content=[SimpleNamespace(type="text", text=text)],
        usage=SimpleNamespace(input_tokens=1000, output_tokens=100),
    )  # fmt: skip
    return SimpleNamespace(custom_id=cid, result=SimpleNamespace(type="succeeded", message=msg))


class Account:
    """A fake Anthropic account holding finished batches, newest first."""

    def __init__(self, batches, status=None):
        self.batches, self.status = batches, status or {}
        self.messages = SimpleNamespace(batches=self)

    def list(self, limit=100):
        return [SimpleNamespace(id=b, created_at=NOW) for b in self.batches]

    def retrieve(self, bid):
        return SimpleNamespace(id=bid, processing_status=self.status.get(bid, "ended"))

    def results(self, bid):
        return self.batches[bid]


def _answers(queue, shift=0):
    fake = FakeProvider()
    return [
        _entry(f"p{i + shift:07d}", fake.complete("", build_user_prompt(it), {}).text)
        for i, it in enumerate(queue)
    ]


def test_finished_batches_fill_the_cache_and_the_ledger(queue, tmp_path):
    half = len(queue) // 2
    answers = _answers(queue)
    account = Account({"b2": answers[half:], "b1": answers[:half], "b3": []}, status={"b3": "in_progress"})
    provider = AnthropicProvider(client=account)
    cache = ResultCache(tmp_path / "c.sqlite")
    ledger = tmp_path / "spend.sqlite"
    rec = recover(provider, queue, cache, ledger_path=str(ledger), since=NOW, echo=lambda s: None)
    assert rec.new == len({build_user_prompt(it) for it in queue}) and rec.pending == ["b3"]
    key = ResultCache.key(provider.info(), build_user_prompt(queue[0]))
    assert json.loads(cache.get(key).text) == json.loads(answers[0].result.message.content[0].text)
    assert Ledger(ledger).total_usd() > 0  # batches the ledger never heard of are put down at their bill
    # a second recovery adds nothing and does not count the bill twice
    total = Ledger(ledger).total_usd()
    again = recover(provider, queue, cache, ledger_path=str(ledger), since=NOW, echo=lambda s: None)
    assert again.new == 0 and Ledger(ledger).total_usd() == total


def test_another_runs_batch_is_not_mapped_onto_this_queue(queue, tmp_path):
    shifted = _answers(queue, shift=1)[:-1]  # same numbering scheme, different passages
    other_model = _answers(queue)
    for e in other_model:
        e.result.message.model = "claude-fable-5-2"
    provider = AnthropicProvider(client=Account({"b8k": shifted, "pilot": other_model}))
    rec = recover(provider, queue, ResultCache(None), ledger_path=str(tmp_path / "s.sqlite"), since=NOW,
                  echo=lambda s: None)  # fmt: skip
    assert rec.new == 0 and {b.status for b in rec.batches} == {"other_run"}
