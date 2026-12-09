<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/ignotia22/hakiki/main/docs/assets/hakiki-banner-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/ignotia22/hakiki/main/docs/assets/hakiki-banner-light.svg">
    <img alt="Hakiki: the tech log for AI agents" src="https://raw.githubusercontent.com/ignotia22/hakiki/main/docs/assets/hakiki-banner-light.svg" width="100%">
  </picture>
</p>

<p align="center">
  <a href="https://github.com/ignotia22/hakiki/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/ignotia22/hakiki/actions/workflows/ci.yml/badge.svg?branch=main"></a>
  <a href="https://github.com/ignotia22/hakiki/blob/main/pyproject.toml"><img alt="Python 3.10 to 3.13" src="https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-3776ab"></a>
  <a href="https://github.com/ignotia22/hakiki/blob/main/LICENSE"><img alt="Licence: Apache 2.0" src="https://img.shields.io/badge/licence-Apache%202.0-blue"></a>
  <a href="https://github.com/ignotia22/hakiki/blob/main/pyproject.toml"><img alt="Dependencies: 1" src="https://img.shields.io/badge/dependencies-1-brightgreen"></a>
  <a href="https://github.com/ignotia22/hakiki/blob/main/.github/workflows/ci.yml"><img alt="Platforms: Linux, macOS, Windows" src="https://img.shields.io/badge/platforms-Linux%20%7C%20macOS%20%7C%20Windows-lightgrey"></a>
</p>

<h3 align="center">Prove what your AI agent did, and who approved it.</h3>

<p align="center">A signed, tamper-evident log of every tool call. Two lines to add. One dependency.</p>

## See it catch tampering

```bash
git clone https://github.com/ignotia22/hakiki && cd hakiki
pip install -e .
python examples/tamper_demo.py
```

The demo records four invoice payments, takes a checkpoint after the third, then attacks the log. This is the output of one run. The key fingerprint is different every time:

```text
== 1. The untouched log
INTACT (exit code 0): Every entry carries a valid signature from key 5d61f763c864d652 and the chain is unbroken. Anyone without that key could not have edited, added, removed or reordered entries. The log matches 1 checkpoint.

== 2. One entry edited (approver changed to 'nobody')
TAMPERED (exit code 1): This log does not verify. At least one entry or checkpoint was edited, added, removed, reordered, rewritten after a checkpoint or signed with a different key, so the log cannot be relied on.
   - entry 1: contents do not match its hash (edited)

== 3. Last entries deleted, checked WITHOUT checkpoints
INTACT: Every entry carries a valid signature from key 5d61f763c864d652 and the chain is unbroken. Anyone without that key could not have edited, added, removed or reordered entries. No checkpoints were checked, so entries deleted from the end would not be detected.
   (missed: this is why checkpoints exist)

== 4. Same truncated log, checked WITH the checkpoint
INCOMPLETE (exit code 2): Entries are missing. An earlier checkpoint recorded more than this log now holds. The entries that are present carry valid signatures from key 5d61f763c864d652 and the chain is unbroken.
   - checkpoint 1 shows the log reached 6 entries, but only 4 remain
```

Case 3 is a miss. Deleting entries from the end leaves a valid chain, so a hash chain on its own cannot see it. Case 4 closes the gap: a checkpoint kept where the operator cannot edit it remembers how long the log was. If someone cuts the log back and writes different entries in their place, the checkpoint no longer matches and the verdict is TAMPERED.

## Why Hakiki

| | Ordinary application logs | Hakiki |
|---|---|---|
| Edits detectable | No | Yes. Every entry is hashed, chained to the one before and signed. |
| Deleted entries detectable | No | Yes, with checkpoints stored out of the operator's reach |
| Who approved each action | Only if you build it | Recorded in the same signed log, before the tool runs |
| Stores raw data by default | Usually | No. SHA-256 hashes and a short summary |
| Report a non-engineer can read | No | `hakiki report`, as HTML or Markdown |
| Extra services to run | None for a local file | None. A Python library and a file |
| Checked independently by a third party | No | Yes, with your public key and `hakiki verify` |

**For business owners.** `hakiki report` turns a log into one HTML page you can hand to a client, insurer or auditor. It opens with a single verdict and a sentence explaining it. Below that it lists what the agent did, who approved each action and whether the approved action was carried out, and it ends with what the report does not prove.

**For agent builders.** Create a `Ledger` and decorate your tools. There is no daemon, proxy or server to run. CI tests every push on Python 3.10 to 3.13 on Linux, macOS and Windows.

