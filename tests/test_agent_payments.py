"""The agent client pays with its own keypair; the Rug-Scout server verifies that payment. End to end, offline."""

import asyncio
import base64
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from helpers import RECEIVER, RUG, RUG_POOL, FakeHTTP, pool, pools, settings, token_info

from rugscout.agent_client import PaymentRefused, RugScoutClient
from rugscout.app import create_app
from rugscout.config import USDC_MINT_MAINNET as USDC
from rugscout.service import RugScout
from rugscout.solana_tx import MEMO_PROGRAM, Keypair, b58decode, b58encode, compact_u16, usdc_payment
from test_app import call

TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
PAYER = Keypair(bytes(range(32)))
PAYER_ATA = b58encode(bytes([7] * 32))  # valid 32-byte addresses
RECEIVER_ATA = b58encode(bytes([9] * 32))
BLOCKHASH = b58encode(bytes([3] * 32))


# ------------------------------------------------------------------ an independent decoder, written from the spec
def read_compact(buf, i):
    value = shift = 0
    while True:
        byte = buf[i]; i += 1
        value |= (byte & 0x7F) << shift; shift += 7
        if not byte & 0x80:
            return value, i


def decode(wire: bytes):
    n, i = read_compact(wire, 0)
    sigs = [wire[i + 64 * k: i + 64 * (k + 1)] for k in range(n)]; i += 64 * n
    message = wire[i:]
    header = tuple(wire[i:i + 3]); i += 3
    nkeys, i = read_compact(wire, i)
    keys = [b58encode(wire[i + 32 * k: i + 32 * (k + 1)]) for k in range(nkeys)]; i += 32 * nkeys
    blockhash = b58encode(wire[i:i + 32]); i += 32
    nix, i = read_compact(wire, i)
    ixs = []
    for _ in range(nix):
        program = wire[i]; i += 1
        na, i = read_compact(wire, i); accounts = list(wire[i:i + na]); i += na
        nd, i = read_compact(wire, i); data = wire[i:i + nd]; i += nd
        ixs.append((keys[program], [keys[a] for a in accounts], data))
    assert i == len(wire)
    return sigs, message, header, keys, blockhash, ixs


def test_base58_and_compact_u16():
    assert b58decode("11111111111111111111111111111111") == bytes(32)
    assert b58encode(b58decode(TOKEN_PROGRAM)) == TOKEN_PROGRAM and len(b58decode(TOKEN_PROGRAM)) == 32
    assert b58encode(b"\0\0\x01") == "112"
    assert [compact_u16(n) for n in (0, 127, 128, 16384)] == [b"\x00", b"\x7f", b"\x80\x01", b"\x80\x80\x01"]


def test_keypair_formats_and_mismatch():
    secret64 = PAYER._key.private_bytes_raw() + PAYER.public
    assert Keypair.from_secret(b58encode(secret64)).address == PAYER.address
    assert Keypair.from_secret(json.dumps(list(secret64))).address == PAYER.address
    with pytest.raises(ValueError):
        Keypair.from_secret(b58encode(secret64[:32] + bytes(32)))
    assert "private" not in repr(PAYER) and PAYER.address in repr(PAYER)


def test_payment_transaction_is_well_formed_and_signed():
    wire, signature = usdc_payment(PAYER, source=PAYER_ATA, destination=RECEIVER_ATA, mint=USDC, token_program=TOKEN_PROGRAM,
                                   amount_atomic=20_000, decimals=6, memo=f"rugscout:{RUG}", recent_blockhash=BLOCKHASH)
    sigs, message, header, keys, blockhash, ixs = decode(wire)
    Ed25519PublicKey.from_public_bytes(PAYER.public).verify(sigs[0], message)  # raises if invalid
    assert b58encode(sigs[0]) == signature and header == (1, 0, 3) and keys[0] == PAYER.address and blockhash == BLOCKHASH
    (p1, a1, d1), (p2, a2, d2) = ixs
    assert p1 == TOKEN_PROGRAM and a1 == [PAYER_ATA, USDC, RECEIVER_ATA, PAYER.address]
    assert d1[0] == 12 and int.from_bytes(d1[1:9], "little") == 20_000 and d1[9] == 6
    assert p2 == MEMO_PROGRAM and a2 == [] and d2 == f"rugscout:{RUG}".encode()
    assert len(wire) <= 1232  # fits a Solana packet


