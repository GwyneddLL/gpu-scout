"""Strict wire contracts. Money is decimal text, never binary floating point."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, model_validator


def decimal_money(value: object) -> Decimal:
    if not isinstance(value, (str, Decimal)):
        raise ValueError('USD amounts must be decimal strings, for example "2.50"')
    try:
        amount = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("Invalid USD amount") from exc
    if not amount.is_finite():
        raise ValueError("USD amount must be finite")
    return amount


Money = Annotated[
    Decimal, BeforeValidator(decimal_money), Field(ge=0, max_digits=18, decimal_places=6)
]
PositiveMoney = Annotated[Money, Field(gt=0)]
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")]
ModelID = Annotated[
    str,
    Field(
        max_length=160,
        pattern=(
            r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*(/[a-zA-Z0-9][a-zA-Z0-9_.-]*)?"
            r"(:[a-zA-Z0-9][a-zA-Z0-9_.-]*)?$"
        ),
    ),
]
PositiveFloat = Annotated[float, Field(gt=0, le=1e12, allow_inf_nan=False)]
NonnegativeFloat = Annotated[float, Field(ge=0, le=1e12, allow_inf_nan=False)]


class Contract(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", frozen=True, validate_default=True, hide_input_in_errors=True
    )


class RuntimeProfile(Contract):
    unit: Literal["tokens", "steps", "frames", "items"]
    work_units: int = Field(ge=1, le=10**9)
    units_per_second: float = Field(ge=0.001, le=10**9, allow_inf_nan=False)


class Workload(Contract):
    kind: Literal["llm_inference", "lora", "training", "blender", "cuda", "comfyui"]
    parameters_billion: PositiveFloat | None = None
    quantization: Literal["fp32", "fp16", "bf16", "fp8", "int8", "int4"] = "fp16"
    context_length: int = Field(default=4096, ge=1, le=2_000_000)
    batch_size: int = Field(default=1, ge=1, le=4096)
    layers: int = Field(default=32, ge=1, le=512)
    kv_heads: int = Field(default=8, ge=1, le=256)
    head_dimension: int = Field(default=128, ge=1, le=1024)
    measured_peak_vram_gib: float | None = Field(default=None, ge=0.01, le=100_000)
    reference_runtime_minutes: float = Field(default=20.0, ge=0.001, le=1_000_000)
    runtime_profile: RuntimeProfile | None = None
    checkpoint_gb: NonnegativeFloat = 0.0
    image_gb: NonnegativeFloat = 5.0
    output_gb: NonnegativeFloat = 0.0

    @model_validator(mode="after")
    def require_sizing_evidence(self) -> Workload:
        if (
            self.kind in {"llm_inference", "lora", "training"}
            and not self.parameters_billion
            and not self.measured_peak_vram_gib
        ):
            raise ValueError("Model workloads require parameters_billion or a model config")
        if self.kind in {"blender", "cuda", "comfyui"} and not self.measured_peak_vram_gib:
            raise ValueError("Blender/CUDA/ComfyUI require a measured_peak_vram_gib")
        return self


class ProjectSource(Contract):
    path: str = Field(min_length=1, max_length=1024)
    format: Literal["model_config", "python_metadata", "blender_profile"]


class EstimateRequest(Contract):
    workload: Workload | None = None
    source: ProjectSource | None = None

    @model_validator(mode="after")
    def require_one_source(self) -> EstimateRequest:
        if (self.workload is None) == (self.source is None):
            raise ValueError("Supply exactly one of workload or source")
        return self


class ResourceEstimate(Contract):
    tier: Literal["token_endpoint_or_container", "container"]
    minimum_vram_gib: PositiveFloat
    recommended_vram_gib: PositiveFloat
    weight_memory_gib: NonnegativeFloat
    kv_cache_gib: NonnegativeFloat
    runtime_minutes: PositiveFloat
    confidence: Literal["analytical", "measured_with_margin"]
    assumptions: list[str]
    warnings: list[str]
    workload: Workload | None = None


class Offer(Contract):
    provider: Identifier
    offer_id: Identifier
    gpu_name: str = Field(min_length=1, max_length=100)
    vram_gib: PositiveFloat
    gpu_count: int = Field(ge=1, le=256)
    region: Identifier
    reliability: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    compliance: list[Identifier] = Field(default_factory=list)
    hourly_rate_usd: Money
    download_mbps: PositiveFloat
    upload_mbps: PositiveFloat
    startup_seconds: NonnegativeFloat
    runtime_factor: float = Field(default=1.0, gt=0, le=100, allow_inf_nan=False)
    billing_quantum_seconds: int = Field(default=1, ge=1, le=3600)
    minimum_bill_seconds: int = Field(default=1, ge=1, le=86400)
    ingress_usd_per_gb: Money = Decimal("0")
    egress_usd_per_gb: Money = Decimal("0")
    fixed_fee_usd: Money = Decimal("0")
    termination_grace_seconds: int = Field(default=60, ge=0, le=3600)
    supports_enforced_deadline: bool = False
    bounded_billing: bool = False
    simulation: bool = False
    observed_at: AwareDatetime
    source_notes: list[str] = Field(default_factory=list)
    provider_scope: Identifier | None = None


class CostEstimate(Contract):
    offer: Offer
    compute_seconds: PositiveFloat
    cold_start_seconds: NonnegativeFloat
    output_transfer_seconds: NonnegativeFloat
    billable_seconds: int = Field(ge=1)
    compute_usd: Money
    transfer_usd: Money
    total_job_usd: Money
    warnings: list[str]


class SurveyRequest(Contract):
    workload: Workload
    min_vram_gib: PositiveFloat
    gpu_count: int = Field(default=1, ge=1, le=256)
    min_reliability: float = Field(default=0.95, ge=0, le=1, allow_inf_nan=False)
    regions: list[Identifier] = Field(default_factory=list, max_length=100)
    required_compliance: list[Identifier] = Field(default_factory=list, max_length=100)
    allow_unrated: bool = False
    limit: int = Field(default=5, ge=1, le=50)


class SurveyResult(Contract):
    offers: list[CostEstimate]
    unavailable_providers: list[str]
    simulation: bool


class QuoteRequest(Contract):
    provider: Identifier
    offer_id: Identifier
    workload: Workload
    ttl_minutes: int = Field(ge=1, le=1440)
    max_spend_usd: PositiveMoney


class Quote(Contract):
    quote_id: Identifier
    cost: CostEstimate
    workload: Workload
    ttl_minutes: int = Field(ge=1, le=1440)
    max_spend_usd: PositiveMoney
    reserved_usd: Money
    expires_at: AwareDatetime
    approval_required: bool


class RentRequest(Contract):
    quote_id: Identifier
    idempotency_key: Identifier


LeaseState = Literal["provisioning", "active", "uncertain", "terminating", "terminated"]


class Lease(Contract):
    lease_id: Identifier
    quote_id: Identifier
    idempotency_key: Identifier
    provider: Identifier
    provider_resource_id: Identifier | None
    state: LeaseState
    created_at: AwareDatetime
    deadline: AwareDatetime
    reserved_usd: Money
    max_spend_usd: PositiveMoney
    hourly_rate_usd: Money
    simulation: bool
    termination_reason: str | None = None
    provider_scope: Identifier | None = None


class LeaseRequest(Contract):
    lease_id: Identifier


class LeaseList(Contract):
    leases: list[Lease]
    total_committed_usd: Money
    commitment_limit_usd: PositiveMoney


class AuditEvent(Contract):
    sequence: int
    at: AwareDatetime
    event: str
    lease_id: Identifier | None


class AuditLog(Contract):
    events: list[AuditEvent]


class ReapResult(Contract):
    terminated: list[Identifier]
    unresolved: list[Identifier]


class CommandRequest(Contract):
    lease_id: Identifier
    argv: list[str] = Field(min_length=1, max_length=100)
    timeout_seconds: int = Field(default=300, ge=1, le=3600)
    terminate_on_completion: bool = True


class CommandResult(Contract):
    lease_id: Identifier
    exit_code: int
    stdout: str
    stderr: str
    truncated: bool
    simulation: bool


class ArtifactRequest(Contract):
    lease_id: Identifier
    direction: Literal["upload", "download"]
    local_path: str = Field(min_length=1, max_length=1024)
    remote_path: str = Field(min_length=1, max_length=1024)


class ArtifactResult(Contract):
    lease_id: Identifier
    bytes_transferred: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    simulation: bool


class BlenderRenderRequest(Contract):
    lease_id: Identifier
    scene_path: str = Field(min_length=1, max_length=1024)
    local_output: str = Field(min_length=1, max_length=1024)
    frame: int = Field(default=1, ge=1, le=9999)
    format: Literal["PNG", "OPEN_EXR"] = "PNG"
    device: Literal["OPTIX", "CUDA"] = "OPTIX"
    timeout_seconds: int = Field(default=600, ge=1, le=3600)


class BlenderRenderResult(Contract):
    command: CommandResult
    artifact: ArtifactResult
    lease: Lease


class EndpointRequest(Contract):
    model: ModelID
    input_tokens: int = Field(ge=1, le=2_000_000)
    max_output_tokens: int = Field(ge=1, le=100_000)
    max_spend_usd: PositiveMoney
    require_zdr: bool = False
    allowed_providers: list[ModelID] = Field(default_factory=list, max_length=30)


class EndpointRoute(Contract):
    provider: Identifier
    model: ModelID
    base_url: str
    api_key_env: Identifier
    estimated_max_usd: Money
    simulation: bool
    warnings: list[str]
    upstream: ModelID | None = None
    observed_at: AwareDatetime | None = None
    price_input_per_million_usd: str | None = None
    price_output_per_million_usd: str | None = None
    max_output_tokens: int | None = None
    require_zdr: bool = False
