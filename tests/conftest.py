import pytest

from shiur.config import Config, RetryConfig
from shiur.context import build_fake_context


class FakeClock:
    def __init__(self, start: float = 1_800_000_000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def cfg(tmp_path) -> Config:
    return Config(
        data_dir=tmp_path / "data",
        retry=RetryConfig(max_attempts=3, base_delay_s=10, max_delay_s=100),
    )


@pytest.fixture
def ctx(cfg, clock):
    context = build_fake_context(cfg, clock=clock)
    yield context
    context.db.close()
