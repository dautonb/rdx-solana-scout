"""Just enough Solana to pay for a scan: base58, a keypair, and a signed legacy transaction that moves SPL-USDC
with a memo. Pure Python plus `cryptography` (Ed25519), so the MCP server needs no Solana SDK."""

from __future__ import annotations

import json
from pathlib import Path
from typing import List, Sequence, Tuple

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_INDEX = {c: i for i, c in enumerate(_ALPHABET)}
MEMO_PROGRAM = "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr"
TRANSFER_CHECKED = 12  # SPL Token instruction index (same in Token-2022)


def b58encode(data: bytes) -> str:
    number = int.from_bytes(data, "big")
    out = ""
    while number:
        number, rem = divmod(number, 58)
        out = _ALPHABET[rem] + out
    pad = len(data) - len(data.lstrip(b"\0"))
    return "1" * pad + out


def b58decode(text: str) -> bytes:
    number = 0
    for char in text:
        if char not in _INDEX:
            raise ValueError("invalid base58")
        number = number * 58 + _INDEX[char]
    body = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    pad = len(text) - len(text.lstrip("1"))
    return b"\0" * pad + body


def pubkey_bytes(address: str) -> bytes:
    raw = b58decode(address)
    if len(raw) != 32:
        raise ValueError("not a 32-byte Solana address")
    return raw


class Keypair:
    """An Ed25519 keypair. The secret never leaves this object; repr() does not show it."""

    def __init__(self, seed: bytes) -> None:
        if len(seed) != 32:
            raise ValueError("seed must be 32 bytes")
        self._key = Ed25519PrivateKey.from_private_bytes(seed)
        self.public = self._key.public_key().public_bytes_raw()

    @property
    def address(self) -> str:
        return b58encode(self.public)

    def sign(self, message: bytes) -> bytes:
        return self._key.sign(message)

    def __repr__(self) -> str:
        return f"Keypair({self.address})"

    @classmethod
    def from_secret(cls, secret: str) -> "Keypair":
        """Accepts a base58 secret key (Phantom export), a JSON byte array, or a path to a Solana CLI keypair file."""
        secret = secret.strip()
        if secret.startswith("["):
            raw = bytes(json.loads(secret))
        elif Path(secret).expanduser().is_file():
            raw = bytes(json.loads(Path(secret).expanduser().read_text()))
        else:
            raw = b58decode(secret)
        if len(raw) not in (32, 64):
            raise ValueError("secret key must be 32 or 64 bytes")
        pair = cls(raw[:32])
        if len(raw) == 64 and raw[32:] != pair.public:
            raise ValueError("secret key does not match its public key")
        return pair


def compact_u16(n: int) -> bytes:
    out = bytearray()
    while True:
        byte = n & 0x7F
        n >>= 7
        if n:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _message(header: Tuple[int, int, int], keys: Sequence[bytes], blockhash: bytes, instructions: Sequence[Tuple[int, List[int], bytes]]) -> bytes:
    parts = [bytes(header), compact_u16(len(keys)), *keys, blockhash, compact_u16(len(instructions))]
    for program, accounts, data in instructions:
        parts += [bytes([program]), compact_u16(len(accounts)), bytes(accounts), compact_u16(len(data)), data]
    return b"".join(parts)


def usdc_payment(
    payer: Keypair,
    *,
    source: str,
    destination: str,
    mint: str,
    token_program: str,
    amount_atomic: int,
    decimals: int,
    memo: str,
    recent_blockhash: str,
) -> Tuple[bytes, str]:
    """A signed legacy transaction: transferChecked(source -> destination) plus a memo. Returns (wire bytes, signature)."""
    if source == destination:
        raise ValueError("source and destination are the same account")
    # Account order: writable signer, writable non-signers, read-only non-signers.
    keys = [payer.public, pubkey_bytes(source), pubkey_bytes(destination), pubkey_bytes(mint), pubkey_bytes(token_program), pubkey_bytes(MEMO_PROGRAM)]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate account in payment")
    header = (1, 0, 3)
    transfer = (4, [1, 3, 2, 0], bytes([TRANSFER_CHECKED]) + int(amount_atomic).to_bytes(8, "little") + bytes([decimals]))
    note = (5, [], memo.encode("utf-8"))
    message = _message(header, keys, pubkey_bytes(recent_blockhash), [transfer, note])
    signature = payer.sign(message)
    return compact_u16(1) + signature + message, b58encode(signature)
