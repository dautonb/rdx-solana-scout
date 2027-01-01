"""Track-record run (every TRACK_EVERY_HOURS hours, default 6): score new Solana tokens, follow up on those seen 24h ago, rewrite summary.json.

Run by .github/workflows/track.yml, which commits the data directory to the `track-record` branch.
A run that starts too soon after the last good one exits without calling CoinGecko; --force overrides that.
Locally: python scripts/track.py --dir /tmp/track
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rugscout.config import load_settings  # noqa: E402
from rugscout.service import RugScout  # noqa: E402
from rugscout.telegram import format_alert, send_message  # noqa: E402
from rugscout.track import EVERY_HOURS, cadence, run_track, too_soon  # noqa: E402
from rugscout.watch import check_watches  # noqa: E402


async def main(directory: Path, new_limit: int, force: bool = False) -> int:
    if not force and too_soon(directory, datetime.now(timezone.utc)):
        print(json.dumps({"skipped": f"runs {cadence(EVERY_HOURS)}; the last one is more recent than that"}))
        return 0
    settings = load_settings()
    if not settings.coingecko_ready:
        print("COINGECKO_API_KEY is not set (or set COINGECKO_BASE_URL to the keyless GeckoTerminal API)", file=sys.stderr)
        return 2
    repo = os.environ.get("GITHUB_REPOSITORY")
    source = f"https://github.com/{repo}/tree/track-record/track" if repo else None
    alert = None
    if settings.telegram_bot_token and settings.telegram_chat_id:
        async def alert(item):  # "rug in progress" goes straight to the Telegram channel
            await send_message(settings.telegram_bot_token, settings.telegram_chat_id, format_alert(item))

    scout = RugScout(settings)
    summary = await run_track(scout, directory, new_limit=new_limit, source_url=source, alert=alert)
    if settings.telegram_bot_token and scout.kv.shared:  # personal watches need Upstash: the bot writes them there
        async def send(chat_id, text):
            await send_message(settings.telegram_bot_token, chat_id, text)

        summary["last_run"]["watches"] = await check_watches(scout, scout.kv, send)
    print(json.dumps({"last_run": summary["last_run"], "observed": summary["observed"], "followed_up": summary["followed_up"]}))
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, required=True, help="data directory (observations.jsonl, outcomes.jsonl, summary.json)")
    parser.add_argument("--new", type=int, default=10, help="new tokens to score per run")
    parser.add_argument("--force", action="store_true", help="run even if the last run is recent")
    args = parser.parse_args()
    sys.exit(asyncio.run(main(args.dir, max(1, min(args.new, 25)), args.force)))
