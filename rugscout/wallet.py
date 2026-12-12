"""A connected wallet's SPL holdings, read from Solana RPC (both token programs)."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

from .http import PostJSON, UpstreamError, http_post_json

TOKEN_PROGRAMS = {
    "spl-token": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
    "token-2022": "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
}


def parse_token_accounts(result: Any, program: str) -> List[Dict[str, Any]]:
    """getTokenAccountsByOwner (jsonParsed) -> [{mint, raw, decimals, program}] for non-empty accounts."""
    accounts = result.get("value") if isinstance(result, dict) else None
    out = []
    for entry in accounts if isinstance(accounts, list) else []:
        try:
            info = entry["account"]["data"]["parsed"]["info"]
            amount = info["tokenAmount"]
            raw, decimals = int(amount["amount"]), int(amount["decimals"])
        except (KeyError, TypeError, ValueError):
            continue
        if raw > 0 and isinstance(info.get("mint"), str):
            out.append({"mint": info["mint"], "raw": raw, "decimals": decimals, "program": program})
    return out


def merge_holdings(accounts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by_mint: Dict[str, Dict[str, Any]] = {}
    for acc in accounts:
        held = by_mint.setdefault(acc["mint"], {"mint": acc["mint"], "raw": 0, "decimals": acc["decimals"], "program": acc["program"]})
        held["raw"] += acc["raw"]
    for held in by_mint.values():
        held["amount"] = held["raw"] / (10 ** held["decimals"]) if held["decimals"] >= 0 else None
    return list(by_mint.values())


async def fetch_holdings(rpc_url: str, owner: str, *, post_json: Optional[PostJSON] = None) -> List[Dict[str, Any]]:
    post = post_json or http_post_json

    async def one(program: str, program_id: str) -> List[Dict[str, Any]]:
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getTokenAccountsByOwner",
            "params": [owner, {"programId": program_id}, {"encoding": "jsonParsed", "commitment": "confirmed"}],
        }
        response = await post(rpc_url, json_body=body)
        if not isinstance(response, dict) or "error" in response:
            raise UpstreamError(502, "getTokenAccountsByOwner failed")
        return parse_token_accounts(response.get("result"), program)

    parts = await asyncio.gather(*(one(name, pid) for name, pid in TOKEN_PROGRAMS.items()))
    return merge_holdings([acc for part in parts for acc in part])
