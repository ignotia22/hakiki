# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [0.2.0] - 2026-12-09

Async agents, keys kept off the agent's machine, checkpoints sent off the
machine, and approvals linked to the calls they allow. The log format is
unchanged: logs written by 0.1.x verify with 0.2, and logs written by 0.2
verify with 0.1.x.

### Added

- **Async and streaming tools.** The decorator works on async functions,
  generators and async generators. `ledger.acall` runs async and plain
  functions, approvers may be async for async tools, and
  `arun_openai_tool_calls` and `arun_anthropic_tool_uses` are async
  versions of the integration helpers. A generator's result records the
  number of items, a SHA-256 over them and whether it stopped early.
- **Signers.** `Ledger(key=...)` accepts any object with `sign()` and
  `public_key_bytes()`, such as a KMS or HSM client or a separate signing
  process. It is checked when the ledger opens. `Ledger.public_key` gives
  the key to verify against.
- **Checkpoint hooks.** `Ledger(on_checkpoint=fn)` passes each checkpoint
  to `fn` as it is made, and `hakiki.hooks.webhook(url)` POSTs it as JSON.
  With a hook, a local checkpoints file is optional. Hooks run on a
  background thread, in order, so a slow or failing hook never holds up a
  tool call or an event loop. A failed delivery is recorded in the log.
  With `on_checkpoint_error="raise"`, the next call on the ledger also
  raises `CheckpointHookError`.
- **`ledger.close()` and `with Ledger(...) as ledger:`.** Close writes a
  final checkpoint if a checkpoint path or hook is set, waits for
  deliveries up to a timeout and returns the checkpoints that did not go.
  Writes after close raise `ValueError`. Closing twice is safe.
- **Approval linking.** `ledger.approve()` returns an `ApprovalGrant` that
  authorises later calls through `ledger.call(..., approval=grant)` or
  `with ledger.using(grant):`. Grants are single use by default, take
  `uses=N`, and can be limited to one tool with `tool=`. Reports show the
  sign-off and the call it allowed as one row.
- **Warnings.** `VerifyResult.warnings` lists timestamps that go backwards
  or cannot be read, and entries written after the last checkpoint. They
  do not change the verdict. The CLI prints them and reports list them.
- **`Ledger(verify_on_open=True)`** refuses to continue a log that does
  not verify, raising `LogVerificationError`.
- **Format specification** in `docs/FORMAT.md`, deterministic test vectors
  in `spec/vectors/` with a published test key, and a threat model in
  `docs/THREAT_MODEL.md`.

### Changed

- `ledger.call` raises `TypeError` for async functions and async
  generators: use `ledger.acall` or the decorator. Generator functions are
  now supported and no longer refused.
- A plain tool whose approver is async is blocked, with the reason
  recorded, since the decision cannot be awaited there.
- `ledger.approve()` returns an `ApprovalGrant`. It is still the entry
  dict, so code that reads it keeps working.
- The approvals table describes linked calls, streams and grants that
  were refused.

## [0.1.1] - 2026-12-03

Fixes from an outside review of 0.1.0, so that verdicts and reports never say
more than the log shows.

### Changed

- **A rewritten log now reports TAMPERED, where it used to report
  INCOMPLETE.** If a checkpoint's entry is present but is not the entry the
  checkpoint recorded, the log was rewritten after that checkpoint. A log
  that is simply shorter than a checkpoint still reports INCOMPLETE. Scripts
  that read the exit code will see `1` instead of `2` for this case.
- The verdict explanations state what was checked. INTACT now reads "Every
  entry carries a valid signature from key <fingerprint> and the chain is
  unbroken. Anyone without that key could not have edited, added, removed or
  reordered entries."
- The approvals table in reports has an Outcome column. It shows the tool
  call each approval led to and whether it succeeded or failed, that a
  rejected call was not recorded, or that no tool call was recorded after a
  hand-recorded sign-off. Before, an approval recorded with
  `ledger.approve(...)` could read as if the action had been carried out.
- `self` and `cls` are no longer captured as tool arguments, and are not
  passed to approver functions.
- Decorating a generator or async generator function raises `TypeError`, as
  async functions already did. `ledger.call` applies the same check.

### Added

- Reports show when they were generated, the Hakiki version and the SHA-256
  of the log and checkpoints files, and say that the way to confirm a report
  is to run `hakiki verify` yourself.
- `LogChangedError`: a ledger refuses to append if another writer has
  changed the file since it last wrote.
- `VerifyResult.log_sha256` and `VerifyResult.checkpoints_sha256`.
- A release workflow that publishes to PyPI with Trusted Publishing, lint
  and type checks in CI, and a seeded fuzz test of `verify` and the reports.

### Fixed

- `verify` and `hakiki report` no longer raise on hostile files: deeply
  nested JSON, malformed entries and malformed checkpoints report TAMPERED.
- Reopening a log whose last line is valid JSON but not an entry raises a
  clear `ValueError`.
- Strings with characters UTF-8 cannot encode (lone surrogates) no longer
  make logging fail after the tool has run. They are stored in
  `backslashreplace` form.
- A tool that returns an awaitable is recorded as a `tool_error` and raises
  `TypeError`. It used to be logged as finished before it had run.
- `run_openai_tool_calls` accepts empty, whitespace-only and `null`
  arguments for tools that take no parameters.
- The source archive on PyPI includes the test fixtures and examples, so its
  tests can run.

## [0.1.0] - 2026-11-27

First public release.

### Added

- `Ledger`: an append-only JSON Lines log where every entry is hash-chained
  with SHA-256 and signed with Ed25519. Writes are thread-safe and synced to
  disk.
- Checkpoints: signed records of a log's length and head hash, written by
  hand, by `hakiki checkpoint`, or automatically every N entries. `verify`
  reports INCOMPLETE when a log is shorter than, or differs from, a
  checkpoint.
- Built-in approvals: standing approvers (`approved_by=`), approver functions
  that block the tool unless they approve (`requires_approval=True`), and
  manual `ledger.approve(...)`.
- Private by default: arguments and results are stored as SHA-256 hashes plus
  a short summary. `capture="full"` stores raw values; `redact=[...]` drops
  named keys in either mode.
- `verify()`, which checks a log against a public key supplied by the caller
  and returns INTACT, TAMPERED or INCOMPLETE.
- Plain-English HTML and Markdown reports.
- `hakiki` CLI with `keygen`, `verify`, `checkpoint` and `report`. Exit codes:
  0 intact, 1 tampered, 2 incomplete, 3 usage error.
- `hakiki.integrations` helpers for OpenAI (Chat Completions and Responses)
  and Anthropic tool-use responses, with no SDK dependency.
- Type hints, with a `py.typed` marker.
- Examples: `quickstart.py`, `approvals.py`, `tamper_demo.py`.
- CI on Python 3.10 to 3.13 on Ubuntu, macOS and Windows.

[0.2.0]: https://github.com/ignotia22/hakiki/releases/tag/v0.2.0
[0.1.1]: https://github.com/ignotia22/hakiki/releases/tag/v0.1.1
[0.1.0]: https://github.com/ignotia22/hakiki/releases/tag/v0.1.0
