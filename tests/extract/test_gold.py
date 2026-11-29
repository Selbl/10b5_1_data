from datetime import date, timedelta

from fakes import FIXTURES, FakeProvider

from tenb51.extract.gold.labels import GoldLabel, is_hard_case, stratified_sample, stratum_of
from tenb51.extract.gold.score import Gate, labeller_agreement, score_runs, scoreboard_markdown
from tenb51.extract.io import read_jsonl
from tenb51.extract.runner import Extractor
from tenb51.schema import QueueItem, sha256_text


def _synthetic_queue(n=300):
    items = []
    for i in range(n):
        text = f"Passage {i}: officer {i} adopted a Rule 10b5-1 plan."
        if i % 10 == 0:
            text += " The plan was later amended and modified."
        items.append(
            QueueItem(
                accession=f"{i:010d}-24-{i:06d}",
                cik=i,
                form="10-K" if i % 3 == 0 else "10-Q",
                filed_date=date(2021, 1, 1) + timedelta(days=5 * i),
                section="item408",
                passage_text=text,
                passage_sha256=sha256_text(text),
                has_xbrl_tags=i % 2 == 0,
            )
        )
    return items


def test_sample_is_deterministic_stratified_and_double_labelled():
    items = _synthetic_queue()
    a = stratified_sample(items, 80, seed=1)
    b = stratified_sample(items, 80, seed=1)
    assert [g.passage_sha256 for g in a] == [g.passage_sha256 for g in b]
    assert len(a) == 80 and len({g.passage_sha256 for g in a}) == 80
    strata = {g.stratum for g in a}
    assert strata == {stratum_of(it) for it in items}  # every stratum represented
    assert sum(g.double_label for g in a) == 16
    assert all(g.status == "todo" and g.plans == [] for g in a)
    hard_share_pool = sum(is_hard_case(it.passage_text) for it in items) / len(items)
    assert sum(g.hard_case for g in a) / len(a) > hard_share_pool  # hard cases are oversampled


def test_sample_small_pool():
    items = _synthetic_queue(5)
    assert len(stratified_sample(items, 400)) == 5
    assert stratified_sample([], 10) == []


def _scored(provider):
    gold = list(read_jsonl(FIXTURES / "gold_small.jsonl", GoldLabel))
    queue = list(read_jsonl(FIXTURES / "queue.jsonl", QueueItem))
    results = Extractor(provider).run(queue)
    return score_runs(gold, [r.to_run() for r in results], [p for r in results for p in r.plans])


def test_scores_against_gold():
    scores = _scored(FakeProvider())
    ((key, entry),) = scores.items()
    assert key[:2] == ("fake", "fake-model-1")
    s = entry["overall"]
    assert (s.tp, s.fn, s.fp) == (4, 0, 0) and s.precision == 1.0 and s.recall == 1.0
    assert s.field_accuracy("plan_date") == 1.0
    assert s.field_accuracy("direction") == 0.75  # the model missed that passage 4's plan is a sale
    assert s.no_plan_correct == s.no_plan_total == 4
    table = scoreboard_markdown(scores)
    assert "| fake | fake-model-1 |" in table and "100.0%" in table


def test_failures_count_as_misses_and_gate_trips():
    scores = _scored(FakeProvider(fail={"0000000001-24-000001"}))
    s = next(iter(scores.values()))["overall"]
    assert s.failed == 1 and s.fn == 2 and s.recall == 0.5
    assert Gate(min_recall=0.9).check(s) == ["recall 50.0% < 90.0%"]
    assert Gate(min_fields={"direction": 0.5}).check(s) == []


def test_regression_gate_on_fixture_gold_set():
    """The CI slice: the reference answers must clear the release floors."""
    s = next(iter(_scored(FakeProvider()).values()))["overall"]
    assert (
        Gate(min_precision=0.95, min_recall=0.95, min_fields={"plan_date": 0.95, "action": 0.95}).check(s)
        == []
    )


def test_labeller_agreement():
    gold = list(read_jsonl(FIXTURES / "gold_small.jsonl", GoldLabel))
    other = [g.model_copy(deep=True) for g in gold]
    other[0].plans[1].plan_date = date(2024, 6, 4)
    other[1].plans = []
    agree = labeller_agreement(gold, other)
    assert agree["records"]["tp"] == 3 and agree["records"]["fn"] == 1
    assert agree["field_accuracy"]["plan_date"] == 2 / 3
