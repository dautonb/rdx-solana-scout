"""Personal Telegram watches: a user asks to watch a token; the tracker run tells them if its liquidity is pulled
(down 50%+ since they subscribed) or the creator wallet dumps into the top pool ($1,000+ since they subscribed).
Each watch fires once and lasts 7 days."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional

from .store import KV

WATCH_SECONDS = 7 * 86400
MAX_PER_CHAT = 10
LIQUIDITY_DROP_PCT = -50.0
CREATOR_DUMP_USD = 1_000.0
MAX_TOKENS_PER_RUN = 200

Send = Callable[[str, str], Awaitable[None]]  # (chat_id, text)


def _k_watchers(mint: str) -> str:
    return f"rs:watch:{mint}"


def _k_chat(chat: str) -> str:
    return f"rs:chat:{chat}"


def _k_sub(chat: str, mint: str) -> str:
    return f"rs:sub:{chat}:{mint}"


WATCHED = "rs:watched"


async def subscribe(kv: KV, chat: str, mint: str, scan: Dict[str, Any], now: datetime) -> str:
    """Returns "ok", "exists" or "limit"."""
    mints = await kv.smembers(_k_chat(chat))
    if mint in mints:
        return "exists"
    if len(mints) >= MAX_PER_CHAT:
        return "limit"
    holders = scan.get("holders") or {}
    await kv.hset(_k_sub(chat, mint), {
        "liquidity": "" if scan.get("liquidity_usd") is None else str(scan["liquidity_usd"]),
        "at": now.isoformat(),
        "symbol": scan.get("symbol") or "",
        "score": str(scan["risk"]["score"]),
        "tier": scan["risk"]["tier"],
        "creator": holders.get("developer_address") or "",
        "creator_alerted": "",
    })
    await kv.sadd(_k_chat(chat), mint)
    await kv.sadd(_k_watchers(mint), chat)
    await kv.sadd(WATCHED, mint)
    for key in (_k_sub(chat, mint), _k_chat(chat), _k_watchers(mint)):
        await kv.expire(key, WATCH_SECONDS)
    return "ok"


async def unsubscribe(kv: KV, chat: str, mint: str) -> bool:
    mints = await kv.smembers(_k_chat(chat))
    await kv.srem(_k_chat(chat), mint)
    await kv.srem(_k_watchers(mint), chat)
    await kv.delete(_k_sub(chat, mint))
    return mint in mints


async def watches(kv: KV, chat: str) -> List[Dict[str, str]]:
    out = []
    for mint in await kv.smembers(_k_chat(chat)):
        sub = await kv.hgetall(_k_sub(chat, mint))
        if sub:
            out.append({"mint": mint, **sub})
    return out


def _name(sub: Dict[str, str], mint: str) -> str:
    return f"${sub['symbol']}" if sub.get("symbol") else mint[:6] + "…"


def _hours_since(iso: str, now: datetime) -> float:
    try:
        return (now - datetime.fromisoformat(iso)).total_seconds() / 3600
    except ValueError:
        return 0.0


def _ts(value: Any) -> Optional[datetime]:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


async def check_watches(scout, kv: KV, send: Send, now: Optional[datetime] = None) -> Dict[str, int]:
    """Called by each tracker run. Fetches each watched token's pools once (and its top pool's trades when a creator is known)."""
    now = now or datetime.now(timezone.utc)
    stats = {"tokens": 0, "alerts": 0, "errors": 0}
    for mint in (await kv.smembers(WATCHED))[:MAX_TOKENS_PER_RUN]:
        chats = await kv.smembers(_k_watchers(mint))
        if not chats:
            await kv.srem(WATCHED, mint)
            continue
        stats["tokens"] += 1
        try:
            pools = await scout.cg.token_pools(mint)
        except Exception:
            stats["errors"] += 1
            continue
        reserves = [p.reserve_usd for p in pools if p.reserve_usd is not None]
        liquidity = 0.0 if not pools else (sum(reserves) if reserves else None)
        top = max(pools, key=lambda p: p.reserve_usd or 0.0) if pools else None
        trades: Optional[List[Dict[str, Any]]] = None

        for chat in chats:
            sub = await kv.hgetall(_k_sub(chat, mint))
            if not sub:
                await kv.srem(_k_watchers(mint), chat)
                continue
            name, hours = _name(sub, mint), _hours_since(sub.get("at", ""), now)
            link = f"https://www.geckoterminal.com/solana/tokens/{mint}"
            before = float(sub["liquidity"]) if sub.get("liquidity") else None
            if before and before > 0 and liquidity is not None:
                change = (liquidity - before) / before * 100
                if change <= LIQUIDITY_DROP_PCT:
                    await send(chat, f"🚨 {name}: liquidity {change:+.0f}% (${before:,.0f} → ${liquidity:,.0f}) since you started watching {hours:.0f}h ago.\n"
                                     f"Rug-Scout scored it {sub.get('score')}/100 ({sub.get('tier')}) then.\n{link}\nWatch ended. Powered by CoinGecko API.")
                    await unsubscribe(kv, chat, mint)
                    stats["alerts"] += 1
                    continue
            creator = sub.get("creator")
            if creator and not sub.get("creator_alerted") and top is not None:
                if trades is None:
                    try:
                        trades = await scout.cg.pool_trades(top.address)
                    except Exception:
                        trades = []
                since = _ts(sub.get("at"))
                sold = sum(
                    t.get("volume_usd") or 0.0 for t in trades
                    if t.get("from_address") == creator and t.get("from_token") == mint and (since is None or (_ts(t.get("at")) or now) >= since)
                )
                if sold >= CREATOR_DUMP_USD:
                    await send(chat, f"⚠️ {name}: the creator wallet sold ${sold:,.0f} into the top pool since you started watching.\n"
                                     f"https://solscan.io/account/{creator}\n{link}\nStill watching for a liquidity pull. Powered by CoinGecko API.")
                    await kv.hset(_k_sub(chat, mint), {"creator_alerted": now.isoformat()})
                    stats["alerts"] += 1
    return stats
