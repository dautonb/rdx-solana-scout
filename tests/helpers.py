"""Payload builders that mirror the documented response shapes, plus fake HTTP functions."""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from rugscout.config import USDC_MINT_MAINNET, Settings
from rugscout.http import UpstreamError

# Format-valid base58 addresses (no 0 O I l), 44 characters.
RUG = "RugMint" + "1" * 37
CLEAN = "CLeanMint" + "1" * 35
RUG_POOL = "PooLRug" + "1" * 37
CLEAN_POOL = "PooLCLean" + "1" * 35
RECEIVER = "Receiver" + "1" * 36
PAYER = "Payer" + "2" * 39
SIG = "5" * 88
USDC = USDC_MINT_MAINNET


def settings(**overrides: Any) -> Settings:
    base = dict(
        coingecko_api_key="test-key",
        coingecko_base_url="https://pro-api.coingecko.com/api/v3",
        network="solana",
        solana_rpc_url="https://rpc.example",
        usdc_mint=USDC,
        receiver_wallet=RECEIVER,
        price_usdc_atomic=20_000,
        payment_max_age_seconds=900,
        payment_commitment="confirmed",
        judge_mode=False,
        judge_token="",
        redis_rest_url="",
        redis_rest_token="",
        telegram_bot_token="",
        telegram_chat_id="",
        brief_max_pools=5,
        megafilter_networks="solana",
        scan_cache_seconds=300,
        congestion_low_max=5_000,
        congestion_high_min=100_000,
    )
    base.update(overrides)
    return Settings(**base)


def token_info(
    address: str,
    *,
    name: str = "Rug Coin",
    symbol: str = "RUG",
    mint: Any = "yes",
    freeze: Any = "no",
    honeypot: Any = "unknown",
    top10: Optional[str] = "73.7977",
    count: Optional[int] = 181,
    verified: Optional[bool] = False,
    categories: Optional[List[str]] = None,
    coin_id: Optional[str] = None,
    dev_pct: Optional[str] = "0.0",
) -> Dict[str, Any]:
    return {
        "data": {
            "id": f"solana_{address}",
            "type": "token",
            "attributes": {
                "address": address,
                "name": name,
                "symbol": symbol,
                "coingecko_coin_id": coin_id,
                "gt_score": 34.43,
                "gt_verified": verified,
                "categories": categories if categories is not None else ["Pump Fun"],
                "gt_category_ids": ["pump-fun"],
                "holders": {
                    "count": count,
                    "distribution_percentage": {"top_10": top10, "11_20": "8.73", "21_40": "5.61", "rest": "11.85"},
                    "last_updated": "2026-12-12T10:00:00Z",
                },
                "mint_authority": mint,
                "freeze_authority": freeze,
                "is_honeypot": honeypot,
                "developer_address": "Dev" + "1" * 41,
                "developer_holding_percentage": dev_pct,
            },
        }
    }


def pool(address: str, base: str, *, reserve: Any, vol: Any, created: Optional[str], locked: Any = None, quote: str = "So11111111111111111111111111111111111111112", price: Any = "0.001") -> Dict[str, Any]:
    return {
        "id": f"solana_{address}",
        "type": "pool",
        "attributes": {
            "address": address,
            "name": "TOKEN / SOL",
            "reserve_in_usd": None if reserve is None else str(reserve),
            "volume_usd": {"h24": None if vol is None else str(vol)},
            "pool_created_at": created,
            "locked_liquidity_percentage": locked,
            "base_token_price_usd": None if price is None else str(price),
            "quote_token_price_usd": "150.0",
            "transactions": {"h24": {"buys": 10, "sells": 12, "unique_traders": 15}},
        },
        "relationships": {
            "base_token": {"data": {"id": f"solana_{base}", "type": "token"}},
            "quote_token": {"data": {"id": f"solana_{quote}", "type": "token"}},
            "dex": {"data": {"id": "raydium", "type": "dex"}},
        },
    }


