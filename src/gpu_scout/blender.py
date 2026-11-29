"""Headless Cycles render, artifact retrieval and unconditional lease cleanup."""

from pathlib import Path

from gpu_scout.broker import Broker
from gpu_scout.errors import ToolError
from gpu_scout.models import (
    ArtifactRequest,
    BlenderRenderRequest,
    BlenderRenderResult,
    CommandRequest,
)
from gpu_scout.paths import local_artifact, remote_artifact


async def render(
    broker: Broker,
    request: BlenderRenderRequest,
    workspace: Path,
) -> BlenderRenderResult:
    lease = broker.store.get(request.lease_id)
    if lease.state != "active" or broker.store.quote(lease.quote_id).workload.kind != "blender":
        raise ToolError("Render requires an active lease quoted for a Blender workload")
    scene = remote_artifact(request.scene_path)
    base = f"/workspace/gpu-scout/{lease.lease_id}"
    if not scene.startswith(base + "/") or not scene.endswith(".blend"):
        raise ToolError("Use a .blend file uploaded to this lease")
    suffix = ".png" if request.format == "PNG" else ".exr"
    if Path(request.local_output).suffix.lower() != suffix:
        raise ToolError(f"Local output extension must be {suffix}")
    local_artifact(workspace, request.local_output, download=True)
    try:
        result = await broker.run(
            CommandRequest(
                lease_id=lease.lease_id,
                timeout_seconds=request.timeout_seconds,
                terminate_on_completion=False,
                argv=[
                    "/usr/local/bin/blender",
                    "--disable-autoexec",
                    "-b",
                    scene,
                    "-E",
                    "CYCLES",
                    "-o",
                    f"{base}/gpu-scout-frame-####",
                    "-F",
                    request.format,
                    "-x",
                    "1",
                    "-f",
                    str(request.frame),
                    "--",
                    "--cycles-device",
                    request.device,
                ],
            )
        )
        if result.exit_code != 0:
            raise ToolError("Blender failed. GPU Scout requested lease cleanup.")
        artifact = await broker.sync(
            ArtifactRequest(
                lease_id=lease.lease_id,
                direction="download",
                local_path=request.local_output,
                remote_path=f"{base}/gpu-scout-frame-{request.frame:04d}{suffix}",
            ),
            workspace,
        )
    finally:
        ended = await broker.terminate(lease.lease_id, "render_finished")
    return BlenderRenderResult(command=result, artifact=artifact, lease=ended)
