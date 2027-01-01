"""Orchestration: CoinGecko facts -> score -> optional enrichments; payment verification and single use.

Framework-free on purpose: the web app, the MCP server and the Telegram brief all call this, and tests drive it
with fake HTTP functions.
"""

from __future__ import annotations

import asyncio
import copy
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from .claims import ClaimStore
from .store import KV
from .coingecko import CoinGeckoClient, TokenFacts, is_valid_address
from .config import Settings
from .congestion import fetch_congestion
from .wallet import fetch_holdings
from .deep import holders_table, pools_table, sell_pressure
from .http import GetJSON, PostJSON, UpstreamError, http_get_json
from .scoring import score_token
from .solana_pay import (
    PaymentCheck,
    fetch_transaction,
    is_valid_signature,
    latest_blockhash,
    payment_reference,
    verify_payment,
)

# Quote assets that show up as a pool's base token; scanning them as "new tokens" is noise.
QUOTE_MINTS = {
    "So11111111111111111111111111111111111111112",  # wrapped SOL
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",  # USDC
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",  # USDT
}
PAID_CLAIM_TTL = 7 * 86400


class InvalidInput(ValueError):
    pass


class TokenNotFound(Exception):
    pass


class RugScout:
    def __init__(
        self,
        settings: Settings,
        *,
        cg: Optional[CoinGeckoClient] = None,
        get_json: Optional[GetJSON] = None,
        post_json: Optional[PostJSON] = None,
        claims: Optional[ClaimStore] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.settings = settings
        self.cg = cg or CoinGeckoClient(
            settings.coingecko_api_key, settings.coingecko_base_url, settings.network, fetch_json=get_json,
            max_calls_per_min=settings.coingecko_max_calls_per_min,
        )
        self._post = post_json
        self._get_json = get_json
        self.claims = claims or ClaimStore(settings.redis_rest_url, settings.redis_rest_token, post_json=post_json)
        self.kv = KV(settings.redis_rest_url, settings.redis_rest_token, post_json=post_json)
        self._clock = clock
        self._cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}

    # ------------------------------------------------------------------ scan
    async def scan(self, token: str, *, with_congestion: bool = True, with_holders: bool = True) -> Dict[str, Any]:
        if not is_valid_address(token):
            raise InvalidInput("token must be a Solana mint address (base58, 32-44 characters)")
        key = f"{token}:{int(with_congestion)}:{int(with_holders)}"
        cached = self._cache.get(key)
        if cached and cached[0] > self._clock():
            return copy.deepcopy(cached[1])

        info, pools = await asyncio.gather(self.cg.token_info(token), self.cg.token_pools(token), return_exceptions=True)
        info_failed, pools_failed = isinstance(info, BaseException), isinstance(pools, BaseException)
        if info_failed and pools_failed:
            if any(isinstance(e, UpstreamError) and e.status == 404 for e in (info, pools)):
                raise TokenNotFound(token)
            raise UpstreamError(502, "CoinGecko unavailable")
        if info_failed and isinstance(info, UpstreamError) and info.status == 404 and not pools:
            raise TokenNotFound(token)

        facts = TokenFacts(address=token) if info_failed else info
        pool_list = [] if pools_failed else pools
        trades = None
        top = max(pool_list, key=lambda p: p.reserve_usd or 0.0) if pool_list else None
        if top is not None:  # one call feeds the sell test (honeypot) and the creator-sales check
            try:
                trades = await self.cg.pool_trades(top.address)
            except Exception:
                trades = None  # reported as "no data", never as safe
        result = score_token(facts, pool_list, self.settings.network, top_pool_trades=trades).to_dict()
        result["data_errors"] = [name for name, failed in (("token_info", info_failed), ("pools", pools_failed)) if failed]

        if with_holders:
            try:  # Analyst-plan endpoint; optional enrichment, never part of the score
                result["holders"]["top"] = (await self.cg.top_holders(token, 10))[:10]
            except Exception:
                result["holders"]["top"] = None
        if with_congestion:
            top_pool = result.get("top_pool")
            accounts = [top_pool["address"]] if top_pool and is_valid_address(top_pool["address"]) else None
            result["congestion"] = await self.congestion(accounts)

        self._cache[key] = (self._clock() + self.settings.scan_cache_seconds, copy.deepcopy(result))
        return result

    async def congestion(self, accounts: Optional[List[str]] = None) -> Dict[str, Any]:
        try:
            return await fetch_congestion(
                self.settings.solana_rpc_url,
                low_max=self.settings.congestion_low_max,
                high_min=self.settings.congestion_high_min,
                accounts=accounts,
                post_json=self._post,
            )
        except Exception:
            return {"level": "unknown", "advice": "Priority-fee data unavailable right now.", "source": "Solana RPC"}

    # ------------------------------------------------------------------ payments
    async def verify_payment(self, subject: str, signature: str) -> PaymentCheck:
        """Check the on-chain payment for `subject` and claim the signature once. Raises UpstreamError if the
        RPC or Redis is down (the caller must then refuse without charging)."""
        if not is_valid_signature(signature):
            return PaymentCheck(False, "malformed transaction signature", signature)
        if not self.settings.payments_configured:
            return PaymentCheck(False, "payments are not configured on this server", signature)
        tx = await fetch_transaction(
            self.settings.solana_rpc_url, signature, commitment=self.settings.payment_commitment, post_json=self._post
        )
        check = verify_payment(
            tx,
            signature=signature,
            receiver=self.settings.receiver_wallet,
            mint=self.settings.usdc_mint,
            min_atomic=self.settings.price_usdc_atomic,
            expected_memo=payment_reference(subject),
            now_ts=int(self._clock()),
            max_age_seconds=self.settings.payment_max_age_seconds,
        )
        if not check.ok:
            return check
        if not await self.claims.claim(self._paid_key(signature), PAID_CLAIM_TTL):
            return PaymentCheck(False, "this payment was already used", signature, check.amount_atomic, check.payer)
        return check

    async def release_payment(self, signature: str) -> None:
        """Make a claimed payment usable again (the paid request failed on our side)."""
        await self.claims.release(self._paid_key(signature))

    async def deep_scan(self, token: str) -> Dict[str, Any]:
        """The paid tier: the scan plus who is selling right now and every pool (plus the top 10 holders on a paid CoinGecko plan)."""
        result = await self.scan(token, with_congestion=True, with_holders=False)
        creator = (result.get("holders") or {}).get("developer_address")
        top = result.get("top_pool") or {}
        trades_call = self.cg.pool_trades(top["address"]) if top.get("address") else asyncio.sleep(0, result=None)
        trades, holders, pools = await asyncio.gather(
            trades_call, self.cg.top_holders(token, 10), self.cg.token_pools(token), return_exceptions=True
        )
        ok = lambda value: value is not None and not isinstance(value, BaseException)
        result["deep"] = {
            "sell_pressure": sell_pressure(trades, token, creator) if ok(trades) else None,
            "top_holders": holders_table(holders, creator) if ok(holders) else None,
            "pools": pools_table(pools, self.settings.network) if ok(pools) else None,
            "unavailable": [name for name, value in (("sell_pressure", trades), ("top_holders", holders), ("pools", pools)) if not ok(value)],
        }
        return result

    async def chart(self, pool: str, token: Optional[str] = None) -> Dict[str, Any]:
        """Price and volume candles for a pool: 7 days of 4h candles, or 24h of 15-minute candles for a young pool."""
        if not is_valid_address(pool) or (token and not is_valid_address(token)):
            raise InvalidInput("pool and token must be Solana addresses")
        key = f"chart:{pool}:{token}"
        cached = self._cache.get(key)
        if cached and cached[0] > self._clock():
            return copy.deepcopy(cached[1])
        timeframe, aggregate, candles = "hour", 4, await self.cg.pool_ohlcv(pool, "hour", 4, 42, token)
        if len(candles) < 6:
            timeframe, aggregate, candles = "minute", 15, await self.cg.pool_ohlcv(pool, "minute", 15, 96, token)
        result = {
            "pool": pool, "token": token, "timeframe": timeframe, "aggregate": aggregate,
            "candles": [[int(c[0]), c[4], c[5]] for c in candles],  # [unix seconds, close USD, volume USD]
            "source": "GeckoTerminal OHLCV (CoinGecko API)",
        }
        self._cache[key] = (self._clock() + 300, copy.deepcopy(result))
        return result

    async def wallet(self, owner: str, max_tokens: int = 30) -> Dict[str, Any]:
        """USDC balance and SPL holdings of a wallet, named and valued with CoinGecko prices (cached 60s)."""
        if not is_valid_address(owner):
            raise InvalidInput("owner must be a Solana wallet address")
        key = f"wallet:{owner}"
        cached = self._cache.get(key)
        if cached and cached[0] > self._clock():
            return copy.deepcopy(cached[1])
        holdings = await fetch_holdings(self.settings.solana_rpc_url, owner, post_json=self._post)
        usdc = next((h["amount"] for h in holdings if h["mint"] == self.settings.usdc_mint), 0.0)
        others = [h for h in holdings if h["mint"] != self.settings.usdc_mint and h["decimals"] > 0]  # decimals 0: mostly NFTs
        shown = others[:max_tokens]
        try:
            meta = await self.cg.tokens_multi([h["mint"] for h in shown])
        except Exception:
            meta = {}
        tokens = []
        for h in shown:
            m = meta.get(h["mint"], {})
            price = m.get("price_usd")
            tokens.append({
                "mint": h["mint"], "symbol": m.get("symbol"), "name": m.get("name"), "amount": h["amount"],
                "price_usd": price, "value_usd": round(h["amount"] * price, 2) if price is not None and h["amount"] is not None else None,
            })
        tokens.sort(key=lambda t: (t["value_usd"] is None, -(t["value_usd"] or 0)))
        result = {"owner": owner, "usdc": usdc, "tokens": tokens, "token_count": len(others), "truncated": len(others) > len(shown),
                  "attribution": "Balances: Solana RPC. Names and prices: Powered by CoinGecko API."}
        self._cache[key] = (self._clock() + 60, copy.deepcopy(result))
        return result

    async def track_record(self) -> Dict[str, Any]:
        """The summary the tracker commits to the track-record branch (cached 10 minutes)."""
        url = self.settings.track_record_url
        if not url:
            return {"available": False, "reason": "not configured"}
        cached = self._cache.get("track-record")
        if cached and cached[0] > self._clock():
            return copy.deepcopy(cached[1])
        try:
            summary = await (self._get_json or http_get_json)(url, timeout=8.0)
        except Exception:
            return {"available": False, "reason": "not published yet"}
        if not isinstance(summary, dict) or "tiers" not in summary:
            return {"available": False, "reason": "unreadable"}
        summary["available"] = True
        self._cache["track-record"] = (self._clock() + 600, copy.deepcopy(summary))
        return summary

    async def recent_blockhash(self) -> Optional[str]:
        """Blockhash for the browser to build the payment transaction (keeps the RPC URL server-side)."""
        try:
            return await latest_blockhash(self.settings.solana_rpc_url, post_json=self._post)
        except Exception:
            return None

    @staticmethod
    def _paid_key(signature: str) -> str:
        return f"rugscout:paid:{signature}"

    # ------------------------------------------------------------------ new-pool scout
    async def scout_new_pools(self, limit: int = 5) -> Dict[str, Any]:
        source = "megafilter"
        try:
            pools = await self.cg.megafilter_new_pools(self.settings.megafilter_networks)
        except Exception:  # Analyst-only endpoint: fall back to the public new_pools list
            pools = []
        if not pools:
            source = "new_pools"
            pools = await self.cg.new_pools()

        tokens: List[str] = []
        for pool in pools:
            mint = pool.base_token
            if mint and is_valid_address(mint) and mint not in QUOTE_MINTS and mint not in tokens:
                tokens.append(mint)
            if len(tokens) >= limit:
                break

        gate = asyncio.Semaphore(3)

        async def one(mint: str) -> Optional[Dict[str, Any]]:
            async with gate:
                try:
                    return await self.scan(mint, with_congestion=False, with_holders=False)
                except Exception:
                    return None

        results = [r for r in await asyncio.gather(*(one(m) for m in tokens)) if r is not None]
        results.sort(key=lambda r: r["risk"]["points"], reverse=True)
        return {"source": source, "pools_seen": len(pools), "results": results}


def build_scout(settings: Settings) -> RugScout:
    return RugScout(settings)
