"""Claude API prices and a cost estimate for a queue of passages. No API calls.

Prices are the published first-party rates, copied from
https://platform.claude.com/docs/en/about-claude/pricing on PRICES_AS_OF. Check that page
before relying on an estimate: prices change.
"""

from __future__ import annotations

from dataclasses import dataclass

PRICES_AS_OF = "2026-12-20"
PRICES_URL = "https://platform.claude.com/docs/en/about-claude/pricing"


@dataclass(frozen=True)
class Price:
    input: float  # USD per million tokens, standard (not batch)
    output: float
    cache_read: float  # multiplier on input for a cache hit
    cache_write: float = 1.25  # 5-minute cache write


PRICES: dict[str, Price] = {
    "claude-haiku-5-5": Price(0.10, 0.50, 0.10),  # prompts up to 100k tokens
    "claude-sonnet-5-5": Price(2.00, 10.00, 0.05),
    "claude-opus-5-5": Price(4.00, 20.00, 0.05),
    "claude-fable-5-2": Price(8.00, 40.00, 0.025),
}
BATCH_DISCOUNT = 0.5  # applies to every token, cache reads and writes included


@dataclass(frozen=True)
class Workload:
    """What a run sends. Tokens are per passage, except the shared system prompt."""

    passages: int
    system_tokens: int  # system prompt + output schema, the same for every request
    user_tokens: float  # mean passage prompt
    output_tokens: float  # mean answer, thinking included


def cost(model: str, w: Workload, *, batch: bool = True, cache_hit_rate: float = 0.0) -> float:
    """USD for the workload. cache_hit_rate is the share of requests that read the system
    prompt from the cache (best effort inside a batch); the rest write it."""
    p = PRICES[model]
    scale = (BATCH_DISCOUNT if batch else 1.0) / 1e6
    sys_mult = cache_hit_rate * p.cache_read + (1 - cache_hit_rate) * (
        p.cache_write if cache_hit_rate else 1.0
    )
    inp = w.passages * (w.system_tokens * sys_mult + w.user_tokens) * p.input
    out = w.passages * w.output_tokens * p.output
    return (inp + out) * scale
