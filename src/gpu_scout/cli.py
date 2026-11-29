"""CLI and stdio entry point. Demo and inspection output is explicit JSON."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import tomllib
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import SecretStr, ValidationError

from gpu_scout.broker import Broker
from gpu_scout.errors import ToolError
from gpu_scout.estimator import estimate
from gpu_scout.logging_config import configure_logging
from gpu_scout.models import (
    ArtifactRequest,
    CommandRequest,
    QuoteRequest,
    RentRequest,
    SurveyRequest,
    Workload,
)
from gpu_scout.providers.base import GPUProvider
from gpu_scout.providers.docker import DockerCLI, DockerSettings, OwnedDockerProvider
from gpu_scout.providers.endpoints import OpenRouterCatalog
from gpu_scout.providers.http import ProviderHTTP
from gpu_scout.providers.markets import RunpodMarket, VastMarket
from gpu_scout.providers.mock import MockProvider
from gpu_scout.server import create_server
from gpu_scout.store import Store


def secret(name: str) -> SecretStr | None:
    value = os.environ.get(name)
    if not value:
        return None
    if any(not 33 <= ord(char) <= 126 for char in value):
        raise ToolError(f"{name} must contain a valid API token")
    return SecretStr(value)


def make_broker(state_dir: Path) -> Broker:
    store = Store(state_dir / "ledger.sqlite3", Decimal("10.00"))
    providers: list[GPUProvider] = []
    if key := secret("RUNPOD_API_KEY"):
        providers.append(RunpodMarket(ProviderHTTP(key)))
    if key := secret("VAST_API_KEY"):
        providers.append(VastMarket(ProviderHTTP(key)))
    docker_profile = os.environ.get("GPU_SCOUT_DOCKER_PROFILE")
    if docker_profile:
        try:
            with Path(docker_profile).open("rb") as source:
                settings = DockerSettings.model_validate(tomllib.load(source))
        except (OSError, ValidationError, ValueError):
            raise ToolError("Invalid operator-owned GPU profile. Check the example TOML.") from None
        providers.append(OwnedDockerProvider(settings, store, DockerCLI(settings.context)))
    return Broker(store, providers or [MockProvider()], allow_paid=bool(docker_profile))


async def demo() -> dict[str, object]:
    with TemporaryDirectory(prefix="gpu-scout-demo-") as directory:
        root = Path(directory)
        provider = MockProvider()
        broker = Broker(Store(root / "ledger.sqlite3", Decimal("10.00")), [provider])
        workload = Workload(
            kind="llm_inference",
            parameters_billion=7.0,
            quantization="int4",
            checkpoint_gb=40.0,
            output_gb=0.001,
            reference_runtime_minutes=10.0,
        )
        sizing = estimate(workload)
        survey = await broker.survey(SurveyRequest(workload=workload, min_vram_gib=24.0))
        best = survey.offers[0].offer
        quote_request = QuoteRequest(
            provider=best.provider,
            offer_id=best.offer_id,
            workload=workload,
            ttl_minutes=30,
            max_spend_usd=Decimal("2.00"),
        )
        try:
            await broker.quote(quote_request.model_copy(update={"max_spend_usd": Decimal("0.10")}))
        except ToolError as exc:
            rejected = {"max_spend_usd": "0.10", "error": str(exc), "creates": provider.creates}
        else:
            raise RuntimeError("Demo budget gate unexpectedly permitted the quote")
        quote = await broker.quote(quote_request)
        rent_request = RentRequest(quote_id=quote.quote_id, idempotency_key="demo")
        lease = await broker.rent(rent_request)
        duplicate = await broker.rent(rent_request)
        if lease != duplicate or provider.creates != 1:
            raise RuntimeError("Demo rental retry created a second lease")
        try:
            result = await broker.run(
                CommandRequest(
                    lease_id=lease.lease_id,
                    argv=["python", "job.py"],
                    terminate_on_completion=False,
                )
            )
            artifact = await broker.sync(
                ArtifactRequest(
                    lease_id=lease.lease_id,
                    direction="download",
                    local_path="result.txt",
                    remote_path=f"/workspace/gpu-scout/{lease.lease_id}/result.txt",
                ),
                root,
            )
        finally:
            await broker.terminate(lease.lease_id)
        if hashlib.sha256((root / "result.txt").read_bytes()).hexdigest() != artifact.sha256:
            raise RuntimeError("Demo artifact digest did not match downloaded bytes")
        ttl_quote = await broker.quote(quote_request)
        ttl_lease = await broker.rent(
            RentRequest(quote_id=ttl_quote.quote_id, idempotency_key="ttl")
        )
        restarted = Broker(
            Store(broker.store.path, broker.store.limit),
            [provider],
            clock=lambda: ttl_lease.deadline + timedelta(seconds=1),
        )
        reaped = await restarted.reap()
        if reaped.terminated != [ttl_lease.lease_id] or provider.resources:
            raise RuntimeError("Demo could not confirm expired lease cleanup")
        return {
            "simulation": True,
            "sizing": sizing.model_dump(mode="json"),
            "market": survey.model_dump(mode="json"),
            "quote": quote.model_dump(mode="json"),
            "execution": result.model_dump(mode="json"),
            "artifact": artifact.model_dump(mode="json"),
            "rejected_budget": rejected,
            "retry_reused_lease": lease.lease_id == duplicate.lease_id,
            "reaper": reaped.model_dump(mode="json"),
            "ledger": broker.list_leases().model_dump(mode="json"),
            "actual_spend_usd": "0.00",
        }


def main() -> None:
    parser = argparse.ArgumentParser(description="GPU Scout: budget-guarded agent compute")
    parser.add_argument("--state-dir", type=Path, default=Path.cwd() / ".gpu-scout")
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("serve", help="Run MCP over stdio (default)")
    commands.add_parser("demo", help="Run a free offline lifecycle in a temporary ledger")
    commands.add_parser("leases", help="Inspect active and terminated leases")
    audit = commands.add_parser("audit", help="Show the latest lease ledger events")
    audit.add_argument("--limit", type=int, choices=range(1, 1001), default=50, metavar="1..1000")
    commands.add_parser("reap", help="Reconcile and terminate expired resources")
    approve = commands.add_parser("approve", help="Operator-only approval of one bounded quote")
    approve.add_argument("quote_id")
    args = parser.parse_args()
    configure_logging()
    try:
        if args.command == "demo":
            sys.stdout.write(json.dumps(asyncio.run(demo()), indent=2) + "\n")
            return
        broker = make_broker(args.state_dir)
        if args.command == "leases":
            sys.stdout.write(broker.list_leases().model_dump_json(indent=2) + "\n")
        elif args.command == "audit":
            sys.stdout.write(broker.store.audit_log(args.limit).model_dump_json(indent=2) + "\n")
        elif args.command == "reap":
            sys.stdout.write(asyncio.run(broker.reap()).model_dump_json(indent=2) + "\n")
        elif args.command == "approve":
            quote = broker.store.quote(args.quote_id)
            sys.stdout.write(quote.model_dump_json(indent=2) + "\n")
            if not sys.stdin.isatty():
                raise ToolError("Approval requires an interactive operator terminal")
            sys.stderr.write(f"Type APPROVE {quote.quote_id} to authorize this exact quote: ")
            sys.stderr.flush()
            if sys.stdin.readline().strip() != f"APPROVE {quote.quote_id}":
                raise ToolError("Approval cancelled")
            broker.store.approve_quote(args.quote_id, datetime.now(UTC))
            sys.stdout.write("Quote approved. Codex paid-tool approval is still required.\n")
        else:
            openrouter_key = secret("OPENROUTER_API_KEY")
            endpoints = (
                OpenRouterCatalog(ProviderHTTP(openrouter_key))
                if openrouter_key or os.environ.get("GPU_SCOUT_OPENROUTER_PUBLIC") == "1"
                else None
            )
            create_server(broker, args.workspace, endpoints).run(transport="stdio")
    except (ToolError, ValueError) as exc:
        sys.stderr.write(f"GPU Scout: {exc}\n")
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
