import sys
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters
from test_broker import rent

from gpu_scout.broker import Broker
from gpu_scout.cli import demo
from gpu_scout.models import QuoteRequest, RentRequest, Workload
from gpu_scout.providers.mock import MockProvider
from gpu_scout.server import create_server

TOOLS = {
    "estimate_resources",
    "survey_compute",
    "quote_gpu",
    "rent_gpu",
    "sync_artifacts",
    "run_remote_cmd",
    "terminate_gpu",
    "list_leases",
    "reap_expired_leases",
    "route_llm_endpoint",
    "render_blender_frame",
}


async def test_sdk_structured_tools_and_errors(broker: Broker, tmp_path: Path) -> None:
    server = create_server(broker, tmp_path)
    async with Client(server) as client:
        listed = await client.list_tools()
        assert {tool.name for tool in listed.tools} == TOOLS
        assert all(tool.output_schema for tool in listed.tools)
        result = await client.call_tool("list_leases")
        assert not result.is_error
        assert result.structured_content["leases"] == []
        invalid = await client.call_tool(
            "rent_gpu", {"request": {"quote_id": "missing", "idempotency_key": "test"}}
        )
        assert invalid.is_error


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_real_stdio_subprocess_protocol(
    tmp_path: Path, mode: str, workload: Workload
) -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "gpu_scout.cli",
            "--state-dir",
            str(tmp_path / "state"),
            "serve",
        ],
    )
    async with Client(params, mode=mode) as client:
        listed = await client.list_tools()
        assert {tool.name for tool in listed.tools} == TOOLS
        result = await client.call_tool(
            "estimate_resources",
            {
                "request": {"workload": workload.model_dump(mode="json")},
            },
        )
        assert not result.is_error
        assert result.structured_content["recommended_vram_gib"] > 0
        invalid = await client.call_tool(
            "estimate_resources",
            {
                "request": {
                    "workload": {
                        "kind": "blender",
                        "measured_peak_vram_gib": -1,
                    }
                }
            },
        )
        assert invalid.is_error


async def test_demo_is_free_and_cleans_up() -> None:
    result = await demo()
    assert result["actual_spend_usd"] == "0.00"
    assert len(result["ledger"]["leases"]) == 2
    assert all(lease["state"] == "terminated" for lease in result["ledger"]["leases"])
    assert result["rejected_budget"]["creates"] == 0
    assert result["retry_reused_lease"] is True
    assert len(result["reaper"]["terminated"]) == 1


async def test_server_lifespan_cleans_expired_lease_without_tool_call(
    broker: Broker,
    provider: MockProvider,
    tmp_path: Path,
    workload: Workload,
) -> None:
    quote = await broker.quote(
        QuoteRequest(
            provider="mock",
            offer_id="fast-4090",
            workload=workload,
            ttl_minutes=30,
            max_spend_usd=Decimal("2.00"),
        )
    )
    lease = await broker.rent(RentRequest(quote_id=quote.quote_id, idempotency_key="stale"))
    broker.clock = lambda: lease.deadline + timedelta(seconds=1)
    async with Client(create_server(broker, tmp_path)) as client:
        await client.list_tools()
        assert broker.store.get(lease.lease_id).state == "terminated"
        assert not provider.resources


async def test_command_progress_reaches_legacy_client(
    broker: Broker,
    tmp_path: Path,
    workload: Workload,
) -> None:
    lease = await rent(broker, workload)
    chunks = []

    async def progress(value: float, total: float | None, message: str | None) -> None:
        chunks.append(message)

    async with Client(create_server(broker, tmp_path), mode="legacy") as client:
        result = await client.call_tool(
            "run_remote_cmd",
            {
                "request": {"lease_id": lease.lease_id, "argv": ["python", "job.py"]},
            },
            progress_callback=progress,
        )
    assert not result.is_error
    assert chunks and chunks[0].startswith("stdout: SIMULATION:")


async def test_mcp_lifecycle_and_decimal_wire_contract(
    broker: Broker,
    tmp_path: Path,
    workload: Workload,
) -> None:
    async with Client(create_server(broker, tmp_path)) as client:
        quote = await client.call_tool(
            "quote_gpu",
            {
                "request": {
                    "provider": "mock",
                    "offer_id": "fast-4090",
                    "workload": workload.model_dump(mode="json"),
                    "ttl_minutes": 30,
                    "max_spend_usd": "2.00",
                }
            },
        )
        assert not quote.is_error
        rented = await client.call_tool(
            "rent_gpu",
            {
                "request": {
                    "quote_id": quote.structured_content["quote_id"],
                    "idempotency_key": "mcp-lifecycle",
                }
            },
        )
        assert not rented.is_error
        lease_id = rented.structured_content["lease_id"]
        executed = await client.call_tool(
            "run_remote_cmd",
            {
                "request": {
                    "lease_id": lease_id,
                    "argv": ["python", "job.py"],
                }
            },
        )
        assert not executed.is_error and executed.structured_content["simulation"]
        leases = await client.call_tool("list_leases")
        assert leases.structured_content["leases"][0]["state"] == "terminated"
        route = await client.call_tool(
            "route_llm_endpoint",
            {
                "request": {
                    "model": "mock-llm",
                    "input_tokens": 10,
                    "max_output_tokens": 20,
                    "max_spend_usd": "0.10",
                }
            },
        )
        assert not route.is_error and route.structured_content["simulation"]
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        assert tools["rent_gpu"].annotations.destructive_hint
        assert not tools["estimate_resources"].annotations.open_world_hint
        assert not tools["quote_gpu"].annotations.read_only_hint
