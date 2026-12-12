from datetime import datetime, timezone

from helpers import CLEAN, CLEAN_POOL, RUG, RUG_POOL, pool, pools, token_info

from rugscout.coingecko import TokenFacts, parse_pools, parse_token_info
from rugscout.scoring import WEIGHTS, score_token

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"


def flags_by_key(result):
    return {f.key: f for f in result.flags}


def test_rug_token_is_high_risk_with_reasons():
    facts = parse_token_info(token_info(RUG, mint="yes", freeze="no", honeypot="unknown", top10="73.8"), RUG)
    pool_list = parse_pools(
        pools(pool(RUG_POOL, RUG, reserve=6000, vol=300000, created="2026-12-12T07:00:00Z", locked=0)), "solana"
    )
    result = score_token(facts, pool_list, now=NOW)
    flags = flags_by_key(result)
    assert result.tier == "high"
    assert flags["mint_authority"].status == "risk"
    assert flags["freeze_authority"].status == "ok"
    assert flags["holder_concentration"].value == "73.8%"
    assert flags["thin_liquidity"].status == "risk"
    assert flags["young_pool"].value == "5h"
    assert flags["volume_anomaly"].status == "risk"  # 300k / 6k = 50x
    assert flags["lp_lock"].status == "risk"
    assert flags["honeypot"].status == "unknown" and flags["honeypot"].points == 0
    assert result.points == sum(WEIGHTS[k] for k in ("mint_authority", "lp_lock", "holder_concentration", "thin_liquidity", "young_pool", "volume_anomaly"))
    assert result.score == 100  # capped
    assert "HIGH rug risk" in result.memo and "73.8%" in result.memo


def test_clean_token_is_low_risk():
    facts = parse_token_info(
        token_info(CLEAN, symbol="CLEAN", mint="no", freeze="no", honeypot=False, top10="21.4", count=48000), CLEAN
    )
    pool_list = parse_pools(
        pools(pool(CLEAN_POOL, CLEAN, reserve=2_400_000, vol=900_000, created="2025-11-01T00:00:00Z", locked=100)), "solana"
    )
    result = score_token(facts, pool_list, now=NOW)
    assert result.tier == "low"
    assert result.points == 0
    assert all(f.status == "ok" for f in result.flags)
    assert result.known_checks == result.total_checks == 8


def test_missing_data_is_never_called_safe():
    result = score_token(TokenFacts(address=RUG), [], now=NOW)
    assert result.points == 0
    assert result.tier == "unverified"
    assert result.known_checks == 0
    assert all(f.status == "unknown" and f.points == 0 for f in result.flags)
    assert "not enough data" in result.memo


def test_verified_stablecoin_issuer_authority_is_context_not_risk():
    facts = parse_token_info(
        token_info(USDC, symbol="USDC", mint="yes", freeze="yes", honeypot=False, top10="40", verified=True, categories=["Stablecoins"], coin_id="usd-coin"),
        USDC,
    )
    pool_list = parse_pools(pools(pool(CLEAN_POOL, USDC, reserve=50_000_000, vol=20_000_000, created="2023-01-01T00:00:00Z", locked=None)), "solana")
    result = score_token(facts, pool_list, now=NOW)
    flags = flags_by_key(result)
    assert flags["mint_authority"].status == "info" and flags["mint_authority"].points == 0
    assert flags["freeze_authority"].status == "info"
    assert result.tier == "low"
    assert result.links["coingecko_coin"] == "https://www.coingecko.com/en/coins/usd-coin"


def test_every_flag_links_to_geckoterminal():
    facts = parse_token_info(token_info(RUG), RUG)
    pool_list = parse_pools(pools(pool(RUG_POOL, RUG, reserve=6000, vol=1000, created="2026-12-10T00:00:00Z")), "solana")
    result = score_token(facts, pool_list, now=NOW)
    for f in result.flags:
        assert f.source_url.startswith("https://www.geckoterminal.com/solana/")
    assert flags_by_key(result)["lp_lock"].source_url.endswith(RUG_POOL)
    assert flags_by_key(result)["mint_authority"].source_url.endswith(RUG)


def test_to_dict_shape():
    result = score_token(TokenFacts(address=RUG), [], now=NOW).to_dict()
    assert set(result["risk"]) == {"score", "points", "tier"}
    assert result["coverage"] == {"known": 0, "total": 8}
    assert "CoinGecko" in result["attribution"]
    assert result["flags"][0]["source_url"]
