"""HTTP layer: a Starlette ASGI app (FastAPI's core), served by uvicorn locally and by a Vercel Python function.

Access to a paid route is granted in this order:
  1. the request carries X-Payment-Signature  -> it is a paid request: the payment must verify (even in Judge Mode)
  2. Judge Mode is on, or X-Judge-Token matches  -> free, rate-limited per client
  3. otherwise                                   -> 402 with the payment instructions
"""

from __future__ import annotations

import hmac
import logging
import time
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, Optional, Tuple, Union

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import __version__
from .coingecko import is_valid_address
from .config import USDC_DECIMALS, Settings, load_settings
from .http import UpstreamError
from .service import InvalidInput, RugScout, TokenNotFound
from .solana_pay import PaymentCheck, payment_reference
from .bot import handle_update
from . import x402
from .telegram import send_message

log = logging.getLogger("rugscout")
STATIC = Path(__file__).parent / "static"
NEW_POOLS_SUBJECT = "new-pools"
CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline' https://esm.sh; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self' https://esm.sh; frame-ancestors 'none'; base-uri 'none'"
)


class RateLimiter:
    """Sliding window per client. In memory, so per server instance: a guard for the free Judge Mode, not a quota."""

    def __init__(self, limit: int, window_seconds: float, clock=time.monotonic) -> None:
        self.limit, self.window, self.clock = limit, window_seconds, clock
        self._hits: Dict[str, Deque[float]] = {}

    def allow(self, key: str) -> bool:
        now = self.clock()
        if len(self._hits) > 10_000:
            self._hits.clear()
        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= now - self.window:
            hits.popleft()
        if len(hits) >= self.limit:
            return False
        hits.append(now)
        return True


