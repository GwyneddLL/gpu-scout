"""Deterministic free adapter. Executes no local or remote processes."""

from datetime import UTC, datetime
from decimal import Decimal

from gpu_scout.models import CommandResult, Lease, Offer, Quote, Workload
from gpu_scout.providers.base import Provisioned, Reconciliation


class MockProvider:
    name = "mock"
    simulation = True

    def __init__(self) -> None:
        self.resources: dict[str, Provisioned] = {}
        self.fenced_tokens: set[str] = set()
        self.creates = 0
        self.terminations = 0
        self.fail_create = False
        self.fail_terminate = False
        self.files: dict[str, bytes] = {}

    async def survey(self, workload: Workload) -> list[Offer]:
        now = datetime.now(UTC)
        offers = []
        for offer_id, gpu, vram, rate, bandwidth, factor in [
            ("slow-4090", "RTX 4090", 24.0, "1.00", 50.0, 1.0),
            ("fast-4090", "RTX 4090", 24.0, "1.60", 2000.0, 1.0),
            ("a100-80", "A100", 80.0, "2.80", 2000.0, 0.65),
        ]:
            offers.append(
                Offer(
                    provider=self.name,
                    offer_id=offer_id,
                    gpu_name=gpu,
                    vram_gib=vram,
                    gpu_count=1,
                    region="eu-gb",
                    reliability=0.99,
                    hourly_rate_usd=Decimal(rate),
                    download_mbps=bandwidth,
                    upload_mbps=1000.0,
                    startup_seconds=30.0,
                    runtime_factor=factor,
                    supports_enforced_deadline=True,
                    bounded_billing=True,
                    simulation=True,
                    observed_at=now,
                )
            )
        return offers

    async def provision(self, quote: Quote, client_token: str, deadline: datetime) -> Provisioned:
        if client_token in self.fenced_tokens:
            raise ValueError("Creation token has been permanently fenced")
        self.creates += 1
        resource = Provisioned(resource_id=f"mock-{client_token}", enforced_deadline=deadline)
        self.resources[client_token] = resource
        if self.fail_create:
            raise TimeoutError("Simulated lost create response")
        return resource

    async def reconcile(self, client_token: str) -> Reconciliation:
        self.fenced_tokens.add(client_token)
        return Reconciliation(
            resource=self.resources.get(client_token), definitive=True, creation_fenced=True
        )

    async def terminate(self, resource_id: str) -> bool:
        self.terminations += 1
        if self.fail_terminate:
            return False
        for token, resource in list(self.resources.items()):
            if resource.resource_id == resource_id:
                del self.resources[token]
                prefix = f"/workspace/gpu-scout/{token}/"
                for path in [name for name in self.files if name.startswith(prefix)]:
                    del self.files[path]
        return True

    async def run(self, lease: Lease, argv: list[str], timeout_seconds: int) -> CommandResult:
        self.files[f"/workspace/gpu-scout/{lease.lease_id}/result.txt"] = (
            b"SIMULATION: mock GPU job completed; no compute was performed.\n"
        )
        if argv[0] == "/usr/local/bin/blender" and len(argv) == 17:
            frame_arg = argv[13]
            if (
                argv[12] == "-f"
                and frame_arg.isascii()
                and frame_arg.isdigit()
                and len(frame_arg) <= 4
            ):
                suffix = ".png" if argv[9] == "PNG" else ".exr"
                frame = int(frame_arg)
                path = f"/workspace/gpu-scout/{lease.lease_id}/gpu-scout-frame-{frame:04d}{suffix}"
                self.files[path] = b"SIMULATION: placeholder bytes, no image was rendered.\n"
        return CommandResult(
            lease_id=lease.lease_id,
            exit_code=0,
            stdout="SIMULATION: no command executed; argv accepted by mock adapter.",
            stderr="",
            truncated=False,
            simulation=True,
        )
