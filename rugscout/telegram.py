"""Daily Telegram brief: the agent acting on its own, with a reason and a source link per pool."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from .http import PostJSON, UpstreamError, http_post_json

TIER_ICON = {"high": "🔴", "caution": "🟡", "low": "🟢", "unverified": "⚪"}
MAX_CHARS = 3900  # Telegram caps a message at 4096 characters


def _reason(result: Dict[str, Any]) -> str:
    risks = [f["label"] for f in result.get("flags", []) if f.get("status") == "risk"][:2]
    if risks:
        return "; ".join(risks)
    if result["risk"]["tier"] == "unverified":
        return "not enough data to call it safe"
    return "no red flags in the checks that have data"


def format_brief(results: List[Dict[str, Any]], source: str, now: datetime) -> str:
    lines = [f"🛡 Rug-Scout: new Solana pools ({source}), {now:%Y-%m-%d %H:%M} UTC", ""]
    if not results:
        lines.append("No new tokens to report this run.")
    for result in results:
        name = result.get("symbol") or result.get("name") or result["token"][:6]
        risk = result["risk"]
        lines.append(f"{TIER_ICON.get(risk['tier'], '⚪')} ${name}: {risk['score']}/100, {_reason(result)}")
        lines.append(f"    {result['links']['geckoterminal_token']}")
    footer = ["", "Powered by CoinGecko API (https://www.coingecko.com/en/api). Not financial advice."]

    text = "\n".join(lines + footer)
    if len(text) <= MAX_CHARS:
        return text
    kept: List[str] = []
    budget = MAX_CHARS - len("\n".join(footer)) - len("\n…")
    for line in lines:
        if len("\n".join(kept + [line])) > budget:
            break
        kept.append(line)
    return "\n".join(kept + ["…"] + footer)


def format_alert(alert: Dict[str, Any]) -> str:
    name = f"${alert['symbol']}" if alert.get("symbol") else alert["token"][:6] + "…"
    tier = {"high": "HIGH risk", "caution": "CAUTION", "low": "low risk", "unverified": "unverified"}.get(alert["tier"], alert["tier"])
    before, now = alert.get("liquidity_before"), alert.get("liquidity_now")
    money = f" (${before:,.0f} → ${now:,.0f})" if before is not None and now is not None else ""
    return (
        f"🚨 Rug in progress: {name}\n"
        f"Liquidity {alert['liquidity_change_pct']:+.0f}%{money} in {alert['hours_after']:.0f}h.\n"
        f"Rug-Scout scored it {alert['score']}/100 ({tier}) when it appeared.\n"
        f"https://www.geckoterminal.com/solana/tokens/{alert['token']}\n"
        "Powered by CoinGecko API (https://www.coingecko.com/en/api). Not financial advice."
    )


async def send_message(bot_token: str, chat_id: str, text: str, *, post_json: Optional[PostJSON] = None) -> None:
    post = post_json or http_post_json
    response = await post(
        f"https://api.telegram.org/bot{bot_token}/sendMessage",
        json_body={"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
    )
    if not isinstance(response, dict) or not response.get("ok"):
        raise UpstreamError(502, "telegram sendMessage failed")
