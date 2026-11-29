"""Total job cost and worst-case lease reservation in exact decimal currency."""

import math
from decimal import ROUND_CEILING, Decimal

from gpu_scout.estimator import runtime_minutes
from gpu_scout.models import CostEstimate, Offer, Workload


def usd(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.000001"), rounding=ROUND_CEILING)


def billable_seconds(offer: Offer, seconds: float) -> int:
    quantum = offer.billing_quantum_seconds
    return max(offer.minimum_bill_seconds, math.ceil(seconds / quantum) * quantum)


def transfer_cost(offer: Offer, workload: Workload) -> Decimal:
    incoming = Decimal(str(workload.checkpoint_gb)) + Decimal(str(workload.image_gb))
    return incoming * offer.ingress_usd_per_gb + Decimal(str(workload.output_gb)) * (
        offer.egress_usd_per_gb
    )


def job_cost(offer: Offer, workload: Workload) -> CostEstimate:
    incoming_gb = workload.checkpoint_gb + workload.image_gb
    cold = offer.startup_seconds + incoming_gb * 8000 / offer.download_mbps
    outgoing = workload.output_gb * 8000 / offer.upload_mbps
    compute = runtime_minutes(workload) * 60 * offer.runtime_factor
    seconds = billable_seconds(offer, cold + outgoing + compute)
    compute_usd = offer.hourly_rate_usd * Decimal(seconds) / 3600
    transfer_usd = transfer_cost(offer, workload)
    return CostEstimate(
        offer=offer,
        compute_seconds=compute,
        cold_start_seconds=cold,
        output_transfer_seconds=outgoing,
        billable_seconds=seconds,
        compute_usd=usd(compute_usd),
        transfer_usd=usd(transfer_usd),
        total_job_usd=usd(compute_usd + transfer_usd + offer.fixed_fee_usd),
        warnings=[
            *offer.source_notes,
            "Bandwidth/runtime estimates are not guarantees; all transfers are assumed uncached.",
            "Hourly rate must include all GPUs and disk; taxes must be bounded by the adapter.",
        ],
    )


def reserve_cost(offer: Offer, workload: Workload, ttl_minutes: int) -> Decimal:
    seconds = billable_seconds(offer, ttl_minutes * 60 + offer.termination_grace_seconds)
    return usd(
        offer.hourly_rate_usd * Decimal(seconds) / 3600
        + transfer_cost(offer, workload)
        + offer.fixed_fee_usd
    )
