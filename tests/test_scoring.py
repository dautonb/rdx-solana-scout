import json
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
    assert flags["dev_holding"].status == "ok"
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
    result = score_token(facts, pool_list, now=NOW, top_pool_trades=[])
    assert result.tier == "low"
    assert result.points == 0
    assert all(f.status == "ok" for f in result.flags)
    assert result.known_checks == result.total_checks == 10  # 9 checks + LP lock, reported for this pool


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
    assert "lp_lock" not in flags_by_key(result)  # not reported, so not shown as a check
    assert flags_by_key(result)["young_pool"].source_url.endswith(RUG_POOL)
    assert flags_by_key(result)["mint_authority"].source_url.endswith(RUG)


def test_to_dict_shape():
    result = score_token(TokenFacts(address=RUG), [], now=NOW).to_dict()
    assert set(result["risk"]) == {"score", "points", "tier"}
    assert result["coverage"] == {"known": 0, "total": 9}
    assert "CoinGecko" in result["attribution"]
    assert result["flags"][0]["source_url"]


def test_creator_wallet_holding_is_scored():
    facts = parse_token_info(token_info(RUG, mint="no", freeze="no", dev_pct="35.5"), RUG)
    flag = flags_by_key(score_token(facts, [], now=NOW))["dev_holding"]
    assert flag.status == "risk" and flag.value == "35.5%" and flag.points == WEIGHTS["dev_holding"]


# Trimmed from a real CoinGecko response (BunkerCoin, 2026-12-12): Solana tokens report is_honeypot "unknown"
# and pools carry no locked_liquidity_percentage.
BUNKER = "8NCievmJCg2d9Vc2TWgz2HkE6ANeSX7kwvdq5AL7pump"
BUNKER_INFO = {"data": {"id": f"solana_{BUNKER}", "type": "token", "attributes": {
    "address": BUNKER, "name": "BunkerCoin", "symbol": "BUNKER", "coingecko_coin_id": "bunkercoin",
    "gt_score": 58.96103896103896, "gt_verified": True, "categories": ["Pump Fun"], "gt_category_ids": ["pump-fun"],
    "holders": {"count": 3184, "distribution_percentage": {"top_10": "33.0262", "11_20": "13.1411", "21_40": "18.6001", "rest": "35.2326"},
                "last_updated": "2026-12-12T15:51:35Z"},
    "mint_authority": "no", "freeze_authority": "no", "is_honeypot": "unknown",
    "developer_address": "J1TaksznZYDmhuuJLvUH3bFP4AcRkwDsvTm2HHugA6PS", "developer_holding_percentage": "0.0"}}}
BUNKER_POOLS = {"data": [
    {"id": "solana_DwuhdBSzAGvjXJz9k5E3Yp1PbMNdveJCSncHpxEdjv47", "type": "pool", "attributes": {
        "address": "DwuhdBSzAGvjXJz9k5E3Yp1PbMNdveJCSncHpxEdjv47", "name": "BUNKER / SOL", "pool_created_at": "2025-01-20T16:47:05Z",
        "transactions": {"h24": {"buys": 1, "sells": 6, "buyers": 1, "sellers": 4, "unique_traders": 4}},
        "volume_usd": {"h24": "716.394982911"}, "reserve_in_usd": "46115.9802"},
     "relationships": {"base_token": {"data": {"id": f"solana_{BUNKER}", "type": "token"}},
                       "dex": {"data": {"id": "raydium", "type": "dex"}}}},
    {"id": "solana_9tvJkXDTjvGvmoMHvBPC6tVkDeXegfwRsbY9KPqA3Zrt", "type": "pool", "attributes": {
        "address": "9tvJkXDTjvGvmoMHvBPC6tVkDeXegfwRsbY9KPqA3Zrt", "name": "BUNKER / SOL", "pool_created_at": "2025-01-26T14:00:01Z",
        "transactions": {"h24": {"buys": 0, "sells": 1, "unique_traders": 1}},
        "volume_usd": {"h24": "29.3098947494"}, "reserve_in_usd": "1877.2629"},
     "relationships": {"base_token": {"data": {"id": f"solana_{BUNKER}", "type": "token"}},
                       "dex": {"data": {"id": "raydium", "type": "dex"}}}},
]}


