"""HTTP layer, driven through raw ASGI calls (no network, no httpx)."""

import asyncio
import json
from datetime import datetime, timezone

from helpers import CLEAN, RUG, RUG_POOL, SIG, FakeHTTP, pool, pools, settings, token_info, transaction

from rugscout.app import create_app
from rugscout.brief import run_brief
from rugscout.service import RugScout

NOW = 1_765_530_060


def build(routes=None, rpc=None, **overrides):
    fake = FakeHTTP(routes, rpc)
    scout = RugScout(settings(**overrides), get_json=fake.get_json, post_json=fake.post_json, clock=lambda: NOW)
    return create_app(settings(**overrides), scout), fake


def call(app, path, query="", headers=None):
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "https",
        "path": path, "raw_path": path.encode(), "query_string": query.encode(), "root_path": "",
        "headers": [(b"host", b"testserver")] + [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
        "client": ("203.0.113.5", 4321), "server": ("testserver", 443),
    }
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    headers = {k.decode(): v.decode() for k, v in start["headers"]}
    is_json = headers.get("content-type", "").startswith("application/json")
    return start["status"], headers, json.loads(body) if is_json else body.decode()


def routes():
    return {
        f"/tokens/{RUG}/info": token_info(RUG),
        f"/tokens/{RUG}/pools": pools(pool(RUG_POOL, RUG, reserve=6000, vol=300000, created="2026-12-12T07:00:00Z", locked=0)),
    }


RPC = {
    "getRecentPrioritizationFees": lambda params: [{"slot": 1, "prioritizationFee": 1000}],
    "getTransaction": lambda params: transaction(memo=f"rugscout:{RUG}"),
    "getLatestBlockhash": lambda params: {"context": {"slot": 1}, "value": {"blockhash": "BLockhash" + "1" * 35, "lastValidBlockHeight": 9}},
}


def test_index_serves_page_with_csp():
    app, _ = build(judge_mode=True)
    status, headers, body = call(app, "/")
    assert status == 200 and "Rug-Scout" in body
    assert "frame-ancestors 'none'" in headers["content-security-policy"]
    assert headers["x-content-type-options"] == "nosniff"


def test_health_reports_config_without_secrets():
    app, _ = build(judge_mode=True)
    status, _, body = call(app, "/health")
    assert status == 200 and body["judge_mode"] is True
    assert "test-key" not in json.dumps(body)


def test_basic_scan_is_free():
    app, _ = build(routes(), RPC, judge_mode=True)
    status, headers, body = call(app, "/v1/scan", f"token={RUG}")
    assert status == 200 and headers["x-access"] == "free"
    assert body["risk"]["tier"] == "high" and body["access"] == {"mode": "free"}


def test_judge_token_header():
    app, _ = build(routes(), RPC, judge_token="s3cret")
    assert call(app, "/v1/deep-scan", f"token={RUG}", {"X-Judge-Token": "wrong"})[0] == 402
    assert call(app, "/v1/deep-scan", f"token={RUG}", {"X-Judge-Token": "s3cret"})[0] == 200


def test_no_payment_gives_402_with_instructions():
    app, _ = build(routes(), RPC)
    status, _, body = call(app, "/v1/deep-scan", f"token={RUG}")
    assert status == 402 and body["error"] == "payment_required"
    assert body["payment"]["memo"] == f"rugscout:{RUG}"
    assert body["payment"]["amount_atomic"] == "20000"


def test_paid_scan_then_replay_refused():
    app, _ = build(routes(), RPC)
    status, headers, body = call(app, "/v1/deep-scan", f"token={RUG}", {"X-Payment-Signature": SIG})
    assert status == 200 and headers["x-access"] == "paid"
    assert body["access"]["payment"]["verified"] is True
    replay = call(app, "/v1/deep-scan", f"token={RUG}", {"X-Payment-Signature": SIG})
    assert replay[0] == 402 and "already used" in replay[2]["message"]


def test_payment_signature_is_checked_even_in_judge_mode():
    app, _ = build(routes(), RPC, judge_mode=True)
    status, _, body = call(app, "/v1/deep-scan", f"token={CLEAN}", {"X-Payment-Signature": SIG})  # memo is for RUG
    assert status == 402 and "memo" in body["message"]


def test_upstream_errors_are_generic_and_retryable():
    broken = {f"/tokens/{RUG}/info": RuntimeError("boom"), f"/tokens/{RUG}/pools": RuntimeError("boom")}
    app, _ = build(broken, RPC)
    status, _, body = call(app, "/v1/deep-scan", f"token={RUG}", {"X-Payment-Signature": SIG})
    assert status == 502 and body["error"] == "upstream_unavailable" and body["retryable"] is True
    assert "boom" not in json.dumps(body)


