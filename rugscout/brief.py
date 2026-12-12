"""The scheduled brief: scout new Solana pools, keep tokens not reported in the last 48h, post to Telegram."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Awaitable, Callable, Optional

from .service import RugScout
from .telegram import format_brief

DEDUPE_SECONDS = 48 * 3600
Sender = Callable[[str], Awaitable[None]]


async def run_brief(scout: RugScout, *, max_items: int, send: Optional[Sender] = None, now: Optional[datetime] = None) -> str:
    """Returns the brief text. With `send`, posts it and marks the tokens as reported (unmarked again if posting fails)."""
    report = await scout.scout_new_pools(limit=max(1, max_items) * 2)
    fresh, claimed = [], []
    for result in report["results"]:
        if len(fresh) >= max_items:
            break
        key = f"rugscout:brief:{result['token']}"
        if send is None or await scout.claims.claim(key, DEDUPE_SECONDS):
            fresh.append(result)
            if send is not None:
                claimed.append(key)
    text = format_brief(fresh, report["source"], now or datetime.now(timezone.utc))
    if send is not None:
        try:
            await send(text)
        except Exception:
            for key in claimed:
                await scout.claims.release(key)
            raise
    return text
