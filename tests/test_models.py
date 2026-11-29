from decimal import Decimal

import pytest
from pydantic import ValidationError

from gpu_scout.estimator import estimate
from gpu_scout.models import QuoteRequest, Workload


@pytest.mark.parametrize("value", [True, False, 1.0, 1, "NaN", "Infinity", "-1", "0"])
def test_reject_invalid_budget(value: object, workload: Workload) -> None:
    with pytest.raises(ValidationError):
        QuoteRequest.model_validate(
            dict(
                provider="mock",
                offer_id="fast-4090",
                workload=workload,
                ttl_minutes=30,
                max_spend_usd=value,
            )
        )


@pytest.mark.parametrize("value", ["2.50", Decimal("2.50")])
def test_money_round_trip(value: object, workload: Workload) -> None:
    request = QuoteRequest.model_validate(
        dict(
            provider="mock",
            offer_id="fast-4090",
            workload=workload,
            ttl_minutes=30,
            max_spend_usd=value,
        )
    )
    assert QuoteRequest.model_validate_json(request.model_dump_json()) == request


@pytest.mark.parametrize(
    "field,value",
    [
        ("context_length", True),
        ("batch_size", "1"),
        ("parameters_billion", float("nan")),
        ("checkpoint_gb", -1.0),
        ("kind", "shell"),
        ("surprise", 1),
    ],
)
def test_strict_workload(field: str, value: object, workload: Workload) -> None:
    data = workload.model_dump()
    data[field] = value
    with pytest.raises(ValidationError):
        Workload.model_validate(data)


@pytest.mark.parametrize("kind", ["blender", "cuda"])
def test_cannot_guess_scene_memory_from_file_size(kind: str) -> None:
    with pytest.raises(ValidationError, match="measured_peak"):
        Workload.model_validate({"kind": kind})


def test_quantized_weights_do_not_quantize_kv_cache(workload: Workload) -> None:
    fp16 = estimate(workload.model_copy(update={"quantization": "fp16"}))
    int4 = estimate(workload)
    assert int4.weight_memory_gib < fp16.weight_memory_gib
    assert int4.kv_cache_gib == fp16.kv_cache_gib
    assert int4.recommended_vram_gib > int4.minimum_vram_gib


def test_training_costs_more_vram_than_inference(workload: Workload) -> None:
    assert estimate(workload.model_copy(update={"kind": "training"})).minimum_vram_gib > 100
    assert estimate(workload.model_copy(update={"kind": "lora"})).tier == "container"


def test_measured_blender_sizing() -> None:
    result = estimate(Workload(kind="blender", measured_peak_vram_gib=20.0))
    assert result.recommended_vram_gib == 25.0
    assert result.confidence == "measured_with_margin"
