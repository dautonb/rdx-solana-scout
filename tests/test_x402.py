import base64
import json

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from helpers import RECEIVER, RUG, RUG_POOL, FakeHTTP, pool, pools, settings, token_info

from rugscout import x402
from rugscout.app import create_app
from rugscout.http import UpstreamError
from rugscout.service import RugScout
from test_app import call

SEED = bytes(range(1, 33))
PUB = Ed25519PrivateKey.from_private_bytes(SEED).public_key().public_bytes_raw()
SECRET = base64.b64encode(SEED + PUB).decode()
FEE_PAYER = "FeePayer" + "1" * 36
EVM_PAY_TO = "0x1111111111111111111111111111111111111111"
FAC = "https://api.cdp.coinbase.com/platform/v2/x402"


def b64url_decode(part):
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def test_cdp_jwt_is_signed_with_the_key_and_scoped_to_the_call():
    token = x402.cdp_jwt("key-id-123", SECRET, "post", FAC + "/verify", now=1_800_000_000)
    head, claims, sig = token.split(".")
    header, body = json.loads(b64url_decode(head)), json.loads(b64url_decode(claims))
    assert header["alg"] == "EdDSA" and header["kid"] == "key-id-123" and header["typ"] == "JWT" and len(header["nonce"]) == 16
    assert body == {"sub": "key-id-123", "iss": "cdp", "aud": ["cdp_service"], "nbf": 1_800_000_000, "exp": 1_800_000_120,
                    "uri": "POST api.cdp.coinbase.com/platform/v2/x402/verify"}
    Ed25519PublicKey.from_public_bytes(PUB).verify(b64url_decode(sig), f"{head}.{claims}".encode())  # raises if wrong


def test_header_decoding_accepts_both_base64_alphabets():
    obj = {"x402Version": 2, "accepted": {"memo": "é?>"}}
    std = base64.b64encode(json.dumps(obj).encode()).decode()
    url = base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")
    assert x402.decode_header(std) == obj == x402.decode_header(url)


def cfg(**kw):
    base = dict(cdp_api_key_id="key-id", cdp_api_key_secret=SECRET, x402_evm_pay_to=EVM_PAY_TO, receiver_wallet=RECEIVER)
    base.update(kw)
    return settings(**base)


def wire(verify=None, settle=None, **kw):
    fake = FakeHTTP({
        f"/tokens/{RUG}/info": token_info(RUG, symbol="RUG"),
        f"/tokens/{RUG}/pools": pools(pool(RUG_POOL, RUG, reserve=6000, vol=300, created="2026-12-12T07:00:00Z")),
        "/x402/supported": {"kinds": [{"x402Version": 2, "scheme": "exact", "network": x402.SOLANA_MAINNET, "extra": {"feePayer": FEE_PAYER}},
                                      {"x402Version": 2, "scheme": "exact", "network": x402.BASE_MAINNET}]},
    }, {"getRecentPrioritizationFees": lambda p: []})
    fake.post_routes["/x402/verify"] = verify or (lambda body, h: {"isValid": True, "payer": "PayerX"})
    fake.post_routes["/x402/settle"] = settle or (lambda body, h: {"success": True, "transaction": "5Tx" + "1" * 60, "network": body["paymentRequirements"]["network"], "payer": "PayerX"})
    s = cfg(**kw)
    return create_app(s, RugScout(s, get_json=fake.get_json, post_json=fake.post_json)), fake


def required_from(headers):
    return json.loads(base64.b64decode(headers["payment-required"]))


def payload_for(requirement, **override):
    accepted = {**requirement, **override}
    return base64.b64encode(json.dumps({"x402Version": 2, "accepted": accepted, "payload": {"transaction": "AQAB"}}).encode()).decode()


def test_402_offers_solana_and_base_plus_the_memo_flow():
    app, _ = wire()
    status, headers, body = call(app, "/v1/deep-scan", f"token={RUG}")
    required = required_from(headers)
    assert status == 402 and required == body["x402"] and required["x402Version"] == 2
    sol, base = required["accepts"]
    assert sol["network"] == x402.SOLANA_MAINNET and sol["payTo"] == RECEIVER and sol["amount"] == "20000"
    assert sol["extra"] == {"feePayer": FEE_PAYER, "memo": f"rugscout:{RUG}"}
    assert base["network"] == "eip155:8453" and base["asset"] == x402.BASE_USDC and base["extra"] == {"name": "USD Coin", "version": "2"}
    assert required["resource"]["url"] == f"https://testserver/v1/deep-scan?token={RUG}"
    assert body["payment"]["memo"] == f"rugscout:{RUG}"  # the website's Phantom flow still works


