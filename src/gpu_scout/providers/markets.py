"""Read-only Vast.ai and Runpod Pod catalogs."""

import hashlib
import math
import re
from datetime import UTC, datetime
from typing import Any

from gpu_scout.costing import usd
from gpu_scout.estimator import estimate
from gpu_scout.models import Offer, SurveyRequest
from gpu_scout.providers.base import CatalogProvider
from gpu_scout.providers.http import ProviderHTTP, decimal_field, rows

VAST_URL = "https://console.vast.ai/api/v0/bundles"
RUNPOD_URL = "https://api.runpod.io/v2/catalog/gpus"
ISO_COUNTRY = re.compile(r"^[a-z]{2}$")
GPU_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _().+\-]{0,99}$")


def country(value: object) -> str:
    suffix = value.rsplit(",", 1)[-1].strip().lower() if isinstance(value, str) else ""
    return suffix if ISO_COUNTRY.fullmatch(suffix) else "unknown"


def name(value: object) -> str:
    if not isinstance(value, str) or not GPU_NAME.fullmatch(value):
        raise ValueError("Invalid GPU display name")
    return value


class VastMarket(CatalogProvider):
    name = "vast"

    def __init__(self, http: ProviderHTTP) -> None:
        self.http = http

    async def search(self, request: SurveyRequest) -> list[Offer]:
        min_vram = max(request.min_vram_gib, estimate(request.workload).recommended_vram_gib)
        payload: dict[str, object] = {
            "limit": 100,
            "type": "on-demand",
            "verified": {"eq": True},
            "rentable": {"eq": True},
            "rented": {"eq": False},
            "gpu_arch": {"eq": "nvidia"},
            "num_gpus": {"eq": request.gpu_count},
            "gpu_ram": {"gte": math.ceil(min_vram * 1024)},
            "allocated_storage": math.ceil(
                max(
                    8,
                    request.workload.checkpoint_gb
                    + request.workload.image_gb
                    + request.workload.output_gb
                    + 3,
                )
            ),
        }
        if request.regions:
            countries = [
                region.upper() for region in request.regions if ISO_COUNTRY.fullmatch(region)
            ]
            if not countries:
                return []
            payload["geolocation"] = {"in": countries}
        if not request.allow_unrated:
            payload["reliability"] = {"gte": request.min_reliability}
        data = await self.http.request("POST", VAST_URL, payload=payload)
        now = datetime.now(UTC)
        offers = []
        for row in rows(data, "offers"):
            if (
                row.get("rentable") is not True
                or row.get("rented") is not False
                or row.get("verification") != "verified"
                or row.get("is_bid") is not False
            ):
                continue
            try:
                offers.append(self.normalize(row, now))
            except (KeyError, TypeError, ValueError, ArithmeticError):
                continue
        return offers

    @staticmethod
    def normalize(row: dict[str, Any], now: datetime) -> Offer:
        if type(row["id"]) is not int or row["id"] <= 0:
            raise ValueError("Invalid Vast offer identifier")
        reliability = row.get("reliability2", row.get("reliability"))
        return Offer(
            provider="vast",
            offer_id=str(row["id"]),
            gpu_name=name(row["gpu_name"]),
            vram_gib=float(decimal_field(row["gpu_ram"]) / 1024),
            gpu_count=row["num_gpus"],
            region=country(row.get("geolocation")),
            reliability=float(decimal_field(reliability)) if reliability is not None else None,
            hourly_rate_usd=usd(decimal_field(row["dph_total"])),
            download_mbps=float(decimal_field(row["inet_down"])),
            upload_mbps=float(decimal_field(row["inet_up"])),
            ingress_usd_per_gb=usd(decimal_field(row["inet_down_cost"])),
            egress_usd_per_gb=usd(decimal_field(row["inet_up_cost"])),
            startup_seconds=90,
            observed_at=now,
            source_notes=[
                "Vast verified on-demand listing. Startup is an assumption.",
                "Bandwidth is treated as Mbps. Verify effective transfer speed.",
                "Market estimate only. GPU Scout cannot begin a strictly capped Vast lease.",
            ],
        )


class RunpodMarket(CatalogProvider):
    name = "runpod"

    def __init__(self, http: ProviderHTTP) -> None:
        self.http = http

    async def search(self, request: SurveyRequest) -> list[Offer]:
        # The catalog has no historical reliability score. Do not spend an API call
        # for a request that would discard every result.
        if not request.allow_unrated or request.required_compliance:
            return []
        params = {
            "include": "AVAILABILITY",
            "product": "POD",
            "cloud": "SECURE",
            "count": str(request.gpu_count),
        }
        if request.regions:
            countries = [
                region.upper() for region in request.regions if ISO_COUNTRY.fullmatch(region)
            ]
            if not countries:
                return []
            params["countryCodes"] = ",".join(countries)
        data = await self.http.request("GET", RUNPOD_URL, params=params)
        now = datetime.now(UTC)
        offers = []
        for row in rows(data, "gpus"):
            try:
                offers.extend(self.normalize(row, request.gpu_count, now))
            except (KeyError, TypeError, ValueError, ArithmeticError):
                continue
        return offers

    @staticmethod
    def normalize(row: dict[str, Any], count: int, now: datetime) -> list[Offer]:
        if (
            row.get("secure") is not True
            or row.get("manufacturer") != "NVIDIA"
            or row.get("availability") not in {"LOW", "MEDIUM", "HIGH"}
            or type(row["maxCount"]["secure"]) is not int
            or row["maxCount"]["secure"] < count
        ):
            return []
        regions = set()
        for dc in row.get("dataCenters", []):
            if not isinstance(dc, dict) or dc.get("availability") in {None, "NONE"}:
                continue
            code = dc.get("countryCode")
            if code is None and isinstance(dc.get("id"), str):
                code = dc["id"].split("-", 1)[0]
            if country(code) not in {"unknown", "eu"}:
                regions.add(country(code))
        if not regions:
            regions.add("unknown")
        offers = []
        for region in sorted(regions):
            identity = hashlib.sha256(f"{row['id']}:{region}:{count}".encode()).hexdigest()[:24]
            offers.append(
                Offer(
                    provider="runpod",
                    offer_id=identity,
                    gpu_name=name(row["name"]),
                    vram_gib=float(decimal_field(row["memory"])),
                    gpu_count=count,
                    region=region,
                    reliability=None,
                    hourly_rate_usd=usd(decimal_field(row["price"]["secure"]) * count),
                    download_mbps=100,
                    upload_mbps=100,
                    startup_seconds=120,
                    observed_at=now,
                    source_notes=[
                        "Runpod Secure Pod catalog estimate. Prices can differ by location.",
                        "Reliability unknown. Uses 100 Mbps each way and 120 seconds startup.",
                        "Catalog estimate excludes disk and any applicable transfer fees.",
                        "GPU Scout cannot begin a strictly capped Runpod lease.",
                    ],
                )
            )
        return offers
