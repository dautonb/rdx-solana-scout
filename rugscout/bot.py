"""Telegram bot commands (webhook): /watch, /unwatch, /list, /scan, and the page's "Alert me on Telegram" deep link."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, Optional

from .coingecko import is_valid_address
from .store import KV
from .watch import MAX_PER_CHAT, subscribe, unsubscribe, watches

Reply = Callable[[str], Awaitable[None]]

HELP = (
    "Rug-Scout checks Solana tokens for rug-pull risk with CoinGecko onchain data.\n\n"
    "/scan <mint>: free rug-risk scan\n"
    "/watch <mint>: I message you if its liquidity is pulled (down 50%+) or the creator dumps ($1,000+), for 7 days\n"
    "/watchwallet <wallet>: watch the tokens in a wallet (up to 10, largest first)\n"
    "/unwatch <mint>\n"
    "/list: your watches\n\n"
    "Not financial advice."
)


def _summary(scan: Dict[str, Any], site_url: str) -> str:
    name = " · ".join(x for x in (f"${scan['symbol']}" if scan.get("symbol") else None, scan.get("name")) if x) or scan["token"][:6] + "…"
    risk = scan["risk"]
    icon = {"high": "🔴", "caution": "🟡", "low": "🟢", "unverified": "⚪"}.get(risk["tier"], "⚪")
    lines = [f"{icon} {name}: {risk['score']}/100 ({risk['tier']}), {scan['coverage']['known']}/{scan['coverage']['total']} checks had data"]
    for flag in [f for f in scan.get("flags", []) if f.get("status") == "risk"][:4]:
        lines.append(f"• {flag['label']} (+{flag['points']})")
    if risk["tier"] == "unverified":
        lines.append("• Not enough data to call it safe.")
    lines.append(f"{site_url}/?token={scan['token']}")
    lines.append("Powered by CoinGecko API (https://www.coingecko.com/en/api). Not financial advice.")
    return "\n".join(lines)


def _command(text: str) -> tuple:
    parts = (text or "").strip().split()
    if not parts:
        return "", ""
    cmd = parts[0].split("@")[0].lower()
    arg = parts[1] if len(parts) > 1 else ""
    if cmd == "/start" and arg.startswith("watch_"):
        return "/watch", arg[len("watch_"):]
    if cmd == "/start" and arg.startswith("wallet_"):
        return "/watchwallet", arg[len("wallet_"):]
    return cmd, arg


async def _watch_wallet(scout, kv: KV, chat_id: str, owner: str, now: datetime) -> str:
    """Watch the largest holdings of a wallet (worth $1+), as many as the chat has room for."""
    try:
        wallet = await scout.wallet(owner)
    except Exception:
        return "I could not read that wallet from Solana right now. Try again shortly."
    room = MAX_PER_CHAT - len(await watches(kv, chat_id))
    candidates = [t for t in wallet["tokens"] if (t.get("value_usd") or 0) >= 1.0][: max(0, room)]
    if room <= 0:
        return f"You already watch {MAX_PER_CHAT} tokens. /unwatch one first."
    if not candidates:
        return "That wallet holds no priced tokens worth $1 or more besides USDC, so there is nothing to watch."
    gate = asyncio.Semaphore(4)

    async def one(token: Dict[str, Any]) -> Optional[str]:
        async with gate:
            try:
                scan = await scout.scan(token["mint"], with_congestion=False, with_holders=False)
            except Exception:
                return None
        status = await subscribe(kv, chat_id, token["mint"], scan, now)
        name = f"${scan['symbol']}" if scan.get("symbol") else token["mint"][:6] + "…"
        return f"• {name}: {scan['risk']['score']}/100 ({scan['risk']['tier']})" if status in ("ok", "exists") else None

    lines = [line for line in await asyncio.gather(*(one(t) for t in candidates)) if line]
    if not lines:
        return "I could not read those tokens from CoinGecko right now. Try again shortly."
    short = owner[:4] + "…" + owner[-4:]
    return (f"🔔 Watching {len(lines)} token(s) from wallet {short} for 7 days. I will message you if one loses 50%+ "
            "of its liquidity or its creator dumps $1,000+.\n" + "\n".join(lines) + "\n\n/list shows them, /unwatch <mint> stops one.")


async def handle_update(update: Dict[str, Any], scout, kv: KV, reply_to: Callable[[str, str], Awaitable[None]], site_url: str,
                        now: Optional[datetime] = None) -> Optional[str]:
    """Handles one Telegram update. Returns the command handled (for logs and tests)."""
    message = update.get("message") or update.get("edited_message")
    if not isinstance(message, dict):
        return None
    chat = message.get("chat") or {}
    chat_id = str(chat.get("id", ""))
    if not chat_id or chat.get("type") not in (None, "private"):
        return None  # private chats only: alerts are personal
    cmd, arg = _command(message.get("text", ""))

    async def reply(text: str) -> None:
        await reply_to(chat_id, text)

    if cmd in ("/watch", "/scan", "/unwatch", "/watchwallet") and not is_valid_address(arg):
        await reply(f"Send a Solana token mint address, e.g. {cmd} DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263")
        return cmd
    if cmd == "/scan":
        try:
            scan = await scout.scan(arg, with_congestion=False, with_holders=False)
        except Exception:
            await reply("CoinGecko has no data for that token right now, or it is unavailable. Try again shortly.")
            return cmd
        await reply(_summary(scan, site_url))
        return cmd
    if cmd == "/watch":
        try:
            scan = await scout.scan(arg, with_congestion=False, with_holders=False)
        except Exception:
            await reply("I could not read that token from CoinGecko, so I cannot watch it yet.")
            return cmd
        status = await subscribe(kv, chat_id, arg, scan, now or datetime.now(timezone.utc))
        if status == "limit":
            await reply(f"You already watch {MAX_PER_CHAT} tokens. /unwatch one first.")
        elif status == "exists":
            await reply("You already watch this token.")
        else:
            liq = scan.get("liquidity_usd")
            now_text = f" (now ${liq:,.0f})" if liq is not None else ""
            await reply(f"🔔 Watching for 7 days. I will message you if liquidity drops 50%+{now_text} or the creator wallet dumps $1,000+.")
            await reply(_summary(scan, site_url))
        return cmd
    if cmd == "/watchwallet":
        await reply(await _watch_wallet(scout, kv, chat_id, arg, now or datetime.now(timezone.utc)))
        return cmd
    if cmd == "/unwatch":
        removed = await unsubscribe(kv, chat_id, arg)
        await reply("Stopped watching." if removed else "You were not watching that token.")
        return cmd
    if cmd == "/list":
        items = await watches(kv, chat_id)
        if not items:
            await reply("No watches. Use /watch <mint>.")
        else:
            await reply("Your watches:\n" + "\n".join(
                f"• {('$' + w['symbol']) if w.get('symbol') else w['mint'][:6] + '…'} since {w.get('at', '')[:16].replace('T', ' ')} UTC, "
                f"score then {w.get('score')}/100" for w in items))
        return cmd
    await reply(HELP)
    return cmd or "/help"
