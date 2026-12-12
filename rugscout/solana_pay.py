"""Pay-per-scan in SPL-USDC on Solana, verified on-chain.

Flow (HTTP 402 style, like x402 but settled by the buyer's own Solana transaction):
  1. GET /v1/scan?token=X without proof            -> 402 with the payment instructions below
  2. the buyer sends >= PRICE USDC to RECEIVER_WALLET with the memo "rugscout:X"
  3. GET /v1/scan?token=X  + X-Payment-Signature: <tx signature>
     -> the server fetches the transaction (jsonParsed) and checks: succeeded, recent, the receiver's USDC
        balance rose by at least the price, and the memo names this exact request. The signature is then
        claimed once (single use), so one payment buys one scan.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from .http import PostJSON, UpstreamError, http_post_json

MEMO_PROGRAM_IDS = {
    "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr",  # SPL Memo v2
    "Memo1UhkJRfHyvLMcVucJwxXeuD728EqVDDwQDxFMNo",  # SPL Memo v1
}
_SIGNATURE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{64,90}$")


def is_valid_signature(value: str) -> bool:
    return bool(_SIGNATURE.match(value or ""))


def payment_reference(subject: str) -> str:
    """The memo that binds a payment to one request (a token address, or "new-pools")."""
    return f"rugscout:{subject}"


@dataclass
class PaymentCheck:
    ok: bool
    reason: str
    signature: str
    amount_atomic: int = 0
    payer: Optional[str] = None
    retryable: bool = False  # True while the transaction is not visible yet

    def to_dict(self) -> Dict[str, Any]:
        return {
            "verified": self.ok,
            "reason": self.reason,
            "signature": self.signature,
            "amount_atomic": self.amount_atomic,
            "payer": self.payer,
            "explorer": f"https://solscan.io/tx/{self.signature}",
        }


def _instructions(tx: Dict[str, Any]) -> List[Dict[str, Any]]:
    message = (tx.get("transaction") or {}).get("message") or {}
    found = [i for i in message.get("instructions") or [] if isinstance(i, dict)]
    for inner in (tx.get("meta") or {}).get("innerInstructions") or []:
        found.extend(i for i in (inner or {}).get("instructions") or [] if isinstance(i, dict))
    return found


def memos(tx: Dict[str, Any]) -> List[str]:
    result = []
    for ins in _instructions(tx):
        if ins.get("program") == "spl-memo" or ins.get("programId") in MEMO_PROGRAM_IDS:
            parsed = ins.get("parsed")
            if isinstance(parsed, str):
                result.append(parsed)
    return result


def _balance(balances: Any, owner: str, mint: str) -> int:
    total = 0
    for entry in balances or []:
        if not isinstance(entry, dict) or entry.get("mint") != mint or entry.get("owner") != owner:
            continue
        try:
            total += int((entry.get("uiTokenAmount") or {}).get("amount", 0))
        except (TypeError, ValueError):
            continue
    return total


def received_atomic(meta: Dict[str, Any], receiver: str, mint: str) -> int:
    """Net change of the receiver's token balance (an account created in the same tx counts from 0)."""
    return _balance(meta.get("postTokenBalances"), receiver, mint) - _balance(meta.get("preTokenBalances"), receiver, mint)


def _payer(tx: Dict[str, Any]) -> Optional[str]:
    keys = ((tx.get("transaction") or {}).get("message") or {}).get("accountKeys") or []
    for key in keys:
        if isinstance(key, dict) and key.get("signer"):
            return key.get("pubkey")
    return None


def verify_payment(
    tx: Optional[Dict[str, Any]],
    *,
    signature: str,
    receiver: str,
    mint: str,
    min_atomic: int,
    expected_memo: str,
    now_ts: int,
    max_age_seconds: int,
) -> PaymentCheck:
    if not tx:
        return PaymentCheck(False, "transaction not found yet (still confirming?)", signature, retryable=True)
    meta = tx.get("meta")
    if not isinstance(meta, dict):
        return PaymentCheck(False, "transaction has no status yet", signature, retryable=True)
    if meta.get("err") is not None:
        return PaymentCheck(False, "transaction failed on-chain", signature)
    block_time = tx.get("blockTime")
    if max_age_seconds and isinstance(block_time, int) and now_ts - block_time > max_age_seconds:
        return PaymentCheck(False, "payment is too old for this request", signature)
    amount = received_atomic(meta, receiver, mint)
    payer = _payer(tx)
    if amount < min_atomic:
        return PaymentCheck(False, "the receiver did not get enough USDC in this transaction", signature, amount, payer)
    if expected_memo not in memos(tx):
        return PaymentCheck(False, f"memo must be exactly {expected_memo!r}", signature, amount, payer)
    return PaymentCheck(True, "paid", signature, amount, payer)


async def fetch_transaction(
    rpc_url: str,
    signature: str,
    *,
    commitment: str = "confirmed",
    post_json: Optional[PostJSON] = None,
) -> Optional[Dict[str, Any]]:
    post = post_json or http_post_json
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "getTransaction",
        "params": [signature, {"encoding": "jsonParsed", "commitment": commitment, "maxSupportedTransactionVersion": 0}],
    }
    response = await post(rpc_url, json_body=body)
    if not isinstance(response, dict) or response.get("error"):
        raise UpstreamError(502, "getTransaction failed")
    result = response.get("result")
    return result if isinstance(result, dict) else None


async def latest_blockhash(rpc_url: str, *, post_json: Optional[PostJSON] = None) -> Optional[str]:
    """For the web page: the browser gets a blockhash from us, so the RPC URL (and its key) stays server-side."""
    post = post_json or http_post_json
    response = await post(rpc_url, json_body={"jsonrpc": "2.0", "id": 1, "method": "getLatestBlockhash", "params": [{"commitment": "confirmed"}]})
    value = ((response or {}).get("result") or {}).get("value") if isinstance(response, dict) else None
    return value.get("blockhash") if isinstance(value, dict) else None