def test_x402_solana_payment_unlocks_deep_scan():
    app, fake = wire()
    requirement = required_from(call(app, "/v1/deep-scan", f"token={RUG}")[1])["accepts"][0]
    status, headers, body = call(app, "/v1/deep-scan", f"token={RUG}", {"PAYMENT-SIGNATURE": payload_for(requirement)})
    assert status == 200 and headers["x-access"] == "paid" and "deep" in body
    settled = json.loads(base64.b64decode(headers["payment-response"]))
    assert settled["success"] is True and settled["network"] == x402.SOLANA_MAINNET
    pay = body["access"]["payment"]
    assert pay["protocol"] == "x402" and pay["amount_atomic"] == 20_000 and pay["explorer"].startswith("https://solscan.io/tx/5Tx")
    sent = [c for c in fake.calls if c[0] == "POST" and c[1].endswith("/x402/verify")][0]
    assert sent[2]["paymentRequirements"]["extra"]["memo"] == f"rugscout:{RUG}"  # the server's requirement, memo included
    assert sent[3]["Authorization"].startswith("Bearer ey")


def test_x402_base_payment_and_basescan_receipt():
    app, _ = wire()
    requirement = required_from(call(app, "/v1/deep-scan", f"token={RUG}")[1])["accepts"][1]
    status, headers, body = call(app, "/v1/deep-scan", f"token={RUG}", {"PAYMENT-SIGNATURE": payload_for(requirement)})
    assert status == 200 and body["access"]["payment"]["explorer"].startswith("https://basescan.org/tx/")


def test_cheaper_or_redirected_payment_is_refused_before_the_facilitator():
    app, fake = wire()
    requirement = required_from(call(app, "/v1/deep-scan", f"token={RUG}")[1])["accepts"][0]
    for override in ({"amount": "1"}, {"payTo": "Attacker" + "1" * 36}):
        status, _, body = call(app, "/v1/deep-scan", f"token={RUG}", {"PAYMENT-SIGNATURE": payload_for(requirement, **override)})
        assert status == 402 and "does not match" in body["message"]
    assert not [c for c in fake.calls if c[1].endswith("/x402/verify")]


def test_invalid_payment_and_failed_settlement():
    app, _ = wire(verify=lambda b, h: {"isValid": False, "invalidReason": "invalid_exact_solana_payload_transaction"})
    requirement = required_from(call(app, "/v1/deep-scan", f"token={RUG}")[1])["accepts"][0]
    status, _, body = call(app, "/v1/deep-scan", f"token={RUG}", {"PAYMENT-SIGNATURE": payload_for(requirement)})
    assert status == 402 and "invalid_exact_solana_payload_transaction" in body["message"]

    app, _ = wire(settle=lambda b, h: {"success": False, "errorReason": "duplicate_settlement", "transaction": "", "network": x402.SOLANA_MAINNET})
    status, headers, body = call(app, "/v1/deep-scan", f"token={RUG}", {"PAYMENT-SIGNATURE": payload_for(requirement)})
    assert status == 402 and "duplicate_settlement" in body["message"] and "deep" not in body
    assert json.loads(base64.b64decode(headers["payment-response"]))["success"] is False


def test_failed_scan_is_never_settled():
    app, fake = wire()
    requirement = required_from(call(app, "/v1/deep-scan", f"token={RUG}")[1])["accepts"][0]
    fake.routes[f"/tokens/{RUG}/info"] = UpstreamError(500, "down")
    fake.routes[f"/tokens/{RUG}/pools"] = UpstreamError(500, "down")
    status, _, _ = call(app, "/v1/deep-scan", f"token={RUG}", {"PAYMENT-SIGNATURE": payload_for(requirement)})
    assert status == 502 and not [c for c in fake.calls if c[1].endswith("/x402/settle")]


def test_facilitator_down_on_verify_is_retryable():
    app, _ = wire(verify=lambda b, h: UpstreamError(500, "boom"))
    requirement = required_from(call(app, "/v1/deep-scan", f"token={RUG}")[1])["accepts"][0]
    status, _, body = call(app, "/v1/deep-scan", f"token={RUG}", {"PAYMENT-SIGNATURE": payload_for(requirement)})
    assert status == 503 and body["retryable"] is True


def test_without_cdp_keys_only_the_memo_flow_is_offered():
    app, _ = wire(cdp_api_key_id="", cdp_api_key_secret="")
    status, headers, body = call(app, "/v1/deep-scan", f"token={RUG}")
    assert status == 402 and "payment-required" not in headers and "x402" not in body and body["payment"]["memo"]


def test_solana_dropped_when_facilitator_has_no_fee_payer():
    app, fake = wire()
    fake.routes["/x402/supported"] = {"kinds": []}
    accepts = required_from(call(app, "/v1/deep-scan", f"token={RUG}")[1])["accepts"]
    assert [a["network"] for a in accepts] == ["eip155:8453"]
