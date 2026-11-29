"""Time-boxed NVIDIA containers on operator-owned Docker capacity."""

import asyncio
import hashlib
import os
import re
import shutil
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Protocol

from pydantic import Field

from gpu_scout.errors import ToolError
from gpu_scout.models import CommandResult, Contract, Identifier, Lease, Offer, Quote, Workload
from gpu_scout.providers.base import Provisioned, Reconciliation
from gpu_scout.store import Store

ARTIFACT_LIMIT = 64 * 1024 * 1024
LOG_LIMIT = 64 * 1024
CONTAINER_ID = re.compile(r"^[a-f0-9]{64}$")
ENGINE_ID = re.compile(r"^[A-Za-z0-9:_.-]{8,128}$")
LABEL = "io.gpu-scout.token"
WORKSPACE = "/workspace/gpu-scout"
UID = "65532:65532"
ZERO = Decimal("0")
OutputSink = Callable[[str, str], Awaitable[None]]

# The trusted image executes this as root. Jobs run unprivileged and cannot signal it.
SUPERVISOR = """
import os, sys, time
path, expires = sys.argv[1], int(sys.argv[2])
os.makedirs(path, mode=0o700)
os.chown(path, 65532, 65532)
time.sleep(max(0, expires - time.time()))
"""

# Walk relative paths with dirfds. A symlink introduced by another process fails closed.
FILE_TRANSFER = """
import os, stat, sys
direction, workspace, relative, bound = sys.argv[1:]
limit = int(bound)
parts = relative.split('/')
if not parts or any(part in ('', '.', '..') for part in parts):
    raise ValueError('invalid path')
fd = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
for part in parts[:-1]:
    if direction == 'upload':
        try:
            os.mkdir(part, mode=0o700, dir_fd=fd)
        except FileExistsError:
            pass
    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
    os.close(fd)
    fd = child
name = parts[-1]
if direction == 'upload':
    output = os.open(name, os.O_WRONLY | os.O_NOFOLLOW | os.O_CREAT | os.O_EXCL,
                     mode=0o600, dir_fd=fd)
    try:
        with os.fdopen(output, 'wb') as stream:
            while chunk := sys.stdin.buffer.read(min(limit + 1, 65536)):
                limit -= len(chunk)
                if limit < 0:
                    raise ValueError('upload exceeds allowance')
                stream.write(chunk)
    except BaseException:
        os.unlink(name, dir_fd=fd)
        raise
else:
    source = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(source, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
            raise ValueError('not a bounded regular file')
        while chunk := stream.read(min(limit + 1, 65536)):
            limit -= len(chunk)
            if limit < 0:
                raise ValueError('download exceeds allowance')
            sys.stdout.buffer.write(chunk)
"""


class DockerSettings(Contract):
    context: Identifier
    gpu_name: str = Field(min_length=1, max_length=60, pattern=r"^[A-Za-z0-9 ._()+-]+$")
    vram_gib: float = Field(ge=1, le=512)
    device: int = Field(default=0, ge=0, le=63)
    cuda_image: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    blender_image: str | None = Field(default=None, pattern=r"^sha256:[a-f0-9]{64}$")
    region: Identifier = "private"
    workspace_gib: int = Field(default=8, ge=1, le=128)
    memory_gib: int = Field(default=16, ge=2, le=256)
    cpus: int = Field(default=4, ge=1, le=128)


class DockerRunner(Protocol):
    async def call(
        self,
        args: list[str],
        *,
        timeout_seconds: int = 20,
        stdin: bytes | None = None,
        output_limit: int = LOG_LIMIT,
        on_output: OutputSink | None = None,
    ) -> tuple[int, bytes, bytes, bool]: ...


