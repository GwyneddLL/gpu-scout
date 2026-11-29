import hashlib
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from gpu_scout.blender import render
from gpu_scout.broker import Broker
from gpu_scout.errors import ToolError
from gpu_scout.models import (
    ArtifactRequest,
    BlenderRenderRequest,
    CommandRequest,
    QuoteRequest,
    RentRequest,
    SurveyRequest,
    Workload,
)
from gpu_scout.providers.docker import LOG_LIMIT, DockerSettings, OutputSink, OwnedDockerProvider
from gpu_scout.providers.mock import MockProvider
from gpu_scout.store import Store

IMAGE = "sha256:" + "e" * 64
CONTAINER = "d" * 64


class EngineDouble:
    """Docker protocol double with independent names, lifecycle and file contents."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.engine_id = b"engine-test-55"
        self.volumes = b"null"
        self.active_token: str | None = None
        self.exit_code = 0
        self.files: dict[str, bytes] = {}

    async def call(
        self,
        args: list[str],
        *,
        timeout_seconds: int = 20,
        stdin: bytes | None = None,
        output_limit: int = LOG_LIMIT,
        on_output: OutputSink | None = None,
    ) -> tuple[int, bytes, bytes, bool]:
        self.calls.append(args)
        data = b""
        if args[0] == "info":
            data = self.engine_id
        elif args[0] == "image":
            data = self.volumes
        elif args[0] == "ps":
            filters = [value for value in args if value.startswith("label=")]
            if self.active_token and (not filters or filters[0].endswith(self.active_token)):
                data = CONTAINER.encode()
        elif args[0] == "create":
            if self.active_token:
                return (1, b"", b"fixture slot occupied", False)
            assert "--network" in args and args[args.index("--network") + 1] == "none"
            assert "--rm" in args and "--read-only" in args
            assert args[args.index("--pull") + 1] == "never"
            assert 0 < int(args[-1]) - int(datetime.now(UTC).timestamp()) <= 1800
            assert IMAGE in args
            self.active_token = args[args.index("--label") + 1].split("=")[1]
            data = CONTAINER.encode()
        elif args[0] == "rm":
            assert args[2] == CONTAINER
            self.active_token = None
            self.files.clear()
        elif args[0] == "exec":
            assert args[args.index("--user") + 1] == "65532:65532"
            if "upload" in args:
                assert stdin is not None and len(stdin) <= int(args[-1])
                self.files[args[-2]] = stdin
            elif "download" in args:
                data = self.files.get(args[-2], b"")
                if len(data) > int(args[-1]):
                    return (1, b"", b"fixture size limit", False)
            elif "/usr/bin/timeout" in args:
                if on_output is not None:
                    await on_output("stdout", "fixture GPU output")
                return (self.exit_code, b"fixture GPU output", b"", False)
        elif args[0] != "start":
            raise AssertionError(args)
        return (0, data, b"", False)


@pytest.fixture
def owned(tmp_path: Path) -> tuple[Broker, EngineDouble]:
    store = Store(tmp_path / "ledger.sqlite3", Decimal("10"))
    engine = EngineDouble()
    config = DockerSettings(
        context="test",
        gpu_name="RTX 4090",
        vram_gib=24,
        cuda_image=IMAGE,
        workspace_gib=8,
        blender_image=IMAGE,
    )
    return Broker(store, [OwnedDockerProvider(config, store, engine)], allow_paid=True), engine


def compute_workload() -> Workload:
    return Workload(
        kind="cuda",
        measured_peak_vram_gib=10.0,
        reference_runtime_minutes=1.0,
        checkpoint_gb=0.001,
        image_gb=0.0,
        output_gb=0.001,
    )


async def owned_rent(broker: Broker, workload: Workload):
    quote = await broker.quote(
        QuoteRequest(
            provider="owned-docker",
            offer_id="gpu-0",
            workload=workload,
            ttl_minutes=30,
            max_spend_usd=Decimal("0.01"),
        )
    )
    assert quote.approval_required and quote.reserved_usd == 0
    request = RentRequest(quote_id=quote.quote_id, idempotency_key="owned-test")
    with pytest.raises(ToolError, match="approval"):
        await broker.rent(request)
    broker.store.approve_quote(quote.quote_id, broker.clock())
    return await broker.rent(request)


async def test_owned_lifecycle_binds_host_and_confirms_artifact(
    owned: tuple[Broker, EngineDouble],
    tmp_path: Path,
) -> None:
    broker, engine = owned
    workload = compute_workload()
    survey = await broker.survey(
        SurveyRequest(
            workload=workload,
            min_vram_gib=12.5,
            allow_unrated=True,
        )
    )
    assert survey.offers[0].offer.provider == "owned-docker"
    assert survey.offers[0].total_job_usd == 0
    lease = await owned_rent(broker, workload)
    assert lease.provider_scope == hashlib.sha256(b"engine-test-55:0").hexdigest()
    assert not (
        await broker.survey(
            SurveyRequest(
                workload=workload,
                min_vram_gib=12.5,
                allow_unrated=True,
            )
        )
    ).offers
    (tmp_path / "data.bin").write_bytes(b"synthetic data")
    remote = f"/workspace/gpu-scout/{lease.lease_id}/nested/data.bin"
    up = await broker.sync(
        ArtifactRequest(
            lease_id=lease.lease_id,
            direction="upload",
            local_path="data.bin",
            remote_path=remote,
        ),
        tmp_path,
    )
    command = await broker.run(
        CommandRequest(
            lease_id=lease.lease_id,
            argv=["python3", "job.py", "argument with spaces"],
            terminate_on_completion=False,
        )
    )
    assert command.exit_code == 0 and command.stdout == "fixture GPU output"
    assert any(call[-1] == "argument with spaces" for call in engine.calls)
    down = await broker.sync(
        ArtifactRequest(
            lease_id=lease.lease_id,
            direction="download",
            local_path="copy.bin",
            remote_path=remote,
        ),
        tmp_path,
    )
    assert down.sha256 == up.sha256
    assert (tmp_path / "copy.bin").read_bytes() == b"synthetic data"
    assert (await broker.terminate(lease.lease_id)).state == "terminated"
    assert engine.active_token is None


async def test_owned_host_change_cannot_delete_or_lie_about_cleanup(
    owned: tuple[Broker, EngineDouble],
) -> None:
    broker, engine = owned
    lease = await owned_rent(broker, compute_workload())
    engine.engine_id = b"other-engine-001"
    with pytest.raises(ToolError, match="unconfirmed"):
        await broker.terminate(lease.lease_id)
    assert broker.store.get(lease.lease_id).state == "terminating"
    assert not any(call[0] == "rm" for call in engine.calls)
    engine.engine_id = b"engine-test-55"
    assert (await broker.reap()).terminated == [lease.lease_id]


async def test_owned_image_with_persistent_volumes_unavailable(
    owned: tuple[Broker, EngineDouble],
) -> None:
    broker, engine = owned
    engine.volumes = b'{"/app/data":{}}'
    result = await broker.survey(
        SurveyRequest(
            workload=compute_workload(),
            min_vram_gib=12.5,
            allow_unrated=True,
        )
    )
    assert result.unavailable_providers == ["owned-docker"]
    assert not any(call[0] == "create" for call in engine.calls)


@pytest.mark.parametrize("failure", [False, True])
async def test_blender_download_and_cleanup_including_failed_render(
    owned: tuple[Broker, EngineDouble],
    tmp_path: Path,
    failure: bool,
) -> None:
    broker, engine = owned
    workload = compute_workload().model_copy(update={"kind": "blender"})
    lease = await owned_rent(broker, workload)
    engine.files["gpu-scout-frame-0010.png"] = b"image fixture"
    if failure:
        engine.exit_code = 2
    request = BlenderRenderRequest(
        lease_id=lease.lease_id,
        scene_path=f"/workspace/gpu-scout/{lease.lease_id}/scene.blend",
        local_output="frame.png",
        frame=10,
    )
    if failure:
        with pytest.raises(ToolError, match="Blender failed"):
            await render(broker, request, tmp_path)
        assert not (tmp_path / "frame.png").exists()
    else:
        result = await render(broker, request, tmp_path)
        assert result.lease.state == "terminated"
        assert (tmp_path / "frame.png").read_bytes() == b"image fixture"
    argv = next(call for call in engine.calls if "--cycles-device" in call)
    assert argv.index("--disable-autoexec") < argv.index("-b")
    assert argv[-2:] == ["--cycles-device", "OPTIX"]
    assert engine.active_token is None


async def test_mock_cycles_lifecycle_needs_no_blender(tmp_path: Path) -> None:
    broker = Broker(Store(tmp_path / "ledger.sqlite3", Decimal("10")), [MockProvider()])
    quote = await broker.quote(
        QuoteRequest(
            provider="mock",
            offer_id="fast-4090",
            workload=compute_workload().model_copy(update={"kind": "blender"}),
            ttl_minutes=30,
            max_spend_usd=Decimal("2"),
        )
    )
    lease = await broker.rent(RentRequest(quote_id=quote.quote_id, idempotency_key="render"))
    result = await render(
        broker,
        BlenderRenderRequest(
            lease_id=lease.lease_id,
            scene_path=f"/workspace/gpu-scout/{lease.lease_id}/fake.blend",
            local_output="fixture.png",
        ),
        tmp_path,
    )
    assert result.artifact.simulation and result.lease.state == "terminated"
    assert (tmp_path / "fixture.png").read_bytes().startswith(b"SIMULATION")
