import asyncio

import pytest
from helpers import CLEAN, RUG, RUG_POOL, SIG, FakeHTTP, pool, pools, settings, token_info, transaction

from rugscout.http import UpstreamError
from rugscout.service import InvalidInput, RugScout, TokenNotFound

WSOL = "So11111111111111111111111111111111111111112"
NOW = 1_765_530_060


def scout_with(routes=None, rpc=None, **overrides):
    fake = FakeHTTP(routes, rpc)
    scout = RugScout(settings(**overrides), get_json=fake.get_json, post_json=fake.post_json, clock=lambda: NOW)
    return scout, fake


def rug_routes(**extra):
    routes = {
        f"/tokens/{RUG}/info": token_info(RUG),
        f"/tokens/{RUG}/pools": pools(pool(RUG_POOL, RUG, reserve=6000, vol=300000, created="2026-12-12T07:00:00Z", locked=0)),
    }
    routes.update(extra)
    return routes


def rpc_fees(params):
    return [{"slot": 1, "prioritizationFee": 250_000}, {"slot": 2, "prioritizationFee": 300_000}]


def test_scan_end_to_end():
    scout, fake = scout_with(rug_routes(), rpc={"getRecentPrioritizationFees": rpc_fees})
    result = asyncio.run(scout.scan(RUG))
    assert result["risk"]["tier"] == "high"
    assert result["congestion"]["level"] == "high"
    assert result["congestion"]["scope"] == f"pool {RUG_POOL}"
    assert result["holders"]["top"] is None  # top_holders not routed: optional, Analyst-only
    assert result["data_errors"] == []


def test_scan_is_cached():
    scout, fake = scout_with(rug_routes(), rpc={"getRecentPrioritizationFees": rpc_fees})
    asyncio.run(scout.scan(RUG))
    before = len(fake.calls)
    asyncio.run(scout.scan(RUG))
    assert len(fake.calls) == before


def test_partial_outage_is_reported_not_hidden():
    scout, _ = scout_with({f"/tokens/{RUG}/info": token_info(RUG), f"/tokens/{RUG}/pools": UpstreamError(500, "boom")}, rpc={})
    result = asyncio.run(scout.scan(RUG, with_congestion=False))
    assert result["data_errors"] == ["pools"]
    assert result["coverage"]["known"] < result["coverage"]["total"]


def test_unknown_token():
    scout, _ = scout_with({}, rpc={})
    with pytest.raises(TokenNotFound):
        asyncio.run(scout.scan(RUG))


def test_invalid_input():
    scout, fake = scout_with()
    with pytest.raises(InvalidInput):
        asyncio.run(scout.scan("not-a-mint"))
    assert fake.calls == []


def test_payment_is_single_use_and_releasable():
    scout, _ = scout_with(rpc={"getTransaction": lambda params: transaction(memo=f"rugscout:{RUG}")})

    async def run():
        first = await scout.verify_payment(RUG, SIG)
        second = await scout.verify_payment(RUG, SIG)
        await scout.release_payment(SIG)
        third = await scout.verify_payment(RUG, SIG)
        return first, second, third

    first, second, third = asyncio.run(run())
    assert first.ok
    assert not second.ok and "already used" in second.reason
    assert third.ok


def test_payment_for_another_token_is_refused():
    scout, _ = scout_with(rpc={"getTransaction": lambda params: transaction(memo=f"rugscout:{RUG}")})
    assert not asyncio.run(scout.verify_payment(CLEAN, SIG)).ok


def test_payments_not_configured():
    scout, fake = scout_with(receiver_wallet="")
    check = asyncio.run(scout.verify_payment(RUG, SIG))
    assert not check.ok and fake.calls == []


def test_rpc_failure_raises_so_caller_does_not_charge():
    scout, _ = scout_with(rpc={})
    with pytest.raises(UpstreamError):
        asyncio.run(scout.verify_payment(RUG, SIG))


def test_scout_falls_back_and_skips_quote_assets():
    routes = rug_routes(
        **{
            "/onchain/pools/megafilter": UpstreamError(401, "plan"),
            "/networks/solana/new_pools": pools(
                pool("PooLSoL" + "1" * 37, WSOL, reserve=1, vol=1, created=None),
                pool(RUG_POOL, RUG, reserve=6000, vol=300000, created="2026-12-12T07:00:00Z", locked=0),
            ),
        }
    )
    scout, _ = scout_with(routes, rpc={})
    report = asyncio.run(scout.scout_new_pools(limit=5))
    assert report["source"] == "new_pools"
    assert [r["token"] for r in report["results"]] == [RUG]


def test_scan_reads_creator_sales_from_top_pool_trades():
    dev = "Dev" + "1" * 41
    trades = {"data": [{"type": "trade", "attributes": {"tx_from_address": dev, "from_token_address": RUG, "to_token_address": WSOL,
                                                          "volume_in_usd": "2500", "kind": "sell"}}]}
    scout, fake = scout_with(rug_routes(**{f"/pools/{RUG_POOL}/trades": trades}), rpc={})
    result = asyncio.run(scout.scan(RUG, with_congestion=False))
    flag = next(f for f in result["flags"] if f["key"] == "creator_selling")
    assert flag["status"] == "risk" and "$2.5k in 1 trade(s)" in flag["label"]


def test_chart_falls_back_to_minutes_for_young_pools():
    few = {"data": {"attributes": {"ohlcv_list": [[1_765_500_000, 1, 1, 1, 0.002, 10]]}}}
    many = {"data": {"attributes": {"ohlcv_list": [[1_765_500_000 + i * 900, 1, 1, 1, 0.001 * i, 5] for i in range(10)]}}}
    scout, fake = scout_with({f"/pools/{RUG_POOL}/ohlcv/hour": few, f"/pools/{RUG_POOL}/ohlcv/minute": many}, rpc={})
    chart = asyncio.run(scout.chart(RUG_POOL, RUG))
    assert chart["timeframe"] == "minute" and chart["aggregate"] == 15 and len(chart["candles"]) == 10
    assert chart["candles"][0] == [1_765_500_000, 0.0, 5.0]
    with pytest.raises(InvalidInput):
        asyncio.run(scout.chart("bad"))
