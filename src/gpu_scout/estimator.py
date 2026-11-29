"""Transparent sizing bounds; never execute untrusted project files."""

import math
from typing import Literal

from gpu_scout.models import ResourceEstimate, Workload

BITS = {"fp32": 32, "fp16": 16, "bf16": 16, "fp8": 8, "int8": 8, "int4": 4}


def runtime_minutes(workload: Workload) -> float:
    profile = workload.runtime_profile
    if profile is None:
        return workload.reference_runtime_minutes
    return profile.work_units / profile.units_per_second / 60


def estimate(workload: Workload) -> ResourceEstimate:
    warnings = [
        "VRAM depends on kernels, fragmentation and workload; validate with a representative run.",
    ]
    assumptions = ["GiB means 2^30 bytes; transfer GB means 10^9 bytes."]
    if workload.runtime_profile:
        profile = workload.runtime_profile
        assumptions.append(
            f"Runtime uses {profile.work_units} {profile.unit} at "
            f"{profile.units_per_second:g} {profile.unit}/s."
        )
        warnings.append("Runtime assumes the measured throughput holds for the entire job.")
    else:
        warnings.append("Runtime uses the supplied reference time (default: 20 minutes).")
    weights = kv = 0.0
    confidence: Literal["analytical", "measured_with_margin"]
    if workload.measured_peak_vram_gib is not None:
        minimum = workload.measured_peak_vram_gib
        confidence = "measured_with_margin"
        assumptions.append("Measured peak uses the same workload and software configuration.")
    else:
        parameters = (workload.parameters_billion or 0) * 1e9
        weights = parameters * BITS[workload.quantization] / 8 / 2**30
        # KV caches commonly remain FP16 even when model weights use INT4/FP8.
        kv = (
            2
            * workload.layers
            * workload.kv_heads
            * workload.head_dimension
            * 2
            * workload.context_length
            * workload.batch_size
            / 2**30
        )
        assumptions.append("KV cache is FP16; supplied layer/head dimensions must match the model.")
        if workload.quantization in {"int4", "int8", "fp8"}:
            weights *= 1.1
            assumptions.append("Quantized weights include a heuristic 10% metadata overhead.")
        if workload.kind == "training":
            minimum = parameters * 16 / 2**30 + kv + 2
            assumptions.append("Full training: 16 bytes/parameter for mixed-precision Adam state.")
            warnings.append(
                "Activation/checkpointing overhead can exceed this training lower bound."
            )
        elif workload.kind == "lora":
            minimum = weights + kv * 2 + max(2.0, weights * 0.25)
            assumptions.append("LoRA activations/adapters use a heuristic; profile before renting.")
        else:
            minimum = weights + kv + max(1.0, weights * 0.1)
        confidence = "analytical"
    return ResourceEstimate(
        tier="token_endpoint_or_container" if workload.kind == "llm_inference" else "container",
        minimum_vram_gib=round(minimum, 3),
        recommended_vram_gib=math.ceil(minimum * 1.25 * 10) / 10,
        weight_memory_gib=round(weights, 3),
        kv_cache_gib=round(kv, 3),
        runtime_minutes=runtime_minutes(workload),
        confidence=confidence,
        assumptions=assumptions,
        warnings=warnings,
        workload=workload,
    )
