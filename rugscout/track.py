"""Track record: score new Solana tokens when they appear, look again 24h later, and count what happened.

Files (JSON Lines, append-only; committed hourly to the `track-record` branch by .github/workflows/track.yml):
  observations.jsonl  one line per token, written when Rug-Scout first scores it
  outcomes.jsonl      one line per token, written at the first run at least FOLLOW_UP_HOURS later
  summary.json        recomputed every run; read by the web page
"""

from __future__ import annotations

import asyncio
import json
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .coingecko import PoolFacts
from .service import RugScout

FOLLOW_UP_HOURS = 24
RUG_DROP_PCT = -90.0  # total liquidity or price down at least this much = rugged
TIERS = ("high", "caution", "low", "unverified")
MIN_SAMPLE = 10  # below this many follow-ups in a tier, the page says the sample is too small


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue  # a torn line never blocks the run
    return rows


def _append_jsonl(path: Path, rows: Iterable[Dict[str, Any]]) -> None:
    rows = list(rows)
    if not rows:
        return
    with path.open("a", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, separators=(",", ":"), sort_keys=True) + "\n")


def _pct_change(before: Optional[float], after: Optional[float]) -> Optional[float]:
    if before is None or after is None or before <= 0:
        return None
    return round((after - before) / before * 100, 2)


def observation(result: Dict[str, Any], now: datetime) -> Dict[str, Any]:
    top = result.get("top_pool") or {}
    return {
        "token": result["token"],
        "symbol": result.get("symbol"),
        "name": result.get("name"),
        "detected_at": now.isoformat(),
        "score": result["risk"]["score"],
        "points": result["risk"]["points"],
        "tier": result["risk"]["tier"],
        "risks": [f["key"] for f in result.get("flags", []) if f.get("status") == "risk"],
        "coverage": [result["coverage"]["known"], result["coverage"]["total"]],
        "top_pool": top.get("address"),
        "pool_created_at": top.get("created_at"),
        "liquidity_usd": result.get("liquidity_usd"),
        "price_usd": top.get("price_usd"),
    }


def outcome(obs: Dict[str, Any], pools: List[PoolFacts], now: datetime) -> Dict[str, Any]:
    token = obs["token"]
    reserves = [p.reserve_usd for p in pools if p.reserve_usd is not None]
    # No pool listed any more counts as zero liquidity; pools without reserve data count as unknown.
    liquidity: Optional[float] = 0.0 if not pools else (sum(reserves) if reserves else None)
    same = next((p for p in pools if p.address == obs.get("top_pool")), None)
    deepest = max(pools, key=lambda p: p.reserve_usd or 0.0) if pools else None
    price = (same or deepest).price_of(token) if (same or deepest) else None
    liq_change = _pct_change(obs.get("liquidity_usd"), liquidity)
    price_change = _pct_change(obs.get("price_usd"), price)
    rugged = any(c is not None and c <= RUG_DROP_PCT for c in (liq_change, price_change))
    detected = datetime.fromisoformat(obs["detected_at"])
    return {
        "token": token,
        "checked_at": now.isoformat(),
        "hours_after": round((now - detected).total_seconds() / 3600, 1),
        "liquidity_usd": liquidity,
        "price_usd": price,
        "liquidity_change_pct": liq_change,
        "price_change_pct": price_change,
        "pools_listed": len(pools),
        "rugged": rugged,
    }


def summarize(observations: List[Dict[str, Any]], outcomes: List[Dict[str, Any]], now: datetime, source_url: Optional[str] = None) -> Dict[str, Any]:
    by_token = {o["token"]: o for o in outcomes}
    tiers: Dict[str, Dict[str, Any]] = {}
    for tier in TIERS:
        seen = [o for o in observations if o.get("tier") == tier]
        done = [by_token[o["token"]] for o in seen if o["token"] in by_token]
        rugged = sum(1 for d in done if d.get("rugged"))
        changes = [d["liquidity_change_pct"] for d in done if d.get("liquidity_change_pct") is not None]
        tiers[tier] = {
            "observed": len(seen),
            "followed_up": len(done),
            "rugged": rugged,
            "rugged_pct": round(rugged / len(done) * 100, 1) if done else None,
            "median_liquidity_change_pct": round(statistics.median(changes), 1) if changes else None,
            "enough_data": len(done) >= MIN_SAMPLE,
        }
    recent = []
    for obs in sorted(observations, key=lambda o: o["detected_at"], reverse=True):
        result = by_token.get(obs["token"])
        if result is None:
            continue
        recent.append({
            "token": obs["token"], "symbol": obs.get("symbol"), "tier": obs["tier"], "score": obs["score"],
            "detected_at": obs["detected_at"], "liquidity_change_pct": result.get("liquidity_change_pct"),
            "price_change_pct": result.get("price_change_pct"), "rugged": result.get("rugged"),
        })
        if len(recent) >= 12:
            break
    return {
        "generated_at": now.isoformat(),
        "since": min((o["detected_at"] for o in observations), default=None),
        "observed": len(observations),
        "followed_up": sum(t["followed_up"] for t in tiers.values()),
        "definition": {
            "follow_up_hours": FOLLOW_UP_HOURS,
            "rugged": f"total liquidity or price down {abs(RUG_DROP_PCT):.0f}% or more between detection and follow-up",
            "universe": "newest Solana pools from CoinGecko (megafilter, else new_pools), base tokens, quote assets skipped",
        },
        "tiers": tiers,
        "recent": recent,
        "source_url": source_url,
    }


async def run_track(
    scout: RugScout,
    directory: Path,
    *,
    new_limit: int = 10,
    follow_up_limit: int = 30,
    now: Optional[datetime] = None,
    source_url: Optional[str] = None,
) -> Dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    directory.mkdir(parents=True, exist_ok=True)
    obs_path, out_path = directory / "observations.jsonl", directory / "outcomes.jsonl"
    observations, outcomes = _read_jsonl(obs_path), _read_jsonl(out_path)
    seen = {o["token"] for o in observations}
    done = {o["token"] for o in outcomes}

    # 1. Follow up on tokens first seen at least FOLLOW_UP_HOURS ago.
    due = [o for o in observations if o["token"] not in done and now - datetime.fromisoformat(o["detected_at"]) >= timedelta(hours=FOLLOW_UP_HOURS)]
    gate = asyncio.Semaphore(3)

    async def follow(obs: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        async with gate:
            try:
                pools = await scout.cg.token_pools(obs["token"])
            except Exception:
                return None  # retried next hour
            return outcome(obs, pools, now)

    new_outcomes = [r for r in await asyncio.gather(*(follow(o) for o in due[:follow_up_limit])) if r]
    _append_jsonl(out_path, new_outcomes)

    # 2. Score tokens seen for the first time.
    errors: List[str] = []
    try:
        report = await scout.scout_new_pools(limit=new_limit)
        fresh = [observation(r, now) for r in report["results"] if r["token"] not in seen][:new_limit]
    except Exception as exc:  # CoinGecko down: still write the follow-ups and summary
        fresh, errors = [], [type(exc).__name__]
    _append_jsonl(obs_path, fresh)

    summary = summarize(observations + fresh, outcomes + new_outcomes, now, source_url)
    summary["last_run"] = {"new": len(fresh), "followed_up": len(new_outcomes), "due": len(due), "errors": errors}
    (directory / "summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return summary
