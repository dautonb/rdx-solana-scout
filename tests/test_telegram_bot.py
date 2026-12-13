import asyncio
import json
from datetime import datetime, timedelta, timezone

from helpers import CLEAN, RUG, RUG_POOL, FakeHTTP, pool, pools, settings, token_info

from rugscout.app import create_app
from rugscout.bot import handle_update
from rugscout.service import RugScout
from rugscout.watch import MAX_PER_CHAT, check_watches, watches
from test_app import call

T0 = datetime(2026, 12, 13, 1, 0, tzinfo=timezone.utc)
DEV = "Dev" + "1" * 41


def msg(text, chat=42, kind="private"):
    return {"update_id": 1, "message": {"message_id": 1, "chat": {"id": chat, "type": kind}, "text": text}}


def setup(reserve=10_000):
    fake = FakeHTTP({f"/tokens/{RUG}/info": token_info(RUG, symbol="RUG"),
                     f"/tokens/{RUG}/pools": pools(pool(RUG_POOL, RUG, reserve=reserve, vol=500, created="2026-12-10T00:00:00Z"))})
    scout = RugScout(settings(), get_json=fake.get_json, post_json=fake.post_json, clock=lambda: T0.timestamp())
    sent = []

    async def reply(chat, text):
        sent.append((chat, text))

    return scout, fake, sent, reply


def run(scout, sent, reply, text, now=T0, **kw):
    return asyncio.run(handle_update(msg(text, **kw), scout, scout.kv, reply, "https://rugscout.example", now=now))


def test_scan_command_replies_with_score_and_link():
    scout, _, sent, reply = setup()
    assert run(scout, sent, reply, f"/scan {RUG}") == "/scan"
    chat, text = sent[-1]
    assert chat == "42" and "$RUG" in text and "/100" in text and f"https://rugscout.example/?token={RUG}" in text


def test_deep_link_watch_then_list_and_unwatch():
    scout, _, sent, reply = setup()
    assert run(scout, sent, reply, f"/start watch_{RUG}") == "/watch"
    assert "Watching for 7 days" in sent[-2][1] and "(now $10,000)" in sent[-2][1]
    run(scout, sent, reply, f"/watch {RUG}")
    assert sent[-1][1] == "You already watch this token."
    run(scout, sent, reply, "/list")
    assert "$RUG" in sent[-1][1]
    run(scout, sent, reply, f"/unwatch {RUG}")
    assert sent[-1][1] == "Stopped watching." and asyncio.run(watches(scout.kv, "42")) == []


def test_bad_input_groups_and_help():
    scout, _, sent, reply = setup()
    run(scout, sent, reply, "/watch nope")
    assert "Send a Solana token mint address" in sent[-1][1]
    assert run(scout, sent, reply, "/scan " + RUG, kind="group") is None  # personal alerts: private chats only
    run(scout, sent, reply, "hello")
    assert "/watch <mint>" in sent[-1][1]


def test_watch_limit():
    scout, fake, sent, reply = setup()
    mints = ["Mint" + "ABCDEFGHJKLMN"[i] + "1" * 39 for i in range(MAX_PER_CHAT + 1)]
    for m in mints:
        fake.routes[f"/tokens/{m}/info"] = token_info(m)
        fake.routes[f"/tokens/{m}/pools"] = pools(pool(RUG_POOL, m, reserve=5000, vol=1, created=None))
        run(scout, sent, reply, f"/watch {m}")
    assert "already watch 10 tokens" in sent[-1][1]


def test_liquidity_pull_alerts_the_subscriber_once():
    scout, fake, sent, reply = setup()
    run(scout, sent, reply, f"/watch {RUG}")
    fake.routes[f"/tokens/{RUG}/pools"] = pools(pool(RUG_POOL, RUG, reserve=2_000, vol=1, created="2026-12-10T00:00:00Z"))
    alerts = []

    async def send(chat, text):
        alerts.append((chat, text))

    stats = asyncio.run(check_watches(scout, scout.kv, send, now=T0 + timedelta(hours=5)))
    assert stats["alerts"] == 1 and alerts[0][0] == "42"
    assert "liquidity -80% ($10,000 → $2,000)" in alerts[0][1] and "5h ago" in alerts[0][1]
    asyncio.run(check_watches(scout, scout.kv, send, now=T0 + timedelta(hours=6)))
    assert len(alerts) == 1  # the watch ended


