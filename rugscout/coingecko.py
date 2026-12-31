"""CoinGecko onchain (GeckoTerminal) client and response parsers.

Paths follow docs.coingecko.com. Parsing is defensive: a field that is missing or null becomes None
("no data") and is never guessed, so every number the agent reports can be traced back to the API.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

import asyncio
import time

from .http import GetJSON, UpstreamError, http_get_json

PATHS = {
    "token_info": "/onchain/networks/{network}/tokens/{address}/info",
    "token_pools": "/onchain/networks/{network}/tokens/{address}/pools",
    "top_holders": "/onchain/networks/{network}/tokens/{address}/top_holders",  # Analyst plan or above
    "new_pools": "/onchain/networks/{network}/new_pools",
    "megafilter": "/onchain/pools/megafilter",  # Analyst plan or above
    "pool_trades": "/onchain/networks/{network}/pools/{pool}/trades",
}

# Same onchain endpoints without "/onchain" and without a key (about 10 calls/min per IP, per CoinGecko's docs).
GECKOTERMINAL_API = "https://api.geckoterminal.com/api/v2"
KEYED_ONLY = {"top_holders", "megafilter"}  # paid-plan endpoints the keyless API does not serve

GECKOTERMINAL = "https://www.geckoterminal.com"
COINGECKO_WEB = "https://www.coingecko.com/en/coins"

# Solana addresses are base58, 32 bytes (32-44 characters). Anything else never reaches a URL path.
_BASE58_ADDRESS = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")

# Categories where an issuer legitimately keeps mint/freeze authority (stablecoins, tokenized stocks, RWA).
_REGULATED_HINTS = ("stablecoin", "tokenized", "tokenised", "real world", "rwa", "xstock", "stock", "treasur")


def is_valid_address(value: str) -> bool:
    return bool(_BASE58_ADDRESS.match(value or ""))


def token_url(network: str, address: str) -> str:
    return f"{GECKOTERMINAL}/{network}/tokens/{address}"


def pool_url(network: str, address: str) -> str:
    return f"{GECKOTERMINAL}/{network}/pools/{address}"


def coin_url(coin_id: str) -> str:
    return f"{COINGECKO_WEB}/{coin_id}"


@dataclass
class TokenFacts:
    address: str
    name: Optional[str] = None
    symbol: Optional[str] = None
    coingecko_coin_id: Optional[str] = None
    gt_score: Optional[float] = None
    gt_verified: Optional[bool] = None
    categories: List[str] = field(default_factory=list)
    mint_authority_live: Optional[bool] = None  # True = still enabled, False = revoked, None = no data
    freeze_authority_live: Optional[bool] = None
    is_honeypot: Optional[bool] = None
    holders_count: Optional[int] = None
    top10_pct: Optional[float] = None
    holders_updated: Optional[str] = None
    developer_address: Optional[str] = None
    developer_holding_pct: Optional[float] = None
    holder_distribution: Dict[str, float] = field(default_factory=dict)  # top_10, 11_20, 21_40, rest (% of supply)

    @property
    def regulated_issuer(self) -> bool:
        """A verified token in a stablecoin / tokenized-asset category, per CoinGecko's own data."""
        if self.gt_verified is not True:
            return False
        joined = " ".join(c.lower() for c in self.categories)
        return any(hint in joined for hint in _REGULATED_HINTS)


@dataclass
class PoolFacts:
    address: str
    name: Optional[str] = None
    dex: Optional[str] = None
    base_token: Optional[str] = None
    reserve_usd: Optional[float] = None
    volume_24h_usd: Optional[float] = None
    created_at: Optional[datetime] = None
    locked_liquidity_pct: Optional[float] = None  # not returned for Solana pools today; used when present
    traders_24h: Optional[int] = None
    quote_token: Optional[str] = None
    base_price_usd: Optional[float] = None
    quote_price_usd: Optional[float] = None

    def price_of(self, token: str) -> Optional[float]:
        """USD price of `token` in this pool, whichever side of the pair it is on."""
        if token == self.base_token:
            return self.base_price_usd
        if token == self.quote_token:
            return self.quote_price_usd
        return None


