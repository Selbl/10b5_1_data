"""Runtime settings, read from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    user_agent: str | None
    max_rps: float

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def warehouse(self) -> Path:
        return self.data_dir / "warehouse.duckdb"


def load_settings() -> Settings:
    return Settings(
        data_dir=Path(os.environ.get("TENB51_DATA_DIR", "data")),
        # SEC requires a declared User-Agent: "Name contact@example.com"
        user_agent=os.environ.get("TENB51_USER_AGENT") or os.environ.get("SEC_USER_AGENT"),
        max_rps=float(os.environ.get("TENB51_MAX_RPS", "8")),
    )
