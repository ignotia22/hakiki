"""Verification: check a log's hashes, chain, signatures and checkpoints."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature

from .checkpoint import checkpoint_problem, parse_checkpoints
from .entry import (
    ENTRY_TYPES,
    FORMAT_VERSION,
    GENESIS_HASH,
    REQUIRED_FIELDS,
    entry_hash,
    parse_json_line,
    sha256_hex,
)
from .keys import as_public_key, key_id

INTACT, TAMPERED, INCOMPLETE = "INTACT", "TAMPERED", "INCOMPLETE"
EXIT_CODES = {INTACT: 0, TAMPERED: 1, INCOMPLETE: 2}

EXPLANATIONS = {
    INTACT: "Every entry carries a valid signature from key {key} and the chain is unbroken. "
    "Anyone without that key could not have edited, added, removed or reordered entries.",
    TAMPERED: "This log does not verify. At least one entry or checkpoint was edited, added, "
    "removed, reordered, rewritten after a checkpoint or signed with a different key, so the "
    "log cannot be relied on.",
    INCOMPLETE: "Entries are missing. An earlier checkpoint recorded more than this log now "
    "holds. The entries that are present carry valid signatures from key {key} and the chain "
    "is unbroken.",
}


@dataclass
class VerifyResult:
    status: str
    problems: list = field(default_factory=list)
    entries: list = field(default_factory=list)
    checkpoints_checked: int = 0
    key_id: str = ""
    log_sha256: str = ""
    checkpoints_sha256: str = ""
    warnings: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == INTACT

    @property
    def exit_code(self) -> int:
        return EXIT_CODES[self.status]

    @property
    def explanation(self) -> str:
        if self.status == INCOMPLETE and not self.entries:
            return "The log contains no entries, so there is nothing to check."
        text = EXPLANATIONS[self.status].format(key=self.key_id)
        if self.status == INTACT:
            n = self.checkpoints_checked
            text += (
                f" The log matches {n} checkpoint{'s' if n != 1 else ''}."
                if n
                else " No checkpoints were checked, so entries deleted from the end "
                "would not be detected."
            )
        return text

    def __bool__(self) -> bool:
        return self.ok


def _short(value: Any) -> str:
    """A short, ASCII-only description of an untrusted value for a problem line."""
    text = ascii(value)
    return text if len(text) <= 60 else text[:57] + "..."


def parse_log(data: bytes) -> tuple[list, list]:
    """Return ``(entries, problems)`` for the bytes of a log file."""
    entries, problems = [], []
    for lineno, line in enumerate(data.splitlines(), 1):
        if not line.strip():
            continue
        try:
            obj = parse_json_line(line)
        except ValueError:
            problems.append(f"line {lineno}: not valid JSON")
            continue
        if not isinstance(obj, dict):
            problems.append(f"line {lineno}: not a log entry")
            continue
        entries.append(obj)
    return entries, problems


def read_log(path) -> tuple[list, list]:
    """Return ``(entries, problems)``. Lines that are not valid JSON become problems."""
    return parse_log(Path(path).read_bytes())


def _entry_problems(i: int, entry: dict, prev: dict | None, public_key, kid: str) -> list:
    where = f"entry {i + 1}"
    missing = [f for f in REQUIRED_FIELDS if f not in entry]
    if missing:
        return [f"{where}: missing field(s) {', '.join(missing)}"]
    out = []
    if entry["v"] != FORMAT_VERSION or isinstance(entry["v"], bool):
        out.append(f"{where}: unknown format version {_short(entry['v'])}")
    if entry["seq"] != i or isinstance(entry["seq"], bool):
        out.append(f"{where}: sequence number is {_short(entry['seq'])}, expected {i}")
    if entry["type"] not in ENTRY_TYPES:
        out.append(f"{where}: unknown entry type {_short(entry['type'])}")
    if prev is not None and entry["log_id"] != prev.get("log_id"):
        out.append(f"{where}: belongs to a different log")
    expected_prev = GENESIS_HASH if prev is None else prev.get("hash")
    if entry["prev_hash"] != expected_prev:
        out.append(f"{where}: does not link to the entry before it")
    try:
        edited = entry_hash(entry) != entry["hash"]
    except (ValueError, RecursionError):
        edited = True
    if edited:
        out.append(f"{where}: contents do not match its hash (edited)")
    if entry["key_id"] != kid:
        out.append(f"{where}: signed by a different key ({_short(entry['key_id'])})")
    else:
        try:
            public_key.verify(bytes.fromhex(entry["sig"]), str(entry["hash"]).encode("ascii"))
        except (InvalidSignature, ValueError, TypeError):
            out.append(f"{where}: signature is not valid")
    return out


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _warnings(entries: list, last_checkpoint: int | None) -> list:
    """Things worth a reader's attention that do not change the verdict."""
    out, previous = [], None
    for i, entry in enumerate(entries):
        when = _parse_time(entry.get("ts"))
        if when is None:
            out.append(f"entry {i + 1}: its time {_short(entry.get('ts'))} cannot be read")
        elif previous is not None and when < previous[1]:
            out.append(
                f"entry {i + 1}: its time is earlier than entry {previous[0] + 1}'s (the clock may have gone backwards)"
            )
        if when is not None:
            previous = (i, when)
    if last_checkpoint is not None:
        after = [e for e in entries[last_checkpoint + 1 :] if e.get("type") != "checkpoint"]
        if after:
            noun = "entry comes" if len(after) == 1 else "entries come"
            out.append(
                f"{len(after)} {noun} after the last checkpoint (entry {last_checkpoint + 1}), "
                "so deleting them would not be detected"
            )
    return out


