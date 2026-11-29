from decimal import Decimal

from gpu_scout.costing import billable_seconds, job_cost, reserve_cost
from gpu_scout.models import Workload
from gpu_scout.providers.mock import MockProvider


async def test_cold_start_reverses_hourly_ranking(
    provider: MockProvider, workload: Workload
) -> None:
    slow, fast, _ = await provider.survey(workload)
    assert slow.hourly_rate_usd < fast.hourly_rate_usd
    assert job_cost(slow, workload).total_job_usd > job_cost(fast, workload).total_job_usd
    assert job_cost(slow, workload).cold_start_seconds == 7230


async def test_billing_quantum_minimum_and_egress(
    provider: MockProvider, workload: Workload
) -> None:
    offer = (await provider.survey(workload))[1].model_copy(
        update={
            "billing_quantum_seconds": 60,
            "minimum_bill_seconds": 120,
            "ingress_usd_per_gb": Decimal("0.01"),
            "egress_usd_per_gb": Decimal("0.10"),
        }
    )
    assert billable_seconds(offer, 1) == 120
    assert billable_seconds(offer, 121) == 180
    result = job_cost(offer, workload)
    assert result.transfer_usd == Decimal("0.451000")
    assert result.billable_seconds % 60 == 0
    assert reserve_cost(offer, workload, 30) > result.total_job_usd


async def test_all_gpus_are_in_offer_price(provider: MockProvider, workload: Workload) -> None:
    offer = (await provider.survey(workload))[1]
    multi = offer.model_copy(update={"gpu_count": 4, "hourly_rate_usd": Decimal("6.40")})
    assert job_cost(multi, workload).compute_usd >= job_cost(offer, workload).compute_usd * 4 - (
        Decimal("0.000004")
    )
