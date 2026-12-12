import asyncio

import pytest
from helpers import CLEAN, RUG, RUG_POOL, FakeHTTP, pool, pools, token_info

from rugscout.coingecko import (
    CoinGeckoClient,
    TokenFacts,
    _authority_live,
    is_valid_address,
    parse_pools,
    parse_token_info,
    parse_top_holders,
)


def test_parse_token_info_reads_security_and_holders():
    facts = parse_token_info(token_info(RUG, mint="yes", freeze="no", honeypot="unknown"), RUG)
    assert facts.symbol == "RUG"
    assert facts.mint_authority_live is True
    assert facts.freeze_authority_live is False
    assert facts.is_honeypot is None
    assert facts.top10_pct == pytest.approx(73.7977)
    assert facts.holders_count == 181


@pytest.mark.parametrize(
    "value, expected",
    [("no", False), ("yes", True), (None, None), ("unknown", None), ("4Nd1mBQtrMJVYVfKf2PJy9NZUZdTAsp7D4xWLs4gDB4T", True), (False, False)],
)
def test_authority_values(value, expected):
    assert _authority_live({"mint_authority": value}, "mint_authority") is expected


def test_missing_authority_is_unknown_not_safe():
    assert _authority_live({}, "mint_authority") is None


def test_parse_token_info_tolerates_garbage():
    facts = parse_token_info({"unexpected": True}, RUG)
    assert facts == TokenFacts(address=RUG)


def test_regulated_issuer_needs_verification_and_category():
    verified = parse_token_info(token_info(CLEAN, verified=True, categories=["Stablecoins"]), CLEAN)
    unverified = parse_token_info(token_info(CLEAN, verified=False, categories=["Stablecoins"]), CLEAN)
    memecoin = parse_token_info(token_info(CLEAN, verified=True, categories=["Pump Fun"]), CLEAN)
    assert verified.regulated_issuer is True
    assert unverified.regulated_issuer is False
    assert memecoin.regulated_issuer is False


def test_parse_pools_strips_network_prefix_and_parses_numbers():
    payload = pools(pool(RUG_POOL, RUG, reserve="6020.5", vol="300000", created="2026-12-12T05:00:00Z", locked=0))
    [p] = parse_pools(payload, "solana")
    assert p.address == RUG_POOL
    assert p.base_token == RUG
    assert p.dex == "raydium"
    assert p.reserve_usd == pytest.approx(6020.5)
    assert p.volume_24h_usd == pytest.approx(300000)
    assert p.created_at.tzinfo is not None
    assert p.locked_liquidity_pct == 0


def test_parse_pools_tolerates_missing_attributes():
    [p] = parse_pools({"data": [{"id": f"solana_{RUG_POOL}"}]}, "solana")
    assert p.address == RUG_POOL and p.reserve_usd is None and p.created_at is None


def test_parse_top_holders_both_shapes():
    nested = {"data": {"attributes": {"holders": [{"address": "A" * 44, "percentage": "12.5", "label": "Raydium"}]}}}
    flat = {"data": [{"attributes": {"address": "B" * 44, "percentage": 3}}]}
    assert parse_top_holders(nested) == [{"address": "A" * 44, "pct": 12.5, "label": "Raydium"}]
    assert parse_top_holders(flat)[0]["pct"] == 3.0
    assert parse_top_holders({"data": "nope"}) == []


def test_client_uses_pro_header_and_documented_path():
    fake = FakeHTTP({f"/tokens/{RUG}/info": token_info(RUG)})
    client = CoinGeckoClient("k", "https://pro-api.coingecko.com/api/v3", fetch_json=fake.get_json)
    asyncio.run(client.token_info(RUG))
    method, url, _, headers = fake.calls[0]
    assert url == f"https://pro-api.coingecko.com/api/v3/onchain/networks/solana/tokens/{RUG}/info"
    assert headers["x-cg-pro-api-key"] == "k"


def test_client_uses_demo_header_on_public_host():
    fake = FakeHTTP({f"/tokens/{RUG}/info": token_info(RUG)})
    client = CoinGeckoClient("k", "https://api.coingecko.com/api/v3", fetch_json=fake.get_json)
    asyncio.run(client.token_info(RUG))
    assert fake.calls[0][3]["x-cg-demo-api-key"] == "k"


def test_client_rejects_bad_address_before_any_request():
    fake = FakeHTTP()
    client = CoinGeckoClient("k", "https://pro-api.coingecko.com/api/v3", fetch_json=fake.get_json)
    with pytest.raises(ValueError):
        asyncio.run(client.token_info("../../simple/price?ids=bitcoin"))
    assert fake.calls == []


@pytest.mark.parametrize("value", ["", "0OIl" * 11, "short", "x" * 45])
def test_address_validation(value):
    assert not is_valid_address(value)


def test_megafilter_sends_sort_and_network():
    fake = FakeHTTP({"/onchain/pools/megafilter": pools()})
    client = CoinGeckoClient("k", "https://pro-api.coingecko.com/api/v3", fetch_json=fake.get_json)
    asyncio.run(client.megafilter_new_pools("solana"))
    assert fake.calls[0][2] == {"networks": "solana", "sort": "pool_created_at_desc", "page": "1"}


def test_parse_trades_and_ohlcv():
    from rugscout.coingecko import parse_ohlcv, parse_trades
    trades = parse_trades({"data": [{"type": "trade", "attributes": {"tx_from_address": "A", "from_token_address": "X", "to_token_address": "Y",
                                                                       "kind": "sell", "volume_in_usd": "12.5", "block_timestamp": "t", "tx_hash": "h"}}, {"bad": 1}]})
    assert trades == [{"from_address": "A", "from_token": "X", "to_token": "Y", "kind": "sell", "volume_usd": 12.5, "at": "t", "tx": "h"}]
    candles = parse_ohlcv({"data": {"attributes": {"ohlcv_list": [[200, 1, 2, 0.5, 1.5, 10], [100, 1, 1, 1, 1, 5], ["x"]]}}})
    assert [c[0] for c in candles] == [100, 200]  # newest-first input, oldest-first output


def test_ohlcv_request_is_validated_and_shaped():
    fake = FakeHTTP({f"/pools/{RUG_POOL}/ohlcv/hour": {"data": {"attributes": {"ohlcv_list": []}}}})
    client = CoinGeckoClient("k", "https://pro-api.coingecko.com/api/v3", fetch_json=fake.get_json)
    asyncio.run(client.pool_ohlcv(RUG_POOL, "hour", 4, 42, RUG))
    assert fake.calls[0][2] == {"aggregate": "4", "limit": "42", "currency": "usd", "token": RUG}
    with pytest.raises(ValueError):
        asyncio.run(client.pool_ohlcv(RUG_POOL, "hour", 5, 42))
