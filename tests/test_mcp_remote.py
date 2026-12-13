"""The remote MCP endpoint (POST /mcp), driven like an MCP client would."""

import asyncio
import base64
import json

from helpers import RECEIVER, RUG, RUG_POOL, SIG, FakeHTTP, pool, pools, settings, token_info, transaction
from test_x402 import FEE_PAYER, SECRET, payload_for
from rugscout import x402
from rugscout.app import create_app
from rugscout.service import RugScout


def build(**kw):
    fake = FakeHTTP({
        f"/tokens/{RUG}/info": token_info(RUG, symbol="RUG"),
        f"/tokens/{RUG}/pools": pools(pool(RUG_POOL, RUG, reserve=6000, vol=300, created="2026-12-12T07:00:00Z")),
        "/x402/supported": {"kinds": [{"x402Version": 2, "scheme": "exact", "network": x402.SOLANA_MAINNET, "extra": {"feePayer": FEE_PAYER}}]},
    }, {"getRecentPrioritizationFees": lambda p: [{"slot": 1, "prioritizationFee": 2000}],
        "getTransaction": lambda p: transaction(memo=f"rugscout:{RUG}", block_time=1_765_530_000)})
    fake.post_routes["/x402/verify"] = lambda b, h: {"isValid": True}
    fake.post_routes["/x402/settle"] = lambda b, h: {"success": True, "transaction": "5Tx" + "1" * 60, "network": x402.SOLANA_MAINNET}
    s = settings(cdp_api_key_id="key", cdp_api_key_secret=SECRET, receiver_wallet=RECEIVER, **kw)
    return create_app(s, RugScout(s, get_json=fake.get_json, post_json=fake.post_json, clock=lambda: 1_765_530_060))


def post(app, body, method="POST"):
    raw = json.dumps(body).encode()
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "https",
             "path": "/mcp", "raw_path": b"/mcp", "query_string": b"", "root_path": "",
             "headers": [(b"host", b"rugscout.example"), (b"content-type", b"application/json"), (b"accept", b"application/json, text/event-stream")],
             "client": ("203.0.113.9", 1), "server": ("rugscout.example", 443)}
    sent, chunks = [], [{"type": "http.request", "body": raw, "more_body": False}]

    async def receive():
        return chunks.pop(0) if chunks else {"type": "http.disconnect"}

    async def send(m):
        sent.append(m)

    asyncio.run(app(scope, receive, send))
    status = next(m for m in sent if m["type"] == "http.response.start")["status"]
    data = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return status, (json.loads(data) if data else None)


def rpc(method, params=None, msg_id=1):
    return {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params or {}}


def call_tool(app, name, arguments):
    status, body = post(app, rpc("tools/call", {"name": name, "arguments": arguments}))
    assert status == 200
    return body["result"]


def test_handshake_and_tool_list():
    app = build()
    status, body = post(app, rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}))
    assert status == 200 and body["result"]["protocolVersion"] == "2025-06-18" and body["result"]["serverInfo"]["name"] == "rug-scout"
    assert post(app, {"jsonrpc": "2.0", "method": "notifications/initialized"}) == (202, None)
    tools = {t["name"]: t for t in post(app, rpc("tools/list"))[1]["result"]["tools"]}
    assert set(tools) == {"scan_token", "deep_scan_token", "scout_new_pools", "track_record", "solana_priority_fee"}
    assert tools["deep_scan_token"]["inputSchema"]["required"] == ["token"]


def test_free_scan_tool():
    result = call_tool(build(), "scan_token", {"token": RUG})
    data = result["structuredContent"]
    assert result["isError"] is False and data["symbol"] == "RUG" and data["tier"] in {"high", "caution", "low", "unverified"}
    assert json.loads(result["content"][0]["text"])["score"] == data["score"]


def test_deep_scan_without_payment_lists_the_options():
    data = call_tool(build(), "deep_scan_token", {"token": RUG})["structuredContent"]
    pr = data["payment_required"]
    assert pr["x402"]["accepts"][0]["network"] == x402.SOLANA_MAINNET
    assert pr["x402"]["resource"]["url"] == f"https://rugscout.example/v1/deep-scan?token={RUG}"
    assert pr["solana_memo_payment"]["memo"] == f"rugscout:{RUG}" and "PaymentPayload" in data["how_to_pay"]


def test_deep_scan_paid_with_x402_through_mcp():
    app = build()
    requirement = call_tool(app, "deep_scan_token", {"token": RUG})["structuredContent"]["payment_required"]["x402"]["accepts"][0]
    result = call_tool(app, "deep_scan_token", {"token": RUG, "payment": payload_for(requirement)})
    data = result["structuredContent"]
    assert result["isError"] is False and data["access"]["mode"] == "paid" and data["access"]["payment"]["protocol"] == "x402"
    assert "sell_pressure" in data["deep"]


def test_deep_scan_paid_with_a_solana_memo_payment_through_mcp():
    data = call_tool(build(), "deep_scan_token", {"token": RUG, "payment": SIG})["structuredContent"]
    assert data["access"]["mode"] == "paid" and data["access"]["payment"]["verified"] is True and "deep" in data


def test_errors_batches_and_methods():
    app = build()
    status, body = post(app, rpc("tools/call", {"name": "nope", "arguments": {}}))
    assert body["error"]["code"] == -32602
    assert call_tool(app, "scan_token", {"token": "bad"})["isError"] is True
    status, body = post(app, [rpc("ping", msg_id=1), {"jsonrpc": "2.0", "method": "notifications/initialized"}, rpc("tools/list", msg_id=2)])
    assert [m["id"] for m in body] == [1, 2]
    assert post(app, {}, method="GET")[0] == 405
    assert post(app, rpc("does/not/exist"))[1]["error"]["code"] == -32601


def test_fee_and_track_tools():
    app = build()
    fee = call_tool(app, "solana_priority_fee", {})["structuredContent"]
    assert fee["level"] == "low" and fee["swap_priority_fee_sol"] is not None
    assert call_tool(app, "track_record", {})["structuredContent"] == {"available": False, "reason": "not configured"}
