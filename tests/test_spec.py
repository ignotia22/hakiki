"""The format document, the test vectors and compatibility with released versions."""

import hashlib
import json
import random
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from independent_verifier import verdict
from test_hardening import _mutate_bytes, _mutate_fields

from hakiki import INTACT, Approval, ApprovalRejected, Ledger, verify
from hakiki.entry import ENTRY_TYPES, REQUIRED_FIELDS

ROOT = Path(__file__).resolve().parent.parent
VECTORS = ROOT / "spec" / "vectors"
KEY = json.loads((VECTORS / "key.json").read_text(encoding="utf-8"))
PUBLIC_RAW = bytes.fromhex(KEY["public_key_hex"])
PUBLIC = Ed25519PublicKey.from_public_bytes(PUBLIC_RAW)
CASES = json.loads((VECTORS / "manifest.json").read_text(encoding="utf-8"))


def _read(rel):
    return (VECTORS / rel).read_bytes() if rel else None


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_vectors_with_hakiki(case):
    cps = VECTORS / case["checkpoints"] if case["checkpoints"] else None
    result = verify(VECTORS / case["log"], PUBLIC, cps)
    assert result.status == case["expected"]
    assert result.warnings == case["warnings"]


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_vectors_with_the_independent_verifier(case):
    assert verdict(_read(case["log"]), PUBLIC_RAW, _read(case["checkpoints"])) == case["expected"]


def test_canonical_vectors_reproduce():
    from hakiki.entry import canonical

    for item in json.loads((VECTORS / "canonical.json").read_text(encoding="utf-8")):
        text = item["canonical_utf8"].encode("utf-8")
        assert canonical(json.loads(text)) == text
        assert hashlib.sha256(text).hexdigest() == item["hash"]
        PUBLIC.verify(bytes.fromhex(item["sig"]), item["hash"].encode("ascii"))


def test_test_key_matches_its_published_seed():
    seed = hashlib.sha256(KEY["seed_text"].encode()).digest()
    assert seed.hex() == KEY["private_key_hex"]
    assert Ed25519PrivateKey.from_private_bytes(seed).public_key() == PUBLIC


def test_vectors_are_up_to_date(tmp_path):
    """Regenerating the vectors must give identical files."""
    before = {p.relative_to(VECTORS): p.read_bytes() for p in VECTORS.rglob("*") if p.is_file()}
    subprocess.run([sys.executable, str(ROOT / "spec" / "make_vectors.py")], check=True, capture_output=True)
    after = {p.relative_to(VECTORS): p.read_bytes() for p in VECTORS.rglob("*") if p.is_file()}
    assert after == before


def test_independent_verifier_agrees_on_fuzzed_logs(tmp_path):
    ledger_key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(KEY["private_key_hex"]))
    log, cps = tmp_path / "run.jsonl", tmp_path / "cps.jsonl"
    ledger = Ledger(log, ledger_key, checkpoint_every=4, checkpoint_path=cps)
    for i in range(6):
        ledger.call("add", lambda a: a + 1, {"a": i})
        ledger.note({"step": i, "ratio": i / 3})
    original, cps_bytes = log.read_bytes(), cps.read_bytes()
    rng, mutated = random.Random(42), tmp_path / "mutated.jsonl"
    for n in range(300):
        data = (_mutate_bytes if n % 2 else _mutate_fields)(rng, original)
        mutated.write_bytes(data)
        assert verdict(data, PUBLIC_RAW, cps_bytes) == verify(mutated, PUBLIC, cps).status, f"mutation {n}"


# -- compatibility ---------------------------------------------------------


@pytest.mark.parametrize("version", ["0.1.0", "0.1.1"])
def test_logs_written_by_released_versions_still_verify(version):
    folder = Path(__file__).parent / "fixtures" / f"v{version}"
    result = verify(folder / "run.jsonl", PUBLIC, folder / "checkpoints.jsonl")
    assert result.status == INTACT, result.problems
    assert result.checkpoints_checked == 3
    log, cps = (folder / "run.jsonl").read_bytes(), (folder / "checkpoints.jsonl").read_bytes()
    assert verdict(log, PUBLIC_RAW, cps) == INTACT


def test_new_logs_use_only_the_version_1_format(tmp_path):
    """Logs written with every 0.2 feature stay readable by 0.1.1."""
    import asyncio

    key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(KEY["private_key_hex"]))
    log, cps = tmp_path / "run.jsonl", tmp_path / "cps.jsonl"

    def broken(cp):
        raise ConnectionError

    ledger = Ledger(log, key, checkpoint_every=3, checkpoint_path=cps, on_checkpoint=broken)

    @ledger.tool
    def rows():
        yield from range(3)

    @ledger.tool
    async def fetch():
        return 1

    list(rows())
    asyncio.run(fetch())
    grant = ledger.approve("refund", by="manager@example.com", tool="refund", uses=2)
    ledger.call("refund", lambda: None, approval=grant)
    with pytest.raises(ApprovalRejected):
        ledger.call("other", lambda: None, approval=grant)
    ledger.call("pay", lambda: None, requires_approval=True, approver=lambda t, a: Approval("approved", "p"))
    ledger.checkpoint()
    ledger.close()

    for line in log.read_bytes().splitlines():
        entry = json.loads(line)
        assert entry["type"] in ENTRY_TYPES
        assert set(entry) <= set(REQUIRED_FIELDS) | {"approval"}
        assert entry["v"] == 1
    assert verdict(log.read_bytes(), PUBLIC_RAW, cps.read_bytes()) == INTACT
