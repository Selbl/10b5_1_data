"""Drain the LLM queue: one call per passage, cached, validated, recorded."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from tenb51.extract.llm_schema import (
    PROMPT_VERSION,
    SYSTEM_PROMPT,
    UNUSABLE_NAME,
    LlmExtraction,
    build_user_prompt,
    check_extraction,
    check_plan,
    json_schema,
    to_plan_record,
)
from tenb51.extract.providers import (
    Completion,
    ModelInfo,
    Provider,
    ProviderError,
    RefusalError,
    Request,
    TruncatedError,
)
from tenb51.schema import SCHEMA_VERSION, ExtractionRun, PlanRecord, QueueItem

BATCH_CHUNK = 5000  # requests per provider batch call


class ExtractionResult(BaseModel):
    """One row of the ``llm_extractions`` table: what happened to one passage."""

    model_config = ConfigDict(extra="forbid")

    accession: str
    cik: int
    passage_sha256: str
    section: str
    form: str
    provider: str
    model: str
    quantization: str | None = None
    model_digest: str | None = None
    prompt_version: str = PROMPT_VERSION
    schema_version: str = SCHEMA_VERSION
    status: str = Field(description="ok | invalid_output | provider_error | refusal | truncated")
    error: str | None = None
    states_no_plans: bool | None = None
    n_plans: int = 0
    problems: list[str] = Field(
        default_factory=list, description="Business-rule problems; 'p<i>:<code>' for plan i"
    )
    evidence: list[str] = Field(default_factory=list, description="Verbatim evidence, one per plan")
    raw_output: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached: bool = False
    extracted_at: datetime
    plans: list[PlanRecord] = Field(default_factory=list, exclude=True)

    @property
    def needs_review(self) -> bool:
        return self.status != "ok" or bool(self.problems)

    def to_run(self) -> ExtractionRun:
        """The shared ``llm_runs`` row (one per passage per run, even with no plans)."""
        status = self.status if self.status in ("ok", "invalid_output") else "error"
        error = (
            self.error
            if self.status in ("ok", "invalid_output", "provider_error")
            else f"{self.status}: {self.error}"
        )
        return ExtractionRun(
            accession=self.accession,
            passage_sha256=self.passage_sha256,
            llm_provider=self.provider,
            llm_model=self.model,
            llm_quantization=self.quantization,
            llm_prompt_version=self.prompt_version,
            schema_version=self.schema_version,
            status=status,
            n_records=self.n_plans,
            error=error,
            ran_at=self.extracted_at,
        )


@dataclass
class DryRunEstimate:
    passages: int
    cached: int
    to_send: int
    est_input_tokens: int
    est_output_tokens: int

    def describe(self, info: ModelInfo) -> str:
        return (
            f"{self.passages} passages, {self.cached} already cached for {info.provider}/{info.model}, "
            f"{self.to_send} to send: about {self.est_input_tokens:,} input and "
            f"{self.est_output_tokens:,} output tokens."
        )


class ResultCache:
    """SQLite cache of raw model output keyed by (provider, model, prompt, schema, input)."""

    def __init__(self, path: str | Path | None) -> None:
        self.path = str(path) if path else ":memory:"
        if path:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._lock = threading.Lock()
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS llm_cache (key TEXT PRIMARY KEY, text TEXT NOT NULL, "
            "input_tokens INTEGER, output_tokens INTEGER, model_digest TEXT, created_at TEXT NOT NULL)"
        )

    @staticmethod
    def key(info: ModelInfo, user_prompt: str) -> str:
        raw = "|".join(
            [info.provider, info.model, info.model_digest or "", PROMPT_VERSION, SCHEMA_VERSION, user_prompt]
        )
        return hashlib.sha256(raw.encode()).hexdigest()

    def get(self, key: str) -> Completion | None:
        with self._lock:
            row = self._db.execute(
                "SELECT text, input_tokens, output_tokens FROM llm_cache WHERE key = ?", (key,)
            ).fetchone()
        return (
            Completion(text=row[0], input_tokens=row[1], output_tokens=row[2], stop_reason="cached")
            if row
            else None
        )

    def put(self, key: str, completion: Completion, digest: str | None) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO llm_cache VALUES (?, ?, ?, ?, ?, ?)",
                (
                    key,
                    completion.text,
                    completion.input_tokens,
                    completion.output_tokens,
                    digest,
                    datetime.now(UTC).isoformat(),
                ),
            )
            self._db.commit()

    def close(self) -> None:
        self._db.close()


class Extractor:
    """Runs a provider over queue items. Every passage gets the LLM, tagged or not."""

    def __init__(
        self,
        provider: Provider,
        cache: ResultCache | None = None,
        *,
        workers: int = 1,
        retries: int = 1,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.provider = provider
        self.cache = cache or ResultCache(None)
        self.workers = max(1, workers)
        self.retries = retries
        self.clock = clock
        self.schema = json_schema()
        self._info: ModelInfo | None = None

    @property
    def info(self) -> ModelInfo:
        if self._info is None:
            self._info = self.provider.info()
        return self._info

    # ------------------------------------------------------------- planning

    def estimate(self, items: Iterable[QueueItem]) -> DryRunEstimate:
        items = list(items)
        cached = sum(1 for it in items if self.cache.get(self.cache.key(self.info, build_user_prompt(it))))
        pending = {
            p for it in items if not self.cache.get(self.cache.key(self.info, p := build_user_prompt(it)))
        }  # distinct prompts: duplicates are sent once
        chars = sum(len(SYSTEM_PROMPT) + len(p) for p in pending)
        return DryRunEstimate(len(items), cached, len(pending), chars // 4, 200 * len(pending))

    # ------------------------------------------------------------- running

    def run(self, items: Iterable[QueueItem], *, batch: bool = False) -> list[ExtractionResult]:
        items = list(items)
        prompts = [build_user_prompt(it) for it in items]
        keys = [self.cache.key(self.info, p) for p in prompts]
        completions: dict[int, Completion | ProviderError] = {}
        for i, key in enumerate(keys):
            hit = self.cache.get(key)
            if hit is not None:
                completions[i] = hit
        cached_idx = set(completions)
        # identical prompts (the same footnote on many Form 4s) are sent once
        first: dict[str, int] = {}
        for i in range(len(items)):
            if i not in completions:
                first.setdefault(keys[i], i)
        todo = sorted(first.values())

        if batch and self.provider.supports_batch:
            for start in range(0, len(todo), BATCH_CHUNK):
                chunk = todo[start : start + BATCH_CHUNK]
                reqs = [Request(f"p{i:07d}", SYSTEM_PROMPT, prompts[i]) for i in chunk]
                answers = self.provider.complete_batch(reqs, self.schema)
                for i in chunk:
                    completions[i] = answers.get(f"p{i:07d}", ProviderError("missing from batch results"))
        elif self.workers > 1 and not self.provider.is_local:
            with ThreadPoolExecutor(self.workers) as pool:
                for i, comp in zip(todo, pool.map(lambda j: self._call(prompts[j]), todo), strict=True):
                    completions[i] = comp
        else:
            for i in todo:
                completions[i] = self._call(prompts[i])

        for i in range(len(items)):
            if i not in completions:
                completions[i] = completions[first[keys[i]]]

        results = []
        for i, item in enumerate(items):
            comp = completions[i]
            result = self._interpret(item, comp, cached=i in cached_idx)
            if result.status == "invalid_output" and i not in cached_idx and not batch:
                for _ in range(self.retries):
                    comp = self._call(prompts[i])
                    result = self._interpret(item, comp, cached=False)
                    if result.status != "invalid_output":
                        break
            if result.status == "ok" and i not in cached_idx and isinstance(comp, Completion):
                self.cache.put(keys[i], comp, self.info.model_digest)
            results.append(result)
        return results

    def _call(self, user_prompt: str) -> Completion | ProviderError:
        try:
            return self.provider.complete(SYSTEM_PROMPT, user_prompt, self.schema)
        except ProviderError as exc:
            return exc

    def _interpret(
        self, item: QueueItem, comp: Completion | ProviderError, *, cached: bool
    ) -> ExtractionResult:
        info = self.info
        base = dict(
            accession=item.accession,
            cik=item.cik,
            passage_sha256=item.passage_sha256,
            section=str(item.section),
            form=item.form,
            provider=info.provider,
            model=info.model,
            quantization=info.quantization,
            model_digest=info.model_digest,
            cached=cached,
            extracted_at=self.clock(),
        )
        if isinstance(comp, ProviderError):
            status = (
                "refusal"
                if isinstance(comp, RefusalError)
                else "truncated"
                if isinstance(comp, TruncatedError)
                else "provider_error"
            )
            return ExtractionResult(**base, status=status, error=str(comp))
        base.update(input_tokens=comp.input_tokens, output_tokens=comp.output_tokens)
        try:
            parsed = LlmExtraction.model_validate_json(comp.text)
        except (ValidationError, json.JSONDecodeError) as exc:
            return ExtractionResult(
                **base, status="invalid_output", error=str(exc)[:500], raw_output=comp.text[:4000]
            )

        problems = check_extraction(parsed)
        records: list[PlanRecord] = []
        for n, plan in enumerate(parsed.plans):
            plan_problems = check_plan(plan, item)
            problems.extend(f"p{n}:{p}" for p in plan_problems)
            if UNUSABLE_NAME.intersection(plan_problems):
                continue  # kept in the run's problems for review, but not a plan record
            records.append(
                to_plan_record(
                    plan,
                    item,
                    provider=info.provider,
                    model=info.model,
                    quantization=info.quantization,
                    problems=plan_problems,
                )
            )
        return ExtractionResult(
            **base,
            status="ok",
            states_no_plans=parsed.states_no_plans,
            n_plans=len(records),
            problems=problems,
            evidence=[p.evidence for p in parsed.plans],
            plans=records,
        )
