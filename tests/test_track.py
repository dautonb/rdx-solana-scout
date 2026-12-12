import asyncio
import json
from datetime import datetime, timedelta, timezone

from helpers import CLEAN, RUG, RUG_POOL, FakeHTTP, pool, pools, settings, token_info

from rugscout.app import create_app
from rugscout.coingecko import parse_pools
from rugscout.service import RugScout
from rugscout.track import outcome, run_track, summarize
from test_app import call

T0 = datetime(2026, 12, 12, 10, 7, tzinfo=timezone.utc)
WSOL = "So11111111111111111111111111111111111111112"


def obs(token=RUG, liquidity=10_000.0, price=0.001, tier="high", hours_ago=25):
    return {"token": token, "symbol": "X", "detected_at": (T0 - timedelta(hours=hours_ago)).isoformat(), "score": 70,
            "tier": tier, "top_pool": RUG_POOL, "liquidity_usd": liquidity, "price_usd": price}


def test_liquidity_pulled_is_rugged():
    after = parse_pools(pools(pool(RUG_POOL, RUG, reserve=400, vol=10, created=None, price="0.0009")), "solana")
    result = outcome(obs(), after, T0)
    assert result["liquidity_change_pct"] == -96.0 and result["rugged"] is True and result["hours_after"] == 25.0


def test_price_dump_is_rugged_even_with_liquidity():
    after = parse_pools(pools(pool(RUG_POOL, RUG, reserve=9_000, vol=10, created=None, price="0.00005")), "solana")
    result = outcome(obs(), after, T0)
    assert result["price_change_pct"] == -95.0 and result["rugged"] is True


def test_healthy_token_is_not_rugged():
    after = parse_pools(pools(pool(RUG_POOL, RUG, reserve=12_000, vol=10, created=None, price="0.0011")), "solana")
    result = outcome(obs(), after, T0)
    assert result["liquidity_change_pct"] == 20.0 and result["rugged"] is False


def test_no_pools_left_counts_as_zero_liquidity():
    result = outcome(obs(), [], T0)
    assert result["liquidity_usd"] == 0.0 and result["rugged"] is True


def test_price_read_from_quote_side():
    after = parse_pools(pools(pool(RUG_POOL, WSOL, reserve=10_000, vol=1, created=None, quote=RUG)), "solana")
    assert after[0].price_of(RUG) == 150.0 and after[0].price_of(WSOL) == 0.001


def test_summary_counts_by_tier_and_flags_small_samples():
    observations = [obs(f"T{i}", tier="high") for i in range(4)] + [obs("L1", tier="low")]
    outcomes = [{"token": "T0", "rugged": True, "liquidity_change_pct": -99.0}, {"token": "T1", "rugged": False, "liquidity_change_pct": -20.0},
                {"token": "L1", "rugged": False, "liquidity_change_pct": 5.0}]
    s = summarize(observations, outcomes, T0)
    assert s["tiers"]["high"] == {"observed": 4, "followed_up": 2, "rugged": 1, "rugged_pct": 50.0, "median_liquidity_change_pct": -59.5, "enough_data": False}
    assert s["tiers"]["low"]["rugged_pct"] == 0.0 and s["tiers"]["caution"]["rugged_pct"] is None
    assert s["followed_up"] == 3 and len(s["recent"]) == 3


def make_scout(fake, now):
    return RugScout(settings(), get_json=fake.get_json, post_json=fake.post_json, clock=lambda: now.timestamp())


def test_two_runs_24h_apart(tmp_path):
    fake = FakeHTTP({
        "/onchain/pools/megafilter": pools(pool(RUG_POOL, RUG, reserve=10_000, vol=50_000, created="2026-12-12T09:00:00Z")),
        f"/tokens/{RUG}/info": token_info(RUG),
        f"/tokens/{RUG}/pools": pools(pool(RUG_POOL, RUG, reserve=10_000, vol=50_000, created="2026-12-12T09:00:00Z")),
    })
    first = asyncio.run(run_track(make_scout(fake, T0), tmp_path, now=T0))
    assert first["observed"] == 1 and first["last_run"] == {"new": 1, "followed_up": 0, "due": 0, "errors": []}
    again = asyncio.run(run_track(make_scout(fake, T0), tmp_path, now=T0 + timedelta(hours=1)))
    assert again["observed"] == 1  # never scored twice

    fake.routes[f"/tokens/{RUG}/pools"] = pools(pool(RUG_POOL, RUG, reserve=200, vol=5, created="2026-12-12T09:00:00Z", price="0.00001"))
    later = T0 + timedelta(hours=25)
    final = asyncio.run(run_track(make_scout(fake, later), tmp_path, now=later))
    assert final["last_run"]["followed_up"] == 1
    assert final["tiers"]["high"]["rugged"] == 1 and final["recent"][0]["rugged"] is True
    lines = (tmp_path / "observations.jsonl").read_text().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["liquidity_usd"] == 10_000.0
    assert json.loads((tmp_path / "summary.json").read_text())["observed"] == 1


def test_coingecko_down_still_writes_summary(tmp_path):
    fake = FakeHTTP({})
    summary = asyncio.run(run_track(make_scout(fake, T0), tmp_path, now=T0))
    assert summary["observed"] == 0 and (tmp_path / "summary.json").exists()


def test_track_record_route():
    url = "https://raw.githubusercontent.com/me/rug-scout/track-record/track/summary.json"
    summary = summarize([obs()], [{"token": RUG, "rugged": True, "liquidity_change_pct": -99.0}], T0)
    fake = FakeHTTP({url: summary})
    s = settings(track_record_url=url, judge_mode=True)
    app = create_app(s, RugScout(s, get_json=fake.get_json, post_json=fake.post_json))
    status, _, body = call(app, "/v1/track-record")
    assert status == 200 and body["available"] is True and body["tiers"]["high"]["rugged"] == 1

    s2 = settings(judge_mode=True)
    status, _, body = call(create_app(s2, RugScout(s2, get_json=fake.get_json)), "/v1/track-record")
    assert status == 200 and body == {"available": False, "reason": "not configured"}
