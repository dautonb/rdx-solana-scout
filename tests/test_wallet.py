import asyncio

import pytest
from helpers import CLEAN, PAYER, RUG, USDC, FakeHTTP, settings

from rugscout.app import create_app
from rugscout.service import InvalidInput, RugScout
from rugscout.wallet import TOKEN_PROGRAMS, merge_holdings, parse_token_accounts
from test_app import call

NFT = "NFTmint" + "1" * 37


def account(mint, raw, decimals):
    return {"pubkey": "x", "account": {"data": {"parsed": {"info": {"mint": mint, "tokenAmount": {"amount": str(raw), "decimals": decimals}}}}}}


def rpc_accounts(params):
    program = params[1]["programId"]
    if program == TOKEN_PROGRAMS["spl-token"]:
        return {"value": [account(USDC, 1_500_000, 6), account(RUG, 5_000_000_000, 6), account(RUG, 1_000_000_000, 6),
                          account(CLEAN, 0, 6), account(NFT, 1, 0)]}
    return {"value": [account(CLEAN, 250_000_000_000, 9)]}


def multi(addresses_suffix):
    return {"data": [
        {"id": f"solana_{RUG}", "type": "token", "attributes": {"address": RUG, "name": "Rug Coin", "symbol": "RUG", "price_usd": "0.002"}},
        {"id": f"solana_{CLEAN}", "type": "token", "attributes": {"address": CLEAN, "name": "Clean", "symbol": "CLN", "price_usd": "1.5"}},
    ]}


def build():
    fake = FakeHTTP({f"/tokens/multi/{RUG},{CLEAN}": multi(None)}, {"getTokenAccountsByOwner": rpc_accounts})
    s = settings(judge_mode=True)
    return RugScout(s, get_json=fake.get_json, post_json=fake.post_json), fake, s


def test_parse_skips_empty_and_malformed():
    rows = parse_token_accounts({"value": [account(RUG, 0, 6), {"account": {}}, account(RUG, 7, 6)]}, "spl-token")
    assert rows == [{"mint": RUG, "raw": 7, "decimals": 6, "program": "spl-token"}]


def test_merge_sums_accounts_of_the_same_mint():
    merged = merge_holdings(parse_token_accounts({"value": [account(RUG, 1_000_000, 6), account(RUG, 2_500_000, 6)]}, "spl-token"))
    assert merged[0]["amount"] == 3.5


def test_wallet_values_and_sorts_holdings():
    scout, fake, _ = build()
    result = asyncio.run(scout.wallet(PAYER))
    assert result["usdc"] == 1.5
    assert [t["symbol"] for t in result["tokens"]] == ["CLN", "RUG"]  # $375 before $12
    assert result["tokens"][0]["value_usd"] == 375.0 and result["tokens"][1]["amount"] == 6000.0
    assert NFT not in [t["mint"] for t in result["tokens"]]  # decimals 0 skipped
    assert result["token_count"] == 2 and result["truncated"] is False


def test_wallet_without_coingecko_still_lists_balances():
    scout, fake, _ = build()
    fake.routes.clear()
    result = asyncio.run(scout.wallet(PAYER))
    assert result["tokens"][0]["value_usd"] is None and len(result["tokens"]) == 2


def test_wallet_rejects_bad_owner():
    scout, _, _ = build()
    with pytest.raises(InvalidInput):
        asyncio.run(scout.wallet("../etc"))


def test_wallet_route():
    scout, _, s = build()
    app = create_app(s, scout)
    status, _, body = call(app, "/v1/wallet", f"owner={PAYER}")
    assert status == 200 and body["usdc"] == 1.5
    assert call(app, "/v1/wallet", "owner=bad")[0] == 422


def test_wallet_route_rpc_down():
    fake = FakeHTTP({}, {})
    s = settings(judge_mode=True)
    app = create_app(s, RugScout(s, get_json=fake.get_json, post_json=fake.post_json))
    status, _, body = call(app, "/v1/wallet", f"owner={PAYER}")
    assert status == 502 and body["retryable"] is True
