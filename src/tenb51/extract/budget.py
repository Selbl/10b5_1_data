"""A hard cap on what a paid run spends, counted from the tokens the API reports as billed.

The runner asks the budget before each batch how many more requests it may send. A request
is counted at its worst case until its result comes back: every input token billed at the
cache-write rate (the dearest input rate) and an answer that uses all of ``max_tokens``.
Once a batch ends, its worst case is replaced by what the API says it billed. So the money
spent can only pass the cap if the prices in ``pricing.py`` are out of date, which is why a
spend limit in the Claude Console is the second guard.

Every finished batch is also written to a ledger (a table in the local answer cache), so
``10b5 backfill spent`` can show what all runs have cost.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from tenb51.extract.pricing import BATCH_DISCOUNT, PRICES

# Claude's tokenizer gives about one token per 3 characters of this English text. Two
# characters a token, plus a fixed allowance for the structured-output scaffolding the API
# adds, is a safe upper bound.
WORST_CHARS_PER_TOKEN = 2.0
OVERHEAD_TOKENS = 1000


class BudgetError(RuntimeError):
    """The run cannot be priced, so it is not started."""


@dataclass
class Usage:
    """Billed tokens, as the API reports them in ``message.usage``."""

    input: int = 0  # uncached input
    cache_write: int = 0
    cache_read: int = 0
    output: int = 0  # thinking included
    requests: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            self.input + other.input,
            self.cache_write + other.cache_write,
            self.cache_read + other.cache_read,
            self.output + other.output,
            self.requests + other.requests,
        )

    def __sub__(self, other: Usage) -> Usage:
        return Usage(
            self.input - other.input,
            self.cache_write - other.cache_write,
            self.cache_read - other.cache_read,
            self.output - other.output,
            self.requests - other.requests,
        )

    @classmethod
    def from_api(cls, usage: object) -> Usage:
        def get(k: str) -> int:
            return int(getattr(usage, k, 0) or 0)

        return cls(
            get("input_tokens"),
            get("cache_creation_input_tokens"),
            get("cache_read_input_tokens"),
            get("output_tokens"),
            1,
        )


def usage_cost(model: str, u: Usage, *, batch: bool) -> float:
    """USD for billed tokens at the published prices."""
    p = PRICES[model]
    scale = (BATCH_DISCOUNT if batch else 1.0) / 1e6
    inp = (u.input + u.cache_write * p.cache_write + u.cache_read * p.cache_read) * p.input
    return (inp + u.output * p.output) * scale


class Budget:
    """Spending cap for one run of one model."""

    def __init__(
        self,
        model: str,
        cap_usd: float,
        *,
        batch: bool,
        max_output_tokens: int,
        ledger: Ledger | None = None,
    ) -> None:
        if model not in PRICES:
            raise BudgetError(f"no price for {model}; add it to tenb51/extract/pricing.py")
        if cap_usd <= 0:
            raise BudgetError("the spending cap must be above $0")
        self.model = model
        self.cap_usd = float(cap_usd)
        self.batch = batch
        self.max_output_tokens = max_output_tokens
        self.ledger = ledger
        self.spent_usd = 0.0
        self.billed = Usage()
        self.capped = False  # True once a request was held back because of the cap

    @property
    def remaining_usd(self) -> float:
        return max(0.0, self.cap_usd - self.spent_usd)

    def worst_case(self, system_chars: int, user_chars: int) -> float:
        """The most one request could be billed."""
        tokens = int((system_chars + user_chars) / WORST_CHARS_PER_TOKEN) + OVERHEAD_TOKENS
        return usage_cost(
            self.model, Usage(cache_write=tokens, output=self.max_output_tokens), batch=self.batch
        )

    def affordable(self, worst_cases: list[float], limit: int) -> int:
        """How many of the next requests (in order) fit in what is left of the cap."""
        room, n = self.remaining_usd, 0
        for w in worst_cases[:limit]:
            if w > room:
                break
            room -= w
            n += 1
        if n < min(limit, len(worst_cases)):
            self.capped = True
        return n

    def charge(self, usage: Usage, *, batch_id: str | None = None) -> float:
        """Record what a finished batch (or call) was billed. Returns its cost in USD."""
        usd = usage_cost(self.model, usage, batch=self.batch)
        self.spent_usd += usd
        self.billed = self.billed + usage
        if self.ledger is not None:
            self.ledger.add(self.model, usage, usd, batch=self.batch, batch_id=batch_id)
        return usd

    def charge_unknown(self, worst_usd: float, *, batch_id: str | None = None) -> None:
        """A chunk failed after it was sent, so what it cost is unknown: count its worst case."""
        self.spent_usd += worst_usd
        if self.ledger is not None:
            self.ledger.add(
                self.model,
                Usage(),
                worst_usd,
                batch=self.batch,
                batch_id=batch_id,
                note="worst case: results lost",
            )

    def describe(self) -> str:
        b = self.billed
        return (
            f"{self.model}: spent ${self.spent_usd:,.4f} of the ${self.cap_usd:,.2f} cap on "
            f"{b.requests:,} billed requests ({b.input:,} input, {b.cache_write:,} cache-write, "
            f"{b.cache_read:,} cache-read, {b.output:,} output tokens)"
        )


class Ledger:
    """What every paid batch has cost, kept next to the answer cache."""

    def __init__(self, path: str | Path | None) -> None:
        self.path = str(path) if path else ":memory:"
        if path:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS llm_spend (at TEXT NOT NULL, model TEXT NOT NULL, "
            "batch_id TEXT, batch INTEGER NOT NULL, requests INTEGER, input_tokens INTEGER, "
            "cache_write_tokens INTEGER, cache_read_tokens INTEGER, output_tokens INTEGER, "
            "usd REAL NOT NULL, prices TEXT, note TEXT)"
        )

    def add(
        self, model: str, u: Usage, usd: float, *, batch: bool, batch_id: str | None, note: str | None = None
    ) -> None:
        p = PRICES[model]
        self._db.execute(
            "INSERT INTO llm_spend VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                datetime.now(UTC).isoformat(),
                model,
                batch_id,
                int(batch),
                u.requests,
                u.input,
                u.cache_write,
                u.cache_read,
                u.output,
                usd,
                json.dumps(p.__dict__),
                note,
            ),
        )
        self._db.commit()

    def totals(self) -> list[tuple[str, int, float]]:
        """(model, billed requests, USD) for every model, dearest first."""
        return self._db.execute(
            "SELECT model, SUM(requests), SUM(usd) FROM llm_spend GROUP BY model ORDER BY 3 DESC"
        ).fetchall()

    def total_usd(self) -> float:
        return float(self._db.execute("SELECT COALESCE(SUM(usd), 0) FROM llm_spend").fetchone()[0])

    def close(self) -> None:
        self._db.close()
