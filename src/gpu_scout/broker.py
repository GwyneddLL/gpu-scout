"""Safety policy and lifecycle orchestration, independent of the MCP transport."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from gpu_scout.costing import job_cost, reserve_cost
from gpu_scout.errors import ToolError
from gpu_scout.estimator import estimate
from gpu_scout.models import (
    ArtifactRequest,
    ArtifactResult,
    CommandRequest,
    CommandResult,
    Lease,
    LeaseList,
    Offer,
    Quote,
    QuoteRequest,
    ReapResult,
    RentRequest,
    SurveyRequest,
    SurveyResult,
)
from gpu_scout.paths import local_artifact, remote_artifact
from gpu_scout.providers.base import CatalogProvider, GPUProvider, Provisioned, Reconciliation
from gpu_scout.providers.docker import ARTIFACT_LIMIT, OutputSink, OwnedDockerProvider
from gpu_scout.providers.mock import MockProvider
from gpu_scout.store import Store

logger = logging.getLogger(__name__)


def utcnow() -> datetime:
    return datetime.now(UTC)


class Broker:
    def __init__(
        self,
        store: Store,
        providers: list[GPUProvider],
        *,
        allow_paid: bool = False,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self.store = store
        self.providers = {p.name: p for p in providers}
        self.allow_paid = allow_paid
        self.clock = clock
        self._mutation_lock = asyncio.Lock()

    def provider(self, name: str) -> GPUProvider:
        provider = self.providers.get(name)
        if provider is None:
            raise ToolError("Provider is not enabled in operator configuration")
        return provider

    async def _offers(self, provider: GPUProvider, request: SurveyRequest) -> list[Offer]:
        async with asyncio.timeout(10):
            if isinstance(provider, CatalogProvider):
                return await provider.search(request)
            return await provider.survey(request.workload)

    async def survey(self, request: SurveyRequest) -> SurveyResult:
        providers = list(self.providers.values())
        results = await asyncio.gather(
            *(self._offers(p, request) for p in providers),
            return_exceptions=True,
        )
        offers = []
        unavailable = []
        now = self.clock()
        minimum = max(request.min_vram_gib, estimate(request.workload).recommended_vram_gib)
        for provider, result in zip(providers, results, strict=True):
            if isinstance(result, BaseException):
                # Raw HTTP errors can contain API keys, signed URLs or request content.
                logger.warning("Provider survey failed: %s", provider.name)
                unavailable.append(provider.name)
                continue
            for offer in result:
                if (
                    offer.provider != provider.name
                    or offer.simulation != provider.simulation
                    or not timedelta(0) <= now - offer.observed_at <= timedelta(minutes=5)
                ):
                    continue
                if (
                    offer.vram_gib < minimum
                    or offer.gpu_count != request.gpu_count
                    or (offer.reliability is None and not request.allow_unrated)
                    or (
                        offer.reliability is not None
                        and offer.reliability < request.min_reliability
                    )
                    or (request.regions and offer.region not in request.regions)
                    or not set(request.required_compliance).issubset(offer.compliance)
                ):
                    continue
                try:
                    offers.append(job_cost(offer, request.workload))
                except (ValueError, ArithmeticError):
                    continue
        offers.sort(key=lambda c: (c.total_job_usd, c.offer.provider, c.offer.offer_id))
        return SurveyResult(
            offers=offers[: request.limit],
            unavailable_providers=unavailable,
            simulation=all(p.simulation for p in providers),
        )

    async def quote(self, request: QuoteRequest) -> Quote:
        provider = self.provider(request.provider)
        if isinstance(provider, CatalogProvider):
            raise ToolError("This provider is survey-only. Choose an offer with a guarded lease.")
        try:
            async with asyncio.timeout(10):
                offers = await provider.survey(request.workload)
        except Exception:
            raise ToolError("Provider unavailable. Quote was not created.") from None
        offer = next((o for o in offers if o.offer_id == request.offer_id), None)
        if offer is None:
            raise ToolError("Offer unavailable; survey again")
        if offer.provider != provider.name or offer.simulation != provider.simulation:
            raise ToolError("Provider returned inconsistent offer identity")
        if not timedelta(0) <= self.clock() - offer.observed_at <= timedelta(minutes=5):
            raise ToolError("Offer is stale; survey again")
        if not offer.supports_enforced_deadline or not offer.bounded_billing:
            raise ToolError("Offer lacks verified deadline/billing bounds; rental is disabled")
        if offer.vram_gib < estimate(request.workload).recommended_vram_gib:
            raise ToolError("Insufficient per-GPU VRAM for the recommended sizing")
        cost = job_cost(offer, request.workload)
        expected_seconds = (
            cost.compute_seconds + cost.cold_start_seconds + (cost.output_transfer_seconds)
        )
        if expected_seconds > request.ttl_minutes * 60:
            raise ToolError("TTL cannot cover cold start, runtime and output transfer")
        reserved = reserve_cost(offer, request.workload, request.ttl_minutes)
        if reserved > request.max_spend_usd:
            raise ToolError(f"Budget too small: full TTL reservation requires USD {reserved}")
        quote = Quote(
            quote_id=uuid4().hex,
            cost=cost,
            workload=request.workload,
            ttl_minutes=request.ttl_minutes,
            max_spend_usd=request.max_spend_usd,
            reserved_usd=reserved,
            expires_at=self.clock() + timedelta(minutes=5),
            approval_required=not provider.simulation,
        )
        self.store.save_quote(quote)
        return quote

    async def rent(self, request: RentRequest) -> Lease:
        async with self._mutation_lock:
            quote = self.store.quote(request.quote_id)
            provider = self.provider(quote.cost.offer.provider)
            # The operator can disable a provider after approval without creating a resource.
            if provider.simulation != quote.cost.offer.simulation:
                raise ToolError("Provider mode changed; create a new quote")
            now = self.clock()
            lease = Lease(
                lease_id=uuid4().hex,
                quote_id=quote.quote_id,
                idempotency_key=request.idempotency_key,
                provider=provider.name,
                provider_resource_id=None,
                state="provisioning",
                created_at=now,
                deadline=now + timedelta(minutes=quote.ttl_minutes),
                reserved_usd=quote.reserved_usd,
                max_spend_usd=quote.max_spend_usd,
                hourly_rate_usd=quote.cost.offer.hourly_rate_usd,
                simulation=provider.simulation,
                provider_scope=quote.cost.offer.provider_scope,
            )
            lease, created = self.store.reserve(lease, now, self.allow_paid)
            if not created:
                return lease
            try:
                async with asyncio.timeout(60):
                    resource = await provider.provision(quote, lease.lease_id, lease.deadline)
                resource = Provisioned.model_validate_json(resource.model_dump_json())
                current = self.store.get(lease.lease_id)
                if current.state != "provisioning":
                    # Cleanup may have been requested by another process while POST was in flight.
                    current = self.store.transition(
                        current.model_copy(
                            update={
                                "provider_resource_id": resource.resource_id,
                                "state": "terminating",
                                "termination_reason": "late_create_response",
                            }
                        ),
                        current.state,
                        "late_create_cleanup",
                    )
                    await self._terminate(current, "late_create_response")
                    raise ToolError("Late provisioning response was reconciled and terminated")
                lease = self.store.transition(
                    lease.model_copy(
                        update={
                            "provider_resource_id": resource.resource_id,
                            "state": "active",
                        }
                    ),
                    "provisioning",
                    "resource_created",
                )
                if resource.enforced_deadline > lease.deadline or lease.deadline <= self.clock():
                    await self._terminate(lease, "deadline_verification_failed")
                    raise ToolError("Provider did not satisfy deadline; cleanup was requested")
                return lease
            except (Exception, asyncio.CancelledError) as exc:
                current = self.store.get(lease.lease_id)
                if current.state == "provisioning":
                    self.store.transition(
                        current.model_copy(update={"state": "uncertain"}),
                        "provisioning",
                        "provisioning_outcome_uncertain",
                    )
                if isinstance(exc, asyncio.CancelledError):
                    raise
                if isinstance(exc, ToolError):
                    raise
                raise ToolError(
                    "Provisioning outcome uncertain; reservation retained. "
                    f"Inspect lease {lease.lease_id} and run the reaper. "
                    "Do not retry with a new key."
                ) from exc

    async def _terminate(self, lease: Lease, reason: str) -> Lease:
        if lease.state == "terminated":
            return lease
        provider = self.provider(lease.provider)
        if lease.provider_resource_id is None:
            try:
                async with asyncio.timeout(15):
                    found = await provider.reconcile(lease.lease_id)
                found = Reconciliation.model_validate_json(found.model_dump_json())
            except Exception as exc:
                raise ToolError("Reconciliation unavailable; reservation retained") from exc
            if found.resource is None and (not found.definitive or not found.creation_fenced):
                raise ToolError("Resource outcome still uncertain; reservation retained")
            lease = self.store.transition(
                lease.model_copy(
                    update={
                        "provider_resource_id": found.resource.resource_id
                        if found.resource
                        else None,
                        "state": "terminating",
                        "termination_reason": reason,
                    }
                ),
                lease.state,
                "termination_requested",
            )
        elif lease.state != "terminating":
            lease = self.store.transition(
                lease.model_copy(
                    update={
                        "state": "terminating",
                        "termination_reason": reason,
                    }
                ),
                lease.state,
                "termination_requested",
            )
        if lease.provider_resource_id:
            try:
                async with asyncio.timeout(15):
                    confirmed = await provider.terminate(lease.provider_resource_id)
            except Exception as exc:
                raise ToolError(
                    "Termination unconfirmed; reaper will retry; reservation retained"
                ) from exc
            if not confirmed:
                raise ToolError("Termination unconfirmed; reaper will retry; reservation retained")
        return self.store.transition(
            lease.model_copy(update={"state": "terminated"}), "terminating", "termination_confirmed"
        )

    async def terminate(self, lease_id: str, reason: str = "user_requested") -> Lease:
        async with self._mutation_lock:
            return await self._terminate(self.store.get(lease_id), reason)

    def list_leases(self) -> LeaseList:
        leases = self.store.leases()
        return LeaseList(
            leases=leases,
            total_committed_usd=sum((lease.reserved_usd for lease in leases), Decimal("0")),
            commitment_limit_usd=self.store.limit,
        )

    async def reap(self) -> ReapResult:
        terminated = []
        unresolved = []
        for snapshot in self.store.leases():
            try:
                async with self._mutation_lock:
                    lease = self.store.get(snapshot.lease_id)
                    # Recheck after acquiring the lock: the snapshot can be stale.
                    if lease.state == "terminated" or (
                        lease.deadline > self.clock()
                        and lease.state not in {"uncertain", "terminating"}
                    ):
                        continue
                    await self._terminate(lease, "ttl_or_recovery")
                terminated.append(lease.lease_id)
            except ToolError:
                logger.warning("Reaper could not confirm cleanup: %s", snapshot.lease_id)
                unresolved.append(snapshot.lease_id)
        return ReapResult(terminated=terminated, unresolved=unresolved)

    async def run(
        self,
        request: CommandRequest,
        *,
        on_output: OutputSink | None = None,
    ) -> CommandResult:
        lease = self.store.get(request.lease_id)
        if lease.state != "active":
            raise ToolError("Command requires an active lease")
        remaining = (lease.deadline - self.clock()).total_seconds()
        if request.timeout_seconds > remaining:
            raise ToolError("Command timeout exceeds remaining lease TTL")
        if any(not arg or len(arg) > 4096 or "\x00" in arg for arg in request.argv):
            raise ToolError("Command arguments are empty, too long or contain NUL bytes")
        provider = self.provider(lease.provider)
        # Live execution is intentionally gated until transport/output contracts are audited.
        if not provider.simulation and not isinstance(provider, OwnedDockerProvider):
            raise ToolError("Live command execution is not enabled in this build")
        self.store.claim_command(lease.lease_id)
        cleanup = True
        try:
            async with asyncio.timeout(request.timeout_seconds):
                if isinstance(provider, OwnedDockerProvider):
                    result = await provider.run(
                        lease,
                        request.argv,
                        request.timeout_seconds,
                        on_output=on_output,
                    )
                else:
                    result = await provider.run(lease, request.argv, request.timeout_seconds)
                    if on_output is not None and result.stdout:
                        await on_output("stdout", result.stdout)
            cleanup = request.terminate_on_completion or result.exit_code != 0
            return result
        except TimeoutError:
            raise ToolError("Remote command timed out. Lease cleanup was requested.") from None
        except Exception:
            raise ToolError("Remote execution failed. Lease cleanup was requested.") from None
        finally:
            try:
                if cleanup:
                    await asyncio.shield(self.terminate(lease.lease_id, "command_finished"))
            finally:
                self.store.release_command(lease.lease_id)

    async def sync(self, request: ArtifactRequest, workspace: Path) -> ArtifactResult:
        lease = self.store.get(request.lease_id)
        if lease.state != "active" or lease.deadline <= self.clock():
            raise ToolError("Artifact transfer requires an active, unexpired lease")
        provider = self.provider(lease.provider)
        mock = isinstance(provider, MockProvider) and provider.simulation
        owned = isinstance(provider, OwnedDockerProvider)
        if not mock and not owned:
            raise ToolError("Live artifact transport is not enabled in this build")
        download = request.direction == "download"
        local = local_artifact(workspace, request.local_path, download=download)
        remote = remote_artifact(request.remote_path)
        if not remote.startswith(f"/workspace/gpu-scout/{lease.lease_id}/"):
            raise ToolError("Remote artifact path must belong to this lease")
        max_bytes = ARTIFACT_LIMIT if owned else 10 * 1024 * 1024
        quote = self.store.quote(lease.quote_id)
        gb_limit = quote.workload.output_gb if download else quote.workload.checkpoint_gb
        allowance = int(Decimal(str(gb_limit)) * 1_000_000_000)
        max_bytes = min(
            max_bytes,
            self.store.transfer_remaining(
                lease.lease_id,
                request.direction,
                allowance,
            ),
        )
        timeout_seconds = min(60, int((lease.deadline - self.clock()).total_seconds()))
        if timeout_seconds < 1:
            raise ToolError("Not enough TTL remaining for artifact transfer")
        content: bytes | None
        if download:
            if isinstance(provider, OwnedDockerProvider):
                try:
                    content = await provider.transfer(
                        lease,
                        remote,
                        content=None,
                        limit=max_bytes,
                        timeout_seconds=timeout_seconds,
                    )
                except Exception:
                    raise ToolError("Docker download failed or exceeded allowance") from None
            else:
                content = provider.files.get(remote) if isinstance(provider, MockProvider) else None
            if content is None:
                raise ToolError("Remote artifact does not exist")
        else:
            if local.stat().st_size > max_bytes:
                raise ToolError("Artifact exceeds transfer size or the remaining allowance")
            with local.open("rb") as file:
                content = file.read(max_bytes + 1)
        if len(content) > max_bytes:
            raise ToolError("Artifact exceeds transfer size or the remaining allowance")
        self.store.reserve_transfer(lease.lease_id, request.direction, len(content), allowance)
        if download:
            # Exclusive creation prevents overwriting scripts, configs or previous results.
            with local.open("xb") as file:
                file.write(content)
        elif isinstance(provider, OwnedDockerProvider):
            try:
                await provider.transfer(
                    lease,
                    remote,
                    content=content,
                    limit=max_bytes,
                    timeout_seconds=timeout_seconds,
                )
            except Exception:
                raise ToolError("Docker upload failed or destination already exists") from None
        elif isinstance(provider, MockProvider):
            provider.files[remote] = content
        return ArtifactResult(
            lease_id=lease.lease_id,
            bytes_transferred=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
            simulation=lease.simulation,
        )
