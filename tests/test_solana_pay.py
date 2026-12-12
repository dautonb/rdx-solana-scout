import pytest
from helpers import PAYER, RECEIVER, RUG, SIG, USDC, transaction

from rugscout.solana_pay import is_valid_signature, memos, payment_reference, received_atomic, verify_payment

NOW = 1_765_530_060


def check(tx, **overrides):
    params = dict(
        signature=SIG,
        receiver=RECEIVER,
        mint=USDC,
        min_atomic=20_000,
        expected_memo=payment_reference(RUG),
        now_ts=NOW,
        max_age_seconds=900,
    )
    params.update(overrides)
    return verify_payment(tx, **params)


def test_valid_payment():
    result = check(transaction())
    assert result.ok and result.amount_atomic == 20_000 and result.payer == PAYER


def test_receiver_account_created_in_same_transaction():
    assert check(transaction(pre=None, post=20_000)).ok


def test_memo_inside_inner_instructions():
    tx = transaction(inner_memo=True)
    assert memos(tx) == [payment_reference(RUG)]
    assert check(tx).ok


def test_insufficient_amount():
    result = check(transaction(pre=1_000_000, post=1_019_999))
    assert not result.ok and "enough USDC" in result.reason


def test_payment_to_someone_else():
    result = check(transaction(receiver="Other" + "1" * 39))
    assert not result.ok and received_atomic(transaction(receiver="Other" + "1" * 39)["meta"], RECEIVER, USDC) == 0


def test_wrong_token_mint():
    assert not check(transaction(mint="Fake" + "1" * 40)).ok


def test_memo_for_another_request_is_refused():
    result = check(transaction(memo="rugscout:SomeOtherMint1111111111111111111111111"))
    assert not result.ok and "memo" in result.reason


def test_failed_transaction():
    assert not check(transaction(err={"InstructionError": [0, "Custom"]})).ok


def test_not_found_yet_is_retryable():
    result = check(None)
    assert not result.ok and result.retryable


def test_too_old():
    result = check(transaction(block_time=NOW - 901))
    assert not result.ok and "too old" in result.reason


@pytest.mark.parametrize("value, ok", [(SIG, True), ("", False), ("0" * 88, False), ("abc", False)])
def test_signature_format(value, ok):
    assert is_valid_signature(value) is ok
