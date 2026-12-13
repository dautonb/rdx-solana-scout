"""x402 v2 over HTTP, settled by the Coinbase CDP facilitator, on Solana and Base.

Flow on a paid route:
  no PAYMENT-SIGNATURE  -> 402 with a base64 PaymentRequired in the PAYMENT-REQUIRED header (and in the body)
  PAYMENT-SIGNATURE     -> facilitator /verify -> do the work -> facilitator /settle -> 200 + PAYMENT-RESPONSE
The work runs before settlement, so a failed scan never charges the payer.
"""

from __future__ import annotations

import base64
import json
import secrets
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .config import Settings
from .http import GetJSON, PostJSON, UpstreamError, http_get_json, http_post_json

SOLANA_MAINNET = "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"
BASE_MAINNET = "eip155:8453"
BASE_USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
X402_VERSION = 2
MAX_TIMEOUT_SECONDS = 120
EXPLORERS = {SOLANA_MAINNET: "https://solscan.io/tx/{}", BASE_MAINNET: "https://basescan.org/tx/{}"}


def b64json(obj: Dict[str, Any]) -> str:
    return base64.b64encode(json.dumps(obj, separators=(",", ":")).encode()).decode()


def decode_header(value: str) -> Dict[str, Any]:
    """Base64 (standard or URL-safe, padding optional) JSON -> dict."""
    value = value.strip()
    padded = value + "=" * (-len(value) % 4)
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            data = json.loads(decoder(padded).decode("utf-8"))
        except Exception:
            continue
        if isinstance(data, dict):
            return data
    raise ValueError("payment header is not base64 JSON")


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def cdp_jwt(key_id: str, key_secret: str, method: str, url: str, now: Optional[int] = None) -> str:
    """Bearer JWT for a CDP REST call: EdDSA over the Ed25519 seed in the base64 secret, valid 120 s."""
    raw = base64.b64decode(key_secret.strip() + "=" * (-len(key_secret.strip()) % 4))
    if len(raw) not in (32, 64):
        raise ValueError("CDP_API_KEY_SECRET must be a base64 Ed25519 key (64 bytes)")
    parsed = urlparse(url)
    now = int(time.time()) if now is None else now
    header = {"alg": "EdDSA", "kid": key_id, "typ": "JWT", "nonce": secrets.token_hex(8)}
    claims = {"sub": key_id, "iss": "cdp", "aud": ["cdp_service"], "nbf": now, "exp": now + 120,
              "uri": f"{method.upper()} {parsed.netloc}{parsed.path}"}
    signing_input = f"{_b64url(json.dumps(header, separators=(',', ':')).encode())}.{_b64url(json.dumps(claims, separators=(',', ':')).encode())}"
    signature = Ed25519PrivateKey.from_private_bytes(raw[:32]).sign(signing_input.encode())
    return f"{signing_input}.{_b64url(signature)}"


