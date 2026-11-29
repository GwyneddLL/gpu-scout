import asyncio
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from gpu_scout.broker import Broker
from gpu_scout.errors import ToolError
from gpu_scout.models import CommandRequest, QuoteRequest, RentRequest, SurveyRequest, Workload
from gpu_scout.providers.mock import MockProvider
from gpu_scout.store import Store


async def quote(broker: Broker, workload: Workload, *, cap: str = "2", ttl: int = 30):
    return await broker.quote(
        QuoteRequest(
            provider="mock",
            offer_id="fast-4090",
            workload=workload,
            ttl_minutes=ttl,
            max_spend_usd=Decimal(cap),
        )
    )


async def rent(broker: Broker, workload: Workload, key: str = "test"):
    plan = await quote(broker, workload)
    return await broker.rent(RentRequest(quote_id=plan.quote_id, idempotency_key=key))


async def test_complete_lifecycle(
    broker: Broker, provider: MockProvider, workload: Workload
) -> None:
    survey = await broker.survey(SurveyRequest(workload=workload, min_vram_gib=24.0))
    assert survey.offers[0].offer.offer_id == "fast-4090"
    lease = await rent(broker, workload)
    result = await broker.run(CommandRequest(lease_id=lease.lease_id, argv=["python", "job.py"]))
    assert result.simulation and result.exit_code == 0
    assert broker.store.get(lease.lease_id).state == "terminated"
    assert not provider.resources
    assert (await broker.terminate(lease.lease_id)).state == "terminated"
    assert provider.terminations == 1


@pytest.mark.parametrize(
    "cap,ttl,match",
    [
        ("0.01", 30, "Budget too small"),
        ("2", 1, "TTL cannot cover"),
    ],
)
async def test_quote_rejects_unsafe_budget_or_ttl(
    broker: Broker,
    provider: MockProvider,
    workload: Workload,
    cap: str,
    ttl: int,
    match: str,
) -> None:
    with pytest.raises(ToolError, match=match):
        await quote(broker, workload, cap=cap, ttl=ttl)
    assert provider.creates == 0


async def test_idempotency_is_exactly_once(
    broker: Broker,
    provider: MockProvider,
    workload: Workload,
) -> None:
    plan = await quote(broker, workload)
    request = RentRequest(quote_id=plan.quote_id, idempotency_key="same")
    a, b = await asyncio.gather(broker.rent(request), broker.rent(request))
    assert a == b
    assert provider.creates == 1
    with pytest.raises(ToolError, match="consumed"):
        await broker.rent(RentRequest(quote_id=plan.quote_id, idempotency_key="different"))
    new = await quote(broker, workload)
    with pytest.raises(ToolError, match="different quote"):
        await broker.rent(RentRequest(quote_id=new.quote_id, idempotency_key="same"))


async def test_budget_reservation_serializes_across_connections(
    tmp_path: Path,
    provider: MockProvider,
    workload: Workload,
) -> None:
    path = tmp_path / "ledger.sqlite3"
    a = Broker(Store(path, Decimal("1")), [provider])
    b = Broker(Store(path, Decimal("1")), [provider])
    qa, qb = await quote(a, workload), await quote(b, workload)
    results = await asyncio.gather(
        a.rent(RentRequest(quote_id=qa.quote_id, idempotency_key="a")),
        b.rent(RentRequest(quote_id=qb.quote_id, idempotency_key="b")),
        return_exceptions=True,
    )
    assert sum(isinstance(r, ToolError) for r in results) == 1
    assert provider.creates == 1


async def test_lost_create_response_is_reconciled_without_double_spend(
    broker: Broker,
    provider: MockProvider,
    workload: Workload,
) -> None:
    provider.fail_create = True
    plan = await quote(broker, workload)
    request = RentRequest(quote_id=plan.quote_id, idempotency_key="lost")
    with pytest.raises(ToolError, match="uncertain"):
        await broker.rent(request)
    lease = await broker.rent(request)
    assert lease.state == "uncertain"
    assert provider.creates == 1
    assert broker.list_leases().total_committed_usd > 0
    reaped = await broker.reap()
    assert reaped.terminated == [lease.lease_id]
    assert not provider.resources


async def test_expired_lease_survives_process_restart(
    broker: Broker,
    provider: MockProvider,
    workload: Workload,
) -> None:
    lease = await rent(broker, workload)
    restarted = Broker(
        Store(broker.store.path, broker.store.limit),
        [provider],
        clock=lambda: lease.deadline + timedelta(seconds=1),
    )
    result = await restarted.reap()
    assert result.terminated == [lease.lease_id]
    # Keep worst-case commitment until provider invoice settlement is implemented.
    assert restarted.list_leases().total_committed_usd == lease.reserved_usd


async def test_termination_failures_remain_visible_and_retryable(
    broker: Broker,
    provider: MockProvider,
    workload: Workload,
) -> None:
    lease = await rent(broker, workload)
    provider.fail_terminate = True
    with pytest.raises(ToolError, match="unconfirmed"):
        await broker.terminate(lease.lease_id)
    assert broker.store.get(lease.lease_id).state == "terminating"
    assert (await broker.reap()).unresolved == [lease.lease_id]
    provider.fail_terminate = False
    assert (await broker.reap()).terminated == [lease.lease_id]


async def test_quote_expiry_and_disabled_provider(broker: Broker, workload: Workload) -> None:
    plan = await quote(broker, workload)
    broker.clock = lambda: plan.expires_at + timedelta(seconds=1)
    with pytest.raises(ToolError, match="expired"):
        await broker.rent(RentRequest(quote_id=plan.quote_id, idempotency_key="expired"))
    with pytest.raises(ToolError, match="not enabled"):
        broker.provider("unknown")


@pytest.mark.parametrize(
    "field,value",
    [
        ("regions", ["us-east"]),
        ("required_compliance", ["soc2"]),
        ("gpu_count", 2),
        ("min_vram_gib", 1000.0),
        ("min_reliability", 1.0),
    ],
)
async def test_survey_filters(
    broker: Broker,
    workload: Workload,
    field: str,
    value: object,
) -> None:
    request = SurveyRequest.model_validate(
        {"workload": workload, "min_vram_gib": 24.0, field: value}
    )
    assert not (await broker.survey(request)).offers


async def test_command_timeout_must_fit_ttl(broker: Broker, workload: Workload) -> None:
    lease = await rent(broker, workload)
    with pytest.raises(ToolError, match="remaining lease TTL"):
        await broker.run(
            CommandRequest(lease_id=lease.lease_id, argv=["python"], timeout_seconds=3600)
        )
