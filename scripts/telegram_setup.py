"""One-time Telegram bot setup: point the bot's webhook at your deployment and register its commands.

  TELEGRAM_BOT_TOKEN=... TELEGRAM_WEBHOOK_SECRET=... python scripts/telegram_setup.py https://your-app.vercel.app

Use the same TELEGRAM_WEBHOOK_SECRET value in Vercel's environment variables.
"""

import os
import sys

import httpx

COMMANDS = [
    {"command": "scan", "description": "Free rug-risk scan: /scan <mint>"},
    {"command": "watch", "description": "Alert me on a liquidity pull or creator dump: /watch <mint>"},
    {"command": "unwatch", "description": "Stop watching: /unwatch <mint>"},
    {"command": "list", "description": "My watches"},
]


def main() -> int:
    token, secret = os.environ.get("TELEGRAM_BOT_TOKEN", ""), os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")
    if not token or not secret or len(sys.argv) != 2 or not sys.argv[1].startswith("https://"):
        print(__doc__)
        return 2
    api = f"https://api.telegram.org/bot{token}"
    url = sys.argv[1].rstrip("/") + "/v1/telegram/webhook"
    hook = httpx.post(f"{api}/setWebhook", json={"url": url, "secret_token": secret, "allowed_updates": ["message"]}, timeout=20).json()
    cmds = httpx.post(f"{api}/setMyCommands", json={"commands": COMMANDS}, timeout=20).json()
    me = httpx.get(f"{api}/getMe", timeout=20).json()
    print("webhook:", hook.get("ok"), hook.get("description", ""))
    print("commands:", cmds.get("ok"))
    if me.get("ok"):
        print("set TELEGRAM_BOT_USERNAME on Vercel to:", me["result"]["username"])
    return 0 if hook.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