class Facilitator:
    def __init__(self, settings: Settings, *, get_json: Optional[GetJSON] = None, post_json: Optional[PostJSON] = None,
                 clock=time.time) -> None:
        self.s = settings
        self._get = get_json or http_get_json
        self._post = post_json or http_post_json
        self._clock = clock
        self._supported: Optional[List[Dict[str, Any]]] = None
        self._supported_until = 0.0

    def _auth(self, method: str, url: str) -> Dict[str, str]:
        token = cdp_jwt(self.s.cdp_api_key_id, self.s.cdp_api_key_secret, method, url, int(self._clock()))
        return {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    async def supported(self) -> List[Dict[str, Any]]:
        if self._supported is not None and self._supported_until > self._clock():
            return self._supported
        url = f"{self.s.x402_facilitator_url}/supported"
        body = await self._get(url, headers=self._auth("GET", url))
        kinds = body.get("kinds") if isinstance(body, dict) else None
        self._supported = [k for k in kinds if isinstance(k, dict)] if isinstance(kinds, list) else []
        self._supported_until = self._clock() + 3600
        return self._supported

    async def solana_fee_payer(self) -> Optional[str]:
        for kind in await self.supported():
            if kind.get("network") == SOLANA_MAINNET and kind.get("scheme") == "exact" and int(kind.get("x402Version", 2)) == 2:
                fee_payer = (kind.get("extra") or {}).get("feePayer")
                if isinstance(fee_payer, str) and fee_payer:
                    return fee_payer
        return None

    async def _call(self, action: str, payload: Dict[str, Any], requirements: Dict[str, Any]) -> Dict[str, Any]:
        url = f"{self.s.x402_facilitator_url}/{action}"
        body = {"x402Version": X402_VERSION, "paymentPayload": payload, "paymentRequirements": requirements}
        result = await self._post(url, json_body=body, headers=self._auth("POST", url))
        if not isinstance(result, dict):
            raise UpstreamError(502, f"facilitator {action} returned no JSON")
        return result

    async def verify(self, payload: Dict[str, Any], requirements: Dict[str, Any]) -> Dict[str, Any]:
        return await self._call("verify", payload, requirements)

    async def settle(self, payload: Dict[str, Any], requirements: Dict[str, Any]) -> Dict[str, Any]:
        return await self._call("settle", payload, requirements)


def networks(settings: Settings) -> List[str]:
    return [n.strip().lower() for n in settings.x402_networks.split(",") if n.strip()]


async def accepts(settings: Settings, facilitator: Facilitator, subject: str) -> List[Dict[str, Any]]:
    """PaymentRequirements for every configured network. Solana needs the facilitator's fee payer."""
    out: List[Dict[str, Any]] = []
    amount = str(settings.price_usdc_atomic)
    wanted = networks(settings)
    if "solana" in wanted and settings.receiver_wallet:
        try:
            fee_payer = await facilitator.solana_fee_payer()
        except Exception:
            fee_payer = None
        if fee_payer:
            out.append({
                "scheme": "exact", "network": SOLANA_MAINNET, "amount": amount, "asset": settings.usdc_mint,
                "payTo": settings.receiver_wallet, "maxTimeoutSeconds": MAX_TIMEOUT_SECONDS,
                "extra": {"feePayer": fee_payer, "memo": f"rugscout:{subject}"},  # the memo binds the payment to this token
            })
    if "base" in wanted and settings.x402_evm_pay_to:
        out.append({
            "scheme": "exact", "network": BASE_MAINNET, "amount": amount, "asset": BASE_USDC,
            "payTo": settings.x402_evm_pay_to, "maxTimeoutSeconds": MAX_TIMEOUT_SECONDS,
            "extra": {"name": settings.x402_base_usdc_name, "version": settings.x402_base_usdc_version},
        })
    return out


def payment_required(resource_url: str, description: str, accepted: List[Dict[str, Any]], error: str) -> Dict[str, Any]:
    return {
        "x402Version": X402_VERSION,
        "error": error,
        "resource": {"url": resource_url, "description": description, "mimeType": "application/json"},
        "accepts": accepted,
        "extensions": {},
    }


_MATCH_KEYS = ("scheme", "network", "amount", "asset", "payTo")


def select(payload: Dict[str, Any], accepted: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The server's own requirement that the client's `accepted` choice matches (never trust the client's copy)."""
    if not isinstance(payload, dict) or int(payload.get("x402Version", 0) or 0) != X402_VERSION:
        return None
    chosen = payload.get("accepted")
    if not isinstance(chosen, dict):
        return None
    for requirement in accepted:
        if all(str(chosen.get(k, "")).lower() == str(requirement[k]).lower() for k in _MATCH_KEYS):
            return requirement
    return None


def receipt(settled: Dict[str, Any], requirement: Dict[str, Any]) -> Dict[str, Any]:
    tx = settled.get("transaction") or ""
    network = settled.get("network") or requirement["network"]
    return {
        "verified": True,
        "protocol": "x402",
        "network": network,
        "signature": tx,
        "amount_atomic": int(settled.get("amount") or requirement["amount"]),
        "payer": settled.get("payer"),
        "explorer": EXPLORERS.get(network, "{}").format(tx) if tx else None,
    }