def verify(log_path, public_key, checkpoints=None) -> VerifyResult:
    """Verify a log against a public key supplied by the caller.

    The key stored in the log is never trusted. ``checkpoints`` is an optional
    path to a checkpoints file kept somewhere the operator cannot edit.
    No file content raises: anything that cannot be checked counts as TAMPERED.
    """
    public_key = as_public_key(public_key)
    kid = key_id(public_key)
    data = Path(log_path).read_bytes()
    entries, tampered = parse_log(data)
    for i, entry in enumerate(entries):
        try:
            tampered += _entry_problems(i, entry, entries[i - 1] if i else None, public_key, kid)
        except Exception:  # fail closed: an entry that cannot be checked is not trusted
            tampered.append(f"entry {i + 1}: is malformed and could not be checked")

    incomplete: list = []
    checked, cps_sha, last_checkpoint = 0, "", None
    if not entries:
        incomplete.append("the log has no entries")
    if checkpoints is not None:
        cps_data = Path(checkpoints).read_bytes()
        cps_sha = sha256_hex(cps_data)
        log_id = entries[0].get("log_id") if entries else None
        cps = parse_checkpoints(cps_data)
        for n, cp in enumerate(cps, 1):
            try:
                why = checkpoint_problem(cp, public_key) if cp is not None else "is not valid JSON"
            except Exception:  # fail closed, as above
                why = "is malformed"
            if why:
                tampered.append(f"checkpoint {n} {why}")
                continue
            if cp["log_id"] != log_id:
                continue  # a checkpoint for another log in the same file
            checked += 1
            seq = cp["seq"]
            if seq < len(entries):
                last_checkpoint = max(seq, last_checkpoint if last_checkpoint is not None else -1)
            if seq >= len(entries):
                incomplete.append(
                    f"checkpoint {n} shows the log reached {seq + 1} entries, "
                    f"but only {len(entries)} remain"
                )
            elif entries[seq].get("hash") != cp["head_hash"]:
                tampered.append(
                    f"entry {seq + 1} is not the entry checkpoint {n} recorded: "
                    "the log was rewritten after that checkpoint"
                )
        if entries and cps and not checked and not tampered:
            incomplete.append("none of the checkpoints belong to this log (it may have been replaced)")

    status = TAMPERED if tampered else INCOMPLETE if incomplete else INTACT
    result = VerifyResult(status, tampered + incomplete, entries, checked, kid, sha256_hex(data), cps_sha)
    result.warnings = _warnings(entries, last_checkpoint)
    return result