class DockerCLI:
    def __init__(self, context: str) -> None:
        executable = shutil.which("docker")
        if executable is None:
            raise ToolError("Docker CLI is required to use the owned-GPU provider")
        self.command = [str(Path(executable).resolve()), "--context", context]
        safely_inherit = {
            "PATH",
            "SYSTEMROOT",
            "WINDIR",
            "HOME",
            "USERPROFILE",
            "APPDATA",
            "LOCALAPPDATA",
            "TEMP",
            "TMP",
            "TMPDIR",
            "DOCKER_CONFIG",
            "SSH_AUTH_SOCK",
            "XDG_CONFIG_HOME",
        }
        self.env: Mapping[str, str] = {
            key: value for key, value in os.environ.items() if key.upper() in safely_inherit
        }

    async def call(
        self,
        args: list[str],
        *,
        timeout_seconds: int = 20,
        stdin: bytes | None = None,
        output_limit: int = LOG_LIMIT,
        on_output: OutputSink | None = None,
    ) -> tuple[int, bytes, bytes, bool]:
        process = await asyncio.create_subprocess_exec(
            *self.command,
            *args,
            env=self.env,
            stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        async def read(
            stream: asyncio.StreamReader | None,
            limit: int,
            stream_name: str,
        ) -> tuple[bytes, bool]:
            if stream is None:
                raise RuntimeError("Missing subprocess stream")
            data = bytearray()
            truncated = False
            while chunk := await stream.read(65_536):
                available = max(0, limit - len(data))
                accepted = chunk[:available]
                data.extend(accepted)
                truncated |= len(chunk) > available
                if on_output is not None and accepted:
                    for offset in range(0, len(accepted), 4096):
                        fragment = accepted[offset : offset + 4096].decode(errors="replace")
                        await on_output(stream_name, fragment)
            return bytes(data), truncated

        async def write() -> None:
            if stdin is not None and process.stdin is not None:
                try:
                    for start in range(0, len(stdin), 65_536):
                        process.stdin.write(stdin[start : start + 65_536])
                        await process.stdin.drain()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    process.stdin.close()

        async with asyncio.timeout(timeout_seconds):
            try:
                async with asyncio.TaskGroup() as group:
                    out = group.create_task(read(process.stdout, output_limit, "stdout"))
                    err = group.create_task(read(process.stderr, LOG_LIMIT, "stderr"))
                    group.create_task(write())
                stdout, stdout_truncated = out.result()
                stderr, stderr_truncated = err.result()
                return await process.wait(), stdout, stderr, stdout_truncated or stderr_truncated
            finally:
                if process.returncode is None:
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                    await process.wait()


class OwnedDockerProvider:
    name = "owned-docker"
    simulation = False

    def __init__(self, settings: DockerSettings, store: Store, runner: DockerRunner) -> None:
        self.settings = settings
        self.store = store
        self.runner = runner
        self.slot = f"gpu-scout-device-{settings.device}"

    def image(self, workload: Workload) -> str:
        if workload.kind == "blender":
            if self.settings.blender_image is None:
                raise ToolError("Set a local Blender image ID for the owned GPU")
            return self.settings.blender_image
        return self.settings.cuda_image

    async def check_image(self, image: str) -> None:
        code, data, _, truncated = await self.runner.call(
            ["image", "inspect", "--format", "{{json .Config.Volumes}}", image]
        )
        if code != 0 or truncated or data.strip() not in {b"null", b"{}"}:
            raise ToolError("Owned image must be preloaded and declare no persistent volumes")

    async def scope(self) -> str:
        code, data, _, truncated = await self.runner.call(["info", "--format", "{{.ID}}"])
        engine = data.decode("ascii", errors="replace").strip()
        if code != 0 or truncated or not ENGINE_ID.fullmatch(engine):
            raise ToolError("Could not verify the owned Docker engine identity")
        return hashlib.sha256(f"{engine}:{self.settings.device}".encode()).hexdigest()

    async def verify_scope(self, expected: str | None) -> None:
        if expected is None or await self.scope() != expected:
            raise ToolError("Owned GPU context changed. Restore the original context for cleanup.")

    async def survey(self, workload: Workload) -> list[Offer]:
        image = self.image(workload)
        await self.check_image(image)
        scope = await self.scope()
        code, out, _, truncated = await self.runner.call(
            ["ps", "-a", "--filter", f"name=^/?{self.slot}$", "--format", "{{.ID}}"]
        )
        if code != 0 or truncated:
            raise ToolError("Owned Docker host is unavailable")
        if out.strip():
            return []
        if workload.checkpoint_gb + workload.output_gb > self.settings.workspace_gib:
            return []
        return [
            Offer(
                provider=self.name,
                offer_id=f"gpu-{self.settings.device}",
                gpu_name=self.settings.gpu_name,
                vram_gib=self.settings.vram_gib,
                gpu_count=1,
                region=self.settings.region,
                reliability=None,
                hourly_rate_usd=ZERO,
                download_mbps=100,
                upload_mbps=100,
                startup_seconds=10,
                observed_at=datetime.now(UTC),
                supports_enforced_deadline=True,
                bounded_billing=True,
                provider_scope=scope,
                source_notes=[
                    "Existing operator-owned capacity. No cloud purchase; electricity is excluded.",
                    "Images and dependencies must be preloaded. Container networking is disabled.",
                    "Operator-declared VRAM. The provider checks its per-device slot.",
                ],
            )
        ]

    async def find(self, token: str) -> str | None:
        code, out, _, truncated = await self.runner.call(
            [
                "ps",
                "-a",
                "--no-trunc",
                "--filter",
                f"name=^/?{self.slot}$",
                "--filter",
                f"label={LABEL}={token}",
                "--format",
                "{{.ID}}",
            ]
        )
        identifier = out.decode("ascii", errors="replace").strip()
        if code != 0 or truncated or (identifier and not CONTAINER_ID.fullmatch(identifier)):
            raise ToolError("Could not verify the owned Docker resource")
        return identifier or None

    async def provision(self, quote: Quote, client_token: str, deadline: datetime) -> Provisioned:
        settings = self.settings
        enforced = datetime.fromtimestamp(int(deadline.timestamp()), UTC)
        if enforced <= datetime.now(UTC):
            raise ToolError("Owned Docker lease expired before creation")
        await self.verify_scope(quote.cost.offer.provider_scope)
        image = self.image(quote.workload)
        await self.check_image(image)
        code, out, _, truncated = await self.runner.call(
            [
                "create",
                "--rm",
                "--pull",
                "never",
                "--name",
                self.slot,
                "--label",
                f"{LABEL}={client_token}",
                "--gpus",
                f"device={settings.device}",
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--cap-add",
                "CHOWN",
                "--security-opt",
                "no-new-privileges",
                "--pids-limit",
                "256",
                "--memory",
                f"{settings.memory_gib}g",
                "--cpus",
                str(settings.cpus),
                "--log-driver",
                "none",
                "--no-healthcheck",
                "--env",
                "HOME=/tmp",
                "--env",
                "XDG_CACHE_HOME=/tmp",
                "--tmpfs",
                f"/workspace:rw,nosuid,nodev,size={settings.workspace_gib}g,mode=0755",
                "--tmpfs",
                "/tmp:rw,nosuid,nodev,size=512m,mode=1777",  # noqa: S108 - container tmpfs
                "--user",
                "0:0",
                "--entrypoint",
                "/usr/bin/python3",
                image,
                "-I",
                "-c",
                SUPERVISOR,
                f"{WORKSPACE}/{client_token}",
                str(int(enforced.timestamp())),
            ]
        )
        container = out.decode("ascii", errors="replace").strip()
        if code != 0 or truncated or not CONTAINER_ID.fullmatch(container):
            raise ToolError(
                "Owned Docker create returned an uncertain result. Reconcile the lease."
            )
        if enforced <= datetime.now(UTC):
            raise ToolError("Owned Docker lease expired during creation")
        if (await self.runner.call(["start", container]))[0] != 0:
            raise ToolError("Owned Docker start failed. Reconcile the lease.")
        for _ in range(5):
            status = await self.runner.call(
                [
                    "exec",
                    "--user",
                    UID,
                    container,
                    "/usr/bin/test",
                    "-d",
                    f"{WORKSPACE}/{client_token}",
                ]
            )
            if status[0] == 0:
                break
            await asyncio.sleep(0.2)
        else:
            raise ToolError("Owned Docker workspace was not initialized. Reconcile the lease.")
        return Provisioned(resource_id=client_token, enforced_deadline=enforced)

    async def reconcile(self, client_token: str) -> Reconciliation:
        lease = self.store.get(client_token)
        await self.verify_scope(lease.provider_scope)
        if await self.find(client_token):
            return Reconciliation(
                resource=Provisioned(
                    resource_id=client_token,
                    enforced_deadline=lease.deadline,
                ),
                definitive=True,
            )
        # Past the absolute supervisor deadline no late create can execute workload.
        expired = datetime.now(UTC) > lease.deadline + timedelta(seconds=60)
        return Reconciliation(resource=None, definitive=expired, creation_fenced=expired)

    async def terminate(self, resource_id: str) -> bool:
        await self.verify_scope(self.store.get(resource_id).provider_scope)
        if container := await self.find(resource_id):
            await self.runner.call(["rm", "-f", container])
        return await self.find(resource_id) is None

    async def run(
        self,
        lease: Lease,
        argv: list[str],
        timeout_seconds: int,
        on_output: OutputSink | None = None,
    ) -> CommandResult:
        await self.verify_scope(lease.provider_scope)
        container = await self.find(lease.lease_id)
        if container is None:
            raise ToolError("Owned Docker container is unavailable")
        code, out, err, truncated = await self.runner.call(
            [
                "exec",
                "--user",
                UID,
                "--workdir",
                f"{WORKSPACE}/{lease.lease_id}",
                container,
                "/usr/bin/timeout",
                "--kill-after=1",
                "--",
                str(timeout_seconds),
                *argv,
            ],
            timeout_seconds=timeout_seconds,
            on_output=on_output,
        )
        return CommandResult(
            lease_id=lease.lease_id,
            exit_code=code,
            stdout=out.decode(errors="replace"),
            stderr=err.decode(errors="replace"),
            truncated=truncated,
            simulation=False,
        )

    async def transfer(
        self,
        lease: Lease,
        remote: str,
        *,
        content: bytes | None,
        limit: int,
        timeout_seconds: int,
    ) -> bytes:
        await self.verify_scope(lease.provider_scope)
        container = await self.find(lease.lease_id)
        if container is None:
            raise ToolError("Owned Docker container is unavailable")
        base = f"{WORKSPACE}/{lease.lease_id}"
        if not remote.startswith(base + "/"):
            raise ToolError("Artifact does not belong to this lease")
        direction = "download" if content is None else "upload"
        code, out, _, truncated = await self.runner.call(
            [
                "exec",
                "-i",
                "--user",
                UID,
                container,
                "/usr/bin/python3",
                "-I",
                "-c",
                FILE_TRANSFER,
                direction,
                base,
                remote.removeprefix(base + "/"),
                str(limit),
            ],
            timeout_seconds=timeout_seconds,
            stdin=content,
            output_limit=limit,
        )
        if code != 0 or truncated:
            raise ToolError("Docker artifact was unavailable, exceeded its allowance or was unsafe")
        return out
