import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from mcp import Client
from pydantic import SecretStr, ValidationError

from gpu_scout.broker import Broker
from gpu_scout.errors import ToolError
from gpu_scout.models import EndpointRequest, QuoteRequest, SurveyRequest, Workload
from gpu_scout.providers.endpoints import OPENROUTER, OpenRouterCatalog
from gpu_scout.providers.http import ProviderHTTP
from gpu_scout.providers.markets import RUNPOD_URL, VAST_URL, RunpodMarket, VastMarket
from gpu_scout.server import create_server
from gpu_scout.store import Store

MODEL = "org/test-model"


def endpoint(tag: str = "host/gpu", **changes: object) -> dict[str, object]:
    return {
        "tag": tag,
        "model_id": MODEL,
        "status": 0,
        "context_length": 4096,
        "max_completion_tokens": 1000,
        "max_prompt_tokens": None,
        "pricing": {"prompt": "0.000001", "completion": "0.000003", "request": "0.000005"},
        **changes,
    }


def routing(**changes: object) -> EndpointRequest:
    return EndpointRequest.model_validate(
        {
            "model": MODEL,
            "input_tokens": 1000,
            "max_output_tokens": 300,
            "max_spend_usd": "0.01",
            **changes,
        }
    )


async def test_openrouter_prefers_cheapest_eligible_provider_through_mcp(
    broker: Broker,
    tmp_path: Path,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == f"{OPENROUTER}/models/{MODEL}/endpoints"
        assert request.method == "GET" and not request.content
        return httpx.Response(
            200,
            json={
                "data": {
                    "id": MODEL,
                    "endpoints": [
                        endpoint("bad/offline", status=-1),
                        endpoint("bad/limit", max_completion_tokens=2),
                        endpoint("bad/mismatch", model_id="someone/else"),
                        endpoint("bad/nan", pricing={"prompt": "NaN", "completion": "0"}),
                        endpoint(
                            "host/high", pricing={"prompt": "0.000005", "completion": "0.000005"}
                        ),
                        endpoint(),
                    ],
                }
            },
        )

    catalog = OpenRouterCatalog(ProviderHTTP(None, httpx.MockTransport(handler)))
    async with Client(create_server(broker, tmp_path, catalog)) as client:
        result = await client.call_tool(
            "route_llm_endpoint",
            {
                "request": routing().model_dump(mode="json"),
            },
        )
    assert not result.is_error
    assert result.structured_content["upstream"] == "host/gpu"
    assert result.structured_content["estimated_max_usd"] == "0.001905"
    assert not result.structured_content["simulation"]


async def test_zdr_uses_distinct_catalog_and_exact_requested_model() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == f"{OPENROUTER}/endpoints/zdr"
        assert request.headers["authorization"] == "Bearer test-key"
        return httpx.Response(
            200,
            json={
                "data": [
                    endpoint(),
                    endpoint("bad/mismatch", model_id="other/model"),
                ]
            },
        )

    http = ProviderHTTP(SecretStr("test-key"), httpx.MockTransport(handler))
    route = await OpenRouterCatalog(http).route(routing(require_zdr=True))
    assert route.require_zdr and route.upstream == "host/gpu"
    assert "test-key" not in route.model_dump_json()
    with pytest.raises(ToolError, match="fits"):
        await OpenRouterCatalog(http).route(routing(require_zdr=True, max_spend_usd="0.001"))
    with pytest.raises(ToolError, match="fits"):
        await OpenRouterCatalog(http).route(
            routing(
                require_zdr=True,
                allowed_providers=["other/host"],
            )
        )


@pytest.mark.parametrize("model", ["../../x", "org/%2e%2e", "https://evil.test/a", "/external"])
def test_model_id_cannot_change_http_origin_or_path(model: str) -> None:
    with pytest.raises(ValidationError):
        routing(model=model)


async def test_http_refuses_redirects_and_redacts_provider_bodies(
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        return httpx.Response(
            307,
            headers={"Location": "https://never.example/"},
            text="fixture-provider-body-private",
        )

    http = ProviderHTTP(SecretStr("fixture-private-key"), httpx.MockTransport(handler))
    with pytest.raises(ToolError, match="307") as failure:
        await http.request("GET", OPENROUTER)
    assert calls == ["openrouter.ai"]
    assert "fixture-private" not in caplog.text
    assert "provider-body-private" not in str(failure.value)


async def test_http_caps_response_bytes() -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=b"X" * 120))
    with pytest.raises(ToolError, match="size limit"):
        await ProviderHTTP(None, transport).request("GET", OPENROUTER, limit=64)