# ------------------------------------------------------------------ a fake chain shared by the agent and the server
class Chain:
    def __init__(self):
        self.balances = {PAYER_ATA: 1_000_000, RECEIVER_ATA: 0}
        self.txs = {}

    def accounts_by_owner(self, params):
        owner = params[0]
        ata = {PAYER.address: PAYER_ATA, RECEIVER: RECEIVER_ATA}.get(owner)
        if ata is None:
            return {"value": []}
        return {"value": [{"pubkey": ata, "account": {"owner": TOKEN_PROGRAM, "data": {"parsed": {"info": {"mint": USDC, "tokenAmount": {"amount": str(self.balances[ata]), "decimals": 6}}}}}}]}

    def send(self, params):
        wire = base64.b64decode(params[0])
        sigs, message, header, keys, blockhash, ixs = decode(wire)
        Ed25519PublicKey.from_public_bytes(b58decode(keys[0])).verify(sigs[0], message)
        (_, accounts, data), (_, _, memo) = ixs
        source, mint, dest, owner = accounts
        amount = int.from_bytes(data[1:9], "little")
        pre = dict(self.balances)
        self.balances[source] -= amount; self.balances[dest] += amount
        owner_of = {PAYER_ATA: PAYER.address, RECEIVER_ATA: RECEIVER}
        bal = lambda b: [{"accountIndex": i, "mint": mint, "owner": owner_of[a], "uiTokenAmount": {"amount": str(b[a]), "decimals": 6}} for i, a in enumerate((source, dest))]
        signature = b58encode(sigs[0])
        self.txs[signature] = {
            "blockTime": 1_765_530_000, "slot": 1,
            "meta": {"err": None, "preTokenBalances": bal(pre), "postTokenBalances": bal(self.balances), "innerInstructions": []},
            "transaction": {"message": {"accountKeys": [{"pubkey": owner, "signer": True}],
                                        "instructions": [{"program": "spl-memo", "programId": MEMO_PROGRAM, "parsed": memo.decode()}]}},
        }
        return signature

    def rpc(self):
        return {
            "getTokenAccountsByOwner": self.accounts_by_owner,
            "getLatestBlockhash": lambda p: {"value": {"blockhash": BLOCKHASH}},
            "sendTransaction": self.send,
            "getTransaction": lambda p: self.txs.get(p[0]),
            "getRecentPrioritizationFees": lambda p: [],
        }


def wire_up(judge_mode=False, **client_kw):
    chain = Chain()
    fake = FakeHTTP({f"/tokens/{RUG}/info": token_info(RUG),
                     f"/tokens/{RUG}/pools": pools(pool(RUG_POOL, RUG, reserve=6000, vol=300000, created="2026-12-12T07:00:00Z"))}, chain.rpc())
    s = settings(judge_mode=judge_mode)
    app = create_app(s, RugScout(s, get_json=fake.get_json, post_json=fake.post_json, clock=lambda: 1_765_530_060))

    async def request(method, url, *, params=None, headers=None, json=None):
        if url == "https://rpc.agent":
            return 200, await fake.post_json(url, json_body=json)
        path = url.replace("https://api.rugscout", "")
        query = "&".join(f"{k}={v}" for k, v in (params or {}).items())
        status, _, body = await asyncio.to_thread(call, app, path, query, headers or {})
        return status, body

    async def no_sleep(_):
        return None

    client = RugScoutClient("https://api.rugscout", rpc_url="https://rpc.agent", request=request, sleep=no_sleep, **client_kw)
    return client, chain


def test_agent_pays_and_server_verifies():
    client, chain = wire_up(payer=PAYER)
    result = asyncio.run(client.deep_scan(RUG))
    assert result["access"]["mode"] == "paid" and result["access"]["payment"]["verified"] is True
    assert result["risk"]["tier"] in {"high", "caution", "low", "unverified"}
    assert chain.balances == {PAYER_ATA: 980_000, RECEIVER_ATA: 20_000}
    assert client.spending()["spent_usdc"] == 0.02 and len(client.payments) == 1


def test_budget_stops_spending():
    client, chain = wire_up(payer=PAYER, budget_atomic=30_000)
    asyncio.run(client.deep_scan(RUG))
    second = asyncio.run(client.deep_scan(RUG))
    assert "budget" in second["auto_pay_refused"] and chain.balances[PAYER_ATA] == 980_000


def test_price_cap_and_asset_checks():
    client = RugScoutClient("https://x", payer=PAYER, max_price_atomic=10_000)
    with pytest.raises(PaymentRefused):
        client._check({"amount_atomic": "20000", "mint": USDC, "receiver": RECEIVER, "memo": "rugscout:x"})
    client = RugScoutClient("https://x", payer=PAYER)
    with pytest.raises(PaymentRefused):
        client._check({"amount_atomic": "20000", "mint": RUG, "receiver": RECEIVER, "memo": "rugscout:x"})


def test_without_payer_returns_instructions():
    client, chain = wire_up(payer=None)
    result = asyncio.run(client.deep_scan(RUG))
    assert result["payment_required"]["memo"] == f"rugscout:{RUG}" and chain.balances[PAYER_ATA] == 1_000_000


def test_always_pay_in_judge_mode():
    client, chain = wire_up(judge_mode=True, payer=PAYER, always_pay=True)
    result = asyncio.run(client.deep_scan(RUG))
    assert result["access"]["mode"] == "paid" and chain.balances[RECEIVER_ATA] == 20_000


def test_mcp_server_lists_tools_and_scans():
    pytest.importorskip("mcp")
    from rugscout.mcp_server import create_server
    client, chain = wire_up(judge_mode=True)
    server = create_server(client)
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert names == {"scan_token", "deep_scan_token", "scout_new_pools", "track_record", "spending"}


def test_mcp_scan_tool_call():
    pytest.importorskip("mcp")
    from rugscout.mcp_server import create_server
    client, chain = wire_up(judge_mode=False, payer=PAYER)
    server = create_server(client)
    result = asyncio.run(server.call_tool("deep_scan_token", {"token": RUG}))
    text = json.dumps(result, default=lambda o: getattr(o, "model_dump", lambda: str(o))())
    assert '"tier"' in text and "paid" in text and chain.balances[RECEIVER_ATA] == 20_000
    spent = asyncio.run(server.call_tool("spending", {}))
    assert "0.02" in json.dumps(spent, default=lambda o: getattr(o, "model_dump", lambda: str(o))())
