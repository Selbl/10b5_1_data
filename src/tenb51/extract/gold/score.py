"""Score model runs against the gold set, compare labellers, and gate releases."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from tenb51.extract.compare import NAME_MATCH, canonical_name, name_score, titles_agree
from tenb51.extract.gold.labels import GoldLabel, GoldPlan
from tenb51.schema import ExtractionRun, PlanRecord

FIELDS = (
    "insider_name",
    "insider_title",
    "action",
    "arrangement_type",
    "direction",
    "plan_date",
    "plan_end_date",
    "aggregate_shares",
)


def _field_equal(name: str, gold: Any, pred: Any) -> bool:
    if name == "insider_name":
        return canonical_name(gold) == canonical_name(pred)
    if name == "insider_title":
        if not gold and not pred:
            return True
        if not gold or not pred:
            return False
        return titles_agree(gold, pred)
    if name == "aggregate_shares":
        if gold is None or pred is None:
            return gold is pred
        return abs(float(gold) - float(pred)) <= max(1.0, 0.01 * abs(float(gold)))
    return gold == pred


def _match(gold: list[Any], pred: list[Any]) -> tuple[list[tuple[Any, Any]], int, int]:
    cands = []
    for i, g in enumerate(gold):
        for j, p in enumerate(pred):
            s = name_score(g.insider_name, p.insider_name)
            if s >= NAME_MATCH:
                cands.append((s + (0.05 if g.action == p.action else 0.0), i, j))
    cands.sort(reverse=True)
    ug, up, pairs = set(), set(), []
    for _, i, j in cands:
        if i not in ug and j not in up:
            ug.add(i)
            up.add(j)
            pairs.append((gold[i], pred[j]))
    return pairs, len(gold) - len(ug), len(pred) - len(up)


@dataclass
class Score:
    passages: int = 0
    not_run: int = 0
    failed: int = 0
    tp: int = 0
    fn: int = 0
    fp: int = 0
    no_plan_correct: int = 0
    no_plan_total: int = 0
    fields: dict[str, list[int]] = field(default_factory=lambda: {f: [0, 0] for f in FIELDS})

    def add(self, other: Score) -> None:
        for k in ("passages", "not_run", "failed", "tp", "fn", "fp", "no_plan_correct", "no_plan_total"):
            setattr(self, k, getattr(self, k) + getattr(other, k))
        for f, (a, n) in other.fields.items():
            self.fields[f][0] += a
            self.fields[f][1] += n

    @property
    def precision(self) -> float | None:
        return self.tp / (self.tp + self.fp) if self.tp + self.fp else None

    @property
    def recall(self) -> float | None:
        return self.tp / (self.tp + self.fn) if self.tp + self.fn else None

    @property
    def f1(self) -> float | None:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if p and r else None

    def field_accuracy(self, name: str) -> float | None:
        a, n = self.fields[name]
        return a / n if n else None

    def as_dict(self) -> dict[str, Any]:
        return {
            "passages": self.passages,
            "not_run": self.not_run,
            "failed": self.failed,
            "records": {
                "tp": self.tp,
                "fn": self.fn,
                "fp": self.fp,
                "precision": self.precision,
                "recall": self.recall,
                "f1": self.f1,
            },
            "no_plan_accuracy": (self.no_plan_correct / self.no_plan_total) if self.no_plan_total else None,
            "field_accuracy": {f: self.field_accuracy(f) for f in FIELDS},
        }


def score_passage(gold: GoldLabel, preds: list[Any], run_ok: bool | None) -> Score:
    s = Score(passages=1)
    if run_ok is None:
        s.not_run = 1
        s.fn = len(gold.plans)
        return s
    if not run_ok:
        s.failed = 1
        s.fn = len(gold.plans)
        return s
    pairs, fn, fp = _match(gold.plans, preds)
    s.tp, s.fn, s.fp = len(pairs), fn, fp
    s.no_plan_total = 1
    s.no_plan_correct = int((not gold.plans) == (not preds))
    for g, p in pairs:
        for f in FIELDS:
            s.fields[f][1] += 1
            s.fields[f][0] += int(_field_equal(f, getattr(g, f), getattr(p, f)))
    return s


RunKey = tuple[str, str, str]  # provider, model, prompt_version


def score_runs(
    gold: Iterable[GoldLabel],
    runs: Iterable[ExtractionRun],
    records: Iterable[PlanRecord],
) -> dict[RunKey, dict[str, Any]]:
    """Per (provider, model, prompt_version): overall and per-stratum scores."""
    gold = [g for g in gold if g.status == "done"]
    run_status: dict[RunKey, dict[str, bool]] = defaultdict(dict)
    for r in runs:
        run_status[(r.llm_provider, r.llm_model, r.llm_prompt_version)][r.passage_sha256] = r.status == "ok"
    preds: dict[RunKey, dict[str, list[PlanRecord]]] = defaultdict(lambda: defaultdict(list))
    for rec in records:
        if rec.extraction_method != "llm" or not rec.passage_sha256:
            continue
        preds[(rec.llm_provider, rec.llm_model, rec.llm_prompt_version)][rec.passage_sha256].append(rec)

    out: dict[RunKey, dict[str, Any]] = {}
    for key, status in sorted(run_status.items()):
        total = Score()
        by_stratum: dict[str, Score] = defaultdict(Score)
        for g in gold:
            s = score_passage(g, preds[key].get(g.passage_sha256, []), status.get(g.passage_sha256))
            total.add(s)
            by_stratum[g.stratum].add(s)
        out[key] = {"overall": total, "by_stratum": dict(sorted(by_stratum.items()))}
    return out


def _pct(v: float | None) -> str:
    return "n/a" if v is None else f"{100 * v:.1f}%"


def scoreboard_markdown(scores: dict[RunKey, dict[str, Any]]) -> str:
    """The per-model table for release notes."""
    lines = [
        "| Provider | Model | Prompt | Passages | Failed | Precision | Recall | F1 | Name | Date | Type | Action |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for (prov, model, pv), entry in scores.items():
        s: Score = entry["overall"]
        lines.append(
            f"| {prov} | {model} | {pv} | {s.passages - s.not_run} | {s.failed} | {_pct(s.precision)} | "
            f"{_pct(s.recall)} | {_pct(s.f1)} | {_pct(s.field_accuracy('insider_name'))} | "
            f"{_pct(s.field_accuracy('plan_date'))} | {_pct(s.field_accuracy('arrangement_type'))} | "
            f"{_pct(s.field_accuracy('action'))} |"
        )
    return "\n".join(lines) + "\n"


def labeller_agreement(a: Iterable[GoldLabel], b: Iterable[GoldLabel]) -> dict[str, Any]:
    """Treat labeller A as gold and B as a prediction on passages both finished."""
    b_by = {g.passage_sha256: g for g in b if g.status == "done"}
    total = Score()
    for g in a:
        other = b_by.get(g.passage_sha256)
        if g.status == "done" and other is not None:
            total.add(score_passage(g, other.plans, True))
    return total.as_dict()


@dataclass
class Gate:
    min_precision: float = 0.0
    min_recall: float = 0.0
    min_fields: dict[str, float] = field(default_factory=dict)

    def check(self, s: Score) -> list[str]:
        failures = []
        if (s.precision or 0) < self.min_precision:
            failures.append(f"precision {_pct(s.precision)} < {_pct(self.min_precision)}")
        if (s.recall or 0) < self.min_recall:
            failures.append(f"recall {_pct(s.recall)} < {_pct(self.min_recall)}")
        for f, floor in self.min_fields.items():
            acc = s.field_accuracy(f)
            if (acc or 0) < floor:
                failures.append(f"{f} accuracy {_pct(acc)} < {_pct(floor)}")
        return failures


def gold_plans_from_records(records: Iterable[PlanRecord]) -> list[GoldPlan]:
    """Prefill helper: turn a model's records into editable gold plans."""
    return [
        GoldPlan(
            insider_name=r.insider_name,
            insider_title=r.insider_title,
            action=r.action,
            arrangement_type=r.arrangement_type,
            direction=r.direction,
            plan_date=r.plan_date,
            plan_end_date=r.plan_end_date,
            aggregate_shares=r.aggregate_shares,
        )
        for r in records
    ]
