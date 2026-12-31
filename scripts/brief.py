"""Post the Rug-Scout brief to Telegram. Run by .github/workflows/brief.yml; `--dry-run` prints instead."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rugscout.brief import run_brief  # noqa: E402
from rugscout.config import load_settings  # noqa: E402
from rugscout.service import RugScout  # noqa: E402
from rugscout.telegram import send_message  # noqa: E402


async def main(dry_run: bool) -> int:
    settings = load_settings()
    if not settings.coingecko_ready:
        print("COINGECKO_API_KEY is not set (or set COINGECKO_BASE_URL to the keyless GeckoTerminal API)", file=sys.stderr)
        return 2
    can_send = bool(settings.telegram_bot_token and settings.telegram_chat_id)
    if not dry_run and not can_send:
        print("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set; printing instead (use --dry-run to silence this)", file=sys.stderr)
        dry_run = True

    async def send(text: str) -> None:
        await send_message(settings.telegram_bot_token, settings.telegram_chat_id, text)

    text = await run_brief(RugScout(settings), max_items=settings.brief_max_pools, send=None if dry_run else send)
    print(text)
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="print the brief instead of posting it")
    sys.exit(asyncio.run(main(parser.parse_args().dry_run)))