def vast_offer(**changes: object) -> dict[str, object]:
    return {
        "id": 99,
        "rentable": True,
        "rented": False,
        "verification": "verified",
        "is_bid": False,
        "gpu_name": "RTX 4090",
        "gpu_ram": 24576,
        "num_gpus": 1,
        "geolocation": "London, GB",
        "reliability2": 0.99,
        "dph_total": 0.42,
        "inet_down": 500,
        "inet_up": 300,
        "inet_down_cost": 0.002,
        "inet_up_cost": 0.01,
        **changes,
    }


async def test_live_market_survey_merges_costs_and_refuses_paid_quotes(
    tmp_path: Path,
    workload: Workload,
) -> None:
    called = set()

    def handler(request: httpx.Request) -> httpx.Response:
        called.add(request.url.host)
        if request.url.host == "console.vast.ai":
            assert request.method == "POST" and str(request.url) == VAST_URL
            body = json.loads(request.content)
            assert body["allocated_storage"] >= 48
            return httpx.Response(
                200,
                json={
                    "offers": [
                        vast_offer(),
                        vast_offer(id=4, verification="unverified"),
                        vast_offer(id=5, dph_total=-1),
                    ]
                },
            )
        assert str(request.url).startswith(RUNPOD_URL)
        assert request.url.params["product"] == "POD"
        return httpx.Response(
            200,
            json={
                "gpus": [
                    {
                        "id": "NVIDIA RTX 4090",
                        "name": "RTX 4090",
                        "manufacturer": "NVIDIA",
                        "memory": 24,
                        "secure": True,
                        "price": {"secure": 0.44},
                        "maxCount": {"secure": 2},
                        "availability": "HIGH",
                        "dataCenters": [{"id": "GB-LON-1", "availability": "HIGH"}],
                    }
                ]
            },
        )

    http = ProviderHTTP(None, httpx.MockTransport(handler))
    broker = Broker(
        Store(tmp_path / "lease.sqlite3", Decimal("10")), [VastMarket(http), RunpodMarket(http)]
    )
    default = await broker.survey(SurveyRequest(workload=workload, min_vram_gib=16.0))
    assert [result.offer.provider for result in default.offers] == ["vast"]
    assert called == {"console.vast.ai"}
    result = await broker.survey(
        SurveyRequest(
            workload=workload,
            min_vram_gib=16.0,
            allow_unrated=True,
            regions=["gb"],
        )
    )
    assert [row.offer.provider for row in result.offers] == ["vast", "runpod"]
    vast, runpod = result.offers
    assert vast.transfer_usd > 0 and runpod.offer.reliability is None
    assert not vast.offer.bounded_billing and not runpod.offer.bounded_billing
    with pytest.raises(ToolError, match="survey-only"):
        await broker.quote(
            QuoteRequest(
                provider="vast",
                offer_id="99",
                workload=workload,
                ttl_minutes=60,
                max_spend_usd=Decimal("3"),
            )
        )


async def test_catalog_failure_is_partial_and_does_not_echo_credentials(
    tmp_path: Path,
    workload: Workload,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.runpod.io":
            return httpx.Response(429, text="concealed-response-fixture")
        return httpx.Response(200, json={"offers": [vast_offer()]})

    http = ProviderHTTP(None, httpx.MockTransport(handler))
    broker = Broker(
        Store(tmp_path / "lease.sqlite3", Decimal("10")), [VastMarket(http), RunpodMarket(http)]
    )
    result = await broker.survey(
        SurveyRequest(
            workload=workload,
            min_vram_gib=16.0,
            allow_unrated=True,
        )
    )
    assert result.unavailable_providers == ["runpod"]
    assert len(result.offers) == 1
    assert "concealed-response-fixture" not in caplog.text