class SecurityHeaders:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def wrapped(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                headers.append((b"x-content-type-options", b"nosniff"))
                headers.append((b"referrer-policy", b"no-referrer"))
                headers.append((b"x-frame-options", b"DENY"))
            await send(message)

        await self.app(scope, receive, wrapped)


def _error(status: int, code: str, message: str, **extra: Any) -> JSONResponse:
    return JSONResponse({"error": code, "message": message, **extra}, status_code=status)


def _client_ip(request: Request) -> str:
    for header in ("x-real-ip", "x-forwarded-for"):  # set by Vercel's edge
        value = request.headers.get(header, "")
        if value:
            return value.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def create_app(settings: Optional[Settings] = None, scout: Optional[RugScout] = None,
               facilitator: Optional[x402.Facilitator] = None) -> Starlette:
    settings = settings or load_settings()
    scout = scout or RugScout(settings)
    facilitator = facilitator or x402.Facilitator(settings, get_json=scout._get_json, post_json=scout._post)
    free_limiter = RateLimiter(limit=30, window_seconds=60)
    try:
        page = (STATIC / "index.html").read_text(encoding="utf-8")
    except OSError:
        page = "<!doctype html><title>Rug-Scout</title><p>Static page missing. API is at /v1/scan.</p>"

    def instructions(subject: str) -> Dict[str, Any]:
        return {
            "chain": "solana",
            "asset": "USDC",
            "mint": settings.usdc_mint,
            "decimals": USDC_DECIMALS,
            "amount": settings.price_usdc,
            "amount_atomic": str(settings.price_usdc_atomic),
            "receiver": settings.receiver_wallet,
            "memo": payment_reference(subject),
            "max_age_seconds": settings.payment_max_age_seconds,
            "retry_with_header": "X-Payment-Signature",
        }

    def payment_required(subject: str, message: str, *, retryable: bool = False) -> JSONResponse:
        return _error(402, "payment_required", message, retryable=retryable, payment=instructions(subject))

    def judge_header_ok(request: Request) -> bool:
        if not settings.judge_token:
            return False
        given = request.headers.get("x-judge-token", "")
        return hmac.compare_digest(given.encode(), settings.judge_token.encode())

    async def access(request: Request, subject: str, judge_mode_ok: bool = True) -> Union[Response, Tuple[str, Optional[PaymentCheck]]]:
        signature = request.headers.get("x-payment-signature", "").strip()
        if signature:
            if not settings.payments_configured:
                return _error(503, "payments_unavailable", "This server does not take payments (no RECEIVER_WALLET).")
            try:
                check = await scout.verify_payment(subject, signature)
            except Exception:
                log.exception("payment verification failed upstream")
                return _error(503, "payment_check_unavailable", "Could not reach Solana RPC. Your payment was not used; retry.", retryable=True)
            if not check.ok:
                return payment_required(subject, check.reason, retryable=check.retryable)
            return "paid", check
        if (judge_mode_ok and settings.judge_mode) or judge_header_ok(request):
            if not free_limiter.allow(_client_ip(request)):
                return _error(429, "rate_limited", "Judge Mode allows 30 free requests per minute. Wait a moment.")
            return "judge", None
        if not settings.payments_configured:
            return _error(503, "payments_unavailable", "Judge Mode is off and this server does not take payments.")
        return payment_required(subject, f"Send {settings.price_usdc} USDC on Solana with the memo below, then retry with X-Payment-Signature.")

    async def release(check: Optional[PaymentCheck]) -> None:
        if check is None:
            return
        try:
            await scout.release_payment(check.signature)
        except Exception:
            log.exception("could not release a payment claim")

    def failure(exc: Exception) -> JSONResponse:
        if isinstance(exc, InvalidInput):
            return _error(422, "invalid_input", str(exc))
        if isinstance(exc, TokenNotFound):
            return _error(404, "token_not_found", f"CoinGecko has no onchain data for this token on {settings.network}.")
        if isinstance(exc, UpstreamError):
            return _error(502, "upstream_unavailable", "CoinGecko or Solana RPC did not answer. Try again shortly.", retryable=True)
        log.exception("unexpected error", exc_info=exc)
        return _error(500, "internal_error", "Something went wrong on our side.")

    def stamp(result: Dict[str, Any], mode: str, check: Optional[PaymentCheck]) -> JSONResponse:
        result["access"] = {"mode": mode, **({"payment": check.to_dict()} if check else {})}
        return JSONResponse(result, headers={"X-Access": mode, "Cache-Control": "no-store"})

    async def index(request: Request) -> Response:
        return HTMLResponse(page, headers={"Content-Security-Policy": CSP})

    async def favicon(request: Request) -> Response:
        return Response(status_code=204)

    async def health(request: Request) -> Response:
        return JSONResponse(
            {
                "ok": True,
                "version": __version__,
                "network": settings.network,
                "judge_mode": settings.judge_mode,
                "payments": {"configured": settings.payments_configured, "price_usdc": settings.price_usdc},
                "coingecko_key_configured": bool(settings.coingecko_api_key),
                "single_use_store": "upstash" if scout.claims.shared else "memory",
                "repo_url": settings.repo_url or None,
                "x402": {"configured": settings.x402_configured, "networks": x402.networks(settings) if settings.x402_configured else []},
                "telegram_bot": settings.telegram_bot_username or None,
            }
        )

    async def pay_info(request: Request) -> Response:
        resource = request.query_params.get("resource", "scan")
        if resource == "new-pools":
            subject = NEW_POOLS_SUBJECT
        else:
            subject = request.query_params.get("token", "").strip()
            if not is_valid_address(subject):
                return _error(422, "invalid_input", "token must be a Solana mint address")
        if not settings.payments_configured:
            return JSONResponse({"payments_configured": False, "judge_mode": settings.judge_mode})
        return JSONResponse(
            {"payments_configured": True, "judge_mode": settings.judge_mode, "payment": instructions(subject), "recent_blockhash": await scout.recent_blockhash()},
            headers={"Cache-Control": "no-store"},
        )

    async def scan(request: Request) -> Response:
        """Free tier: score, checks, memo. Rate-limited per client."""
        token = request.query_params.get("token", "").strip()
        if not is_valid_address(token):
            return _error(422, "invalid_input", "token must be a Solana mint address (base58, 32-44 characters)")
        with_congestion = request.query_params.get("congestion", "1").lower() not in {"0", "false", "no"}
        if not free_limiter.allow(_client_ip(request)):
            return _error(429, "rate_limited", "Free scans are limited to 30 a minute. Wait a moment.")
        try:
            result = await scout.scan(token, with_congestion=with_congestion, with_holders=False)
        except Exception as exc:
            return failure(exc)
        return stamp(result, "free", None)

    def resource_url(request: Request) -> str:
        host = request.headers.get("host")
        query = f"?{request.url.query}" if request.url.query else ""
        return f"https://{host}{request.url.path}{query}" if host else str(request.url)

    async def x402_challenge(request: Request, subject: str, error: str, base: Optional[Dict[str, Any]] = None,
                             status: int = 402, extra_headers: Optional[Dict[str, str]] = None) -> JSONResponse:
        """402 carrying both the x402 v2 PaymentRequired (header + body) and the Solana memo instructions."""
        body = dict(base or {"error": "payment_required", "message": error, "retryable": False, "payment": instructions(subject)})
        headers = dict(extra_headers or {})
        if settings.x402_configured:
            accepted = await x402.accepts(settings, facilitator, subject)
            if accepted:
                required = x402.payment_required(resource_url(request), "Rug-Scout Deep scan: sell pressure, top 10 holders, every pool", accepted, error)
                body["x402"] = required
                headers["PAYMENT-REQUIRED"] = x402.b64json(required)
        return JSONResponse(body, status_code=status, headers=headers)

    async def deep_scan_x402(request: Request, token: str, header: str) -> Response:
        try:
            payload = x402.decode_header(header)
        except ValueError:
            return await x402_challenge(request, token, "PAYMENT-SIGNATURE is not base64 JSON")
        requirement = x402.select(payload, await x402.accepts(settings, facilitator, token))
        if requirement is None:
            return await x402_challenge(request, token, "payment does not match this resource's requirements (x402Version 2, scheme, network, amount, asset, payTo)")
        try:
            verdict = await facilitator.verify(payload, requirement)
        except Exception:
            log.exception("x402 verify failed")
            return _error(503, "payment_check_unavailable", "The x402 facilitator did not answer. Nothing was charged; retry.", retryable=True)
        if not verdict.get("isValid"):
            return await x402_challenge(request, token, f"payment rejected: {verdict.get('invalidReason') or 'invalid'}")
        try:
            result = await scout.deep_scan(token)
        except Exception as exc:
            return failure(exc)  # not settled, so nothing was charged
        try:
            settled = await facilitator.settle(payload, requirement)
        except Exception:
            log.exception("x402 settle failed")
            return _error(503, "settlement_unavailable", "Settlement did not go through. Nothing was charged; retry.", retryable=True)
        if not settled.get("success"):
            return await x402_challenge(request, token, f"settlement failed: {settled.get('errorReason') or 'unknown'}",
                                        extra_headers={"PAYMENT-RESPONSE": x402.b64json(settled)})
        result["access"] = {"mode": "paid", "payment": x402.receipt(settled, requirement)}
        return JSONResponse(result, headers={"X-Access": "paid", "PAYMENT-RESPONSE": x402.b64json(settled), "Cache-Control": "no-store"})

    async def deep_scan(request: Request) -> Response:
        """Paid tier, always (Judge Mode does not unlock it): the scan plus sell pressure, top holders and every pool.
        Pays with x402 v2 (PAYMENT-SIGNATURE, Solana or Base USDC via the CDP facilitator) or a Solana USDC memo payment."""
        token = request.query_params.get("token", "").strip()
        if not is_valid_address(token):
            return _error(422, "invalid_input", "token must be a Solana mint address (base58, 32-44 characters)")
        x402_header = request.headers.get("payment-signature") or request.headers.get("x-payment")
        if x402_header and settings.x402_configured:
            return await deep_scan_x402(request, token, x402_header)
        granted = await access(request, token, judge_mode_ok=False)
        if isinstance(granted, Response):
            if granted.status_code == 402:
                import json as _json

                return await x402_challenge(request, token, "payment required", base=_json.loads(granted.body))
            return granted
        mode, check = granted
        try:
            result = await scout.deep_scan(token)
        except Exception as exc:
            await release(check)  # we failed, so the payment stays usable for a retry
            return failure(exc)
        return stamp(result, mode, check)

    async def new_pools(request: Request) -> Response:
        try:
            limit = min(10, max(1, int(request.query_params.get("limit", "5"))))
        except ValueError:
            return _error(422, "invalid_input", "limit must be a number from 1 to 10")
        granted = await access(request, NEW_POOLS_SUBJECT)
        if isinstance(granted, Response):
            return granted
        mode, check = granted
        try:
            report = await scout.scout_new_pools(limit)
        except Exception as exc:
            await release(check)
            return failure(exc)
        return stamp(report, mode, check)

    async def chart(request: Request) -> Response:
        pool, token = request.query_params.get("pool", "").strip(), request.query_params.get("token", "").strip() or None
        if not is_valid_address(pool) or (token and not is_valid_address(token)):
            return _error(422, "invalid_input", "pool (and token, if given) must be Solana addresses")
        if not free_limiter.allow(_client_ip(request)):
            return _error(429, "rate_limited", "Too many requests. Wait a moment.")
        try:
            return JSONResponse(await scout.chart(pool, token), headers={"Cache-Control": "public, max-age=300"})
        except Exception as exc:
            return failure(exc)

    async def wallet(request: Request) -> Response:
        owner = request.query_params.get("owner", "").strip()
        if not is_valid_address(owner):
            return _error(422, "invalid_input", "owner must be a Solana wallet address")
        if not free_limiter.allow(_client_ip(request)):
            return _error(429, "rate_limited", "Too many requests. Wait a moment.")
        try:
            return JSONResponse(await scout.wallet(owner), headers={"Cache-Control": "no-store"})
        except Exception as exc:
            return failure(exc)

    async def telegram_webhook(request: Request) -> Response:
        """Telegram calls this for each message to the bot. Guarded by the secret set with setWebhook."""
        secret = settings.telegram_webhook_secret
        given = request.headers.get("x-telegram-bot-api-secret-token", "")
        if not (secret and settings.telegram_bot_token) or not hmac.compare_digest(given.encode(), secret.encode()):
            return _error(403, "forbidden", "not a Telegram webhook call")
        body = await request.body()
        if len(body) > 64_000:
            return JSONResponse({"ok": True})
        try:
            import json

            update = json.loads(body)
        except ValueError:
            return JSONResponse({"ok": True})

        async def reply(chat_id: str, text: str) -> None:
            await send_message(settings.telegram_bot_token, chat_id, text)

        site = f"https://{request.headers.get('host')}" if request.headers.get("host") else ""
        try:
            await handle_update(update if isinstance(update, dict) else {}, scout, scout.kv, reply, site)
        except Exception:
            log.exception("telegram update failed")
        return JSONResponse({"ok": True})  # always 200, or Telegram retries the same update

    async def track_record(request: Request) -> Response:
        return JSONResponse(await scout.track_record(), headers={"Cache-Control": "public, max-age=300"})

    async def congestion(request: Request) -> Response:
        pool = request.query_params.get("pool", "").strip()
        if pool and not is_valid_address(pool):
            return _error(422, "invalid_input", "pool must be a Solana address")
        if not free_limiter.allow(_client_ip(request)):
            return _error(429, "rate_limited", "Too many requests. Wait a moment.")
        return JSONResponse(await scout.congestion([pool] if pool else None))

    return Starlette(
        routes=[
            Route("/", index),
            Route("/favicon.ico", favicon),
            Route("/health", health),
            Route("/v1/pay/info", pay_info),
            Route("/v1/scan", scan),
            Route("/v1/deep-scan", deep_scan),
            Route("/v1/new-pools", new_pools),
            Route("/v1/congestion", congestion),
            Route("/v1/track-record", track_record),
            Route("/v1/telegram/webhook", telegram_webhook, methods=["POST"]),
            Route("/v1/wallet", wallet),
            Route("/v1/chart", chart),
        ],
        middleware=[
            Middleware(SecurityHeaders),
            Middleware(
                CORSMiddleware,
                allow_origins=["*"],
                allow_methods=["GET"],
                allow_headers=["X-Payment-Signature", "X-Judge-Token", "PAYMENT-SIGNATURE", "X-PAYMENT"],
                expose_headers=["X-Access", "PAYMENT-REQUIRED", "PAYMENT-RESPONSE"],
            ),
        ],
    )


app = create_app()
