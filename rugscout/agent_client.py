"""Client for the Rug-Scout API, made for AI agents: when a call answers 402, it can pay 0.02 USDC on Solana
from its own wallet (within a spending budget) and retry with the transaction signature.

The client checks every payment request before paying: the asset must be USDC, the price must be under
max_price, the memo must be a Rug-Scout memo, and the session budget must cover it.
"""

from __future__ import annotations

import asyncio
import base64
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

from .config import USDC_MINT_MAINNET
from .solana_tx import Keypair, b58decode, usdc_payment

Request = Callable[..., Awaitable[Tuple[int, Any]]]  # (method, url, *, params, headers, json) -> (status, body)


async def http_request(method: str, url: str, *, params=None, headers=None, json=None, timeout: float = 30.0) -> Tuple[int, Any]:
    import httpx

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        response = await client.request(method, url, params=params, headers=headers, json=json)
    try:
        body = response.json()
    except ValueError:
        body = {"message": response.text[:300]}
    return response.status_code, body


class PaymentRefused(Exception):
    pass


class RugScoutClient:
    def __init__(
        self,
        api_url: str,
        *,
        rpc_url: str = "https://api.mainnet-beta.solana.com",
        payer: Optional[Keypair] = None,
        max_price_atomic: int = 50_000,  # 0.05 USDC
        budget_atomic: int = 200_000,  # 0.20 USDC per process
        always_pay: bool = False,
        request: Optional[Request] = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        poll_attempts: int = 20,
    ) -> None:
        self.api_url = api_url.rstrip("/")
        self.rpc_url = rpc_url
        self.payer = payer
        self.max_price_atomic = max_price_atomic
        self.budget_atomic = budget_atomic
        self.always_pay = always_pay
        self.spent_atomic = 0
        self.payments: list = []
        self._request = request or http_request
        self._sleep = sleep
        self._poll_attempts = poll_attempts

    # ------------------------------------------------------------------ public calls
    async def scan(self, token: str) -> Dict[str, Any]:
        """Free tier."""
        return (await self._request("GET", self.api_url + "/v1/scan", params={"token": token}))[1]

    async def deep_scan(self, token: str, payment_signature: Optional[str] = None) -> Dict[str, Any]:
        """Paid tier: sell pressure, top holders, every pool."""
        return await self._paid("/v1/deep-scan", {"token": token}, {"token": token}, payment_signature)

    async def new_pools(self, limit: int = 5, payment_signature: Optional[str] = None) -> Dict[str, Any]:
        return await self._paid("/v1/new-pools", {"limit": str(limit)}, {"resource": "new-pools"}, payment_signature)

    async def track_record(self) -> Dict[str, Any]:
        return (await self._request("GET", self.api_url + "/v1/track-record"))[1]

    def spending(self) -> Dict[str, Any]:
        return {
            "auto_pay": self.payer is not None,
            "payer": self.payer.address if self.payer else None,
            "spent_usdc": self.spent_atomic / 1e6,
            "budget_usdc": self.budget_atomic / 1e6,
            "max_price_usdc": self.max_price_atomic / 1e6,
            "payments": list(self.payments),
        }

    # ------------------------------------------------------------------ payment flow
    async def _paid(self, path: str, params: Dict[str, str], pay_params: Dict[str, str], signature: Optional[str]) -> Dict[str, Any]:
        url = self.api_url + path
        if signature is None and self.always_pay and self.payer is not None:
            status, info = await self._request("GET", self.api_url + "/v1/pay/info", params=pay_params)
            if status == 200 and info.get("payments_configured"):
                signature = await self._pay(info["payment"])
        if signature is not None:
            return await self._with_signature(url, params, signature)

        status, body = await self._request("GET", url, params=params)
        if status != 402:
            return body
        instructions = body.get("payment") or {}
        if self.payer is None:
            return {
                "payment_required": instructions,
                "message": body.get("message"),
                "how_to_pay": "Send amount_atomic USDC (6 decimals) to `receiver` with the exact `memo`, then call again with payment_signature.",
            }
        try:
            signature = await self._pay(instructions)
        except PaymentRefused as exc:
            return {"payment_required": instructions, "auto_pay_refused": str(exc)}
        return await self._with_signature(url, params, signature)

    async def _with_signature(self, url: str, params: Dict[str, str], signature: str) -> Dict[str, Any]:
        body: Any = {}
        for _ in range(self._poll_attempts):
            status, body = await self._request("GET", url, params=params, headers={"X-Payment-Signature": signature})
            if status == 200:
                return body
            if status in (402, 503) and isinstance(body, dict) and body.get("retryable"):
                await self._sleep(2.0)  # transaction not visible to the API's RPC yet
                continue
            break
        return {"error": "payment_not_accepted", "payment_signature": signature, "detail": body}

    def _check(self, p: Dict[str, Any]) -> int:
        try:
            amount = int(p["amount_atomic"])
            b58decode(p["receiver"])
        except (KeyError, TypeError, ValueError):
            raise PaymentRefused("malformed payment instructions")
        if p.get("mint") != USDC_MINT_MAINNET:
            raise PaymentRefused("asset is not USDC")
        if not str(p.get("memo", "")).startswith("rugscout:"):
            raise PaymentRefused("unexpected memo")
        if amount <= 0 or amount > self.max_price_atomic:
            raise PaymentRefused(f"price {amount / 1e6} USDC is above the {self.max_price_atomic / 1e6} USDC limit")
        if self.spent_atomic + amount > self.budget_atomic:
            raise PaymentRefused(f"budget of {self.budget_atomic / 1e6} USDC would be exceeded")
        if self.payer is not None and p["receiver"] == self.payer.address:
            raise PaymentRefused("receiver is the payer")
        return amount

    async def _rpc(self, method: str, params: list) -> Any:
        status, body = await self._request("POST", self.rpc_url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        if status != 200 or not isinstance(body, dict) or "error" in body:
            message = body.get("error", {}).get("message") if isinstance(body, dict) and isinstance(body.get("error"), dict) else status
            raise PaymentRefused(f"Solana RPC {method} failed: {message}")
        return body.get("result")

    async def _token_account(self, owner: str, mint: str, need: int = 0) -> Tuple[str, str]:
        result = await self._rpc("getTokenAccountsByOwner", [owner, {"mint": mint}, {"encoding": "jsonParsed", "commitment": "confirmed"}])
        best: Optional[Tuple[int, str, str]] = None
        for entry in (result or {}).get("value", []):
            try:
                amount = int(entry["account"]["data"]["parsed"]["info"]["tokenAmount"]["amount"])
                candidate = (amount, entry["pubkey"], entry["account"]["owner"])
            except (KeyError, TypeError, ValueError):
                continue
            if best is None or candidate[0] > best[0]:
                best = candidate
        if best is None:
            raise PaymentRefused(f"{owner} has no USDC token account")
        if best[0] < need:
            raise PaymentRefused(f"not enough USDC: {best[0] / 1e6} available")
        return best[1], best[2]

    async def _pay(self, p: Dict[str, Any]) -> str:
        if self.payer is None:
            raise PaymentRefused("no payer configured")
        amount = self._check(p)
        source, token_program = await self._token_account(self.payer.address, p["mint"], amount)
        destination, _ = await self._token_account(p["receiver"], p["mint"])
        blockhash = ((await self._rpc("getLatestBlockhash", [{"commitment": "confirmed"}])) or {}).get("value", {}).get("blockhash")
        if not blockhash:
            raise PaymentRefused("no recent blockhash")
        wire, signature = usdc_payment(
            self.payer, source=source, destination=destination, mint=p["mint"], token_program=token_program,
            amount_atomic=amount, decimals=int(p.get("decimals", 6)), memo=p["memo"], recent_blockhash=blockhash,
        )
        sent = await self._rpc("sendTransaction", [base64.b64encode(wire).decode(), {"encoding": "base64", "preflightCommitment": "confirmed", "maxRetries": 3}])
        if sent != signature:
            raise PaymentRefused("RPC returned an unexpected signature")
        self.spent_atomic += amount
        self.payments.append({"signature": signature, "usdc": amount / 1e6, "memo": p["memo"], "explorer": f"https://solscan.io/tx/{signature}"})
        return signature
