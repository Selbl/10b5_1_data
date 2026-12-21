from fakes import FakeProvider

from tenb51.extract.runner import Extractor, ResultCache


def test_every_passage_gets_the_llm_and_rows_carry_provenance(queue, fake):
    results = Extractor(fake).run(queue)
    assert sorted(fake.calls) == sorted(q.accession for q in queue)  # tagged and untagged alike
    assert [r.status for r in results] == ["ok"] * 4
    by_acc = {r.accession: r for r in results}
    assert by_acc["0000000001-24-000001"].n_plans == 2
    assert (
        by_acc["0000000003-25-000003"].states_no_plans is True and by_acc["0000000003-25-000003"].n_plans == 0
    )
    rec = by_acc["0000000002-24-000002"].plans[0]
    assert (rec.llm_provider, rec.llm_model) == ("fake", "fake-model-1")
    assert rec.extraction_method == "llm" and rec.llm_prompt_version
    assert str(rec.plan_date) == "2024-09-09" and rec.aggregate_shares == 12500


def test_runs_written_even_with_zero_plans(queue, fake):
    runs = [r.to_run() for r in Extractor(fake).run(queue)]
    assert len(runs) == 4
    none = next(r for r in runs if r.accession == "0000000003-25-000003")
    assert none.status == "ok" and none.n_records == 0 and none.llm_provider == "fake"


def test_cache_makes_reruns_free(queue, tmp_path):
    cache_path = tmp_path / "cache.sqlite"
    first = FakeProvider()
    Extractor(first, ResultCache(cache_path)).run(queue)
    second = FakeProvider()
    results = Extractor(second, ResultCache(cache_path)).run(queue)
    assert second.calls == [] and all(r.cached for r in results)
    other_model = FakeProvider(model="fake-model-2")
    Extractor(other_model, ResultCache(cache_path)).run(queue)
    assert len(other_model.calls) == 4  # cache is per model


def test_invalid_output_is_retried_then_reported(queue):
    flaky = FakeProvider(garbage={"0000000002-24-000002": 1})
    res = {r.accession: r for r in Extractor(flaky).run(queue)}
    assert res["0000000002-24-000002"].status == "ok"
    broken = FakeProvider(garbage={"0000000002-24-000002": 5})
    res = {r.accession: r for r in Extractor(broken, retries=1).run(queue)}
    bad = res["0000000002-24-000002"]
    assert bad.status == "invalid_output" and bad.raw_output and bad.to_run().status == "invalid_output"


def test_provider_errors_become_error_runs(queue):
    res = {r.accession: r for r in Extractor(FakeProvider(fail={"0000000001-24-000001"})).run(queue)}
    bad = res["0000000001-24-000001"]
    assert bad.status == "provider_error" and bad.plans == []
    assert bad.to_run().status == "error" and "boom" in bad.to_run().error


def test_failed_results_are_not_cached(queue, tmp_path):
    cache = ResultCache(tmp_path / "c.sqlite")
    Extractor(FakeProvider(fail={"0000000001-24-000001"}), cache).run(queue)
    again = FakeProvider()
    Extractor(again, cache).run(queue)
    assert again.calls == ["0000000001-24-000001"]


def test_batch_path(queue):
    class BatchFake(FakeProvider):
        supports_batch = True

        def complete_batch(self, requests, schema):
            self.batched = [r.custom_id for r in requests]
            return super().complete_batch(requests, schema)

    p = BatchFake()
    results = Extractor(p).run(queue, batch=True)
    assert len(p.batched) == 4 and all(r.status == "ok" for r in results)


def test_dry_run_estimate(queue, tmp_path):
    cache = ResultCache(tmp_path / "c.sqlite")
    est = Extractor(FakeProvider(), cache).estimate(queue)
    assert est.passages == 4 and est.to_send == 4 and est.est_input_tokens > 0
    Extractor(FakeProvider(), cache).run(queue[:1])
    est = Extractor(FakeProvider(), cache).estimate(queue)
    assert est.cached == 1 and est.to_send == 3


def test_placeholder_names_are_flagged_but_not_written(queue):
    # seen live: a generic "our directors may adopt Rule 10b5-1 plans" paragraph read as a plan
    answers = FakeProvider().answers
    acc = "0000000002-24-000002"
    plan = dict(answers[acc]["plans"][0], insider_name="unknown")
    fake = FakeProvider(answers={**answers, acc: {**answers[acc], "plans": [plan]}})
    res = {r.accession: r for r in Extractor(fake).run(queue)}[acc]
    assert res.status == "ok" and res.plans == [] and res.n_plans == 0
    assert "p0:name_placeholder" in res.problems


def test_identical_prompts_are_sent_once(queue, fake):
    copy = queue[1].model_copy(update={"accession": "0000000009-24-000009"})  # same passage, other filing
    results = Extractor(fake).run([*queue, copy])
    assert len(fake.calls) == 4 and len(results) == 5
    assert results[-1].accession == "0000000009-24-000009" and results[-1].status == "ok"
    assert results[-1].n_plans == results[1].n_plans
