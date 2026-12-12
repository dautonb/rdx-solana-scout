import asyncio
from datetime import datetime, timezone

import pytest
from helpers import RUG_POOL, FakeHTTP

from rugscout.claims import ClaimStore
from rugscout.congestion import fetch_congestion, percentile, summarize_fees
from rugscout.http import UpstreamError
from rugscout.telegram import MAX_CHARS, format_brief, send_message


def fees(*values):
    return [{"slot": i, "prioritizationFee": v} for i, v in enumerate(values)]


def test_percentile_nearest_rank():
    assert percentile([5, 1, 3, 2, 4], 50) == 3
    assert percentile([1, 2, 3, 4], 75) == 3
    with pytest.raises(ValueError):
        percentile([], 50)


@pytest.mark.parametrize(
    "values, level",
    [((0, 0, 100, 2000), "low"), ((1000, 20000, 50000, 60000), "medium"), ((50000, 150000, 300000, 900000), "high")],
)
def test_levels(values, level):
    assert summarize_fees(fees(*values), 5_000, 100_000)["level"] == level


def test_no_data_is_unknown():
    assert summarize_fees([], 5_000, 100_000)["level"] == "unknown"


def test_fetch_congestion_scopes_to_pool():
    fake = FakeHTTP(rpc={"getRecentPrioritizationFees": lambda params: fees(10, 20, 30)})
    summary = asyncio.run(fetch_congestion("https://rpc", low_max=5000, high_min=100000, accounts=[RUG_POOL], post_json=fake.post_json))
    assert fake.calls[0][2]["params"] == [[RUG_POOL]]
    assert summary["scope"] == f"pool {RUG_POOL}" and summary["level"] == "low"


def test_fetch_congestion_rpc_error():
    fake = FakeHTTP(rpc={})
    with pytest.raises(UpstreamError):
        asyncio.run(fetch_congestion("https://rpc", low_max=1, high_min=2, post_json=fake.post_json))


def test_memory_claims_are_single_use():
    store = ClaimStore()

    async def run():
        assert await store.claim("k", 60) is True
        assert await store.claim("k", 60) is False
        await store.release("k")
        assert await store.claim("k", 60) is True

    asyncio.run(run())


def test_redis_claims_use_set_nx():
    fake = FakeHTTP()
    store = ClaimStore("https://redis.example", "token", post_json=fake.post_json)

    async def run():
        assert await store.claim("k", 600) is True
        assert await store.claim("k", 600) is False

    asyncio.run(run())
    assert fake.calls[0][2] == ["SET", "k", "1", "NX", "EX", "600"]
    assert fake.calls[0][3]["Authorization"] == "Bearer token"


def result(symbol, tier, score, risks=()):
    return {
        "token": symbol * 4,
        "symbol": symbol,
        "risk": {"tier": tier, "score": score, "points": score},
        "flags": [{"label": r, "status": "risk"} for r in risks],
        "links": {"geckoterminal_token": f"https://www.geckoterminal.com/solana/tokens/{symbol}"},
    }


def test_brief_format():
    text = format_brief([result("RUG", "high", 95, ["Mint authority still enabled"]), result("OK", "low", 0)], "megafilter", datetime(2026, 12, 12, tzinfo=timezone.utc))
    assert "🔴 $RUG: 95/100, Mint authority still enabled" in text
    assert "🟢 $OK" in text
    assert "geckoterminal.com/solana/tokens/RUG" in text
    assert text.endswith("Not financial advice.")


def test_brief_truncates_under_telegram_limit():
    many = [result(f"T{i}", "caution", 40, ["x" * 120]) for i in range(80)]
    text = format_brief(many, "new_pools", datetime(2026, 12, 12, tzinfo=timezone.utc))
    assert len(text) <= MAX_CHARS and "…" in text and text.endswith("Not financial advice.")


def test_send_message_raises_when_telegram_refuses():
    async def refuse(url, *, json_body=None, headers=None, timeout=None):
        return {"ok": False, "description": "chat not found"}

    with pytest.raises(UpstreamError):
        asyncio.run(send_message("123:abc", "42", "hi", post_json=refuse))


def test_priority_fee_in_sol_for_a_swap():
    summary = summarize_fees(fees(100_000, 100_000, 100_000, 100_000), 5_000, 100_000)
    assert summary["swap_priority_fee_sol"] == 0.00002 and summary["base_fee_sol"] == 0.000005