**For engineers.** The package is 2,133 lines (`wc -l src/hakiki/*.py`) and depends only on `cryptography`. It uses SHA-256, Ed25519 and canonical JSON. The test suite attacks the log with edits, deletions, reordering, insertions, forged signatures, wrong keys, truncation, rewritten history and tampered checkpoints, and a fuzz test applies 600 random mutations to a valid log. One test documents the attack it misses without a checkpoint. The format is specified in [`docs/FORMAT.md`](https://github.com/ignotia22/hakiki/blob/main/docs/FORMAT.md), with test vectors and a second verifier written from the spec alone, and [`docs/THREAT_MODEL.md`](https://github.com/ignotia22/hakiki/blob/main/docs/THREAT_MODEL.md) says which attacks it stops.

## Quickstart

```bash
pip install hakiki
hakiki keygen                      # writes hakiki.key (private) and hakiki.pub (public)
```

Add a ledger to your agent, and a decorator to each tool:

```python
from hakiki import Ledger

ledger = Ledger("run.jsonl", key="hakiki.key", agent="support-bot", model="example-model-1",
                checkpoint_every=50, checkpoint_path="checkpoints.jsonl")

@ledger.tool
def lookup_order(order_id):
    return {"order_id": order_id, "status": "shipped"}

@ledger.tool(approved_by="jane@example.com")
def send_email(to, body):
    ...
```

Anyone with the public key can then check the log and produce a report:

```bash
hakiki verify run.jsonl --pubkey hakiki.pub --checkpoints checkpoints.jsonl
hakiki report run.jsonl --pubkey hakiki.pub --checkpoints checkpoints.jsonl --format html --out report.html
```

`verify` exits with `0` for intact, `1` for tampered, `2` for incomplete and `3` for a usage error, so it slots into scripts and CI. The [`examples/`](https://github.com/ignotia22/hakiki/tree/main/examples) folder has runnable versions of everything in this README.

## Works with any model

Hakiki records tool calls, not model internals. The decorator and `ledger.call` wrap plain Python functions, so they work with any model or framework, or with none. `model` is a free-text label stored in every entry and shown in the report.

```python
ledger = Ledger("run.jsonl", key="hakiki.key", agent="triage-bot", model="my-local-model")

def lookup_order(order_id):          # a plain function, no decorator
    return {"order_id": order_id, "status": "shipped"}

ledger.call("lookup_order", lookup_order, {"order_id": "A-1001"})
```

Two helpers take a model's response, record each tool call in it, run the tool through the ledger and return the messages to send back:

```python
from hakiki.integrations import run_openai_tool_calls, run_anthropic_tool_uses

tool_messages = run_openai_tool_calls(ledger, response, {"lookup_order": lookup_order})
tool_results = run_anthropic_tool_uses(ledger, response, {"lookup_order": lookup_order})
```

`run_openai_tool_calls` handles OpenAI Chat Completions and Responses API responses. `run_anthropic_tool_uses` handles Anthropic Messages responses. Both accept SDK objects or plain dicts, and neither SDK is a dependency. Tool errors and rejected approvals are recorded and returned to the model as error results, so the agent loop keeps going.

A tool with no parameters works too: empty or `null` arguments, which several providers send, are treated as no arguments. For async agents, `arun_openai_tool_calls` and `arun_anthropic_tool_uses` do the same and accept async tools.

`run_openai_tool_calls` also accepts the raw JSON body of a chat-completions response. That is the format servers with an OpenAI-compatible API return, Ollama and vLLM among them. [`test_openai_compatible_chat_completions_json`](https://github.com/ignotia22/hakiki/blob/main/tests/test_integrations.py) checks a body in that format. The integration tests use fake responses and make no network calls. They check the format and do not run against any provider's service.

### Async and streaming tools

The decorator works on async functions, generators and async generators as well as plain functions. Use `ledger.acall` where you would use `ledger.call` in async code.

```python
@ledger.tool
async def fetch_order(order_id):
    return await orders.get(order_id)

@ledger.tool
def export_rows(query):           # a generator: logged when iteration starts
    yield from db.stream(query)
```

A generator's call is recorded when iteration starts. When it ends, the result records how many items it produced, a SHA-256 over them and whether it stopped early. An exception is recorded as an error with the item count.

## Approvals

Approvals live in the same signed log as the actions they cover. There are three ways to record one:

```python
from hakiki import Approval, ApprovalRejected

@ledger.tool(approved_by="jane@example.com")            # standing approval, recorded on every call
def send_receipt(order_id): ...

def refund_policy(tool_name, args):                     # decided before each call
    if args["amount"] <= 100:
        return Approval("approved", by="refund-policy", reason="under limit")
    return Approval("rejected", by="refund-policy", reason="needs a manager")

@ledger.tool(requires_approval=True, approver=refund_policy)
def issue_refund(order_id, amount): ...

ledger.approve("refund 950 on A-1002", by="manager@example.com")   # recorded by hand
```

With `requires_approval=True`, the tool runs only when the approver returns `Approval("approved", ...)`. A rejection, no answer, any other return value or an approver that raises all count as no. The decision is logged, the tool does not run, and `ApprovalRejected` is raised.

A sign-off recorded by hand can authorise the exact call it was for. `ledger.approve` returns a grant: pass it to `ledger.call(..., approval=grant)`, or wrap decorated tools in `with ledger.using(grant):`.

```python
grant = ledger.approve("refund 950 on A-1002", by="manager@example.com", tool="issue_refund")
with ledger.using(grant):
    issue_refund("A-1002", amount=950)
```

A grant is single use unless you pass `uses=N`, and `tool=` limits it to one tool. Using a rejection, a spent grant or a grant for another tool is blocked and recorded, and the tool does not run. An explicit grant stands in for the tool's approver.

In the report, each approval has an Outcome that says only what the log shows: the tool call it led to and whether it succeeded, or that no call was recorded. A sign-off made with `ledger.approve` and never used shows "No tool call recorded after this approval", rather than implying the action happened.

## Privacy

By default the log holds a SHA-256 hash of each set of arguments and each result, plus a summary of type, length and top-level keys. This is the real `data` field written by `lookup_order("A-1001")` in the quickstart:

```json
{"args": {"sha256": "0dd3a2b2afaa5ee2f9c3d72769d7935bc51b2a8986f94cb93097cc93dd915303",
          "summary": {"keys": ["order_id"], "len": 1, "type": "dict"}},
 "tool": "lookup_order"}
```

`A-1001` appears nowhere in the file. A test (`test_default_mode_never_stores_raw_values`) checks that for arguments, results and error messages. To store raw values, opt in. `redact` drops the named keys at any depth before anything is hashed or written, in either mode:

```python
Ledger("run.jsonl", key="hakiki.key", capture="full", redact=["password", "api_key"])
```

`redact` only removes dictionary keys. It does not search inside values. In `capture="full"` mode a secret still reaches the file if it is inside a plain string, an exception message, the `repr` of an object or a list of tuples. If a value might hold a secret, keep the default `capture="hash"`.

## Checkpoints

A checkpoint is a small signed record of how far the log had reached: `log_id`, `seq`, `head_hash`, `count` and `ts`. If the log later turns out shorter than a checkpoint recorded, `verify` reports INCOMPLETE. If the entry at that position is a different one, the log was rewritten and `verify` reports TAMPERED.

```bash
hakiki checkpoint run.jsonl --key hakiki.key --out checkpoints.jsonl
```

The ledger can also write one every N entries: `Ledger(..., checkpoint_every=50, checkpoint_path="checkpoints.jsonl")`.

A checkpoint only protects you if it is stored where the agent's operator cannot edit it. A checkpoint file on the same machine as the log can be trimmed along with it. Copy each one somewhere else as it is made:

- email it to the client
- commit it to a separate repository the operator cannot rewrite
- copy it to separate storage with versioning or write-once retention

The ledger can send each checkpoint off the machine as it is made. With a hook, a local checkpoints file is optional:

```python
from hakiki.hooks import webhook

Ledger("run.jsonl", key="hakiki.key", checkpoint_every=50,
       on_checkpoint=webhook("https://audit.example.com/checkpoints",
                             headers={"Authorization": "Bearer ..."}))
```

`on_checkpoint` takes any function that accepts the checkpoint as a dict. The hook runs on a background thread, one checkpoint at a time and in order, so a slow or failing hook never holds up a tool call or an event loop. The thread exists only while checkpoints are waiting to be sent.

If a delivery fails, the failure is recorded in the log and work continues. With `on_checkpoint_error="raise"`, the failure is still recorded, and the next call on that ledger raises `CheckpointHookError` before it writes anything or runs a tool.

Call `ledger.close()` when a run or a call ends, or use `with`:

```python
with Ledger("call-1234.jsonl", key="hakiki.key", on_checkpoint=webhook(url)) as ledger:
    ...                            # the run
# on exit: a final checkpoint is written, and close waits for deliveries
```

`close()` writes a final checkpoint if a checkpoint path or hook is set, waits up to `timeout` seconds (10 by default) for deliveries, and returns the checkpoints that did not go. After it, writes raise `ValueError`, and closing twice is safe. Long-running agents should close each ledger when its run or call ends. Without `close()`, checkpoints still waiting to be sent are lost when the process exits.

Protection reaches the latest checkpoint held somewhere safe. Entries written after it can still be dropped unnoticed, and `verify` warns how many there are.

## Keeping the key off the agent's machine

By default the ledger signs with a key file the agent's process can read. To keep the key somewhere the agent cannot copy it, pass a signer instead: any object with `sign(message) -> bytes` and `public_key_bytes() -> bytes`, such as a wrapper around a KMS, an HSM or a separate signing process.

```python
class KmsSigner:
    def sign(self, message: bytes) -> bytes: ...          # returns a 64-byte Ed25519 signature
    def public_key_bytes(self) -> bytes: ...              # the raw 32-byte public key

ledger = Ledger("run.jsonl", key=KmsSigner())
```

The ledger checks the signer when it opens, by signing a random message and verifying it against the public key the signer reports. If signing fails later, nothing is written and the tool does not run. Signatures are still Ed25519, so verification is unchanged. A signer stops the key being copied. It cannot stop a compromised agent asking the signer to sign false entries while it runs: see the [threat model](https://github.com/ignotia22/hakiki/blob/main/docs/THREAT_MODEL.md).

## Reports

```bash
hakiki report run.jsonl --pubkey hakiki.pub --checkpoints checkpoints.jsonl --format html --out report.html
hakiki report run.jsonl --pubkey hakiki.pub --format md --out report.md
```

The HTML report is one file with no JavaScript, and it prints cleanly. Its overview shows when it was generated, the Hakiki version and the SHA-256 of the log and checkpoints files. A report is a summary that anyone could edit, so the way to confirm one is to run `hakiki verify` on the log yourself and compare the file hash. This is the top of a real report, from running [`examples/approvals.py`](https://github.com/ignotia22/hakiki/blob/main/examples/approvals.py) and taking one checkpoint:

<p align="center"><img src="https://raw.githubusercontent.com/ignotia22/hakiki/main/docs/assets/report-preview.png" alt="Hakiki report: an INTACT verdict, an overview table, tool counts and an approvals table" width="720"></p>

The full report, including the timeline and the section on what it does and does not prove, is in [`examples/sample-report.html`](https://github.com/ignotia22/hakiki/blob/main/examples/sample-report.html). Download it and open it in a browser.

## How it works

Each event is one line of JSON. This is the entry behind the privacy example above:

```json
{"actor":"ops","agent":"support-bot","data":{"args":{"sha256":"0dd3a2b2...","summary":{"keys":["order_id"],"len":1,"type":"dict"}},"tool":"lookup_order"},"hash":"b93c4838c7b86a8f...","key_id":"4f9d68b887ebdabd","log_id":"08c57a4d-a538-4a61-8e13-641505ce81aa","model":"example-model-1","prev_hash":"0000000000000000...","seq":0,"sig":"89e9b4a8776c0861...","ts":"2026-11-24T19:54:31.483524Z","type":"tool_call","v":1}
```

- **Types.** `tool_call`, `tool_result`, `tool_error`, `approval`, `note` and `checkpoint`. An `approval` field is added when one applies.
- **Hash.** SHA-256 over the entry's canonical JSON without `hash` and `sig`: `json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")`.
- **Chain.** `prev_hash` is the previous entry's `hash`. The first entry uses 64 zeros.
- **Signature.** `sig` is Ed25519 over the hex `hash`. `key_id` is a 16-character fingerprint of the public key, for display only.
- **Verification.** `verify` checks `seq`, `prev_hash`, `hash` and `sig` for every entry against the public key you pass in. It never trusts a key stored in the log. Checkpoints are signed over their own canonical JSON and checked the same way.
- **Verdict.** TAMPERED if any entry or checkpoint fails, or if a checkpoint's entry exists but is not the one it recorded. Otherwise INCOMPLETE if the log is empty or shorter than a checkpoint recorded. Otherwise INTACT. No file content makes `verify` or `report` raise: anything that cannot be checked counts as TAMPERED.
- **Warnings.** `verify` also reports things that do not change the verdict: a timestamp earlier than the one before it, a timestamp that cannot be read, and entries written after the last checkpoint. The CLI prints them and reports list them.
- **Writes.** Appends happen under a lock and are flushed and synced to disk before the call returns. Before each append the ledger checks that the file is the size it left it, and raises `LogChangedError` if something else has written to it. Reopening a log continues its chain. `Ledger(..., verify_on_open=True)` verifies the existing log, with its checkpoints file if there is one, and refuses to continue one that is not INTACT.

The full format, precise enough to write a verifier in another language, is in [`docs/FORMAT.md`](https://github.com/ignotia22/hakiki/blob/main/docs/FORMAT.md). The core lives in [`ledger.py`](https://github.com/ignotia22/hakiki/blob/main/src/hakiki/ledger.py), [`verify.py`](https://github.com/ignotia22/hakiki/blob/main/src/hakiki/verify.py), [`checkpoint.py`](https://github.com/ignotia22/hakiki/blob/main/src/hakiki/checkpoint.py) and [`entry.py`](https://github.com/ignotia22/hakiki/blob/main/src/hakiki/entry.py).

## Limitations

Hakiki shows that a log was not changed by anyone without the signing key after it was written. It does not show that the log is complete or true.

- **No checkpoint, no truncation detection.** Without a checkpoint kept out of the operator's reach, entries deleted from the end go unnoticed.
- **The key holder can rewrite history.** With a key file, whoever controls the agent's machine can forge new entries, or rewrite the log back to the latest checkpoint they cannot reach. A signer keeps the key off the machine, but a compromised agent can still have false entries signed while it runs.
- **It only sees what it wraps.** Actions taken outside `@ledger.tool`, `ledger.call` or the integrations are not recorded.
- **Timestamps come from the local clock** and are not independently certified. `verify` warns when they go backwards, but cannot prove when anything happened.
- **Hashes are not encryption.** A hash of a guessable value, such as "yes", a small amount or an email address from a known list, can be found by trying candidates. Summaries reveal types, lengths and top-level dictionary keys. Redacted keys are dropped before hashing, so the hash does not cover them.
- **Approvers are not authenticated.** Names, reasons and notes are stored as your code supplies them.
- **Checkpoints are sent in the background.** A checkpoint that is still waiting for the hook is lost if the process dies or exits without `ledger.close()`. The local checkpoints file, if you set one, is written before the tool call returns. `verify` warns about entries after the last checkpoint it is given.
- **Log writes are synchronous.** Each entry is written and synced to disk on the calling thread, which normally takes a millisecond or two. Only hook delivery is moved to the background.
- **One writer per log file.** Threads sharing one `Ledger` are safe. A second `Ledger` on the same file, in the same process or another, gets `LogChangedError` on its next write once the first has written. Two writers that append at the very same moment can still each add one entry before both are stopped, and that log then reports TAMPERED.
- **Streams are recorded by count and hash.** A generator's items are not captured one by one, even in full mode. A plain (non-generator) function that returns a generator object is logged as finished before the generator runs. A plain function that returns an awaitable is recorded as an error: use an async tool or `ledger.acall`.
- **Grants live in memory.** A grant from `ledger.approve` can only be used by the same `Ledger` object that recorded it.
- **`redact` only removes dictionary keys.** See Privacy above.
- **Values that are not JSON** are captured with `repr()`, so their hashes may not be reproducible elsewhere. The `self` and `cls` arguments of methods are left out for that reason.
- **Characters UTF-8 cannot encode** (lone surrogates, which a bad escape in model output can produce) are stored in Python's `backslashreplace` form, for example the six characters `\ud800`. Hashes are taken over that form, so they stay reproducible.
- **Reopening a log does not verify it by default.** `Ledger` reads only the last line unless you pass `verify_on_open=True`, because verifying reads the whole file.
- **A crash mid-write** can leave a partial last line. `verify` then reports TAMPERED, and the ledger refuses to append.

## When Hakiki isn't the right tool

Hakiki is a tamper-evident record and nothing more. If you need to replay agent runs, diff behaviour between versions, enforce policy through a proxy or browse traces in a dashboard, use a fuller observability or governance platform. Hakiki can run alongside it when you also want a signed record that a third party can check.

## Roadmap

- **0.2.1:** a LangChain adapter, installed with `pip install hakiki[langchain]`
- **0.3:** RFC 3161 trusted timestamps for entries and checkpoints, installed with `pip install hakiki[timestamps]`
- **Later:**
  - adapters for CrewAI and MCP
  - a signer that refuses anything that does not extend the chain
  - EU AI Act and ISO 42001 mapping in reports
  - a hosted checkpoint service

The base install stays at one dependency. Optional features come as extras.

## Contributing

See [CONTRIBUTING.md](https://github.com/ignotia22/hakiki/blob/main/CONTRIBUTING.md) for how to run the tests and what changes fit.

## Security

Report vulnerabilities privately, as described in [SECURITY.md](https://github.com/ignotia22/hakiki/blob/main/SECURITY.md).

## Licence

[Apache License 2.0](https://github.com/ignotia22/hakiki/blob/main/LICENSE).

---

<p align="center">Built by David Gitau · <a href="https://hillframe.co.uk">HillFrame</a></p>
