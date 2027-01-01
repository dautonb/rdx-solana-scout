"""Track record: score new Solana tokens when they appear, look again 24h later, and count what happened.

Files (JSON Lines, append-only; committed after each run to the `track-record` branch by .github/workflows/track.yml):
  observations.jsonl  one line per token, written when Rug-Scout first scores it
  outcomes.jsonl      one line per token, written at the first run at least FOLLOW_UP_HOURS later
  alerts.jsonl        one line per "rug in progress" alert: liquidity down ALERT_DROP_PCT since detection
  summary.json        recomputed every run; read by the web page
"""

from __future__ import annotations

import asyncio
import json
import os
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional

from .coingecko import PoolFacts
from .service import RugScout

FOLLOW_UP_HOURS = 24
RUG_DROP_PCT = -90.0  # total liquidity or price down at least this much = rugged
TIERS = ("high", "caution", "low", "unverified")
MIN_SAMPLE = 10  # below this many follow-ups in a tier, the page says the sample is too small
ALERT_DROP_PCT = -50.0  # liquidity down this much since detection, before the follow-up = rug in progress
MIN_WATCH_LIQUIDITY = 1_000.0  # pools smaller than this are too noisy to alert on
EVERY_HOURS = max(1, int(os.environ.get("TRACK_EVERY_HOURS") or 6))  # time between runs; 6 fits a Demo key's 10,000 calls a month
RUN_SLACK_MINUTES = 30  # a scheduler that fires a little early still counts as on time
MAX_WATCH = int(os.environ.get("TRACK_MAX_WATCH") or 150)  # tokens re-checked per run (newest first); lower it on a small plan
Alert = Callable[[Dict[str, Any]], Awaitable[None]]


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


def summarize(
    observations: List[Dict[str, Any]],
    outcomes: List[Dict[str, Any]],
    now: datetime,
    source_url: Optional[str] = None,
    alerts: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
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
            "every_hours": EVERY_HOURS,
            "rugged": f"total liquidity or price down {abs(RUG_DROP_PCT):.0f}% or more between detection and follow-up",
            "universe": "newest Solana pools from CoinGecko (megafilter, else new_pools), base tokens, quote assets skipped",
        },
        "tiers": tiers,
        "recent": recent,
        "latest": [
            {"token": o["token"], "symbol": o.get("symbol"), "tier": o["tier"], "score": o["score"], "detected_at": o["detected_at"],
             "liquidity_usd": o.get("liquidity_usd"), "checked": o["token"] in by_token}
            for o in sorted(observations, key=lambda o: o["detected_at"], reverse=True)[:8]
        ],
        "first_follow_up_at": (
            (datetime.fromisoformat(min(o["detected_at"] for o in observations)) + timedelta(hours=FOLLOW_UP_HOURS)).isoformat()
            if observations else None
        ),
        "alerts": {
            "count": len(alerts or []),
            "rule": f"liquidity down {abs(ALERT_DROP_PCT):.0f}% or more since detection, checked {cadence(EVERY_HOURS)} for {FOLLOW_UP_HOURS}h",
            "recent": sorted(alerts or [], key=lambda a: a["alerted_at"], reverse=True)[:10],
        },
        "source_url": source_url,
    }


def _error_name(exc: BaseException) -> str:
    """"UpstreamError:401" rather than "UpstreamError", so summary.json says whether it was the key, the quota or an outage."""
    status = getattr(exc, "status", None)
    return f"{type(exc).__name__}:{status}" if status else type(exc).__name__


def cadence(hours: int) -> str:
    return "every hour" if hours == 1 else f"every {hours} hours"


def too_soon(directory: Path, now: datetime, every_hours: int = EVERY_HOURS) -> bool:
    """True when the last good run is younger than every_hours. A run that CoinGecko refused never blocks the next one."""
    try:
        last = json.loads((directory / "summary.json").read_text(encoding="utf-8"))
        age = now - datetime.fromisoformat(last["generated_at"])
        errors = (last.get("last_run") or {}).get("errors") or []
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False  # no readable summary yet
    if any(str(e).startswith("UpstreamError") for e in errors):
        return False
    return age < timedelta(hours=every_hours) - timedelta(minutes=RUN_SLACK_MINUTES)


async def run_track(
    scout: RugScout,
    directory: Path,
    *,
    new_limit: int = 10,
    follow_up_limit: int = 30,
    now: Optional[datetime] = None,
    source_url: Optional[str] = None,
    alert: Optional[Alert] = None,
) -> Dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    directory.mkdir(parents=True, exist_ok=True)
    obs_path, out_path, alert_path = directory / "observations.jsonl", directory / "outcomes.jsonl", directory / "alerts.jsonl"
    observations, outcomes, alerts = _read_jsonl(obs_path), _read_jsonl(out_path), _read_jsonl(alert_path)
    alerted = {a["token"] for a in alerts}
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
                return None  # retried on the next run
            return outcome(obs, pools, now)

    new_outcomes = [r for r in await asyncio.gather(*(follow(o) for o in due[:follow_up_limit])) if r]
    _append_jsonl(out_path, new_outcomes)

    # 1b. Watch tokens still inside the follow-up window: is liquidity being pulled right now?
    window = [
        o for o in observations
        if o["token"] not in done and o["token"] not in alerted
        and now - datetime.fromisoformat(o["detected_at"]) < timedelta(hours=FOLLOW_UP_HOURS)
        and (o.get("liquidity_usd") or 0) >= MIN_WATCH_LIQUIDITY
    ]
    window.sort(key=lambda o: o["detected_at"], reverse=True)
    watch_gate = asyncio.Semaphore(5)

    async def watch(obs: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        async with watch_gate:
            try:
                pools = await scout.cg.token_pools(obs["token"])
            except Exception:
                return None
        reserves = [p.reserve_usd for p in pools if p.reserve_usd is not None]
        liquidity = 0.0 if not pools else (sum(reserves) if reserves else None)
        change = _pct_change(obs.get("liquidity_usd"), liquidity)
        if change is None or change > ALERT_DROP_PCT:
            return None
        detected = datetime.fromisoformat(obs["detected_at"])
        return {
            "token": obs["token"], "symbol": obs.get("symbol"), "tier": obs["tier"], "score": obs["score"],
            "detected_at": obs["detected_at"], "alerted_at": now.isoformat(),
            "hours_after": round((now - detected).total_seconds() / 3600, 1),
            "liquidity_before": obs.get("liquidity_usd"), "liquidity_now": liquidity, "liquidity_change_pct": change,
        }

    new_alerts = [a for a in await asyncio.gather(*(watch(o) for o in window[:MAX_WATCH])) if a]
    _append_jsonl(alert_path, new_alerts)
    errors: List[str] = []
    if alert is not None:
        for item in new_alerts[:10]:
            try:
                await alert(item)
            except Exception as exc:
                errors.append(f"alert:{type(exc).__name__}")

    # 2. Score tokens seen for the first time.
    try:
        report = await scout.scout_new_pools(limit=new_limit)
        fresh = [observation(r, now) for r in report["results"] if r["token"] not in seen][:new_limit]
    except Exception as exc:  # CoinGecko down: still write the follow-ups and summary
        fresh = []
        errors.append(_error_name(exc))
    _append_jsonl(obs_path, fresh)

    summary = summarize(observations + fresh, outcomes + new_outcomes, now, source_url, alerts + new_alerts)
    summary["last_run"] = {"new": len(fresh), "followed_up": len(new_outcomes), "due": len(due), "watched": min(len(window), MAX_WATCH),
                           "alerts": len(new_alerts), "errors": errors}
    (directory / "summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return summary
