"""Configuration: one optional config.toml, sensible defaults for everything."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class RetryConfig:
    max_attempts: int = 5
    base_delay_s: float = 30.0
    max_delay_s: float = 3600.0

    def delay_for(self, attempts: int) -> float:
        """Backoff before retry number `attempts` (1-based): base, 2*base, 4*base ... capped."""
        return min(self.max_delay_s, self.base_delay_s * (2 ** (attempts - 1)))


@dataclass(frozen=True)
class Config:
    data_dir: Path
    retry: RetryConfig = field(default_factory=RetryConfig)
    code_prefix: str = "BM"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "state.db"

    @property
    def work_dir(self) -> Path:
        return self.data_dir / "work"

    @property
    def fake_dir(self) -> Path:
        return self.data_dir / "fake"


def default_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    return Path(base) / "ShiurPipeline" if base else Path.home() / ".shiur"


def load_config(config_path: Path | None = None, data_dir: Path | None = None) -> Config:
    raw: dict = {}
    if config_path is not None:
        with open(config_path, "rb") as f:
            raw = tomllib.load(f)
    paths = raw.get("paths", {})
    retry = raw.get("retry", {})
    chosen_dir = data_dir or (Path(paths["data_dir"]) if "data_dir" in paths else default_data_dir())
    return Config(
        data_dir=chosen_dir,
        retry=RetryConfig(
            max_attempts=int(retry.get("max_attempts", 5)),
            base_delay_s=float(retry.get("base_delay_s", 30)),
            max_delay_s=float(retry.get("max_delay_s", 3600)),
        ),
        code_prefix=str(raw.get("lessons", {}).get("code_prefix", "BM")),
    )
