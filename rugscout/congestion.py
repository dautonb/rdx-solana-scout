"""Solana congestion from recent priority fees (native RPC: getRecentPrioritizationFees).

Passing the top pool's address scopes the fees to transactions that write-lock that pool, which is what a
swap on it will compete with. Values are micro-lamports per compute unit.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence

from .http import PostJSON, UpstreamError, http_post_json

SOURCE = "Solana RPC getRecentPrioritizationFees"


def percentile(values: Sequence[int], q: float) -> int:
    """Nearest-rank percentile (q in 0-100)."""
    if not values:
        raise ValueError("no values")
    ordered = sorted(values)
    rank = max(1, math.ceil(q / 100 * len(ordered)))
    return ordered[rank - 1]


def summarize_fees(result: Any, low_max: int, high_min: int, scope: Optional[str] = None) -> Dict[str, Any]:
    fees: List[int] = []
    for entry in result if isinstance(result, list) else []:
        if isinstance(entry, dict):
            try:
                fees.append(int(entry.get("prioritizationFee", 0)))
            except (TypeError, ValueError):
                continue
    if not fees:
        return {"level": "unknown", "advice": "No recent priority-fee data.", "source": SOURCE, "scope": scope}
    p50, p75 = percentile(fees, 50), percentile(fees, 75)
    if p75 <= low_max:
        level, advice = "low", "Network is quiet: a default priority fee should land the swap."
    elif p75 >= high_min:
        level, advice = "high", "Congested: raise the priority fee or wait before swapping."
    else:
        level, advice = "medium", "Moderate activity: a small priority fee is advisable."
    return {
        "level": level,
        "p50_microlamports_per_cu": p50,
        "p75_microlamports_per_cu": p75,
        "slots_sampled": len(fees),
        # What a typical swap (~200k compute units) pays at the p75 price, plus the 5,000-lamport base fee.
        "swap_priority_fee_sol": round(p75 * 200_000 / 1_000_000 / 1e9, 9),
        "base_fee_sol": 0.000005,
        "advice": advice,
        "scope": scope or "global",
        "source": SOURCE,
    }


async def fetch_congestion(
    rpc_url: str,
    *,
    low_max: int,
    high_min: int,
    accounts: Optional[List[str]] = None,
    post_json: Optional[PostJSON] = None,
) -> Dict[str, Any]:
    post = post_json or http_post_json
    params: List[Any] = [accounts[:128]] if accounts else []
    response = await post(rpc_url, json_body={"jsonrpc": "2.0", "id": 1, "method": "getRecentPrioritizationFees", "params": params})
    if not isinstance(response, dict) or response.get("error"):
        raise UpstreamError(502, "getRecentPrioritizationFees failed")
    scope = f"pool {accounts[0]}" if accounts else None
    return summarize_fees(response.get("result"), low_max, high_min, scope)
