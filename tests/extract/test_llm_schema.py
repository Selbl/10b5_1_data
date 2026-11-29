from datetime import date

from tenb51.extract.llm_schema import (
    LlmExtraction,
    LlmPlan,
    build_user_prompt,
    check_extraction,
    check_plan,
    json_schema,
    to_plan_record,
)


def _walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def test_schema_is_strict_and_self_contained():
    schema = json_schema()
    assert "$defs" not in schema
    for node in _walk(schema):
        assert "$ref" not in node
        if node.get("type") == "object":
            assert node["additionalProperties"] is False
            assert set(node["required"]) == set(node["properties"])
    plan = schema["properties"]["plans"]["items"]
    assert "evidence" in plan["properties"]
    # a property literally called "title" must survive stripping of schema titles
    assert "insider_title" in plan["properties"]


def _plan(**kw):
    base = dict(
        insider_name="Jane Q. Doe",
        insider_title="CFO",
        action="adopt",
        arrangement_type="rule10b5_1",
        direction="sale",
        plan_date="2024-05-14",
        plan_end_date="2025-05-30",
        duration_text=None,
        aggregate_shares=40000,
        evidence="On May 14, 2024, Jane Q. Doe, our Chief Financial Officer, adopted",
    )
    base.update(kw)
    return LlmPlan(**base)


def test_clean_plan_has_no_problems(queue):
    assert check_plan(_plan(), queue[0]) == []


def test_business_rules(queue):
    item = queue[0]
    assert "end_before_start" in check_plan(_plan(plan_end_date="2024-01-01"), item)
    assert "plan_date_invalid" in check_plan(_plan(plan_date="May 2024"), item)
    assert "plan_date_after_filing" in check_plan(_plan(plan_date="2024-12-01", plan_end_date=None), item)
    assert "name_looks_like_entity" in check_plan(_plan(insider_name="Doe Holdings LLC"), item)
    assert "name_single_token" in check_plan(_plan(insider_name="Doe"), item)
    assert "evidence_not_in_passage" in check_plan(_plan(evidence="something the model invented"), item)
    assert "shares_not_positive" in check_plan(_plan(aggregate_shares=0), item)
    for placeholder in ("unknown", "N/A", "director or executive officer", "Our officers and directors"):
        assert "name_placeholder" in check_plan(_plan(insider_name=placeholder), item)
    assert "name_placeholder" not in check_plan(_plan(insider_name="Una Known"), item)


def test_states_no_plans_conflict():
    ex = LlmExtraction(plans=[_plan()], states_no_plans=True)
    assert check_extraction(ex) == ["states_no_plans_but_plans_listed"]


def test_to_plan_record_carries_provenance(queue):
    rec = to_plan_record(
        _plan(plan_date="bad"),
        queue[0],
        provider="ollama",
        model="m",
        quantization="Q8_0",
        problems=["plan_date_invalid"],
    )
    assert rec.extraction_method == "llm"
    assert rec.llm_provider == "ollama" and rec.llm_model == "m" and rec.llm_quantization == "Q8_0"
    assert rec.llm_prompt_version and rec.schema_version
    assert rec.passage_sha256 == queue[0].passage_sha256
    assert rec.plan_date is None and rec.plan_end_date == date(2025, 5, 30)
    assert rec.needs_review is True


def test_prompt_contains_passage(queue):
    prompt = build_user_prompt(queue[1])
    assert queue[1].passage_text in prompt and "Filed: 2024-11-12" in prompt
