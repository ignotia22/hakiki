"""Signing through an object other than a private key held by the ledger."""

import pytest
from cryptography.hazmat.primitives import serialization

from hakiki import INTACT, Ledger, generate_keypair, key_id, make_checkpoint, verify
from hakiki.checkpoint import append_checkpoint, checkpoint_problem


class RemoteSigner:
    """Stands in for a KMS, an HSM or a separate signing process."""

    def __init__(self, private_key=None):
        self._key = private_key or generate_keypair()[0]
        self.calls = 0

    def sign(self, message: bytes) -> bytes:
        self.calls += 1
        return self._key.sign(message)

    def public_key_bytes(self) -> bytes:
        return self._key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def public_key_of(signer):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    return Ed25519PublicKey.from_public_bytes(signer.public_key_bytes())


def test_ledger_signs_entries_and_checkpoints_through_a_signer(log_path, tmp_path):
    signer = RemoteSigner()
    cps = tmp_path / "cps.jsonl"
    ledger = Ledger(log_path, signer, checkpoint_every=2, checkpoint_path=cps)
    assert key_id(ledger.public_key) == key_id(public_key_of(signer))
    for i in range(4):
        ledger.note(i)
    result = verify(log_path, ledger.public_key, cps)
    assert result.status == INTACT
    assert result.checkpoints_checked == 2
    assert signer.calls >= 1 + 6 + 2  # the check on open, six entries, two checkpoints


def test_signer_that_does_not_match_its_public_key_is_refused(log_path):
    class Mismatched(RemoteSigner):
        def public_key_bytes(self):
            return RemoteSigner().public_key_bytes()

    with pytest.raises(ValueError, match="does not verify"):
        Ledger(log_path, Mismatched())
    assert not log_path.exists()


def test_signer_returning_text_is_refused(log_path):
    class Hex(RemoteSigner):
        def sign(self, message):
            return super().sign(message).hex()

    with pytest.raises(ValueError, match="does not verify"):
        Ledger(log_path, Hex())


def test_object_without_signer_methods_is_refused(log_path):
    with pytest.raises(TypeError, match="sign"):
        Ledger(log_path, object())


def test_signer_failure_writes_nothing_and_does_not_run_the_tool(log_path):
    class Flaky(RemoteSigner):
        down = False

        def sign(self, message):
            if self.down:
                raise ConnectionError("signing service unavailable")
            return super().sign(message)

    signer = Flaky()
    ledger = Ledger(log_path, signer)
    ledger.note("before")
    size = log_path.stat().st_size
    ran = []

    @ledger.tool
    def act():
        ran.append(1)

    signer.down = True
    with pytest.raises(ConnectionError):
        act()
    assert ran == [] and log_path.stat().st_size == size
    signer.down = False
    ledger.note("after")
    result = verify(log_path, ledger.public_key)
    assert result.status == INTACT
    assert [e["data"]["message"] for e in result.entries] == ["before", "after"]


def test_make_checkpoint_accepts_a_signer(log_path, tmp_path):
    signer = RemoteSigner()
    ledger = Ledger(log_path, signer)
    ledger.note("x")
    entry = verify(log_path, ledger.public_key).entries[-1]
    cp = make_checkpoint(entry["log_id"], entry["seq"], entry["hash"], signer)
    assert checkpoint_problem(cp, ledger.public_key) is None
    append_checkpoint(cp, tmp_path / "cps.jsonl")
    assert verify(log_path, ledger.public_key, tmp_path / "cps.jsonl").status == INTACT


def test_reopening_with_a_signer_for_the_same_key(keys, log_path):
    Ledger(log_path, keys[0]).note("written with the key file")
    Ledger(log_path, RemoteSigner(keys[0])).note("written through a signer")
    assert verify(log_path, keys[1]).status == INTACT
