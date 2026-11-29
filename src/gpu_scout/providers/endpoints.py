"""Discovery of exact OpenRouter routes for caller-budgeted, text-only inference."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from pydantic import TypeAdapter

from gpu_scout.costing import usd
from gpu_scout.errors import ToolError
from gpu_scout.models import EndpointRequest, EndpointRoute, ModelID
from gpu_scout.providers.http import ProviderHTTP, decimal_field, rows

OPENROUTER = "https://openrouter.ai/api/v1"
model_id = TypeAdapter(ModelID)


class OpenRouterCatalog:
    def __init__(self, http: ProviderHTTP) -> None:
        self.http = http

    async def route(self, request: EndpointRequest) -> EndpointRoute:
        if "/" not in request.model or ":" in request.model:
            raise ToolError("Use an exact OpenRouter model ID in author/model form")
        if request.require_zdr:
            if self.http.key is None:
                raise ToolError("The ZDR catalog requires OPENROUTER_API_KEY")
            records = rows(await self.http.request("GET", f"{OPENROUTER}/endpoints/zdr"), "data")
        else:
            data = await self.http.request(
                "GET", f"{OPENROUTER}/models/{request.model}/endpoints", missing_ok=True
            )
            if data is None:
                raise ToolError("Model is absent from the OpenRouter endpoint catalog")
            if not isinstance(data, dict) or not isinstance(data.get("data"), dict):
                raise ToolError("Invalid OpenRouter endpoint catalog response")
            model = data["data"]
            if model.get("id") != request.model:
                raise ToolError("OpenRouter catalog did not confirm the exact requested model")
            records = rows(model, "endpoints")
        candidates = []
        for row in records:
            try:
                candidate = self.candidate(row, request)
            except (KeyError, TypeError, ValueError, ArithmeticError):
                continue
            if candidate is not None:
                candidates.append(candidate)
        if not candidates:
            raise ToolError("No active route fits the model, token limits, provider policy and cap")
        return min(candidates, key=lambda route: (route.estimated_max_usd, route.upstream or ""))

    @staticmethod
    def candidate(row: dict[str, Any], request: EndpointRequest) -> EndpointRoute | None:
        if row.get("model_id", request.model if not request.require_zdr else None) != request.model:
            return None
        slug = model_id.validate_python(row["tag"], strict=True)
        if ":" in slug or (request.allowed_providers and slug not in request.allowed_providers):
            return None
        if type(row.get("status")) is not int or row["status"] != 0:
            return None
        context = row["context_length"]
        input_limit = row.get("max_prompt_tokens") or context
        output_limit = row["max_completion_tokens"]
        if (
            any(type(x) is not int for x in (context, input_limit, output_limit))
            or request.input_tokens + request.max_output_tokens > context
            or request.input_tokens > input_limit
            or request.max_output_tokens > output_limit
        ):
            return None
        pricing = row["pricing"]
        prompt, completion, base = (
            decimal_field(pricing["prompt"]),
            decimal_field(pricing["completion"]),
            decimal_field(pricing.get("request", "0")),
        )
        cost = usd(prompt * request.input_tokens + completion * request.max_output_tokens + base)
        if cost > request.max_spend_usd:
            return None
        million = Decimal(1_000_000)
        return EndpointRoute(
            provider="openrouter",
            model=request.model,
            upstream=slug,
            base_url=OPENROUTER,
            api_key_env="OPENROUTER_API_KEY",
            estimated_max_usd=cost,
            simulation=False,
            observed_at=datetime.now(UTC),
            price_input_per_million_usd=format(prompt * million, "f"),
            price_output_per_million_usd=format(completion * million, "f"),
            max_output_tokens=request.max_output_tokens,
            require_zdr=request.require_zdr,
            warnings=[
                "Discovery only. No prompt was transmitted and no spend was authorized.",
                "Estimate assumes the supplied token counts and one text completion.",
                "Pin the upstream with provider.only, disable fallbacks, and use the output limit.",
                "Apply provider price controls in the calling client. Prices can change.",
            ],
        )
