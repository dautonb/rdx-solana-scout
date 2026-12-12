"""Tiny async HTTP helpers. httpx is imported lazily so the pure modules stay testable without it.

Every network call in the project goes through a function with this signature, so tests inject fakes.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict, Mapping, Optional

GetJSON = Callable[..., Awaitable[Any]]
PostJSON = Callable[..., Awaitable[Any]]


class UpstreamError(Exception):
    """An upstream service (CoinGecko, Solana RPC, Telegram, Redis) answered with an error."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.message = message


async def http_get_json(
    url: str,
    *,
    params: Optional[Mapping[str, str]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 15.0,
) -> Any:
    import httpx

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        response = await client.get(url, params=params, headers=headers)
    if response.status_code >= 400:
        raise UpstreamError(response.status_code, response.text[:300])
    return response.json()


async def http_post_json(
    url: str,
    *,
    json_body: Any,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 15.0,
) -> Any:
    import httpx

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        response = await client.post(url, json=json_body, headers=headers)
    if response.status_code >= 400:
        raise UpstreamError(response.status_code, response.text[:300])
    return response.json()
