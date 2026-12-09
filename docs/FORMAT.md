# Hakiki log format, version 1

This document describes Hakiki's log and checkpoint files precisely enough to write an independent verifier in another language. The test vectors in [`spec/vectors/`](../spec/vectors) let you check a verifier against known answers.

The key words MUST, MUST NOT and SHOULD are used as in RFC 2119.

## 1. Files

A **log** is a UTF-8 text file. Each non-empty line holds one **entry**: a JSON object followed by a line feed (`\n`, byte `0x0A`). Lines that contain only whitespace are ignored.

A **checkpoints file** has the same layout, with one **checkpoint** per line. It may hold checkpoints for more than one log.

## 2. Canonical JSON

Hashes and signatures are computed over the **canonical form** of an object. It is the output of Python's

```python
json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
```

which means:

- **Objects:** members sorted by key, comparing keys by Unicode code point. No whitespace anywhere: `{"a":1,"b":[1,2]}`.
- **Strings:** UTF-8. Characters outside ASCII are written as themselves, not as `\u` escapes. These are escaped:
  - `"` as `\"` and `\` as `\\`
  - backspace, form feed, line feed, carriage return and tab as `\b`, `\f`, `\n`, `\r` and `\t`
  - every other character below U+0020 as `\u00XX`, with lower-case hex
  - U+007F and everything above it are written unescaped
- **Integers:** plain decimal with no exponent, of any size.
- **Floats:** Python's `repr` (the shortest form that reads back to the same value). For example `1.5`, `0.1`, `1e+16`, `1e-07`. NaN and infinity never appear: Hakiki stores them as strings. Implementations in other languages MUST reproduce this form exactly, or they will compute different hashes for entries that hold floats.
- **Literals:** `true`, `false` and `null`.

Hakiki never writes lone surrogates (U+D800 to U+DFFF). It replaces them with the six characters `\udXXX` before hashing.

## 3. Entries

Every entry has these fields:

| Field | Type | Meaning |
|---|---|---|
| `v` | integer | Format version. Always `1`. |
| `seq` | integer | Position in the log, starting at `0`. |
| `ts` | string | UTC time, ISO 8601 with microseconds and `Z`, for example `2026-12-01T09:00:00.000000Z`. Taken from the writer's clock. |
| `log_id` | string | A UUID fixed when the log is created. The same on every entry. |
| `prev_hash` | string | The previous entry's `hash`. For `seq` 0, sixty-four `0` characters. |
| `agent` | string | Free-text name of the agent. |
| `model` | string or null | Free-text model label. |
| `actor` | string or null | Free-text name of whoever ran the agent. |
| `type` | string | One of `tool_call`, `tool_result`, `tool_error`, `approval`, `note`, `checkpoint`. |
| `data` | any JSON value | Depends on `type`. See section 6. |
| `key_id` | string | Fingerprint of the signing key. See section 5. |
| `hash` | string | Lower-case hex SHA-256 over the canonical form of the entry **without** `hash` and `sig`. |
| `sig` | string | Lower-case hex Ed25519 signature (64 bytes) over the ASCII bytes of `hash`. |

An entry MAY also have `approval`, an object described in section 6.

Writers MUST NOT add other top-level fields in version 1. Verifiers MUST include any extra fields in the hash, so an added field is detected as an edit.

## 4. Checkpoints

A checkpoint records how far a log had reached. It has these fields:

| Field | Type | Meaning |
|---|---|---|
| `v` | integer | Always `1`. |
| `log_id` | string | The log it belongs to. |
| `seq` | integer | The `seq` of the log's last entry at that moment. |
| `head_hash` | string | That entry's `hash`. |
| `count` | integer | Always `seq + 1`. |
| `ts` | string | UTC time, as for entries. |
| `key_id` | string | Fingerprint of the signing key. |
| `sig` | string | Lower-case hex Ed25519 signature over the canonical form of the checkpoint **without** `sig`. |

Unlike an entry's, a checkpoint's signature covers its canonical JSON directly, not a hash.

## 5. Keys

Keys are Ed25519 (RFC 8032). `key_id` is the first 16 lower-case hex characters of the SHA-256 of the raw 32-byte public key. It is for display only. A verifier MUST check signatures against a public key supplied by the person verifying, never against a key found in the log.

## 6. Data shapes

These shapes are written by Hakiki 0.1 and 0.2. They are informative: verification never depends on them, so a verifier MUST NOT reject an entry because its `data` has an unexpected shape.

**Captured values.** Arguments and results are stored in one of two forms:
- **Hash mode** (the default): `{"sha256": <hex>, "summary": {"type": <name>, "len": <int>, "keys": [<up to 20 names>]}}`. The hash is over the canonical form of the value after redaction.
- **Full mode:** the value itself, after redaction.

| `type` | `data` fields |
|---|---|
| `tool_call` | `tool`, `args` (captured) |
| `tool_result` | `tool`, `call_seq`, `ms`, and either `result` (captured) or `stream` |
| `tool_error` | `tool`, `call_seq`, `error` (exception type), `message` (captured), `ms`, and `items` for streams |
| `approval` | Decided before a tool call: `tool`, `args`. Recorded by hand: `action`, optional `for_tool`, optional `uses` (omitted when 1). |
| `note` | `message`. A failed checkpoint hook writes `message`, `event: "checkpoint_hook_failed"`, `error` and `checkpoint_seq`. |
| `checkpoint` | `seq`, `head_hash`, `file` (name of the checkpoints file, or null) |

**Streams.** A generator tool's result has `stream`: `{"items": <count>, "items_sha256": <hex>, "stopped_early": <bool>}`. `items_sha256` is the SHA-256 of the concatenation, for each item in order, of the item's own lower-case hex SHA-256 (over its canonical form after redaction) followed by `\n`.

**The `approval` field.**
- On an `approval` entry: `{"status": "approved" | "rejected", "by": <string or null>, "reason": <string>}`.
- On a `tool_call` entry, one of:
  - `{"status": "approved", "by": ..., "standing": true}`: a standing approval.
  - `{"status": "approved", "by": ..., "ref_seq": <seq>}`: the call ran under the approval entry at `ref_seq`.

## 7. Verifying

Given a log, a public key and, optionally, a checkpoints file, a verifier MUST return exactly one of three verdicts. It MUST NOT fail with an error on any file content.

**Step 1: parse.** Each non-empty line MUST be valid UTF-8 JSON whose top level is an object. Any other line is a problem. A verifier SHOULD treat nesting it cannot parse as an invalid line.

**Step 2: check each entry.** For entry number `i` (counting parsed entries from 0), each of these is a problem:

1. any field from section 3 is missing, apart from `approval`
2. `v` is not the integer `1`
3. `seq` is not the integer `i`
4. `type` is not one of the six types
5. `log_id` differs from the previous entry's
6. `prev_hash` is not the previous entry's `hash`, or 64 zeros when `i` is 0
7. the recomputed hash differs from `hash`, or cannot be computed
8. `key_id` is not the supplied key's fingerprint
9. `sig` is not a valid signature by the supplied key over the ASCII bytes of `hash`

Booleans are not integers for rules 2 and 3.

**Step 3: check each checkpoint**, if a file was supplied. A checkpoint is a problem if:
- it does not parse,
- it lacks a field,
- its `seq` is not a non-negative integer,
- its `key_id` is not the supplied key's,
- its signature does not verify, or
- its `count` is not `seq + 1`.

Checkpoints whose `log_id` differs from the log's first entry are skipped. They may belong to other logs. Each remaining checkpoint is then compared with the log:
- If its `seq` is at or beyond the number of entries, entries are **missing**.
- If the entry at its `seq` has a different `hash`, the log was **rewritten** after the checkpoint. This is a problem.

**Step 4: decide.**
- **TAMPERED** if steps 1 to 3 found any problem.
- Otherwise **INCOMPLETE** if:
  - the log has no entries,
  - any checkpoint shows entries are missing, or
  - checkpoints were supplied, none of them belongs to this log, and the file was not empty.
- Otherwise **INTACT**.

The Hakiki command line uses exit code 0 for INTACT, 1 for TAMPERED and 2 for INCOMPLETE.

**Warnings.** A verifier SHOULD also report these, without changing the verdict:
- an entry whose `ts` cannot be read
- an entry whose `ts` is earlier than the previous readable one
- entries after the last matching checkpoint's `seq`, not counting `checkpoint` entries

## 8. What a verdict means

INTACT means every entry carries a valid signature from the supplied key and the chain is unbroken. It does not mean the log is complete or true. See [THREAT_MODEL.md](THREAT_MODEL.md) for what each verdict does and does not rule out.

## 9. Test vectors

[`spec/vectors/`](../spec/vectors) holds:

- **`key.json`:** the published test key, including the private key. Never use it for a real log.
- **`canonical.json`:** for each entry of the valid log, the exact canonical text that is hashed, the hash and the signature.
- **`manifest.json`:** test cases, each with a log, an optional checkpoints file, the expected verdict and Hakiki's warnings.

An implementation that agrees with every expected verdict in `manifest.json`, and reproduces every hash and signature in `canonical.json`, implements this format. Regenerate the vectors with `python spec/make_vectors.py`. The output is deterministic.
