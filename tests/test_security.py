import ast
import sqlite3
from decimal import Decimal
from pathlib import Path

import pytest

from gpu_scout.broker import Broker
from gpu_scout.errors import ToolError
from gpu_scout.models import ArtifactRequest, Offer, QuoteRequest, RentRequest, Workload
from gpu_scout.paths import local_artifact, remote_artifact
from gpu_scout.providers.mock import MockProvider
from gpu_scout.store import Store


@pytest.mark.parametrize(
    "path",
    [
        "../outside",
        ".env",
        ".env.production",
        "nested/.env.local",
        ".aws/credentials",
        ".ssh/id_rsa",
        ".git/config",
        "secret.pem",
        "secret.key",
        "secret.key.",
        ".aws./credentials",
        "NUL",
        "COM1.txt",
        "secre~1.key",
        "file ",
        "C:\\Windows\\win.ini",
    ],
)
def test_sensitive_local_paths_denied(tmp_path: Path, path: str) -> None:
    with pytest.raises(ToolError):
        local_artifact(tmp_path, path, download=False)


@pytest.mark.parametrize(
    "path",
    [
        "/etc/passwd",
        "/workspace/gpu-scout/../key",
        "/workspace/gpu-scout",
        "/workspace/gpu-scout-evil/file",
        "/workspace/gpu-scout/a\\b",
        "/workspace/gpu-scout/a\x00b",
    ],
)
def test_remote_traversal_denied(path: str) -> None:
    with pytest.raises(ToolError):
        remote_artifact(path)


def test_no_print_calls_in_server_source() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "gpu_scout"
    for file in root.rglob("*.py"):
        tree = ast.parse(file.read_text(encoding="utf-8"))
        assert not any(
            isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "print"
            for n in ast.walk(tree)
        ), file


class PaidDouble(MockProvider):
    """Simulate an adapter classified as paid without making network calls."""

    simulation = False

    async def survey(self, workload: Workload) -> list[Offer]:
        return [o.model_copy(update={"simulation": False}) for o in await super().survey(workload)]


async def test_paid_calls_need_both_operator_enable_and_quote_approval(
    tmp_path: Path,
    workload: Workload,
) -> None:
    provider = PaidDouble()
    broker = Broker(Store(tmp_path / "ledger.sqlite3", Decimal("10")), [provider])
    quote = await broker.quote(
        QuoteRequest(
            provider="mock",
            offer_id="fast-4090",
            workload=workload,
            ttl_minutes=30,
            max_spend_usd=Decimal("2"),
        )
    )
    request = RentRequest(quote_id=quote.quote_id, idempotency_key="paid")
    with pytest.raises(ToolError, match="disabled"):
        await broker.rent(request)
    broker.allow_paid = True
    with pytest.raises(ToolError, match="approval"):
        await broker.rent(request)
    assert provider.creates == 0
    broker.store.approve_quote(quote.quote_id, broker.clock())
    assert (await broker.rent(request)).state == "active"


async def test_live_offer_without_enforced_deadline_is_not_rentable(
    broker: Broker,
    provider: MockProvider,
    workload: Workload,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = provider.survey

    async def unsafe(workload: Workload) -> list[Offer]:
        return [
            o.model_copy(update={"supports_enforced_deadline": False})
            for o in await original(workload)
        ]

    monkeypatch.setattr(provider, "survey", unsafe)
    with pytest.raises(ToolError, match="deadline/billing"):
        await broker.quote(
            QuoteRequest(
                provider="mock",
                offer_id="fast-4090",
                workload=workload,
                ttl_minutes=30,
                max_spend_usd=Decimal("2"),
            )
        )
    assert provider.creates == 0


async def test_artifact_hash_and_no_overwrite_or_budget_bloat(
    broker: Broker,
    workload: Workload,
    tmp_path: Path,
) -> None:
    quote = await broker.quote(
        QuoteRequest(
            provider="mock",
            offer_id="fast-4090",
            workload=workload,
            ttl_minutes=30,
            max_spend_usd=Decimal("2"),
        )
    )
    lease = await broker.rent(RentRequest(quote_id=quote.quote_id, idempotency_key="files"))
    (tmp_path / "input.txt").write_bytes(b"test artifact")
    remote = f"/workspace/gpu-scout/{lease.lease_id}/input.txt"
    uploaded = await broker.sync(
        ArtifactRequest(
            lease_id=lease.lease_id, direction="upload", local_path="input.txt", remote_path=remote
        ),
        tmp_path,
    )
    downloaded = await broker.sync(
        ArtifactRequest(
            lease_id=lease.lease_id,
            direction="download",
            local_path="output.txt",
            remote_path=remote,
        ),
        tmp_path,
    )
    assert uploaded.sha256 == downloaded.sha256
    assert (tmp_path / "output.txt").read_bytes() == b"test artifact"
    with pytest.raises(ToolError, match="new file"):
        await broker.sync(
            ArtifactRequest(
                lease_id=lease.lease_id,
                direction="download",
                local_path="output.txt",
                remote_path=remote,
            ),
            tmp_path,
        )
    with pytest.raises(ToolError, match="allowance"):
        broker.store.reserve_transfer(lease.lease_id, "download", 20_000_000, 10_000_000)


def test_schema_version_fail_closed(tmp_path: Path) -> None:
    path = tmp_path / "future.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version=999")
    with pytest.raises(ToolError, match="Unsupported ledger schema"):
        Store(path, Decimal("10"))
