"""A few Redis commands over the Upstash REST API, with an in-memory stand-in for local runs and tests."""

from __future__ import annotations

import time
from typing import Dict, List, Optional, Set

from .http import PostJSON, UpstreamError, http_post_json


class KV:
    def __init__(self, rest_url: str = "", rest_token: str = "", post_json: Optional[PostJSON] = None) -> None:
        self.rest_url = rest_url.rstrip("/")
        self.rest_token = rest_token
        self._post = post_json or http_post_json
        self._sets: Dict[str, Set[str]] = {}
        self._hashes: Dict[str, Dict[str, str]] = {}
        self._expiry: Dict[str, float] = {}

    @property
    def shared(self) -> bool:
        return bool(self.rest_url and self.rest_token)

    async def _cmd(self, *args: str):
        response = await self._post(self.rest_url, json_body=[str(a) for a in args], headers={"Authorization": f"Bearer {self.rest_token}"})
        if not isinstance(response, dict) or "error" in response:
            raise UpstreamError(502, "redis command failed")
        return response.get("result")

    def _alive(self, key: str) -> None:
        until = self._expiry.get(key)
        if until is not None and until <= time.time():
            self._sets.pop(key, None)
            self._hashes.pop(key, None)
            self._expiry.pop(key, None)

    async def sadd(self, key: str, *members: str) -> None:
        if self.shared:
            await self._cmd("SADD", key, *members)
            return
        self._alive(key)
        self._sets.setdefault(key, set()).update(members)

    async def srem(self, key: str, *members: str) -> None:
        if self.shared:
            await self._cmd("SREM", key, *members)
            return
        self._sets.get(key, set()).difference_update(members)

    async def smembers(self, key: str) -> List[str]:
        if self.shared:
            return sorted(await self._cmd("SMEMBERS", key) or [])
        self._alive(key)
        return sorted(self._sets.get(key, set()))

    async def hset(self, key: str, mapping: Dict[str, str]) -> None:
        if self.shared:
            flat = [x for pair in mapping.items() for x in pair]
            await self._cmd("HSET", key, *flat)
            return
        self._alive(key)
        self._hashes.setdefault(key, {}).update({k: str(v) for k, v in mapping.items()})

    async def hgetall(self, key: str) -> Dict[str, str]:
        if self.shared:
            flat = await self._cmd("HGETALL", key) or []
            if isinstance(flat, dict):
                return flat
            return dict(zip(flat[::2], flat[1::2]))
        self._alive(key)
        return dict(self._hashes.get(key, {}))

    async def delete(self, *keys: str) -> None:
        if self.shared:
            await self._cmd("DEL", *keys)
            return
        for key in keys:
            self._sets.pop(key, None)
            self._hashes.pop(key, None)

    async def expire(self, key: str, seconds: int) -> None:
        if self.shared:
            await self._cmd("EXPIRE", key, str(int(seconds)))
            return
        self._expiry[key] = time.time() + seconds