def test_failed_scan_releases_the_payment():
    fake = FakeHTTP({f"/tokens/{RUG}/info": RuntimeError("boom"), f"/tokens/{RUG}/pools": RuntimeError("boom")}, RPC)
    scout = RugScout(settings(), get_json=fake.get_json, post_json=fake.post_json, clock=lambda: NOW)
    app = create_app(settings(), scout)
    assert call(app, "/v1/deep-scan", f"token={RUG}", {"X-Payment-Signature": SIG})[0] == 502
    fake.routes.update(routes())  # upstream recovers
    assert call(app, "/v1/deep-scan", f"token={RUG}", {"X-Payment-Signature": SIG})[0] == 200


def test_rpc_down_during_payment_check_is_503_retryable():
    app, _ = build(routes(), {})
    status, _, body = call(app, "/v1/deep-scan", f"token={RUG}", {"X-Payment-Signature": SIG})
    assert status == 503 and body["retryable"] is True


def test_invalid_token_and_not_found():
    app, _ = build({}, RPC, judge_mode=True)
    assert call(app, "/v1/scan", "token=<script>")[0] == 422
    assert call(app, "/v1/scan", f"token={RUG}")[0] == 404


def test_pay_info_includes_blockhash_not_rpc_url():
    app, _ = build(routes(), RPC)
    status, _, body = call(app, "/v1/pay/info", f"token={RUG}")
    assert status == 200 and body["recent_blockhash"].startswith("BLockhash")
    assert "rpc.example" not in json.dumps(body)


def test_judge_mode_rate_limit():
    app, _ = build(routes(), RPC, judge_mode=True)
    codes = [call(app, "/v1/scan", f"token={RUG}&congestion=0")[0] for _ in range(31)]
    assert codes[:30] == [200] * 30 and codes[30] == 429


def test_new_pools_and_congestion_routes():
    r = routes()
    r["/onchain/pools/megafilter"] = pools(pool(RUG_POOL, RUG, reserve=6000, vol=300000, created="2026-12-12T07:00:00Z"))
    app, _ = build(r, RPC, judge_mode=True)
    status, _, body = call(app, "/v1/new-pools", "limit=3")
    assert status == 200 and body["source"] == "megafilter" and body["results"][0]["token"] == RUG
    assert call(app, "/v1/new-pools", "limit=abc")[0] == 422
    status, _, body = call(app, "/v1/congestion", f"pool={RUG_POOL}")
    assert status == 200 and body["level"] == "low"
    assert call(app, "/v1/congestion", "pool=bad!")[0] == 422


def test_brief_dedupes_and_unmarks_on_send_failure():
    r = routes()
    r["/onchain/pools/megafilter"] = pools(pool(RUG_POOL, RUG, reserve=6000, vol=300000, created="2026-12-12T07:00:00Z"))
    fake = FakeHTTP(r, RPC)
    scout = RugScout(settings(), get_json=fake.get_json, post_json=fake.post_json, clock=lambda: NOW)
    sent = []

    async def ok(text):
        sent.append(text)

    async def broken(text):
        raise RuntimeError("telegram down")

    now = datetime(2026, 12, 12, tzinfo=timezone.utc)

    async def run():
        try:
            await run_brief(scout, max_items=5, send=broken, now=now)
        except RuntimeError:
            pass
        first = await run_brief(scout, max_items=5, send=ok, now=now)   # token was unmarked, so it is reported
        second = await run_brief(scout, max_items=5, send=ok, now=now)  # now deduped
        return first, second

    first, second = asyncio.run(run())
    assert "$RUG" in first and "$RUG" not in second and "No new tokens" in second


def test_basic_scan_is_free_even_without_judge_mode():
    app, _ = build(routes(), RPC)
    status, headers, body = call(app, "/v1/scan", f"token={RUG}")
    assert status == 200 and headers["x-access"] == "free" and "deep" not in body


def test_deep_scan_is_always_paid_and_has_extras():
    r = routes()
    dev = "Dev" + "1" * 41
    r[f"/pools/{RUG_POOL}/trades"] = {"data": [
        {"attributes": {"tx_from_address": dev, "from_token_address": RUG, "to_token_address": "W", "volume_in_usd": "900"}},
        {"attributes": {"tx_from_address": "Buyer", "from_token_address": "W", "to_token_address": RUG, "volume_in_usd": "100"}}]}
    r[f"/tokens/{RUG}/top_holders"] = {"data": {"attributes": {"holders": [{"address": dev, "percentage": "12.5", "label": None}]}}}
    app, _ = build(r, RPC, judge_mode=True)
    assert call(app, "/v1/deep-scan", f"token={RUG}")[0] == 402  # Judge Mode does not unlock the paid tier
    status, headers, body = call(app, "/v1/deep-scan", f"token={RUG}", {"X-Payment-Signature": SIG})
    deep = body["deep"]
    assert status == 200 and headers["x-access"] == "paid" and deep["unavailable"] == []
    assert body["access"]["payment"]["verified"] is True
    assert deep["sell_pressure"]["sell_share_pct"] == 90.0 and deep["sell_pressure"]["top_sellers"][0]["creator"] is True
    assert deep["top_holders"][0] == {"rank": 1, "wallet": dev, "pct": 12.5, "label": None, "creator": True}
    assert deep["pools"][0]["pool"] == RUG_POOL and deep["pools"][0]["url"].endswith(RUG_POOL)
