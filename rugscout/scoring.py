"""Rug-risk scoring. Pure and explainable: every flag carries its value and the CoinGecko page it came from.

Rules of grounding:
  * a missing field is reported as "no data" and adds 0 points, it is never guessed;
  * when too much is unknown, the tier is "unverified" instead of a reassuring "low";
  * issuer-controlled mint/freeze authority on a verified stablecoin or tokenized asset is shown as context,
    not as rug risk (Circle keeps USDC's mint authority, issuers of tokenized stocks do the same).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from .coingecko import PoolFacts, TokenFacts, coin_url, pool_url, token_url

WEIGHTS = {
    "honeypot": 40,
    "mint_authority": 35,
    "freeze_authority": 25,
    "dev_holding": 25,
    "creator_selling": 30,
    "lp_lock": 25,  # only when CoinGecko reports a locked share for the pool
    "holder_concentration": 20,
    "thin_liquidity": 15,
    "young_pool": 10,
    "volume_anomaly": 10,
    "activity": 0,  # context only: never adds points, not counted as a check
}
CONTEXT_KEYS = {"activity"}

THRESHOLDS = {
    "top10_pct": 60.0,  # top-10 holders own more than this share of supply
    "min_liquidity_usd": 20_000.0,  # total pool liquidity below this is thin
    "young_pool_hours": 48.0,  # oldest pool younger than this
    "volume_to_liquidity": 30.0,  # 24h volume / liquidity above this suggests wash trading
    "lp_locked_min_pct": 50.0,  # less than this share of the top pool's liquidity locked or burned
    "dev_holding_pct": 10.0,  # the creator wallet still holds more than this share of supply
    "creator_sold_usd": 1_000.0,  # creator wallet sold at least this much in the top pool's recent trades
    "creator_sell_count": 3,  # ... or at least this many times
    "sell_test_min_sellers": 3,  # this many distinct wallets selling = the token can be sold
    "sell_test_min_buys": 8,  # this many buys with no sell at all = possible honeypot
    "inactive_volume_usd": 1_000.0,  # 24h volume across all pools below this: barely traded
}

LOW_MAX, CAUTION_MAX = 30, 60  # points: 0-30 low, 31-60 caution, 61+ high
UNVERIFIED_UNKNOWNS = 3  # a "low" result with this many unknown checks is reported as "unverified"


@dataclass
class Flag:
    key: str
    label: str
    status: str  # "risk" | "ok" | "info" | "unknown"
    points: int
    value: str
    source_url: str


@dataclass
class ScanResult:
    token: str
    network: str
    name: Optional[str]
    symbol: Optional[str]
    points: int
    score: int
    tier: str  # "low" | "caution" | "high" | "unverified"
    flags: List[Flag]
    memo: str
    known_checks: int
    total_checks: int
    top_pool: Optional[Dict[str, Any]]
    holders: Dict[str, Any]
    gt_score: Optional[float]
    links: Dict[str, str]
    generated_at: str
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["risk"] = {"score": data.pop("score"), "points": data.pop("points"), "tier": data.pop("tier")}
        data["coverage"] = {"known": data.pop("known_checks"), "total": data.pop("total_checks")}
        data.update(data.pop("extra"))
        data["attribution"] = "Powered by CoinGecko API (https://www.coingecko.com/en/api)"
        return data


def _usd(value: float) -> str:
    if value >= 1_000_000:
        return f"${value / 1_000_000:,.2f}M"
    if value >= 1_000:
        return f"${value / 1_000:,.1f}k"
    return f"${value:,.0f}"


def _flag(key: str, label: str, status: str, value: str, url: str) -> Flag:
    return Flag(key, label, status, WEIGHTS[key] if status == "risk" else 0, value, url)


def _authority_flag(key: str, live: Optional[bool], token: TokenFacts, url: str, what: str) -> Flag:
    if live is None:
        return _flag(key, f"{what} authority", "unknown", "no data", url)
    if not live:
        return _flag(key, f"{what} authority revoked", "ok", "revoked", url)
    if token.regulated_issuer:
        return _flag(
            key,
            f"{what} authority kept by a verified issuer (expected for stablecoins and tokenized assets)",
            "info",
            "enabled (issuer)",
            url,
        )
    consequence = "supply can still be inflated" if what == "Mint" else "holders' tokens can be frozen"
    return _flag(key, f"{what} authority still enabled: {consequence}", "risk", "enabled", url)


def score_token(
    token: TokenFacts,
    pools: List[PoolFacts],
    network: str = "solana",
    now: Optional[datetime] = None,
    top_pool_trades: Optional[List[Dict[str, Any]]] = None,  # None = not fetched
) -> ScanResult:
    now = now or datetime.now(timezone.utc)
    t_url = token_url(network, token.address)
    top = max(pools, key=lambda p: p.reserve_usd or 0.0) if pools else None
    p_url = pool_url(network, top.address) if top else t_url
    flags: List[Flag] = []

    # 1. Honeypot: CoinGecko's verdict when it has one; otherwise a sell test on the top pool's recent trades
    #    (on Solana CoinGecko usually reports "unknown", so the trades decide).
    if token.is_honeypot is True:
        flags.append(_flag("honeypot", "CoinGecko flags it as a honeypot: buyers may be unable to sell", "risk", "yes", t_url))
    elif token.is_honeypot is False:
        flags.append(_flag("honeypot", "CoinGecko: not a honeypot", "ok", "no", t_url))
    elif top_pool_trades is not None and top is not None:
        buys = [t for t in top_pool_trades if t.get("to_token") == token.address]
        sellers = {t.get("from_address") for t in top_pool_trades if t.get("from_token") == token.address and t.get("from_address")}
        if len(sellers) >= THRESHOLDS["sell_test_min_sellers"]:
            flags.append(_flag("honeypot", f"Sell test passed: {len(sellers)} wallets sold in the top pool's recent trades", "ok", f"{len(sellers)} sellers", p_url))
        elif not sellers and len(buys) >= THRESHOLDS["sell_test_min_buys"]:
            flags.append(_flag("honeypot", f"Sell test failed: {len(buys)} buys and no sells in the top pool's recent trades (possible honeypot)",
                               "risk", f"{len(buys)} buys / 0 sells", p_url))
        else:
            flags.append(_flag("honeypot", f"Sell test: too few recent trades to tell ({len(buys)} buy(s), {len(sellers)} seller(s))", "unknown", "too few trades", p_url))
    else:
        flags.append(_flag("honeypot", "Sell test (no recent trades available)", "unknown", "no data", t_url))

    # 2-3. Mint and freeze authority
    flags.append(_authority_flag("mint_authority", token.mint_authority_live, token, t_url, "Mint"))
    flags.append(_authority_flag("freeze_authority", token.freeze_authority_live, token, t_url, "Freeze"))

    # 4. Liquidity lock / burn on the deepest pool
    if top is not None and top.locked_liquidity_pct is not None:
        pct = top.locked_liquidity_pct
        if pct < THRESHOLDS["lp_locked_min_pct"]:
            flags.append(_flag("lp_lock", f"Only {pct:.1f}% of the top pool's liquidity is locked or burned", "risk", f"{pct:.1f}%", p_url))
        else:
            flags.append(_flag("lp_lock", f"{pct:.1f}% of the top pool's liquidity is locked or burned", "ok", f"{pct:.1f}%", p_url))

    # 4b. Creator wallet's remaining share
    if token.developer_holding_pct is not None:
        pct = token.developer_holding_pct
        status = "risk" if pct > THRESHOLDS["dev_holding_pct"] else "ok"
        label = f"Creator wallet holds {pct:.1f}% of supply" + (" (can dump on buyers)" if status == "risk" else "")
        flags.append(_flag("dev_holding", label, status, f"{pct:.1f}%", t_url))
    else:
        flags.append(_flag("dev_holding", "Creator wallet holding", "unknown", "no data", t_url))

    # 4c. Creator wallet selling into the deepest pool (recent trades)
    dev = token.developer_address
    if dev and top_pool_trades is not None:
        sells = [t for t in top_pool_trades if t.get("from_address") == dev and t.get("from_token") == token.address]
        sold = sum(t.get("volume_usd") or 0.0 for t in sells)
        if not sells:
            flags.append(_flag("creator_selling", "No sales by the creator wallet in the top pool's recent trades", "ok", "none", p_url))
        else:
            heavy = sold >= THRESHOLDS["creator_sold_usd"] or len(sells) >= THRESHOLDS["creator_sell_count"]
            label = f"Creator wallet sold {_usd(sold)} in {len(sells)} trade(s) in the top pool's recent trades"
            flags.append(_flag("creator_selling", label + (" (dumping)" if heavy else ""), "risk" if heavy else "info", f"{_usd(sold)} / {len(sells)}", p_url))
    else:
        reason = "no creator address from CoinGecko" if not dev else "trades unavailable"
        flags.append(_flag("creator_selling", f"Creator wallet sales ({reason})", "unknown", "no data", p_url))

    # 5. Holder concentration
    if token.top10_pct is not None:
        pct = token.top10_pct
        status = "risk" if pct > THRESHOLDS["top10_pct"] else "ok"
        label = f"Top 10 holders own {pct:.1f}% of supply" + (" (concentrated)" if status == "risk" else "")
        flags.append(_flag("holder_concentration", label, status, f"{pct:.1f}%", t_url))
    else:
        flags.append(_flag("holder_concentration", "Holder concentration", "unknown", "no data", t_url))

    # 6. Liquidity depth across all pools
    reserves = [p.reserve_usd for p in pools if p.reserve_usd is not None]
    if reserves:
        total = sum(reserves)
        status = "risk" if total < THRESHOLDS["min_liquidity_usd"] else "ok"
        where = "the top 20 pools" if len(reserves) >= 20 else f"{len(reserves)} pool(s)"
        label = f"{_usd(total)} total liquidity across {where}" + (" (thin)" if status == "risk" else "")
        flags.append(_flag("thin_liquidity", label, status, _usd(total), p_url))
    else:
        flags.append(_flag("thin_liquidity", "Liquidity depth", "unknown", "no data", p_url))

    # 7. Age of the oldest pool
    created = [p.created_at for p in pools if p.created_at is not None]
    if created:
        hours = max(0.0, (now - min(created)).total_seconds() / 3600)
        status = "risk" if hours < THRESHOLDS["young_pool_hours"] else "ok"
        age = f"{hours:.0f}h" if hours < 72 else f"{hours / 24:.0f}d"
        flags.append(_flag("young_pool", f"Oldest pool is {age} old" + (" (very new)" if status == "risk" else ""), status, age, p_url))
    else:
        flags.append(_flag("young_pool", "Pool age", "unknown", "no data", p_url))

    # 8. Volume vs liquidity on the deepest pool
    if top is not None and top.reserve_usd and top.volume_24h_usd is not None:
        ratio = top.volume_24h_usd / top.reserve_usd
        status = "risk" if ratio > THRESHOLDS["volume_to_liquidity"] else "ok"
        shown = f"{ratio:.2f}x" if ratio < 1 else f"{ratio:.1f}x"
        label = f"24h volume ({_usd(top.volume_24h_usd)}) is {shown} the top pool's liquidity" + (" (possible wash trading)" if status == "risk" else "")
        flags.append(_flag("volume_anomaly", label, status, shown, p_url))
    else:
        flags.append(_flag("volume_anomaly", "Volume vs liquidity", "unknown", "no data", p_url))

    # Context: a token nobody trades is not "safe", it is dead or abandoned. Shown, never scored.
    volumes = [p.volume_24h_usd for p in pools if p.volume_24h_usd is not None]
    if volumes and sum(volumes) < THRESHOLDS["inactive_volume_usd"]:
        traders = f", {top.traders_24h} trader(s) on the top pool" if top is not None and top.traders_24h is not None else ""
        flags.append(_flag("activity", f"Barely traded: {_usd(sum(volumes))} volume in 24h across all pools{traders}", "info", f"{_usd(sum(volumes))}/24h", p_url))

    points = sum(f.points for f in flags)
    checks = [f for f in flags if f.key not in CONTEXT_KEYS]
    unknown = sum(1 for f in checks if f.status == "unknown")
    if points > CAUTION_MAX:
        tier = "high"
    elif points > LOW_MAX:
        tier = "caution"
    elif unknown >= UNVERIFIED_UNKNOWNS:
        tier = "unverified"
    else:
        tier = "low"

    links = {"geckoterminal_token": t_url}
    if top is not None:
        links["geckoterminal_top_pool"] = p_url
    if token.coingecko_coin_id:
        links["coingecko_coin"] = coin_url(token.coingecko_coin_id)

    top_pool = None
    if top is not None:
        top_pool = {
            "address": top.address,
            "name": top.name,
            "dex": top.dex,
            "reserve_usd": top.reserve_usd,
            "volume_24h_usd": top.volume_24h_usd,
            "created_at": top.created_at.isoformat() if top.created_at else None,
            "price_usd": top.price_of(token.address),
            "url": p_url,
        }

    result = ScanResult(
        token=token.address,
        network=network,
        name=token.name,
        symbol=token.symbol,
        points=points,
        score=min(100, points),
        tier=tier,
        flags=flags,
        memo="",
        known_checks=len(checks) - unknown,
        total_checks=len(checks),
        top_pool=top_pool,
        holders={
            "count": token.holders_count,
            "top10_pct": token.top10_pct,
            "updated": token.holders_updated,
            "developer_address": token.developer_address,
            "developer_holding_pct": token.developer_holding_pct,
            "distribution": token.holder_distribution,
        },
        gt_score=token.gt_score,
        links=links,
        generated_at=now.isoformat(),
        extra={"liquidity_usd": sum(reserves) if reserves else None},
    )
    result.memo = build_memo(result)
    return result


def build_memo(result: ScanResult) -> str:
    """A short due-diligence note. Numbers come from the flags, each of which links to its source."""
    name = f"${result.symbol}" if result.symbol else (result.name or result.token[:8])
    headline = {
        "high": f"{name}: HIGH rug risk ({result.score}/100).",
        "caution": f"{name}: CAUTION ({result.score}/100).",
        "low": f"{name}: low rug risk ({result.score}/100).",
        "unverified": f"{name}: not enough data to call it safe ({result.score}/100, {result.known_checks}/{result.total_checks} checks known).",
    }[result.tier]
    risks = [f.label for f in result.flags if f.status == "risk"]
    context = [f.label for f in result.flags if f.status == "info"]
    fine = [f.label for f in result.flags if f.status == "ok"]
    missing = [f.label for f in result.flags if f.status == "unknown"]
    parts = [headline]
    if risks:
        parts.append("Risks: " + "; ".join(risks) + ".")
    if context:
        parts.append("Context: " + "; ".join(context) + ".")
    if fine:
        parts.append("Checked OK: " + "; ".join(fine) + ".")
    if missing:
        parts.append("No data: " + "; ".join(missing) + ".")
    parts.append("Source: GeckoTerminal (CoinGecko API); every figure links to its page there.")
    return " ".join(parts)