def test_real_bunker_response():
    result = score_token(parse_token_info(BUNKER_INFO, BUNKER), parse_pools(BUNKER_POOLS, "solana"), now=NOW)
    flags = flags_by_key(result)
    assert result.tier == "low" and result.points == 0
    assert (result.known_checks, result.total_checks) == (7, 9)  # honeypot + creator sales (trades not given) unknown
    assert "lp_lock" not in flags
    assert flags["dev_holding"].value == "0.0%"
    assert flags["volume_anomaly"].value == "0.02x" and "$716" in flags["volume_anomaly"].label
    assert flags["activity"].status == "info" and flags["activity"].points == 0
    assert "Barely traded: $746 volume in 24h" in flags["activity"].label and "4 trader(s)" in flags["activity"].label
    assert "Context: Barely traded" in result.memo
    assert "2 pool(s)" in flags["thin_liquidity"].label


DEV = "J1TaksznZYDmhuuJLvUH3bFP4AcRkwDsvTm2HHugA6PS"


def trade(sender, sold_token, usd):
    return {"from_address": sender, "from_token": sold_token, "to_token": "So11111111111111111111111111111111111111112", "volume_usd": usd}


def test_creator_dumping_is_risk_and_buys_do_not_count():
    trades = [trade(DEV, BUNKER, 800.0), trade(DEV, BUNKER, 900.0), trade(DEV, "So11111111111111111111111111111111111111112", 5000.0),
              trade("Someone" + "1" * 37, BUNKER, 50_000.0)]
    result = score_token(parse_token_info(BUNKER_INFO, BUNKER), parse_pools(BUNKER_POOLS, "solana"), now=NOW, top_pool_trades=trades)
    flag = flags_by_key(result)["creator_selling"]
    assert flag.status == "risk" and flag.points == WEIGHTS["creator_selling"]
    assert "$1.7k in 2 trade(s)" in flag.label and flag.source_url.endswith("DwuhdBSzAGvjXJz9k5E3Yp1PbMNdveJCSncHpxEdjv47")


def test_small_creator_sale_is_context():
    result = score_token(parse_token_info(BUNKER_INFO, BUNKER), parse_pools(BUNKER_POOLS, "solana"), now=NOW, top_pool_trades=[trade(DEV, BUNKER, 40.0)])
    flag = flags_by_key(result)["creator_selling"]
    assert flag.status == "info" and flag.points == 0


def test_no_creator_sales():
    result = score_token(parse_token_info(BUNKER_INFO, BUNKER), parse_pools(BUNKER_POOLS, "solana"), now=NOW, top_pool_trades=[])
    assert flags_by_key(result)["creator_selling"].status == "ok"
    assert (result.known_checks, result.total_checks) == (8, 9)
    assert result.holders["distribution"] == {"top_10": 33.0262, "11_20": 13.1411, "21_40": 18.6001, "rest": 35.2326}


def _sell_test(trades):
    result = score_token(parse_token_info(BUNKER_INFO, BUNKER), parse_pools(BUNKER_POOLS, "solana"), now=NOW, top_pool_trades=trades)
    return flags_by_key(result)["honeypot"]


def test_sell_test_passes_when_wallets_can_sell():
    trades = [trade(f"Seller{i}" + "1" * 38, BUNKER, 50) for i in range(3)]
    flag = _sell_test(trades)
    assert flag.status == "ok" and "3 wallets sold" in flag.label and flag.source_url.endswith("DwuhdBSzAGvjXJz9k5E3Yp1PbMNdveJCSncHpxEdjv47")


def test_sell_test_fails_when_nobody_can_sell():
    buys = [{"from_address": f"Buyer{i}" + "1" * 39, "from_token": "So11111111111111111111111111111111111111112", "to_token": BUNKER, "volume_usd": 20} for i in range(8)]
    flag = _sell_test(buys)
    assert flag.status == "risk" and flag.points == WEIGHTS["honeypot"] and "8 buys and no sells" in flag.label


def test_sell_test_says_too_few_trades_instead_of_guessing():
    assert _sell_test([trade(DEV, BUNKER, 10)]).status == "unknown"
    assert _sell_test(None).label == "Sell test (no recent trades available)"


def test_coingecko_verdict_wins_over_the_sell_test():
    info = json.loads(json.dumps(BUNKER_INFO)); info["data"]["attributes"]["is_honeypot"] = True
    result = score_token(parse_token_info(info, BUNKER), parse_pools(BUNKER_POOLS, "solana"), now=NOW,
                         top_pool_trades=[trade(f"Seller{i}" + "1" * 38, BUNKER, 50) for i in range(5)])
    assert flags_by_key(result)["honeypot"].status == "risk"
