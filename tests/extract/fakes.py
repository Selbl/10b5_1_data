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
