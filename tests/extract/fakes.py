"""Test doubles for the extract stage."""

import json
from pathlib import Path

from tenb51.extract.io import read_jsonl
from tenb51.extract.providers import Completion, Provider, ProviderError
from tenb51.schema import QueueItem

FIXTURES = Path(__file__).parent / "fixtures"


class FakeProvider(Provider):
    """Answers from fixtures/answers.json by accession found in the prompt."""

    name = "fake"
    default_model = "fake-model-1"

    def __init__(self, model=None, answers=None, fail=(), garbage=(), **options):
        super().__init__(model, **options)
        self.answers = answers if answers is not None else json.loads((FIXTURES / "answers.json").read_text())
        self.fail = set(fail)
        self.garbage = dict.fromkeys(garbage, 0) if not isinstance(garbage, dict) else garbage
        self.calls = []
        self.passage_to_acc = {
            q.passage_text.strip(): q.accession for q in read_jsonl(FIXTURES / "queue.jsonl", QueueItem)
        }

    def _acc(self, user):
        passage = user.split("<<<\n", 1)[1].rsplit("\n>>>", 1)[0]
        return self.passage_to_acc[passage]

    def complete(self, system, user, schema):
        acc = self._acc(user)
        self.calls.append(acc)
        if acc in self.fail:
            raise ProviderError("boom")
        if acc in self.garbage and self.garbage[acc] > 0:
            self.garbage[acc] -= 1
            return Completion(text='{"plans": [', input_tokens=10, output_tokens=3)
        return Completion(
            text=json.dumps(self.answers[acc]), input_tokens=100, output_tokens=50, stop_reason="stop"
        )


class BilledFakeProvider(FakeProvider):
    """A fake paid provider: reports billed tokens like the Claude provider, and can batch."""

    name = "anthropic"
    supports_batch = True

    def __init__(self, model="claude-haiku-5-5", usage=None, explode_on_batch=None, **kw):
        from tenb51.extract.budget import Usage

        super().__init__(model, **kw)
        self.billed = Usage()
        self.usage = usage or Usage(input=100, cache_write=2000, output=200, requests=1)
        self.batches = []
        self.last_batch_id = None
        self.explode_on_batch = explode_on_batch
        self.max_tokens = 4096

    def complete(self, system, user, schema):
        out = super().complete(system, user, schema)
        self.billed = self.billed + self.usage
        return out

    def complete_batch(self, requests, schema):
        self.batches.append(len(requests))
        self.last_batch_id = f"b{len(self.batches)}"
        if self.explode_on_batch == len(self.batches):
            self.billed = self.billed + self.usage  # billed, but the results never arrive
            raise ProviderError("connection lost while polling")
        return super().complete_batch(requests, schema)