# --------------------------------------------------------------------------- parsing helpers
def _to_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _to_int(value: Any) -> Optional[int]:
    number = _to_float(value)
    return int(number) if number is not None else None


def _authority_live(attrs: Mapping[str, Any], key: str) -> Optional[bool]:
    """CoinGecko reports "no" when revoked; "yes" or an address when enabled; null when unknown."""
    if key not in attrs:
        return None
    value = attrs[key]
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"no", "false", "none", "revoked", "disabled", "0"}:
        return False
    if text in {"", "unknown", "null"}:
        return None
    return True


def _honeypot(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in {"yes", "true"}:
        return True
    if text in {"no", "false"}:
        return False
    return None  # "unknown"


def _strip_network(identifier: Optional[str], network: str) -> Optional[str]:
    if not identifier:
        return None
    prefix = f"{network}_"
    return identifier[len(prefix):] if identifier.startswith(prefix) else identifier


def _parse_datetime(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _categories(attrs: Mapping[str, Any]) -> List[str]:
    found: List[str] = []
    for key in ("categories", "gt_category_ids", "gt_categories_id"):
        value = attrs.get(key)
        if isinstance(value, list):
            found.extend(str(item) for item in value if item)
    return found


# --------------------------------------------------------------------------- parsers
def parse_token_info(payload: Any, address: str) -> TokenFacts:
    data = payload.get("data") if isinstance(payload, dict) else None
    attrs = data.get("attributes") if isinstance(data, dict) else None
    attrs = attrs if isinstance(attrs, dict) else {}
    holders = attrs.get("holders") if isinstance(attrs.get("holders"), dict) else {}
    distribution = holders.get("distribution_percentage")
    distribution = distribution if isinstance(distribution, dict) else {}
    verified = attrs.get("gt_verified")
    return TokenFacts(
        address=str(attrs.get("address") or address),
        name=attrs.get("name"),
        symbol=attrs.get("symbol"),
        coingecko_coin_id=attrs.get("coingecko_coin_id"),
        gt_score=_to_float(attrs.get("gt_score")),
        gt_verified=verified if isinstance(verified, bool) else None,
        categories=_categories(attrs),
        mint_authority_live=_authority_live(attrs, "mint_authority"),
        freeze_authority_live=_authority_live(attrs, "freeze_authority"),
        is_honeypot=_honeypot(attrs.get("is_honeypot")),
        holders_count=_to_int(holders.get("count")),
        top10_pct=_to_float(distribution.get("top_10")),
        holders_updated=holders.get("last_updated"),
        developer_address=attrs.get("developer_address") if isinstance(attrs.get("developer_address"), str) else None,
        developer_holding_pct=_to_float(attrs.get("developer_holding_percentage")),
        holder_distribution={k: v for k in ("top_10", "11_20", "21_40", "rest") if (v := _to_float(distribution.get(k))) is not None},
    )


def parse_pools(payload: Any, network: str) -> List[PoolFacts]:
    items = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(items, dict):
        items = [items]
    pools: List[PoolFacts] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
        relationships = item.get("relationships") if isinstance(item.get("relationships"), dict) else {}
        address = attrs.get("address") or _strip_network(str(item.get("id") or ""), network)
        if not address:
            continue
        volume = attrs.get("volume_usd") if isinstance(attrs.get("volume_usd"), dict) else {}
        txs = attrs.get("transactions") if isinstance(attrs.get("transactions"), dict) else {}
        txs_24h = txs.get("h24") if isinstance(txs.get("h24"), dict) else {}

        def related(name: str) -> Optional[str]:
            node = relationships.get(name)
            node = node.get("data") if isinstance(node, dict) else None
            return node.get("id") if isinstance(node, dict) else None

        pools.append(
            PoolFacts(
                address=str(address),
                name=attrs.get("name"),
                dex=related("dex"),
                base_token=_strip_network(related("base_token"), network),
                reserve_usd=_to_float(attrs.get("reserve_in_usd")),
                volume_24h_usd=_to_float(volume.get("h24")),
                created_at=_parse_datetime(attrs.get("pool_created_at")),
                locked_liquidity_pct=_to_float(attrs.get("locked_liquidity_percentage")),
                traders_24h=_to_int(txs_24h.get("unique_traders")),
                quote_token=_strip_network(related("quote_token"), network),
                base_price_usd=_to_float(attrs.get("base_token_price_usd")),
                quote_price_usd=_to_float(attrs.get("quote_token_price_usd")),
            )
        )
    return pools


def parse_top_holders(payload: Any) -> List[Dict[str, Any]]:
    """Top holders (Analyst plan). Used for display only; the score uses Token Info's distribution."""
    data = payload.get("data") if isinstance(payload, dict) else None
    holders: Any = None
    if isinstance(data, dict):
        attrs = data.get("attributes") if isinstance(data.get("attributes"), dict) else {}
        holders = attrs.get("holders")
    elif isinstance(data, list):
        holders = data
    result: List[Dict[str, Any]] = []
    for entry in holders or []:
        if not isinstance(entry, dict):
            continue
        attrs = entry.get("attributes") if isinstance(entry.get("attributes"), dict) else entry
        holder = attrs.get("address")
        if not holder:
            continue
        result.append({"address": holder, "pct": _to_float(attrs.get("percentage")), "label": attrs.get("label")})
    return result


def parse_trades(payload: Any) -> List[Dict[str, Any]]:
    """Pool trades: who sent the transaction, which token went in and out, and its USD size."""
    items = payload.get("data") if isinstance(payload, dict) else None
    trades = []
    for item in items if isinstance(items, list) else []:
        attrs = item.get("attributes") if isinstance(item, dict) and isinstance(item.get("attributes"), dict) else None
        if not attrs:
            continue
        trades.append({
            "from_address": attrs.get("tx_from_address"),
            "from_token": attrs.get("from_token_address"),
            "to_token": attrs.get("to_token_address"),
            "kind": attrs.get("kind"),
            "volume_usd": _to_float(attrs.get("volume_in_usd")) or 0.0,
            "at": attrs.get("block_timestamp"),
            "tx": attrs.get("tx_hash"),
        })
    return trades


def parse_ohlcv(payload: Any) -> List[List[float]]:
    """data.attributes.ohlcv_list -> [[ts, open, high, low, close, volume], ...] oldest first."""
    data = payload.get("data") if isinstance(payload, dict) else None
    attrs = data.get("attributes") if isinstance(data, dict) else None
    rows = attrs.get("ohlcv_list") if isinstance(attrs, dict) else None
    candles = []
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, list) and len(row) >= 6:
            values = [_to_float(v) for v in row[:6]]
            if all(v is not None for v in values):
                candles.append(values)
    candles.sort(key=lambda c: c[0])
    return candles


def parse_tokens_multi(payload: Any) -> Dict[str, Dict[str, Any]]:
    items = payload.get("data") if isinstance(payload, dict) else None
    out: Dict[str, Dict[str, Any]] = {}
    for item in items if isinstance(items, list) else []:
        attrs = item.get("attributes") if isinstance(item, dict) and isinstance(item.get("attributes"), dict) else {}
        address = attrs.get("address")
        if isinstance(address, str):
            out[address] = {"name": attrs.get("name"), "symbol": attrs.get("symbol"), "price_usd": _to_float(attrs.get("price_usd"))}
    return out


# --------------------------------------------------------------------------- client
class CoinGeckoClient:
    def __init__(
        self,
        api_key: str,
        base_url: str,
        network: str = "solana",
        fetch_json: Optional[GetJSON] = None,
        timeout: float = 15.0,
        max_calls_per_min: int = 0,
        retries_on_429: int = 3,
        sleep=asyncio.sleep,
        clock=time.monotonic,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.network = network
        self.timeout = timeout
        self._fetch = fetch_json or http_get_json
        # 0 = no client-side pacing. Set it to stay under the plan's per-minute limit.
        self._interval = 60.0 / max_calls_per_min if max_calls_per_min > 0 else 0.0
        self._retries = max(0, retries_on_429)
        self._sleep = sleep
        self._clock = clock
        self._pace_lock = asyncio.Lock()
        self._next_slot = 0.0

    @property
    def is_pro(self) -> bool:
        return "pro-api." in self.base_url

    @property
    def is_keyless(self) -> bool:
        """The public GeckoTerminal API: same JSON, no key, no "/onchain" prefix, no paid-plan endpoints."""
        return "api.geckoterminal.com" in self.base_url

    @property
    def _onchain(self) -> str:
        return "" if self.is_keyless else "/onchain"

    def _headers(self) -> Dict[str, str]:
        headers = {"accept": "application/json"}
        if self.api_key and not self.is_keyless:
            headers["x-cg-pro-api-key" if self.is_pro else "x-cg-demo-api-key"] = self.api_key
        return headers

    async def _pace(self) -> None:
        if not self._interval:
            return
        async with self._pace_lock:
            now = self._clock()
            wait = self._next_slot - now
            self._next_slot = max(now, self._next_slot) + self._interval
        if wait > 0:
            await self._sleep(wait)

    async def _call(self, url: str, params: Optional[Dict[str, str]] = None) -> Any:
        """One GET, paced, retried with backoff on HTTP 429 (every request counts toward the limit, 429s too)."""
        attempt = 0
        while True:
            await self._pace()
            try:
                return await self._fetch(url, params=params, headers=self._headers(), timeout=self.timeout)
            except UpstreamError as exc:
                if exc.status != 429 or attempt >= self._retries:
                    raise
                attempt += 1
                await self._sleep(min(60.0, 5.0 * 2 ** (attempt - 1)))

    async def _get(self, key: str, params: Optional[Dict[str, str]] = None, **path_args: str) -> Any:
        for value in path_args.values():
            if not is_valid_address(value):
                raise ValueError("invalid Solana address")
        if self.is_keyless and key in KEYED_ONLY:
            raise UpstreamError(403, f"{key} needs a paid CoinGecko plan")
        path = PATHS[key].format(network=self.network, **path_args)
        if self.is_keyless:
            path = path.replace("/onchain", "", 1)
        return await self._call(self.base_url + path, params=params)

    async def token_info(self, address: str) -> TokenFacts:
        return parse_token_info(await self._get("token_info", address=address), address)

    async def token_pools(self, address: str) -> List[PoolFacts]:
        return parse_pools(await self._get("token_pools", address=address), self.network)

    async def top_holders(self, address: str, count: int = 10) -> List[Dict[str, Any]]:
        return parse_top_holders(await self._get("top_holders", params={"holders": str(count)}, address=address))

    async def new_pools(self, page: int = 1) -> List[PoolFacts]:
        return parse_pools(await self._get("new_pools", params={"page": str(page)}), self.network)

    async def pool_trades(self, pool: str) -> List[Dict[str, Any]]:
        return parse_trades(await self._get("pool_trades", pool=pool))

    async def pool_ohlcv(self, pool: str, timeframe: str, aggregate: int, limit: int, token: Optional[str] = None) -> List[List[float]]:
        allowed = {"day": {1}, "hour": {1, 4, 12}, "minute": {1, 5, 15}}
        if not is_valid_address(pool) or aggregate not in allowed.get(timeframe, set()) or (token and not is_valid_address(token)):
            raise ValueError("invalid OHLCV request")
        url = f"{self.base_url}{self._onchain}/networks/{self.network}/pools/{pool}/ohlcv/{timeframe}"
        params = {"aggregate": str(aggregate), "limit": str(max(1, min(limit, 1000))), "currency": "usd"}
        if token:
            params["token"] = token
        return parse_ohlcv(await self._call(url, params=params))

    async def tokens_multi(self, addresses: List[str]) -> Dict[str, Dict[str, Any]]:
        """Name, symbol and USD price for up to 30 tokens in one call."""
        addresses = [a for a in addresses if is_valid_address(a)][:30]
        if not addresses:
            return {}
        url = f"{self.base_url}{self._onchain}/networks/{self.network}/tokens/multi/{','.join(addresses)}"
        return parse_tokens_multi(await self._call(url))

    async def megafilter_new_pools(self, networks: str, extra: Optional[Dict[str, str]] = None) -> List[PoolFacts]:
        params = {"networks": networks, "sort": "pool_created_at_desc", "page": "1"}
        params.update(extra or {})
        return parse_pools(await self._get("megafilter", params=params), self.network)
