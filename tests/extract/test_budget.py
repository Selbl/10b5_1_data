"""The spending cap: requests that could pass it are never sent."""

import json
from types import SimpleNamespace

import pytest
from fakes import FIXTURES, BilledFakeProvider, FakeProvider

from tenb51.extract.budget import Budget, BudgetError, Ledger, Usage, usage_cost
from tenb51.extract.providers import ProviderError
from tenb51.extract.runner import Extractor


def _budget(cap, ledger=None, model="claude-haiku-5-5", batch=True):
    return Budget(model, cap, batch=batch, max_output_tokens=4096, ledger=ledger)


def test_usage_cost_matches_published_prices():
    # Haiku 5.5: $0.10 / $0.50 per million; cache write 1.25x, read 0.1x; batch half price
    u = Usage(input=1_000_000, cache_write=1_000_000, cache_read=1_000_000, output=1_000_000)
    assert usage_cost("claude-haiku-5-5", u, batch=False) == pytest.approx(0.10 + 0.125 + 0.01 + 0.50)
    assert usage_cost("claude-haiku-5-5", u, batch=True) == pytest.approx((0.10 + 0.125 + 0.01 + 0.50) / 2)


def test_worst_case_is_above_any_realistic_request():
    b = _budget(50)
    # 2,200-token system prompt + a 1,000-token passage, answer at max_tokens, all cache writes
    real = usage_cost("claude-haiku-5-5", Usage(cache_write=3200, output=4096), batch=True)
    assert b.worst_case(9000, 3000) >= real


def test_cap_must_be_positive_and_model_priced():
    with pytest.raises(BudgetError):
        _budget(0)
    with pytest.raises(BudgetError):
        _budget(10, model="claude-unknown")


def test_unbilled_provider_cannot_take_a_budget():
    with pytest.raises(BudgetError):
        Extractor(FakeProvider(), budget=_budget(10))


def test_batches_stop_before_the_cap(queue, tmp_path):
    p = BilledFakeProvider(usage=Usage(output=4096, requests=1))  # close to the worst case
    ledger = Ledger(tmp_path / "spend.sqlite")
    ex = Extractor(p, budget=_budget(1.0, ledger))  # placeholder cap, set below
    ex.budget.cap_usd = 2.5 * ex._worst("a" * 4000)  # room for two or three requests, not four
    results = ex.run(queue, batch=True)
    assert sum(p.batches) < len(queue) and ex.skipped
    assert ex.budget.spent_usd <= ex.budget.cap_usd
    assert len(results) == len(queue) - len(ex.skipped)
    assert ledger.total_usd() == pytest.approx(ex.budget.spent_usd)
    assert ex.budget.billed.requests == sum(p.batches)


def test_a_rerun_resumes_and_pays_only_for_the_rest(queue, tmp_path):
    from tenb51.extract.runner import ResultCache

    cache = ResultCache(tmp_path / "c.sqlite")
    p = BilledFakeProvider(usage=Usage(output=4096, requests=1))
    ex = Extractor(p, cache, budget=_budget(1.0))
    ex.budget.cap_usd = 2.5 * ex._worst("a" * 4000)
    ex.run(queue, batch=True)
    sent_first = sum(p.batches)
    p2 = BilledFakeProvider(usage=Usage(output=4096, requests=1))
    ex2 = Extractor(p2, cache, budget=_budget(50))
    results = ex2.run(queue, batch=True)
    assert sum(p2.batches) == len(queue) - sent_first and not ex2.skipped
    assert len(results) == len(queue)


def test_lost_batch_is_counted_at_its_worst_case(queue, tmp_path):
    p = BilledFakeProvider(explode_on_batch=1)
    ledger = Ledger(tmp_path / "spend.sqlite")
    ex = Extractor(p, budget=_budget(50, ledger))
    with pytest.raises(ProviderError):
        ex.run(queue, batch=True)
    # nothing came back, so the whole first chunk is counted at its worst case
    assert ex.budget.spent_usd >= len(queue) * ex._worst("")
    assert ex.budget.spent_usd > 0 and ledger.total_usd() == pytest.approx(ex.budget.spent_usd)


def test_one_by_one_calls_are_charged_as_they_go(queue):
    p = BilledFakeProvider()
    p.supports_batch = False
    ex = Extractor(p, budget=_budget(50, batch=False))
    ex.run(queue)
    assert ex.budget.billed.requests == len(queue)
    assert ex.budget.spent_usd == pytest.approx(
        len(queue) * usage_cost("claude-haiku-5-5", p.usage, batch=False)
    )


def test_claude_provider_counts_every_billed_message():
    from tenb51.extract.providers.anthropic import AnthropicProvider

    def msg(stop):
        return SimpleNamespace(
            stop_reason=stop,
            stop_details=None,
            content=[SimpleNamespace(type="text", text="{}")],
            usage=SimpleNamespace(
                input_tokens=5, cache_creation_input_tokens=2000, cache_read_input_tokens=0, output_tokens=30
            ),
        )

    replies = iter([msg("end_turn"), msg("refusal")])
    client = SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: next(replies)))
    p = AnthropicProvider(client=client)
    p.complete("s", "u", {})
    with pytest.raises(ProviderError):
        p.complete("s", "u", {})  # a refusal is still billed
    assert p.billed == Usage(input=10, cache_write=4000, cache_read=0, output=60, requests=2)


def test_cli_cap_leaves_whole_filings_for_later(tmp_path, monkeypatch):
    from click.testing import CliRunner

    import tenb51.extract.cli as extract_cli
    from tenb51.cli import main

    made = {}

    def get(name, model=None, **opts):
        made["p"] = BilledFakeProvider(usage=Usage(output=4096, requests=1))
        return made["p"]

    monkeypatch.setattr(extract_cli, "get_provider", get)
    args = ["extract", "--provider", "anthropic", "--model", "claude-haiku-5-5", "--batch"]
    args += ["--queue", str(FIXTURES / "queue.jsonl"), "--out-dir", str(tmp_path)]
    args += ["--cache", str(tmp_path / "c.sqlite"), "--ledger", str(tmp_path / "l.sqlite")]
    res = CliRunner().invoke(main, [*args, "--max-usd", "0.003"])
    assert res.exit_code == 0, res.output
    out = json.loads(res.stdout[res.stdout.index("{") :])
    assert out["not_sent_cap"] > 0 and out["billed_usd"] <= 0.003
    assert "spending cap reached" in res.stderr
    assert Ledger(tmp_path / "l.sqlite").total_usd() <= 0.003


def test_batches_back_before_a_crash_are_cached_and_not_paid_again(queue, tmp_path, monkeypatch):
    from tenb51.extract import runner
    from tenb51.extract.runner import ResultCache

    monkeypatch.setattr(runner, "BATCH_CHUNK", 2)
    cache = tmp_path / "cache.sqlite"
    p = BilledFakeProvider(explode_on_batch=2)
    with pytest.raises(ProviderError):
        Extractor(p, ResultCache(cache), budget=_budget(50)).run(queue, batch=True)
    p2 = BilledFakeProvider()
    results = Extractor(p2, ResultCache(cache), budget=_budget(50)).run(queue, batch=True)
    assert sum(p2.batches) == len({r.passage_sha256 for r in results}) - 2  # the first batch came from cache
    assert sum(r.cached for r in results) >= 2
