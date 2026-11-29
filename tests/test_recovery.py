import asyncio
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from gpu_scout.broker import Broker
from gpu_scout.errors import ToolError
from gpu_scout.models import Quote, QuoteRequest, RentRequest, Workload
from gpu_scout.providers.base import Provisioned, Reconciliation
from gpu_scout.providers.mock import MockProvider
from gpu_scout.store import Store


class DelayedProvider(MockProvider):
    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def provision(self, quote: Quote, client_token: str, deadline: datetime) -> Provisioned:
        self.started.set()
        await self.release.wait()
        return await super().provision(quote, client_token, deadline)


async def plan(broker: Broker, workload: Workload) -> Quote:
    return await broker.quote(
        QuoteRequest(
            provider="mock",
            offer_id="fast-4090",
            workload=workload,
            ttl_minutes=30,
            max_spend_usd=Decimal("2"),
        )
    )


async def test_cleanup_fences_delayed_create_across_processes(
    tmp_path: Path,
    workload: Workload,
) -> None:
    provider = DelayedProvider()
    a = Broker(Store(tmp_path / "ledger.sqlite3", Decimal("10")), [provider])
    b = Broker(Store(a.store.path, a.store.limit), [provider])
    quote = await plan(a, workload)
    task = asyncio.create_task(a.rent(RentRequest(quote_id=quote.quote_id, idempotency_key="race")))
    await provider.started.wait()
    lease = b.list_leases().leases[0]
    assert (await b.terminate(lease.lease_id)).state == "terminated"
    provider.release.set()
    with pytest.raises(ToolError):
        await task
    assert not provider.resources
    assert a.store.get(lease.lease_id).state == "terminated"


async def test_unfenced_absence_is_never_treated_as_destroyed(
    tmp_path: Path,
    workload: Workload,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = DelayedProvider()
    broker = Broker(Store(tmp_path / "ledger.sqlite3", Decimal("10")), [provider])
    quote = await plan(broker, workload)
    task = asyncio.create_task(
        broker.rent(RentRequest(quote_id=quote.quote_id, idempotency_key="unfenced"))
    )
    await provider.started.wait()
    lease = broker.list_leases().leases[0]
    other = Broker(Store(broker.store.path, broker.store.limit), [provider])

    async def absent(client_token: str) -> Reconciliation:
        return Reconciliation(resource=None, definitive=True, creation_fenced=False)

    monkeypatch.setattr(provider, "reconcile", absent)
    with pytest.raises(ToolError, match="still uncertain"):
        await other.terminate(lease.lease_id)
    assert other.store.get(lease.lease_id).state == "provisioning"
    provider.release.set()
    created = await task
    assert created.state == "active"
    await broker.terminate(created.lease_id)


async def test_malformed_adapter_response_cannot_poison_ledger(
    broker: Broker,
    provider: MockProvider,
    workload: Workload,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = provider.provision

    async def malformed(quote: Quote, client_token: str, deadline: datetime) -> Provisioned:
        resource = await original(quote, client_token, deadline)
        return resource.model_copy(update={"resource_id": "bad/id"})

    monkeypatch.setattr(provider, "provision", malformed)
    quote = await plan(broker, workload)
    with pytest.raises(ToolError, match="uncertain"):
        await broker.rent(RentRequest(quote_id=quote.quote_id, idempotency_key="malformed"))
    lease = broker.list_leases().leases[0]
    assert lease.state == "uncertain" and lease.provider_resource_id is None
    assert (await broker.reap()).terminated == [lease.lease_id]
    assert not provider.resources


def test_naive_deadline_rejected() -> None:
    with pytest.raises(ValidationError, match="timezone"):
        Provisioned(resource_id="bad-time", enforced_deadline=datetime(2026, 1, 1))


async def test_provider_deadline_mismatch_immediately_terminates(
    broker: Broker,
    provider: MockProvider,
    workload: Workload,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = provider.provision

    async def too_late(quote: Quote, client_token: str, deadline: datetime) -> Provisioned:
        resource = await original(quote, client_token, deadline)
        return resource.model_copy(update={"enforced_deadline": deadline + timedelta(minutes=1)})

    monkeypatch.setattr(provider, "provision", too_late)
    quote = await plan(broker, workload)
    with pytest.raises(ToolError, match="deadline"):
        await broker.rent(RentRequest(quote_id=quote.quote_id, idempotency_key="deadline"))
    assert broker.list_leases().leases[0].state == "terminated"
    assert not provider.resources


async def test_task_cancellation_retains_recoverable_lease(
    tmp_path: Path, workload: Workload
) -> None:
    provider = DelayedProvider()
    broker = Broker(Store(tmp_path / "ledger.sqlite3", Decimal("10")), [provider])
    quote = await plan(broker, workload)
    task = asyncio.create_task(
        broker.rent(RentRequest(quote_id=quote.quote_id, idempotency_key="cancelled"))
    )
    await provider.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert broker.list_leases().leases[0].state == "uncertain"
    assert (await broker.reap()).unresolved == []
