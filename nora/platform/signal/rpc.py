"""Shared JSON-RPC HTTP transport for signal-cli's /api/v1/rpc endpoint."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import aiohttp


@dataclass(frozen=True)
class SignalRpcResponse:
    """HTTP status, Retry-After header, and JSON body decoded only on HTTP 200."""

    status: int
    payload: Any = None
    retry_after: str | None = None


class SignalRpcClient:
    """Posts single or batched JSON-RPC 2.0 requests to one signal-cli daemon."""

    def __init__(self, base_url: str, *, timeout: float = 10.0) -> None:
        self._url = f"{base_url.rstrip('/')}/api/v1/rpc"
        self._timeout = aiohttp.ClientTimeout(total=timeout)

    @property
    def url(self) -> str:
        return self._url

    async def post_raw(
        self,
        payload: Mapping[str, Any] | Sequence[Mapping[str, Any]],
        *,
        client_timeout: aiohttp.ClientTimeout | float | None = None,
    ) -> SignalRpcResponse:
        """POST a JSON-RPC payload and read JSON only when the daemon answers HTTP 200."""
        effective_timeout = (
            self._timeout if client_timeout is None
            else client_timeout if isinstance(client_timeout, aiohttp.ClientTimeout)
            else aiohttp.ClientTimeout(total=client_timeout)
        )
        async with (
            aiohttp.ClientSession(timeout=effective_timeout) as session,
            session.post(self._url, json=payload) as resp,
        ):
            if resp.status != 200:
                return SignalRpcResponse(
                    status=resp.status,
                    retry_after=resp.headers.get("Retry-After"),
                )
            return SignalRpcResponse(status=resp.status, payload=await resp.json())

    async def call(
        self,
        method: str,
        params: Mapping[str, Any],
        *,
        request_id: str | None = None,
        client_timeout: aiohttp.ClientTimeout | float | None = None,
    ) -> SignalRpcResponse:
        """Invoke one JSON-RPC 2.0 method and return status, headers, and body."""
        payload = {
            "jsonrpc": "2.0",
            "method": method,
            "params": params,
            "id": request_id if request_id is not None else f"nora-{method}",
        }
        return await self.post_raw(payload, client_timeout=client_timeout)

    async def batch(
        self,
        calls: Sequence[tuple[str, str, Mapping[str, Any]]],
        *,
        client_timeout: aiohttp.ClientTimeout | float | None = None,
    ) -> SignalRpcResponse:
        """Post a JSON-RPC 2.0 batch of (request_id, method, params) tuples."""
        payload = [
            {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
            for req_id, method, params in calls
        ]
        return await self.post_raw(payload, client_timeout=client_timeout)
