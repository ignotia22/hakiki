"""Write the test vectors in spec/vectors/.

    python spec/make_vectors.py

Everything is fixed (key, times, IDs) and Ed25519 signatures are
deterministic, so running this again produces identical files. The tests
check that, so a change to the format cannot slip in unnoticed.

The key is published here on purpose. Never use it for a real log.
"""

from __future__ import annotations

import copy
import hashlib
import json
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from hakiki.checkpoint import CHECKPOINT_FIELDS
from hakiki.entry import GENESIS_HASH, canonical, entry_hash, sign_entry
from hakiki.keys import key_id
from hakiki.verify import verify

SEED_TEXT = b"hakiki test vectors: published key, never use it for real logs"
OTHER_SEED_TEXT = b"hakiki test vectors: a second published key"
LOG_ID = "00000000-0000-4000-8000-000000000001"
OUT = Path(__file__).resolve().parent / "vectors"


def test_key(text: bytes = SEED_TEXT) -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(hashlib.sha256(text).digest())


def _ts(i: int) -> str:
    return f"2026-12-01T09:00:{i:02d}.000000Z"


BODIES = [
    ("tool_call", {"tool": "send_receipt", "args": {"order_id": "A-1"}},
     {"status": "approved", "by": "jane@example.com", "standing": True}),
    ("tool_result", {"tool": "send_receipt", "call_seq": 0, "result": {"sent": "A-1"}, "ms": 3}, None),
    ("approval", {"tool": "issue_refund", "args": {"order_id": "A-1", "amount": 40}},
     {"status": "approved", "by": "refund-policy", "reason": "under the 100 limit"}),
    ("tool_call", {"tool": "issue_refund", "args": {"order_id": "A-1", "amount": 40}},
     {"status": "approved", "by": "refund-policy", "ref_seq": 2}),
    ("tool_result", {"tool": "issue_refund", "call_seq": 3, "result": "refunded 40", "ms": 12}, None),
    ("note", {"message": {"text": "café ✓ \"quoted\"\n", "ratio": 1.5, "big": 10**20,
                          "nested": {"b": 2, "a": [1, None, True, False]}}}, None),
    ("approval", {"action": "refund 950 on A-2"},
     {"status": "approved", "by": "manager@example.com", "reason": "long-standing customer"}),
]


def build_entries(key: Ed25519PrivateKey, bodies=BODIES, start_prev: str = GENESIS_HASH) -> list:
    entries, prev = [], start_prev
    kid = key_id(key.public_key())
    for seq, (type_, data, approval) in enumerate(bodies):
        entry = {
            "v": 1, "seq": seq, "ts": _ts(seq), "log_id": LOG_ID, "prev_hash": prev,
            "agent": "vector-bot", "model": "example-model-1", "actor": "spec",
            "type": type_, "data": copy.deepcopy(data), "key_id": kid,
        }
        if approval is not None:
            entry["approval"] = dict(approval)
        sign_entry(entry, key)
        prev = entry["hash"]
        entries.append(entry)
    return entries


def resign(entries: list, key: Ed25519PrivateKey) -> list:
    """Re-sign a chain from the start, as someone holding the key could."""
    out, prev = [], GENESIS_HASH
    for e in copy.deepcopy(entries):
        e.pop("hash"), e.pop("sig")
        e["prev_hash"], e["key_id"] = prev, key_id(key.public_key())
        sign_entry(e, key)
        prev = e["hash"]
        out.append(e)
    return out


def checkpoint(entry: dict, key: Ed25519PrivateKey, ts: str = "2026-12-01T09:01:00.000000Z") -> dict:
    cp = {"v": 1, "log_id": entry["log_id"], "seq": entry["seq"], "head_hash": entry["hash"],
          "count": entry["seq"] + 1, "ts": ts, "key_id": key_id(key.public_key())}
    cp["sig"] = key.sign(canonical(cp)).hex()
    assert tuple(cp) == CHECKPOINT_FIELDS
    return cp


def lines(objs: list) -> bytes:
    return b"".join(canonical(o) + b"\n" for o in objs)