def test_creator_dump_after_subscribing_alerts_once():
    scout, fake, sent, reply = setup()
    run(scout, sent, reply, f"/watch {RUG}")
    trade = lambda at, usd: {"attributes": {"tx_from_address": DEV, "from_token_address": RUG, "to_token_address": "W",
                                           "volume_in_usd": str(usd), "block_timestamp": at}}
    fake.routes[f"/pools/{RUG_POOL}/trades"] = {"data": [trade("2026-12-12T20:00:00Z", 9_000), trade("2026-12-13T03:00:00Z", 1_500)]}
    alerts = []

    async def send(chat, text):
        alerts.append(text)

    asyncio.run(check_watches(scout, scout.kv, send, now=T0 + timedelta(hours=3)))
    assert len(alerts) == 1 and "creator wallet sold $1,500" in alerts[0]  # the earlier $9,000 predates the watch
    asyncio.run(check_watches(scout, scout.kv, send, now=T0 + timedelta(hours=4)))
    assert len(alerts) == 1


def test_webhook_requires_the_secret_and_replies():
    fake = FakeHTTP({f"/tokens/{RUG}/info": token_info(RUG, symbol="RUG"),
                     f"/tokens/{RUG}/pools": pools(pool(RUG_POOL, RUG, reserve=10_000, vol=500, created=None))})
    posted = []
    orig = fake.post_json

    async def post(url, *, json_body=None, headers=None, timeout=None):
        if "api.telegram.org" in url:
            posted.append((url, json_body))
            return {"ok": True}
        return await orig(url, json_body=json_body, headers=headers, timeout=timeout)

    s = settings(telegram_bot_token="123:abc", telegram_webhook_secret="hook-secret")
    app = create_app(s, RugScout(s, get_json=fake.get_json, post_json=post))
    import rugscout.telegram as tg
    original = tg.http_post_json
    tg.http_post_json = post
    try:
        body = json.dumps(msg(f"/scan {RUG}")).encode()
        assert post_call(app, body, {"X-Telegram-Bot-Api-Secret-Token": "wrong"})[0] == 403
        status, _ = post_call(app, body, {"X-Telegram-Bot-Api-Secret-Token": "hook-secret"})
    finally:
        tg.http_post_json = original
    assert status == 200 and posted and posted[0][1]["chat_id"] == "42" and "$RUG" in posted[0][1]["text"]


def post_call(app, body, headers):
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "https",
             "path": "/v1/telegram/webhook", "raw_path": b"/v1/telegram/webhook", "query_string": b"", "root_path": "",
             "headers": [(b"host", b"rugscout.example"), (b"content-type", b"application/json")] + [(k.lower().encode(), v.encode()) for k, v in headers.items()],
             "client": ("149.154.167.1", 1), "server": ("rugscout.example", 443)}
    sent, chunks = [], [{"type": "http.request", "body": body, "more_body": False}]

    async def receive():
        return chunks.pop(0) if chunks else {"type": "http.disconnect"}

    async def send(m):
        sent.append(m)

    asyncio.run(app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    return start["status"], b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")


def test_watch_wallet_subscribes_largest_priced_holdings():
    from helpers import PAYER, USDC
    from test_wallet import multi, rpc_accounts
    scout, fake, sent, reply = setup()
    fake.rpc["getTokenAccountsByOwner"] = rpc_accounts
    fake.routes[f"/tokens/multi/{RUG},{CLEAN}"] = multi(None)
    fake.routes[f"/tokens/{CLEAN}/info"] = token_info(CLEAN, symbol="CLN")
    fake.routes[f"/tokens/{CLEAN}/pools"] = pools(pool(RUG_POOL, CLEAN, reserve=50_000, vol=10, created=None))
    assert run(scout, sent, reply, f"/start wallet_{PAYER}") == "/watchwallet"
    text = sent[-1][1]
    assert "Watching 2 token(s) from wallet" in text and "$CLN" in text and "$RUG" in text
    assert {w["mint"] for w in asyncio.run(watches(scout.kv, "42"))} == {RUG, CLEAN}
