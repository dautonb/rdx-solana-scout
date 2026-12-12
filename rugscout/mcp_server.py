"""Rug-Scout as an MCP server: AI agents check a Solana token before they swap, and pay per scan in USDC.

Run:  python -m rugscout.mcp_server            (stdio, for Claude Desktop / Claude Code / any MCP client)
      python -m rugscout.mcp_server --check    (show the payer address and limits, pay nothing)

Environment:
  RUGSCOUT_API_URL          the Rug-Scout deployment, e.g. https://your-app.vercel.app   (required)
  RUGSCOUT_PAYER_KEY        optional: the agent's own Solana wallet (base58 secret, JSON byte array, or a keypair
                            file path). Without it, paid calls return the payment instructions instead of paying.
  RUGSCOUT_BUDGET_USDC      most this server may spend per run (default 0.20)
  RUGSCOUT_MAX_PRICE_USDC   most it pays for one call (default 0.05)
  RUGSCOUT_ALWAYS_PAY       1 = pay even when the API is in Judge Mode, to demonstrate the paid flow
  RUGSCOUT_RPC_URL          Solana RPC used to send payments (default public mainnet)
"""

from __future__ import annotations

import os
import sys
from decimal import Decimal
from typing import Any, Dict, List, Optional

from .agent_client import RugScoutClient
from .solana_tx import Keypair

INSTRUCTIONS = (
    "Rug-Scout checks Solana tokens for rug-pull risk using CoinGecko onchain data. Call scan_token before buying "
    "or swapping into an unfamiliar Solana token and report its tier, score and the listed risks, citing the source "
    "links. A tier of 'unverified' means not enough data, never 'safe'. scan_token is free; use deep_scan_token "
    "(0.02 USDC, paid from the configured wallet within its budget) before a sizeable trade, to see who is selling "
    "and who holds the supply. Check spending() if unsure."
)


def _usdc(name: str, default: str) -> int:
    try:
        return int(Decimal(os.environ.get(name) or default) * 1_000_000)
    except Exception:
        return int(Decimal(default) * 1_000_000)


def build_client() -> RugScoutClient:
    api = os.environ.get("RUGSCOUT_API_URL", "").strip()
    if not api.startswith(("https://", "http://localhost", "http://127.0.0.1")):
        raise SystemExit("Set RUGSCOUT_API_URL to your Rug-Scout deployment (https://...)")
    secret = os.environ.get("RUGSCOUT_PAYER_KEY", "").strip()
    return RugScoutClient(
        api,
        rpc_url=os.environ.get("RUGSCOUT_RPC_URL") or "https://api.mainnet-beta.solana.com",
        payer=Keypair.from_secret(secret) if secret else None,
        budget_atomic=_usdc("RUGSCOUT_BUDGET_USDC", "0.20"),
        max_price_atomic=_usdc("RUGSCOUT_MAX_PRICE_USDC", "0.05"),
        always_pay=os.environ.get("RUGSCOUT_ALWAYS_PAY", "").lower() in {"1", "true", "yes"},
    )


def compact_scan(result: Dict[str, Any]) -> Dict[str, Any]:
    """What an agent needs to decide, without the page furniture."""
    if "risk" not in result:
        return result  # payment instructions or an error, passed through
    flags: List[Dict[str, Any]] = result.get("flags", [])
    pick = lambda status: [{"check": f["label"], "points": f["points"], "source": f["source_url"]} for f in flags if f["status"] == status]
    out = {
        "token": result["token"], "symbol": result.get("symbol"), "name": result.get("name"),
        "score": result["risk"]["score"], "tier": result["risk"]["tier"],
        "checks_with_data": f"{result['coverage']['known']}/{result['coverage']['total']}",
        "risks": pick("risk"), "context": [f["check"] for f in pick("info")],
        "checked_ok": [f["check"] for f in pick("ok")], "no_data": [f["check"] for f in pick("unknown")],
        "memo": result.get("memo"), "links": result.get("links"),
        "network_congestion": (result.get("congestion") or {}).get("level"),
        "attribution": result.get("attribution"),
    }
    if result.get("access"):
        out["access"] = result["access"]
    if result.get("deep"):
        out["deep"] = result["deep"]
    return out


def create_server(client: RugScoutClient):
    try:
        from mcp.server.mcpserver import MCPServer as Server  # mcp >= 2
    except ImportError:  # pragma: no cover - mcp 1.x
        from mcp.server.fastmcp import FastMCP as Server

    server = Server("rug-scout", instructions=INSTRUCTIONS)

    @server.tool()
    async def scan_token(token: str) -> Dict[str, Any]:
        """Free rug-risk scan of a Solana token (mint address): 0-100 score, tier, each risk with its CoinGecko source."""
        return compact_scan(await client.scan(token.strip()))

    @server.tool()
    async def deep_scan_token(token: str, payment_signature: Optional[str] = None) -> Dict[str, Any]:
        """Paid deep scan (0.02 USDC on Solana): the scan plus who is selling right now (top sellers, creator sales,
        buy/sell pressure), the top 10 holders and every pool. Pays automatically if a payer wallet is configured;
        otherwise returns payment instructions, and you can call again with payment_signature after paying."""
        return compact_scan(await client.deep_scan(token.strip(), payment_signature))

    @server.tool()
    async def scout_new_pools(limit: int = 5, payment_signature: Optional[str] = None) -> Dict[str, Any]:
        """Scan the newest Solana pools (base tokens), riskiest first. Paid like scan_token."""
        report = await client.new_pools(max(1, min(int(limit), 10)), payment_signature)
        if "results" in report:
            report = {**report, "results": [compact_scan(r) for r in report["results"]]}
        return report

    @server.tool()
    async def track_record() -> Dict[str, Any]:
        """How Rug-Scout's past calls turned out: per tier, how many tokens were rugged 24h later, and live alerts."""
        return await client.track_record()

    @server.tool()
    async def spending() -> Dict[str, Any]:
        """This server's payer wallet, USDC spent so far, its budget, and the payments made (with explorer links)."""
        return client.spending()

    return server


def main(argv: List[str]) -> int:
    client = build_client()
    if "--check" in argv:
        info = client.spending()
        print(f"API: {client.api_url}")
        print(f"Payer: {info['payer'] or 'none (paid calls return payment instructions)'}")
        print(f"Budget: {info['budget_usdc']} USDC, max {info['max_price_usdc']} USDC per call, always pay: {client.always_pay}")
        return 0
    create_server(client).run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
