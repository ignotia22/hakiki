# Hakiki threat model

This document sets out who might attack a Hakiki log, what each attacker can do, and which attacks Hakiki stops. It covers version 0.2 and the format in [FORMAT.md](FORMAT.md).

## What Hakiki protects

- **The log:** the record of tool calls, results, errors, approvals and notes.
- **Checkpoints:** signed records of how far the log had reached.
- **Verdicts and reports:** what a reader concludes from the log.

The guarantee is narrow on purpose. If the log verifies as INTACT against a public key you trust, then nobody without the matching private key edited, added, removed or reordered its entries after they were written. Checkpoints extend this to entries deleted from the end, up to the latest checkpoint you hold.

## Assumptions

- **Ed25519 and SHA-256 are secure.** Hakiki uses the `cryptography` library for both.
- **The verifier has the right public key,** obtained some other way than from the log itself. Hakiki never trusts a key found in the log.
- **The verifier runs on a machine they trust.** A report is only as trustworthy as the machine that produced it.

## Attackers

| Attacker | Can | Cannot |
|---|---|---|
| **Outsider with file access** (a backup, a shared drive, a stolen copy) | Read and change the log and the checkpoints file | Sign anything |
| **Operator without the key** (runs the agent's machine, but the key is in a KMS or a separate signing process) | Change, delete or replace files on that machine. Ask the signer to sign while the agent runs, if they can reach it. | Get the private key. Sign once the signer refuses or is gone. |
| **Operator with the key** (the key is a file on the agent's machine, the 0.1 default) | Anything the key allows: forge entries, rewrite the log and its local checkpoints | Change checkpoints already stored somewhere they cannot reach |
| **Compromised agent process** | Call tools, write misleading arguments or notes, ask the signer to sign | Change what is already written without being detected, if checkpoints are held elsewhere |
| **Report editor** (anyone who handles the HTML or Markdown report) | Edit the report | Make the log match the edited report |

## What is detected

| Attack | Detected? | How |
|---|---|---|
| Edit any field of an entry | Yes | The hash no longer matches. A recomputed hash then has no valid signature. |
| Insert, remove or reorder entries in the middle | Yes | The `seq` and `prev_hash` chain breaks. |
| Replay a genuine entry | Yes | `seq` and `prev_hash` |
| Forge an entry or a signature without the key | Yes | Signature check |
| Present a log signed by a different key | Yes | `key_id` and signature check against the key the verifier supplies |
| Delete entries from the end, **no checkpoint** | **No** | What remains is a valid chain. This is the gap checkpoints close. |
| Delete entries from the end, **checkpoint held elsewhere** | Yes, back to that checkpoint: INCOMPLETE | The log is shorter than the checkpoint recorded. |
| Rewrite history with the key, **checkpoint held elsewhere** | Yes, back to that checkpoint: TAMPERED | The entry at the checkpoint's `seq` has a different hash. |
| Rewrite history with the key, **no checkpoint out of reach** | **No** | The rewritten log is a valid chain signed by the right key. |
| Edit or forge a checkpoint | Yes: TAMPERED | Checkpoints are signed. |
| Swap in another log's checkpoints | Yes: INCOMPLETE | No checkpoint matches the log's `log_id`. |
| Edit a report | Yes, by anyone who re-runs `hakiki verify` | The report shows the log file's SHA-256 and says how to confirm it. |
| A second writer forks the log | Mostly prevented | The ledger raises `LogChangedError` instead of appending. Two writes at the very same moment can still fork it, which then verifies as TAMPERED. |
| Crafted files that crash the verifier | Prevented | No file content raises. Anything unreadable is TAMPERED. This is fuzz-tested. |

## What Hakiki does not protect against

- **Lies at the moment of writing.** Hakiki records what the code passes to it. A compromised agent, or an operator who changes the code, can log false arguments, false notes or false approver names, and they will verify as INTACT.
- **Actions outside the wrapped tools.** Anything the agent does without going through `@ledger.tool`, `ledger.call` or the integrations is not recorded.
- **Time.** Timestamps come from the writer's clock. `verify` warns when they go backwards, but cannot prove when anything happened. Trusted timestamps are planned for 0.3.
- **Approver identity.** Names are strings supplied by the code. Hakiki does not authenticate approvers.
- **Confidentiality.** Hash mode keeps raw values out of the log, but a hash of a guessable value can be found by trying candidates, and summaries reveal types, lengths and top-level keys. `redact` removes dictionary keys only. Full mode stores values as given.
- **Availability.** Anyone who can write to the file can delete it. Hakiki makes damage visible; it does not prevent it.

## The signer

With a signer (0.2), the private key can live in a KMS, an HSM or a separate process that the agent's operator cannot read.

- **It stops** the key being copied, and stops anyone forging or rewriting the log after the signer refuses them or is gone.
- **It does not stop** a compromised agent process asking the signer to sign false entries while it runs. The signer signs whatever the process asks it to.

A stricter signer that refuses anything that does not extend the chain, and so would block rewrites even from the agent's own machine, is possible later.

## Checkpoints are the main defence

Most of the strong guarantees above depend on a checkpoint stored somewhere the operator cannot edit. In practice:

- send checkpoints off the machine as they are made, with `on_checkpoint` and `hakiki.hooks.webhook`
- call `ledger.close()` when a run ends, so the final checkpoint is written and sent
- or commit them to a repository the operator cannot rewrite, or email them to the client
- checkpoint often: entries after the latest checkpoint held elsewhere can be dropped without detection, and `verify` warns how many there are

### Checkpoints that are still waiting to be sent

Hooks deliver checkpoints from a background thread, so that a slow receiver never holds up the agent. This leaves a short window:

- A checkpoint that has been made but not yet delivered is **lost if the process dies**, or exits without `ledger.close()`. It is still in the local checkpoints file if one is set, but that file is within the operator's reach.
- An attacker who can kill the process, or block the network, can therefore stop recent checkpoints from leaving the machine. They cannot remove checkpoints that were already delivered.
- A failed delivery is recorded in the log, and `close()` reports checkpoints that did not go.
- `verify` still warns how many entries come after the last checkpoint it is given. If the checkpoints held elsewhere stop short of the end of the log, that warning shows the gap.

## Reporting a vulnerability

Anything that lets a changed log verify as INTACT, or a rewritten log pass a checkpoint, is in scope. See [SECURITY.md](../SECURITY.md).
