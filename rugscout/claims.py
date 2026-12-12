"""Single-use claims (payment signatures, already-posted pools) in Upstash Redis, with an in-memory fallback.

The fallback is for local development only: serverless instances do not share memory, so set
UPSTASH_REDIS_REST_URL / UPSTASH_REDIS_REST_TOKEN in production or a payment could be reused across instances.
"""

from __future__ import annotations

import asyncio
import time
from typing import Dict, Optional

from .http import PostJSON, UpstreamError, http_post_json


class ClaimStore:
    def __init__(self, rest_url: str = "", rest_token: str = "", post_json: Optional[PostJSON] = None) -> None:
        self.rest_url = rest_url.rstrip("/")
        self.rest_token = rest_token
        self._post = post_json or http_post_json
        self._memory: Dict[str, float] = {}
        self._lock = asyncio.Lock()

    @property
    def shared(self) -> bool:
        return bool(self.rest_url and self.rest_token)

    async def _command(self, *args: str):
        response = await self._post(self.rest_url, json_body=list(args), headers={"Authorization": f"Bearer {self.rest_token}"})
        if not isinstance(response, dict) or "error" in response:
            raise UpstreamError(502, "redis command failed")
        return response.get("result")

    async def claim(self, key: str, ttl_seconds: int) -> bool:
        """Atomically mark `key` as used. False if it was already used."""
        if self.shared:
            return await self._command("SET", key, "1", "NX", "EX", str(max(60, int(ttl_seconds)))) is not None
        async with self._lock:
            now = time.time()
            for stale in [k for k, until in self._memory.items() if until <= now]:
                del self._memory[stale]
            if key in self._memory:
                return False
            self._memory[key] = now + ttl_seconds
            return True

    async def release(self, key: str) -> None:
        if self.shared:
            try:
                await self._command("DEL", key)
            except UpstreamError:
                pass
            return
        async with self._lock:
            self._memory.pop(key, None)
