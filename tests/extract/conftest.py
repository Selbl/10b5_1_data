from pathlib import Path

import pytest
from fakes import FakeProvider

from tenb51.extract.io import read_jsonl
from tenb51.schema import PlanRecord, QueueItem

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def queue():
    return list(read_jsonl(FIXTURES / "queue.jsonl", QueueItem))


@pytest.fixture
def xbrl():
    return list(read_jsonl(FIXTURES / "xbrl_plan_records.jsonl", PlanRecord))


@pytest.fixture
def fake():
    return FakeProvider()
