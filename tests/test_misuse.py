import asyncio
import os
from decimal import Decimal
from pathlib import Path

import pytest
from mcp import Client
from test_broker import rent

from gpu_scout.broker import Broker
from gpu_scout.errors import ToolError
from gpu_scout.models import CommandRequest, CommandResult, Lease, Workload
from gpu_scout.paths import local_artifact
from gpu_scout.providers.mock import MockProvider
from gpu_scout.server import create_server
from gpu_scout.store import Store


def test_cannot_raise_ledger_budget_with_a_second_process(tmp_path: Path) -> None:
    path = tmp_path / "ledger.sqlite3"
    Store(path, Decimal("1.0"))
    assert Store(path, Decimal("1.00")).limit == 1
    with pytest.raises(ToolError, match="conflicts"):
        Store(path, Decimal("1000"))


@pytest.mark.parametrize(
    "filename", ["account.sqlite3-shm", "account.sqlite3-wal", "backup.db-wal"]
)
def test_ledger_sidecars_are_ineligible_inputs(tmp_path: Path, filename: str) -> None:
    (tmp_path / filename).write_bytes(b"private")
    with pytest.raises(ToolError, match="Sensitive"):
        local_artifact(tmp_path, filename, download=False)


def test_hardlink_cannot_bypass_secret_filename_checks(tmp_path: Path) -> None:
    secret = tmp_path / ".env"
    secret.write_bytes(b"private")
    os.link(secret, tmp_path / "innocent.txt")
    with pytest.raises(ToolError, match="Hard-linked"):
        local_artifact(tmp_path, "innocent.txt", download=False)


@pytest.mark.parametrize("failure", ["nonzero", "exception", "timeout"])
async def test_command_failures_clean_up_even_when_success_would_keep_lease(
    broker: Broker,
    provider: MockProvider,
    workload: Workload,
    failure: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lease = await rent(broker, workload)

    async def broken(lease: Lease, argv: list[str], timeout_seconds: int) -> CommandResult:
        if failure == "nonzero":
            return CommandResult(
                lease_id=lease.lease_id,
                exit_code=1,
                stdout="",
                stderr="mock failure",
                truncated=False,
                simulation=True,
            )
        if failure == "timeout":
            raise TimeoutError("never return secret provider details")
        raise ValueError("never return secret provider details")

    monkeypatch.setattr(provider, "run", broken)
    request = CommandRequest(lease_id=lease.lease_id, argv=["test"], terminate_on_completion=False)
    if failure == "nonzero":
        assert (await broker.run(request)).exit_code == 1
    else:
        with pytest.raises(ToolError, match="cleanup was requested"):
            await broker.run(request)
    assert broker.store.get(lease.lease_id).state == "terminated"
    assert not provider.resources


async def test_malformed_request_does_not_reflect_values_or_keys(
    broker: Broker,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sensitive = "fixture-credential-should-not-echo"
    caplog.set_level("INFO")
    async with Client(create_server(broker, tmp_path)) as client:
        for request in [sensitive, {"source": {sensitive: sensitive}}]:
            outcome = await client.call_tool("estimate_resources", {"request": request})
            assert outcome.is_error
            assert sensitive not in outcome.model_dump_json()
    assert sensitive not in caplog.text


async def test_audit_is_ordered_and_records_lifecycle_without_command_content(
    broker: Broker,
    workload: Workload,
) -> None:
    lease = await rent(broker, workload)
    await broker.run(CommandRequest(lease_id=lease.lease_id, argv=["private-task-argument"]))
    record = broker.store.audit_log(limit=4)
    assert [event.event for event in record.events] == [
        "command_finished",
        "termination_confirmed",
        "termination_requested",
        "command_started",
    ]
    assert all(event.lease_id == lease.lease_id for event in record.events)
    assert "private-task-argument" not in broker.store.audit_log().model_dump_json()


async def test_same_lease_cannot_run_two_commands_from_separate_brokers(
    broker: Broker,
    provider: MockProvider,
    workload: Workload,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lease = await rent(broker, workload)
    original = provider.run
    started = asyncio.Event()
    finish = asyncio.Event()

    async def delayed(lease: Lease, argv: list[str], timeout_seconds: int) -> CommandResult:
        started.set()
        await finish.wait()
        return await original(lease, argv, timeout_seconds)

    monkeypatch.setattr(provider, "run", delayed)
    request = CommandRequest(lease_id=lease.lease_id, argv=["python", "work.py"])
    first = asyncio.create_task(broker.run(request))
    await started.wait()
    try:
        other = Broker(Store(broker.store.path, broker.store.limit), [provider])
        with pytest.raises(ToolError, match="already running"):
            await other.run(request)
        assert broker.store.get(lease.lease_id).state == "active"
    finally:
        finish.set()
        await first
    assert broker.store.get(lease.lease_id).state == "terminated"
