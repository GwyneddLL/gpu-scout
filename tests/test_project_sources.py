import json
import os
from pathlib import Path

import pytest
from mcp import Client

from gpu_scout.broker import Broker
from gpu_scout.costing import job_cost
from gpu_scout.errors import ToolError
from gpu_scout.estimator import estimate
from gpu_scout.models import ProjectSource, RuntimeProfile, Workload
from gpu_scout.project_sources import inspect_source
from gpu_scout.providers.mock import MockProvider
from gpu_scout.server import create_server

LLAMA = {
    "model_type": "llama",
    "vocab_size": 128256,
    "hidden_size": 4096,
    "intermediate_size": 14336,
    "num_hidden_layers": 32,
    "num_attention_heads": 32,
    "num_key_value_heads": 8,
    "gpu_scout": {"context_length": 8192, "quantization": "int4"},
}


async def test_model_config_sizes_gqa_through_mcp(broker: Broker, tmp_path: Path) -> None:
    (tmp_path / "config.json").write_text(json.dumps(LLAMA), encoding="utf-8")
    async with Client(create_server(broker, tmp_path)) as client:
        result = await client.call_tool(
            "estimate_resources",
            {
                "request": {"source": {"path": "config.json", "format": "model_config"}},
            },
        )
    assert not result.is_error
    data = result.structured_content
    assert data["workload"]["parameters_billion"] == pytest.approx(8.03, abs=0.01)
    assert data["kv_cache_gib"] == 1
    assert data["workload"]["quantization"] == "int4"


def test_python_metadata_never_executes_source(tmp_path: Path) -> None:
    path = tmp_path / "job.py"
    path.write_text(
        "raise RuntimeError('would run if imported')\n"
        "GPU_SCOUT_WORKLOAD = {'kind':'cuda', 'measured_peak_vram_gib':7.0}\n",
        encoding="utf-8",
    )
    source = ProjectSource(path=path.name, format="python_metadata")
    assert inspect_source(tmp_path, source)[0].measured_peak_vram_gib == 7.0
    path.write_text("GPU_SCOUT_WORKLOAD = get_local_secrets()\n", encoding="utf-8")
    with pytest.raises(ToolError, match="Invalid sizing source"):
        inspect_source(tmp_path, source)


def test_blender_sidecar_uses_measurement_and_rejects_stale_file(tmp_path: Path) -> None:
    scene = tmp_path / "shot.blend"
    scene.write_bytes(b"scene fixture")
    sidecar = tmp_path / "shot.blend.scout.json"
    sidecar.write_text(
        json.dumps(
            {
                "kind": "blender",
                "measured_peak_vram_gib": 24.0,
                "runtime_profile": {"unit": "frames", "work_units": 60, "units_per_second": 0.2},
            }
        ),
        encoding="utf-8",
    )
    source = ProjectSource(path=scene.name, format="blender_profile")
    sizing = estimate(inspect_source(tmp_path, source)[0])
    assert sizing.recommended_vram_gib == 30.0
    assert sizing.runtime_minutes == 5.0
    os.utime(scene, ns=(sidecar.stat().st_atime_ns, sidecar.stat().st_mtime_ns + 2_000_000_000))
    with pytest.raises(ToolError, match="predates"):
        inspect_source(tmp_path, source)


@pytest.mark.parametrize("data", [b"{}", b'{"gpu_scout":{}, "gpu_scout":{}}', b" " * 262145])
def test_invalid_or_oversize_metadata_fails_closed(tmp_path: Path, data: bytes) -> None:
    (tmp_path / "config.json").write_bytes(data)
    with pytest.raises(ToolError, match="Invalid sizing source|exceeds"):
        inspect_source(tmp_path, ProjectSource(path="config.json", format="model_config"))


async def test_profile_runtime_is_used_by_market_model(
    workload: Workload,
    provider: MockProvider,
) -> None:
    workload = workload.model_copy(
        update={
            "runtime_profile": RuntimeProfile(
                unit="tokens",
                work_units=10_000,
                units_per_second=100.0,
            )
        }
    )
    offer = (await provider.survey(workload))[1]
    assert estimate(workload).runtime_minutes == pytest.approx(100 / 60)
    assert job_cost(offer, workload).compute_seconds == 100
