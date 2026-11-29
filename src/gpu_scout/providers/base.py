"""Async adapter boundary; ambiguous creates must be reconciled, never retried."""

from datetime import datetime
from typing import Protocol

from pydantic import AwareDatetime

from gpu_scout.errors import ToolError
from gpu_scout.models import (
    CommandResult,
    Contract,
    Identifier,
    Lease,
    Offer,
    Quote,
    SurveyRequest,
    Workload,
)


class Provisioned(Contract):
    resource_id: Identifier
    enforced_deadline: AwareDatetime


class Reconciliation(Contract):
    resource: Provisioned | None
    definitive: bool
    creation_fenced: bool = False


class GPUProvider(Protocol):
    name: str
    simulation: bool

    async def survey(self, workload: Workload) -> list[Offer]: ...

    async def provision(self, quote: Quote, client_token: str, deadline: datetime) -> Provisioned:
        """Create at most once; include a searchable client token and enforced deadline."""
        ...

    async def reconcile(self, client_token: str) -> Reconciliation:
        """Absence is terminal only when creation_fenced prevents any late create for this token."""
        ...

    async def terminate(self, resource_id: str) -> bool:
        """True only after confirmed destruction, including persistent billable resources."""
        ...

    async def run(self, lease: Lease, argv: list[str], timeout_seconds: int) -> CommandResult: ...


class CatalogProvider:
    """A discovery-only adapter cannot reach provider mutation APIs."""

    name: str
    simulation = False

    async def search(self, request: SurveyRequest) -> list[Offer]:
        raise NotImplementedError

    async def survey(self, workload: Workload) -> list[Offer]:
        return await self.search(SurveyRequest(workload=workload, min_vram_gib=1))

    async def provision(self, quote: Quote, client_token: str, deadline: datetime) -> Provisioned:
        raise ToolError("This market adapter only supports discovery")

    async def reconcile(self, client_token: str) -> Reconciliation:
        raise ToolError("This market adapter only supports discovery")

    async def terminate(self, resource_id: str) -> bool:
        raise ToolError("This market adapter only supports discovery")

    async def run(self, lease: Lease, argv: list[str], timeout_seconds: int) -> CommandResult:
        raise ToolError("This market adapter only supports discovery")