def cases(key, other) -> list:
    good = build_entries(key)
    cp = checkpoint(good[4], key)
    edited = copy.deepcopy(good)
    edited[3]["data"]["args"]["amount"] = 4000
    rewritten_tail = copy.deepcopy(good)
    rewritten_tail[3]["data"]["args"]["amount"] = 4000
    rewritten = resign(rewritten_tail, key)
    forged = copy.deepcopy(good)
    forged[0]["sig"] = other.sign(forged[0]["hash"].encode("ascii")).hex()
    bad_cp = dict(cp, seq=2, count=3)
    backwards = copy.deepcopy(good)
    backwards[3]["ts"] = "2026-12-01T08:59:59.000000Z"
    backwards = resign(backwards, key)
    return [
        ("valid", good, [cp], "Every entry and the checkpoint are genuine."),
        ("valid_without_checkpoints", good, None, "The same log checked without checkpoints."),
        ("edited_entry", edited, [cp], "Entry 4's arguments were changed after signing."),
        ("reordered", [good[i] for i in (0, 1, 2, 4, 3, 5, 6)], None, "Entries 4 and 5 swapped."),
        ("deleted_middle", good[:2] + good[3:], None, "Entry 3 removed."),
        ("inserted_replay", good[:2] + [good[1]] + good[2:], None, "Entry 2 repeated as entry 3."),
        ("truncated_without_checkpoint", good[:4], None,
         "Last three entries removed. Without a checkpoint this cannot be detected: the expected verdict is INTACT."),
        ("truncated_with_checkpoint", good[:3], [cp], "Cut back to 3 entries; the checkpoint recorded 5."),
        ("rewritten_after_checkpoint", rewritten, [cp],
         "Entry 4's amount changed and the chain re-signed with the real key; "
         "entry 5 no longer matches the checkpoint."),
        ("signed_by_other_key", resign(good, other), None, "A complete, consistent log signed by a different key."),
        ("forged_signature", forged, None, "Entry 1 carries another key's signature."),
        ("tampered_checkpoint", good, [bad_cp], "The checkpoint's seq and count were changed after signing."),
        ("empty_log", [], None, "No entries at all."),
        ("clock_backwards", backwards, None, "Entry 4's time is earlier than entry 3's. A warning, not a verdict."),
    ]


def main() -> None:
    key, other = test_key(), test_key(OTHER_SEED_TEXT)
    pub_raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    (OUT / "logs").mkdir(parents=True, exist_ok=True)
    (OUT / "checkpoints").mkdir(exist_ok=True)
    files = {
        "key.json": {
            "warning": "Published test key. Never use it for a real log.",
            "seed_text": SEED_TEXT.decode(),
            "private_key_hex": hashlib.sha256(SEED_TEXT).hexdigest(),
            "public_key_hex": pub_raw.hex(),
            "public_key_pem": key.public_key().public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode(),
            "key_id": key_id(key.public_key()),
        },
        "canonical.json": [
            {"seq": e["seq"],
             "canonical_utf8": canonical({k: v for k, v in e.items() if k not in ("hash", "sig")}).decode("utf-8"),
             "hash": e["hash"], "sig": e["sig"]}
            for e in build_entries(key)
        ],
    }
    manifest = []
    for name, entries, cps, description in cases(key, other):
        (OUT / "logs" / f"{name}.jsonl").write_bytes(lines(entries))
        cps_path = None
        if cps is not None:
            cps_path = f"checkpoints/{name}.jsonl"
            (OUT / cps_path).write_bytes(lines(cps))
        result = verify(OUT / "logs" / f"{name}.jsonl", key.public_key(), OUT / cps_path if cps_path else None)
        assert all(entry_hash(e) == e["hash"] or name == "edited_entry" for e in entries)
        manifest.append({"name": name, "description": description, "log": f"logs/{name}.jsonl",
                         "checkpoints": cps_path, "expected": result.status, "warnings": result.warnings})
    files["manifest.json"] = manifest
    for name, obj in files.items():
        (OUT / name).write_bytes((json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    print(f"wrote {len(manifest)} cases to {OUT}", file=sys.stderr)


if __name__ == "__main__":
    main()
