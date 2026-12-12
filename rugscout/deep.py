"""Deep scan extras (the paid tier): who is selling right now, who holds the supply, and every pool."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .coingecko import PoolFacts, pool_url

TRADES_WINDOW = "the top pool's recent trades on CoinGecko (up to the last 24h)"


def sell_pressure(trades: List[Dict[str, Any]], token: str, creator: Optional[str], top: int = 5) -> Dict[str, Any]:
    buys = [t for t in trades if t.get("to_token") == token]
    sells = [t for t in trades if t.get("from_token") == token]
    buy_usd = sum(t.get("volume_usd") or 0.0 for t in buys)
    sell_usd = sum(t.get("volume_usd") or 0.0 for t in sells)
    by_wallet: Dict[str, Dict[str, Any]] = {}
    for t in sells:
        wallet = t.get("from_address")
        if not wallet:
            continue
        row = by_wallet.setdefault(wallet, {"wallet": wallet, "sold_usd": 0.0, "trades": 0, "creator": wallet == creator})
        row["sold_usd"] += t.get("volume_usd") or 0.0
        row["trades"] += 1
    sellers = sorted(by_wallet.values(), key=lambda r: r["sold_usd"], reverse=True)
    for row in sellers:
        row["sold_usd"] = round(row["sold_usd"], 2)
        row["share_of_sells_pct"] = round(row["sold_usd"] / sell_usd * 100, 1) if sell_usd else None
    total = buy_usd + sell_usd
    return {
        "window": TRADES_WINDOW,
        "trades": len(buys) + len(sells),
        "buy_usd": round(buy_usd, 2),
        "sell_usd": round(sell_usd, 2),
        "buys": len(buys),
        "sells": len(sells),
        "buyers": len({t.get("from_address") for t in buys if t.get("from_address")}),
        "sellers": len(by_wallet),
        "sell_share_pct": round(sell_usd / total * 100, 1) if total else None,
        "creator_sold_usd": round(sum(r["sold_usd"] for r in sellers if r["creator"]), 2) if creator else None,
        "top_sellers": sellers[:top],
    }


def holders_table(holders: List[Dict[str, Any]], creator: Optional[str]) -> List[Dict[str, Any]]:
    return [
        {"rank": i + 1, "wallet": h["address"], "pct": h.get("pct"), "label": h.get("label"), "creator": bool(creator) and h["address"] == creator}
        for i, h in enumerate(holders)
    ]


def pools_table(pools: List[PoolFacts], network: str, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    now = now or datetime.now(timezone.utc)
    rows = []
    for p in sorted(pools, key=lambda p: p.reserve_usd or 0.0, reverse=True):
        rows.append({
            "pool": p.address, "name": p.name, "dex": p.dex, "liquidity_usd": p.reserve_usd, "volume_24h_usd": p.volume_24h_usd,
            "age_hours": round((now - p.created_at).total_seconds() / 3600, 1) if p.created_at else None,
            "url": pool_url(network, p.address),
        })
    return rows
