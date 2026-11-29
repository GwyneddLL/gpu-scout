"""Bounded provider HTTP with no redirects, inherited proxy or response-body diagnostics."""

import asyncio
import json
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
from pydantic import SecretStr

from gpu_scout.errors import ToolError


class ProviderHTTP:
    def __init__(
        self,
        key: SecretStr | None,
        transport: httpx.AsyncBaseTransport | None = None,
        *,
        verify: bool = True,
    ) -> None:
        self.key = key
        self.transport = transport
        self.verify = verify

    async def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str] | None = None,
        payload: object = None,
        timeout_seconds: float = 8.0,
        limit: int = 4 * 1024 * 1024,
        raw: bool = False,
        missing_ok: bool = False,
    ) -> Any:
        headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
        if self.key is not None:
            headers["Authorization"] = f"Bearer {self.key.get_secret_value()}"
        try:
            async with (
                asyncio.timeout(timeout_seconds),
                httpx.AsyncClient(
                    timeout=httpx.Timeout(min(timeout_seconds, 8.0)),
                    follow_redirects=False,
                    trust_env=False,
                    transport=self.transport,
                    verify=self.verify,
                ) as client,
                client.stream(
                    method, url, params=params, json=payload, headers=headers
                ) as response,
            ):
                if response.status_code == 404 and missing_ok:
                    return None
                if not response.is_success:
                    raise ToolError(f"Provider returned HTTP {response.status_code}")
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ToolError("Provider sent unsupported content encoding")
                data = bytearray()
                if response.is_stream_consumed:
                    data.extend(response.content)
                else:
                    async for chunk in response.aiter_raw(chunk_size=64 * 1024):
                        if len(data) + len(chunk) > limit:
                            raise ToolError("Provider response exceeds size limit")
                        data.extend(chunk)
                if len(data) > limit:
                    raise ToolError("Provider response exceeds size limit")
                if raw:
                    return bytes(data)
                return json.loads(data, parse_float=Decimal) if data else {}
        except (httpx.HTTPError, TimeoutError, ValueError, UnicodeError, RecursionError):
            raise ToolError("Provider request failed or returned invalid data") from None


def decimal_field(value: object) -> Decimal:
    if not isinstance(value, (str, Decimal, int)) or isinstance(value, bool):
        raise ValueError("Invalid decimal field")
    if isinstance(value, str) and len(value) > 64:
        raise ValueError("Invalid decimal field")
    try:
        result = Decimal(value)
    except InvalidOperation:
        raise ValueError("Invalid decimal field") from None
    if not result.is_finite() or not 0 <= result <= 10**9:
        raise ValueError("Invalid decimal bounds")
    return result


def rows(data: object, field: str) -> list[dict[str, Any]]:
    if not isinstance(data, dict) or not isinstance(data.get(field), list):
        raise ToolError("Invalid provider catalog response")
    return [entry for entry in data[field][:5000] if isinstance(entry, dict)]
