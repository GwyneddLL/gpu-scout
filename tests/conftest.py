from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from gpu_scout.broker import Broker
from gpu_scout.models import Workload
from gpu_scout.providers.mock import MockProvider
from gpu_scout.store import Store


@pytest.fixture
def workload() -> Workload:
    return Workload(
        kind="llm_inference",
        parameters_billion=7.0,
        quantization="int4",
        checkpoint_gb=40.0,
        output_gb=0.01,
        reference_runtime_minutes=10.0,
    )


@pytest.fixture
def provider() -> MockProvider:
    return MockProvider()


@pytest.fixture
def broker(tmp_path: Path, provider: MockProvider) -> Broker:
    return Broker(Store(tmp_path / "state" / "ledger.sqlite3", Decimal("10")), [provider])


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime.now(UTC)

    def __call__(self) -> datetime:
        return self.now
