"""One-time Telegram bot setup: point the bot's webhook at your deployment and register its commands.

  python scripts/telegram_setup.py https://your-app.vercel.app

It asks for the bot token (from @BotFather) if TELEGRAM_BOT_TOKEN is not set, and creates a webhook secret if
TELEGRAM_WEBHOOK_SECRET is not set. At the end it prints the values to put in Vercel's environment variables.
Works on Windows, macOS and Linux with the Python standard library only.
"""

import getpass
import json
import os
import re
import secrets
import sys
import urllib.error
import urllib.request

COMMANDS = [
    {"command": "scan", "description": "Free rug-risk scan: /scan <mint>"},
    {"command": "watch", "description": "Alert me on a liquidity pull or creator dump: /watch <mint>"},
    {"command": "watchwallet", "description": "Watch the tokens in a wallet: /watchwallet <wallet>"},
    {"command": "unwatch", "description": "Stop watching: /unwatch <mint>"},
    {"command": "list", "description": "My watches"},
]


def call(token: str, method: str, payload=None) -> dict:
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}", data=data, headers={"Content-Type": "application/json"}, method="POST" if data else "GET"
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode())
        except ValueError:
            return {"ok": False, "description": f"HTTP {exc.code}"}


def main() -> int:
    if len(sys.argv) != 2 or not sys.argv[1].startswith("https://"):
        print(__doc__)
        return 2
    site = sys.argv[1].rstrip("/")

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip() or getpass.getpass("Bot token from @BotFather (input hidden): ").strip()
    if not re.fullmatch(r"\d+:[A-Za-z0-9_-]{30,}", token):
        print("That does not look like a bot token (expected something like 123456789:AA...).")
        return 2
    secret = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "").strip()
    created = False
    if not secret:
        secret, created = secrets.token_urlsafe(32), True
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", secret):
        print("TELEGRAM_WEBHOOK_SECRET may only contain letters, digits, _ and -.")
        return 2

    me = call(token, "getMe")
    if not me.get("ok"):
        print("Telegram rejected the token:", me.get("description"))
        return 1
    username = me["result"]["username"]
    hook = call(token, "setWebhook", {"url": f"{site}/v1/telegram/webhook", "secret_token": secret, "allowed_updates": ["message"]})
    cmds = call(token, "setMyCommands", {"commands": COMMANDS})

    print(f"Bot: @{username}")
    print("Webhook set:", hook.get("ok"), hook.get("description", ""))
    print("Commands set:", cmds.get("ok"))
    print("\nNow add these in Vercel > Project > Settings > Environment Variables, then redeploy:")
    print("  TELEGRAM_BOT_TOKEN       = (the token you just entered)")
    print(f"  TELEGRAM_WEBHOOK_SECRET  = {secret}" + ("   <- newly created, copy it now" if created else ""))
    print(f"  TELEGRAM_BOT_USERNAME    = {username}")
    print("  UPSTASH_REDIS_REST_URL / UPSTASH_REDIS_REST_TOKEN = from your Upstash database")
    print("Add TELEGRAM_BOT_TOKEN and the two UPSTASH values as GitHub repository secrets too (for the alerts).")
    return 0 if hook.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