def pools(*entries: Dict[str, Any]) -> Dict[str, Any]:
    return {"data": list(entries)}


def transaction(
    *,
    receiver: str = RECEIVER,
    mint: str = USDC,
    pre: Optional[int] = 1_000_000,
    post: int = 1_020_000,
    memo: str = f"rugscout:{RUG}",
    err: Any = None,
    block_time: int = 1_765_530_000,
    inner_memo: bool = False,
) -> Dict[str, Any]:
    memo_ix = {"program": "spl-memo", "programId": "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr", "parsed": memo}
    transfer_ix = {
        "program": "spl-token",
        "programId": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
        "parsed": {"type": "transferChecked", "info": {"mint": mint, "tokenAmount": {"amount": str(post - (pre or 0))}}},
    }

    def balance(amount: int, owner: str) -> Dict[str, Any]:
        return {"accountIndex": 2, "mint": mint, "owner": owner, "uiTokenAmount": {"amount": str(amount), "decimals": 6}}

    pre_balances = [balance(5_000_000, PAYER)] + ([] if pre is None else [balance(pre, receiver)])
    post_balances = [balance(5_000_000 - (post - (pre or 0)), PAYER), balance(post, receiver)]
    return {
        "blockTime": block_time,
        "slot": 300_000_000,
        "meta": {
            "err": err,
            "preTokenBalances": pre_balances,
            "postTokenBalances": post_balances,
            "innerInstructions": [{"index": 0, "instructions": [memo_ix]}] if inner_memo else [],
        },
        "transaction": {
            "message": {
                "accountKeys": [{"pubkey": PAYER, "signer": True, "writable": True}],
                "instructions": [transfer_ix] + ([] if inner_memo else [memo_ix]),
            },
            "signatures": [SIG],
        },
    }


class FakeHTTP:
    """GET routes match by URL suffix; JSON-RPC POSTs by method; anything else is a Redis REST command."""

    def __init__(
        self,
        routes: Optional[Dict[str, Any]] = None,
        rpc: Optional[Dict[str, Callable[[Any], Any]]] = None,
    ) -> None:
        self.routes = routes or {}
        self.rpc = rpc or {}
        self.calls: List[tuple] = []
        self.redis: Dict[str, str] = {}
        self.post_routes: Dict[str, Callable[[Any, Dict[str, str]], Any]] = {}  # URL suffix -> handler(body, headers)

    async def get_json(self, url: str, *, params=None, headers=None, timeout=None) -> Any:
        self.calls.append(("GET", url, dict(params or {}), dict(headers or {})))
        for suffix in sorted(self.routes, key=len, reverse=True):
            if url.endswith(suffix):
                answer = self.routes[suffix]
                if isinstance(answer, Exception):
                    raise answer
                return answer
        raise UpstreamError(404, "not found")

    async def post_json(self, url: str, *, json_body=None, headers=None, timeout=None) -> Any:
        self.calls.append(("POST", url, json_body, dict(headers or {})))
        for suffix, handler in self.post_routes.items():
            if url.endswith(suffix):
                answer = handler(json_body, dict(headers or {}))
                if isinstance(answer, Exception):
                    raise answer
                return answer
        if isinstance(json_body, dict) and "method" in json_body:
            handler = self.rpc.get(json_body["method"])
            if handler is None:
                return {"jsonrpc": "2.0", "id": 1, "error": {"code": -32601, "message": "method not found"}}
            return {"jsonrpc": "2.0", "id": 1, "result": handler(json_body.get("params"))}
        command = list(json_body)
        if command[0] == "SET":
            key = command[1]
            if "NX" in command and key in self.redis:
                return {"result": None}
            self.redis[key] = command[2]
            return {"result": "OK"}
        if command[0] == "DEL":
            return {"result": 1 if self.redis.pop(command[1], None) is not None else 0}
        return {"error": "unsupported"}
