"""Settings, read from environment variables. Nothing secret has a default."""

from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

USDC_MINT_MAINNET = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDC_DECIMALS = 6


def _env(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    return value.strip()


def _flag(name: str, default: bool) -> bool:
    value = _env(name)
    if not value:
        return default
    return value.lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


def _usdc_atomic(name: str, default: str) -> int:
    try:
        value = Decimal(_env(name, default))
    except InvalidOperation:
        value = Decimal(default)
    if not value.is_finite() or value <= 0:
        value = Decimal(default)
    return int(value * (10**USDC_DECIMALS))


@dataclass(frozen=True)
class Settings:
    coingecko_api_key: str
    coingecko_base_url: str
    network: str
    solana_rpc_url: str
    usdc_mint: str
    receiver_wallet: str
    price_usdc_atomic: int
    payment_max_age_seconds: int
    payment_commitment: str
    judge_mode: bool
    judge_token: str
    redis_rest_url: str
    redis_rest_token: str
    telegram_bot_token: str
    telegram_chat_id: str
    brief_max_pools: int
    megafilter_networks: str
    scan_cache_seconds: int
    congestion_low_max: int
    congestion_high_min: int
    track_record_url: str = ""
    repo_url: str = ""
    telegram_bot_username: str = ""
    telegram_webhook_secret: str = ""
    # x402 v2 through the CDP facilitator (Solana + Base)
    cdp_api_key_id: str = ""
    cdp_api_key_secret: str = ""
    x402_facilitator_url: str = "https://api.cdp.coinbase.com/platform/v2/x402"
    x402_networks: str = "solana,base"
    x402_evm_pay_to: str = ""
    x402_base_usdc_name: str = "USD Coin"
    x402_base_usdc_version: str = "2"
    # Client-side pacing for CoinGecko / GeckoTerminal calls (0 = off).
    coingecko_max_calls_per_min: int = 0

    @property
    def coingecko_ready(self) -> bool:
        """A key, or the keyless GeckoTerminal API (which needs none)."""
        return bool(self.coingecko_api_key) or "api.geckoterminal.com" in self.coingecko_base_url

    @property
    def x402_configured(self) -> bool:
        return bool(self.cdp_api_key_id and self.cdp_api_key_secret)

    @property
    def price_usdc(self) -> str:
        text = format(Decimal(self.price_usdc_atomic) / (10**USDC_DECIMALS), "f")
        return text.rstrip("0").rstrip(".") if "." in text else text

    @property
    def payments_configured(self) -> bool:
        return bool(self.receiver_wallet)


def load_settings() -> Settings:
    return Settings(
        coingecko_api_key=_env("COINGECKO_API_KEY"),
        # Analyst / Lite / Pro keys use the pro host; a Demo key needs https://api.coingecko.com/api/v3;
        # https://api.geckoterminal.com/api/v2 is the keyless public API (no top holders, no megafilter).
        coingecko_base_url=_env("COINGECKO_BASE_URL", "https://pro-api.coingecko.com/api/v3"),
        network=_env("CG_NETWORK", "solana"),
        solana_rpc_url=_env("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com"),
        usdc_mint=_env("USDC_MINT", USDC_MINT_MAINNET),
        receiver_wallet=_env("RECEIVER_WALLET"),
        price_usdc_atomic=_usdc_atomic("PRICE_USDC", "0.02"),
        payment_max_age_seconds=_int("PAYMENT_MAX_AGE_SECONDS", 900),
        payment_commitment=_env("PAYMENT_COMMITMENT", "confirmed"),
        # Judge Mode is ON unless explicitly disabled, so judges can always run the demo for free.
        judge_mode=_flag("JUDGE_MODE", True),
        judge_token=_env("JUDGE_TOKEN"),
        redis_rest_url=_env("UPSTASH_REDIS_REST_URL"),
        redis_rest_token=_env("UPSTASH_REDIS_REST_TOKEN"),
        telegram_bot_token=_env("TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=_env("TELEGRAM_CHAT_ID"),
        brief_max_pools=_int("BRIEF_MAX_POOLS", 8),
        megafilter_networks=_env("MEGAFILTER_NETWORKS", "solana"),
        scan_cache_seconds=_int("SCAN_CACHE_SECONDS", 300),
        # Priority-fee thresholds in micro-lamports per compute unit (heuristics; tune with live data).
        congestion_low_max=_int("CONGESTION_LOW_MAX", 5_000),
        congestion_high_min=_int("CONGESTION_HIGH_MIN", 100_000),
        track_record_url=_track_record_url(),
        repo_url=_repo_url(),
        telegram_bot_username=_env("TELEGRAM_BOT_USERNAME").lstrip("@"),
        telegram_webhook_secret=_env("TELEGRAM_WEBHOOK_SECRET"),
        cdp_api_key_id=_env("CDP_API_KEY_ID"),
        cdp_api_key_secret=_env("CDP_API_KEY_SECRET"),
        x402_facilitator_url=_env("X402_FACILITATOR_URL", "https://api.cdp.coinbase.com/platform/v2/x402").rstrip("/"),
        x402_networks=_env("X402_NETWORKS", "solana,base"),
        x402_evm_pay_to=_env("X402_EVM_PAY_TO"),
        x402_base_usdc_name=_env("X402_BASE_USDC_NAME", "USD Coin"),
        x402_base_usdc_version=_env("X402_BASE_USDC_VERSION", "2"),
        coingecko_max_calls_per_min=_int("CG_MAX_CALLS_PER_MIN", 0),
    )


def _repo_url() -> str:
    explicit = _env("REPO_URL")
    if explicit.startswith("https://github.com/"):
        return explicit.rstrip("/")
    owner, repo = _env("VERCEL_GIT_REPO_OWNER"), _env("VERCEL_GIT_REPO_SLUG")
    return f"https://github.com/{owner}/{repo}" if owner and repo else ""


def _track_record_url() -> str:
    """summary.json on the track-record branch. Vercel exposes the repo owner and name to the deployment."""
    explicit = _env("TRACK_RECORD_URL")
    if explicit:
        return explicit if explicit.startswith("https://") else ""
    owner, repo = _env("VERCEL_GIT_REPO_OWNER"), _env("VERCEL_GIT_REPO_SLUG")
    if owner and repo:
        return f"https://raw.githubusercontent.com/{owner}/{repo}/track-record/track/summary.json"
    return ""
