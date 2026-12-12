"""Hourly track-record run: score new Solana tokens, follow up on those seen 24h ago, rewrite summary.json.

Run by .github/workflows/track.yml, which commits the data directory to the `track-record` branch.
Locally: python scripts/track.py --dir /tmp/track
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rugscout.config import load_settings  # noqa: E402
from rugscout.service import RugScout  # noqa: E402
from rugscout.track import run_track  # noqa: E402


async def main(directory: Path, new_limit: int) -> int:
    settings = load_settings()
    if not settings.coingecko_api_key:
        print("COINGECKO_API_KEY is not set", file=sys.stderr)
        return 2
    repo = os.environ.get("GITHUB_REPOSITORY")
    source = f"https://github.com/{repo}/tree/track-record/track" if repo else None
    summary = await run_track(RugScout(settings), directory, new_limit=new_limit, source_url=source)
    print(json.dumps({"last_run": summary["last_run"], "observed": summary["observed"], "followed_up": summary["followed_up"]}))
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, required=True, help="data directory (observations.jsonl, outcomes.jsonl, summary.json)")
    parser.add_argument("--new", type=int, default=10, help="new tokens to score per run")
    args = parser.parse_args()
    sys.exit(asyncio.run(main(args.dir, max(1, min(args.new, 25)))))
