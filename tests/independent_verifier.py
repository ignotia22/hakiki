"""A second verifier, written from docs/FORMAT.md alone.

It deliberately imports nothing from hakiki, so the tests can check that the
format document is complete and that the two implementations agree.
"""

import hashlib
import json

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

TYPES = {"tool_call", "tool_result", "tool_error", "approval", "note", "checkpoint"}
ENTRY_FIELDS = ("v", "seq", "ts", "log_id", "prev_hash", "agent", "model", "actor", "type", "data", "key_id",
                "hash", "sig")
CHECKPOINT_FIELDS = ("v", "log_id", "seq", "head_hash", "count", "ts", "key_id", "sig")


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def parse(data: bytes):
    objects, bad = [], False
    for line in data.split(b"\n"):
        if not line.strip():
            continue
        try:
            obj = json.loads(line.decode("utf-8"))
        except (ValueError, RecursionError):
            bad = True
            continue
        if isinstance(obj, dict):
            objects.append(obj)
        else:
            bad = True
    return objects, bad


def signature_ok(public_key, sig, message):
    try:
        public_key.verify(bytes.fromhex(sig), message)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def entry_ok(i, entry, prev, public_key, fingerprint):
    if any(f not in entry for f in ENTRY_FIELDS):
        return False
    if not (is_int(entry["v"]) and entry["v"] == 1 and is_int(entry["seq"]) and entry["seq"] == i):
        return False
    if not isinstance(entry["type"], str) or entry["type"] not in TYPES:
        return False
    if prev is not None and entry["log_id"] != prev.get("log_id"):
        return False
    if entry["prev_hash"] != ("0" * 64 if prev is None else prev.get("hash")):
        return False
    try:
        body = {k: v for k, v in entry.items() if k not in ("hash", "sig")}
        if hashlib.sha256(canonical(body)).hexdigest() != entry["hash"]:
            return False
        message = entry["hash"].encode("ascii")
    except (ValueError, TypeError, AttributeError, RecursionError, UnicodeEncodeError):
        return False
    return entry["key_id"] == fingerprint and signature_ok(public_key, entry["sig"], message)


def checkpoint_ok(cp, public_key, fingerprint):
    if any(f not in cp for f in CHECKPOINT_FIELDS):
        return False
    if not (is_int(cp["seq"]) and cp["seq"] >= 0) or cp["key_id"] != fingerprint:
        return False
    try:
        message = canonical({k: v for k, v in cp.items() if k != "sig"})
    except (ValueError, TypeError, RecursionError):
        return False
    return signature_ok(public_key, cp["sig"], message) and cp["count"] == cp["seq"] + 1


def verdict(log: bytes, public_key_raw: bytes, checkpoints: bytes | None = None) -> str:
    public_key = Ed25519PublicKey.from_public_bytes(public_key_raw)
    fingerprint = hashlib.sha256(public_key_raw).hexdigest()[:16]
    entries, tampered = parse(log)
    for i, entry in enumerate(entries):
        if not entry_ok(i, entry, entries[i - 1] if i else None, public_key, fingerprint):
            tampered = True
    missing = not entries
    if checkpoints is not None:
        cps, bad = parse(checkpoints)
        tampered = tampered or bad
        log_id = entries[0].get("log_id") if entries else None
        matched = 0
        for cp in cps:
            if not checkpoint_ok(cp, public_key, fingerprint):
                tampered = True
                continue
            if cp["log_id"] != log_id:
                continue
            matched += 1
            if cp["seq"] >= len(entries):
                missing = True
            elif entries[cp["seq"]].get("hash") != cp["head_hash"]:
                tampered = True
        if entries and checkpoints.strip() and not matched:
            missing = True
    return "TAMPERED" if tampered else "INCOMPLETE" if missing else "INTACT"
