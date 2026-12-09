"""The Ledger: records tool calls, results and approvals as signed log entries."""

from __future__ import annotations

import collections
import contextlib
import contextvars
import functools
import hashlib
import inspect
import math
import os
import threading
import time
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .checkpoint import append_checkpoint, make_checkpoint
from .entry import (
    FORMAT_VERSION,
    GENESIS_HASH,
    canonical,
    parse_json_line,
    safe_text,
    sha256_hex,
    sign_entry,
    utc_now,
)
from .hooks import CheckpointHookError
from .keys import as_signer, key_id, signer_public_key
from .verify import INTACT, verify

_MAX_DEPTH = 32


@dataclass(frozen=True)
class Approval:
    """A decision returned by an approver: ``status`` is "approved" or "rejected"."""

    status: str
    by: str | None = None
    reason: str = ""

    def __post_init__(self):
        if self.status not in ("approved", "rejected"):
            raise ValueError('Approval status must be "approved" or "rejected"')


class ApprovalRejected(Exception):
    """Raised when a tool that requires approval was rejected or not approved."""

    def __init__(self, tool: str, approval: Approval | None = None):
        self.tool = tool
        self.approval = approval
        if approval is None:
            detail = "no approval was given"
        else:
            detail = f"rejected by {approval.by or 'unknown'}"
            if approval.reason:
                detail += f": {approval.reason}"
        super().__init__(f"tool {tool!r} did not run: {detail}")


class ApprovalGrant(dict):
    """The approval entry returned by :meth:`Ledger.approve`.

    It is still the entry dict, as in 0.1, and can also authorise later tool
    calls: pass it as ``approval=`` to :meth:`Ledger.call` or use
    :meth:`Ledger.using`. The calls record which approval they ran under.
    """

    seq: int
    status: str
    by: str
    tool: str | None
    uses_left: int
    ledger: Ledger


_ACTIVE_GRANT: contextvars.ContextVar[ApprovalGrant | None] = contextvars.ContextVar("hakiki_grant", default=None)


class LogVerificationError(ValueError):
    """Raised by ``Ledger(verify_on_open=True)`` when the existing log does not verify."""

    def __init__(self, result):
        self.result = result
        detail = f": {result.problems[0]}" if result.problems else ""
        super().__init__(f"the existing log is {result.status}{detail}; refusing to continue it")


class LogChangedError(RuntimeError):
    """Raised when the log file was changed by something other than this Ledger."""


class AwaitableReturned(TypeError):
    """Raised when a tool returns an awaitable, which this version cannot record."""


class Ledger:
    """Append-only, signed, hash-chained log of what an agent did.

    Two lines to add::

        ledger = Ledger("run.jsonl", key="hakiki.key", agent="my-agent", model="model-name")

        @ledger.tool
        def search(query): ...
    """

    def __init__(
        self,
        path,
        key,
        *,
        agent: str = "agent",
        model: str | None = None,
        actor: str | None = None,
        capture: str = "hash",
        redact: Iterable[str] = (),
        checkpoint_every: int | None = None,
        checkpoint_path=None,
        on_checkpoint: Callable[[dict], Any] | None = None,
        on_checkpoint_error: str = "record",
        verify_on_open: bool = False,
    ):
        if capture not in ("hash", "full"):
            raise ValueError('capture must be "hash" or "full"')
        if checkpoint_every is not None:
            if checkpoint_every < 1:
                raise ValueError("checkpoint_every must be a positive integer")
            if checkpoint_path is None and on_checkpoint is None:
                raise ValueError("checkpoint_every needs a checkpoint_path or on_checkpoint")
        if on_checkpoint is not None and not callable(on_checkpoint):
            raise TypeError("on_checkpoint must be a function that takes a checkpoint dict")
        if on_checkpoint_error not in ("record", "raise"):
            raise ValueError('on_checkpoint_error must be "record" or "raise"')
        self.on_checkpoint, self.on_checkpoint_error = on_checkpoint, on_checkpoint_error
        self.path = Path(path)
        self._key = as_signer(key)
        self.public_key = signer_public_key(self._key)
        self.key_id = key_id(self.public_key)
        self.agent, self.model, self.actor = agent, model, actor
        self.capture = capture
        self.redact = {str(k).lower() for k in redact}
        self.checkpoint_every = checkpoint_every
        self.checkpoint_path = Path(checkpoint_path) if checkpoint_path is not None else None
        self._lock = threading.RLock()
        self._since_checkpoint = 0
        self._checkpointed_seq = -1  # the last entry covered by a checkpoint, or the checkpoint entry itself
        self._closed = False
        # Checkpoints waiting for the hook, delivered in order by a background worker.
        self._delivery_lock = threading.Lock()
        self._pending: collections.deque = collections.deque()
        self._worker: threading.Thread | None = None
        self._undelivered: list = []
        self._hook_errors: list = []

        if verify_on_open and _file_size(self.path) > 0:
            self._verify_existing()
        last = _last_entry(self.path)
        self._size = _file_size(self.path)
        if last is None:
            self.log_id, self._seq, self._head = str(uuid.uuid4()), -1, GENESIS_HASH
        else:
            if last.get("key_id") != self.key_id:
                raise ValueError(f"{self.path} was written with a different key")
            self.log_id, self._seq, self._head = last["log_id"], last["seq"], last["hash"]

    def _verify_existing(self) -> None:
        cps = self.checkpoint_path if self.checkpoint_path is not None and self.checkpoint_path.exists() else None
        result = verify(self.path, self.public_key, cps)
        if result.status != INTACT:
            raise LogVerificationError(result)

    # -- writing ---------------------------------------------------------

    def _check_unchanged(self) -> None:
        """Refuse to write if the file is not as this ledger left it."""
        if _file_size(self.path) != self._size:
            raise LogChangedError(
                f"{self.path} was changed by another writer since this ledger last wrote to it; "
                "refusing to append. Use one Ledger per log file."
            )

    def _in_worker(self) -> bool:
        return threading.current_thread() is self._worker

    def _check_usable(self) -> None:
        """Called at the start of each public write: refuse a closed ledger, surface hook failures."""
        if self._in_worker():
            return
        if self._closed:
            raise ValueError("this ledger is closed")
        if self._hook_errors:
            exc = self._hook_errors.pop(0)
            raise CheckpointHookError(f"a checkpoint could not be delivered: {type(exc).__name__}") from exc

    def _append(self, type_: str, data: Any, approval: dict | None = None, *, count: bool = True) -> dict:
        with self._lock:
            if self._closed and not self._in_worker():
                raise ValueError("this ledger is closed")
            self._check_unchanged()
            entry: dict = {
                "v": FORMAT_VERSION,
                "seq": self._seq + 1,
                "ts": utc_now(),
                "log_id": self.log_id,
                "prev_hash": self._head,
                "agent": self.agent,
                "model": self.model,
                "actor": self.actor,
                "type": type_,
                "data": data,
                "key_id": self.key_id,
            }
            if approval is not None:
                entry["approval"] = approval
            try:
                sign_entry(entry, self._key)
            except UnicodeEncodeError:  # a lone surrogate in a name, reason or label
                entry = _clean(entry, set())
                sign_entry(entry, self._key)
            line = canonical(entry) + b"\n"
            with open(self.path, "ab") as f:
                f.write(line)
                f.flush()
                os.fsync(f.fileno())
            self._size += len(line)
            self._seq, self._head = entry["seq"], entry["hash"]
            if count and type_ != "checkpoint" and self.checkpoint_every and not self._in_worker():
                self._since_checkpoint += 1
                if self._since_checkpoint >= self.checkpoint_every:
                    self.checkpoint()
            return entry

    def note(self, message: Any) -> dict:
        """Record a free-form note. Notes are stored as given (they are not hashed)."""
        self._check_usable()
        return self._append("note", {"message": _clean(message, self.redact)})

    def approve(
        self,
        action: str,
        by: str,
        *,
        status: str = "approved",
        reason: str = "",
        tool: str | None = None,
        uses: int = 1,
    ) -> ApprovalGrant:
        """Record a human approval (or rejection) made outside a tool call.

        The returned grant can authorise up to ``uses`` later tool calls, of
        ``tool`` only if it is given. See :meth:`using`.
        """
        self._check_usable()
        if not isinstance(uses, int) or isinstance(uses, bool) or uses < 1:
            raise ValueError("uses must be a positive integer")
        decision = Approval(status=status, by=by, reason=reason)
        data: dict = {"action": action}
        if tool is not None:
            data["for_tool"] = tool
        if uses != 1:  # single use is the default, so 0.1-style entries stay unchanged
            data["uses"] = uses
        entry = self._append(
            "approval",
            data,
            approval={"status": decision.status, "by": decision.by, "reason": decision.reason},
        )
        grant = ApprovalGrant(entry)
        grant.seq, grant.status, grant.by, grant.tool = entry["seq"], decision.status, by, tool
        grant.uses_left, grant.ledger = uses, self
        return grant

    @contextlib.contextmanager
    def using(self, grant: ApprovalGrant):
        """Run the tool calls inside the ``with`` block under ``grant``."""
        self._check_grant(grant)
        token = _ACTIVE_GRANT.set(grant)
        try:
            yield grant
        finally:
            _ACTIVE_GRANT.reset(token)

    def _check_grant(self, grant: Any) -> None:
        if not isinstance(grant, ApprovalGrant):
            raise TypeError("approval must be the grant returned by ledger.approve()")
        if grant.ledger is not self:
            raise ValueError("this approval was recorded in another log")

    def _current_grant(self, explicit: ApprovalGrant | None) -> ApprovalGrant | None:
        if explicit is not None:
            self._check_grant(explicit)
            return explicit
        grant = _ACTIVE_GRANT.get()
        return grant if grant is not None and grant.ledger is self else None

    def _use_grant(self, tool_name: str, args: dict, grant: ApprovalGrant) -> dict:
        """Spend one use of ``grant`` on this call, or record why it cannot be used."""
        with self._lock:
            where = f"the approval at entry {grant.seq + 1}"
            if grant.status != "approved":
                reason = f"{where} is a rejection"
            elif grant.tool is not None and grant.tool != tool_name:
                reason = f"{where} is for {grant.tool}"
            elif grant.uses_left < 1:
                reason = f"{where} has already been used"
            else:
                grant.uses_left -= 1
                return {"status": "approved", "by": grant.by, "ref_seq": grant.seq}
            refusal = Approval("rejected", by=grant.by, reason=reason)
            self._append(
                "approval",
                {"tool": tool_name, "args": self._capture(args)},
                approval={"status": "rejected", "by": grant.by, "reason": reason},
            )
            raise ApprovalRejected(tool_name, refusal)

    def checkpoint(self, path=None) -> dict:
        """Write a signed checkpoint of the current head and queue it for the hook, if any.

        The hook runs on a background thread, so this returns without waiting for it.
        """
        self._check_usable()
        return self._checkpoint(path)

    def _checkpoint(self, path=None) -> dict:
        path = Path(path) if path is not None else self.checkpoint_path
        if path is None and self.on_checkpoint is None:
            raise ValueError("no checkpoint path or hook: pass a path here, or checkpoint_path or on_checkpoint")
        with self._lock:
            self._check_unchanged()
            if self._seq < 0:
                raise ValueError("cannot checkpoint an empty log")
            cp = make_checkpoint(self.log_id, self._seq, self._head, self._key)
            if path is not None:
                append_checkpoint(cp, path)
            self._since_checkpoint = 0
            self._append(
                "checkpoint",
                {"seq": cp["seq"], "head_hash": cp["head_hash"], "file": path.name if path else None},
            )
            self._checkpointed_seq = self._seq
            if self.on_checkpoint is not None:
                self._enqueue(cp)
            return cp

    # -- checkpoint delivery ----------------------------------------------
    # The hook never runs on the caller's thread: a slow or failing hook must
    # not hold up a tool call or an event loop. A daemon worker delivers the
    # queue in order and exits as soon as it is empty.

    def _enqueue(self, cp: dict) -> None:
        with self._delivery_lock:
            self._pending.append(cp)
            if self._worker is None:
                self._worker = threading.Thread(target=self._deliver, name="hakiki-checkpoints", daemon=True)
                self._worker.start()

    def _deliver(self) -> None:
        while True:
            with self._delivery_lock:
                if not self._pending:
                    self._worker = None
                    return
                cp = self._pending[0]
            try:
                self.on_checkpoint(dict(cp))  # type: ignore[misc]
            except Exception as exc:
                self._delivery_failed(cp, exc)
            with self._delivery_lock:
                self._pending.popleft()

    def _delivery_failed(self, cp: dict, exc: Exception) -> None:
        failure = {
            "message": "checkpoint hook failed",
            "event": "checkpoint_hook_failed",
            "error": type(exc).__name__,  # not the message, which may hold a URL or token
            "checkpoint_seq": cp["seq"],
        }
        with self._lock:
            self._undelivered.append(cp)
            if self.on_checkpoint_error == "raise":
                self._hook_errors.append(exc)
            try:
                self._append("note", failure, count=False)
            except Exception as write_error:  # the log itself cannot be written: keep the failure for close()
                self._hook_errors.append(write_error)

    def close(self, timeout: float = 10.0) -> list:
        """Finish the log: write a final checkpoint and wait for checkpoints to be delivered.

        A final checkpoint is written if a checkpoint path or hook is set and
        entries were written since the last one. Then this waits up to
        ``timeout`` seconds for the hook to receive every queued checkpoint and
        returns the checkpoints that did not go, an empty list when all went.
        With ``on_checkpoint_error="raise"`` it raises instead. After close,
        writes raise ``ValueError``. Closing twice is safe.
        """
        with self._lock:
            if self._closed:
                return list(self._undelivered)
            has_target = self.checkpoint_path is not None or self.on_checkpoint is not None
            try:
                if has_target and self._seq > self._checkpointed_seq:
                    self._checkpoint()
            finally:
                self._closed = True
        worker = self._worker
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout)
        with self._delivery_lock:
            waiting = list(self._pending)
        with self._lock:
            self._undelivered.extend(cp for cp in waiting if cp not in self._undelivered)
            undelivered, errors = list(self._undelivered), list(self._hook_errors)
            self._hook_errors.clear()
        if undelivered and (self.on_checkpoint_error == "raise" or errors):
            cause = errors[0] if errors else None
            raise CheckpointHookError(f"{len(undelivered)} checkpoint(s) could not be delivered") from cause
        return undelivered

    def __enter__(self) -> Ledger:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is None:
            self.close()
            return
        with contextlib.suppress(Exception):  # never hide the exception that ended the block
            self.close()

    # -- tools -----------------------------------------------------------

    def tool(
        self,
        fn: Callable | None = None,
        *,
        name: str | None = None,
        approved_by: str | None = None,
        requires_approval: bool = False,
        approver: Callable | None = None,
    ):
        """Decorator that records each call of a tool, its result and its approval.

        Works on plain functions, async functions, generators and async generators.
        """
        _check_approval_options(approved_by, requires_approval, approver)
        opts = (approved_by, requires_approval, approver)

        def decorate(f):
            sig, tool_name, kind = inspect.signature(f), name or f.__name__, _kind(f)

            def make(args, kwargs):
                return lambda: f(*args, **kwargs)

            wrapper: Callable
            if kind == "async":

                async def wrapper(*args, **kwargs):
                    grant = self._current_grant(None)
                    return await self._arun(tool_name, make(args, kwargs), _bind(sig, args, kwargs), opts, grant)

            elif kind == "gen":

                def wrapper(*args, **kwargs):
                    grant = self._current_grant(None)  # taken now, not when iteration starts
                    return self._run_gen(tool_name, make(args, kwargs), _bind(sig, args, kwargs), opts, grant)

            elif kind == "agen":

                def wrapper(*args, **kwargs):
                    grant = self._current_grant(None)
                    return self._run_agen(tool_name, make(args, kwargs), _bind(sig, args, kwargs), opts, grant)

            else:

                def wrapper(*args, **kwargs):
                    grant = self._current_grant(None)
                    return self._run(tool_name, make(args, kwargs), _bind(sig, args, kwargs), opts, grant)

            wrapper = functools.wraps(f)(wrapper)
            wrapper.__hakiki_ledger__ = self  # type: ignore[attr-defined]  # marks wrapped tools
            return wrapper

        return decorate(fn) if fn is not None else decorate

    def call(
        self,
        tool_name: str,
        fn: Callable,
        args: dict | None = None,
        *,
        approved_by: str | None = None,
        requires_approval: bool = False,
        approver: Callable | None = None,
        approval: ApprovalGrant | None = None,
    ):
        """Run ``fn(**args)`` through the ledger without decorating it.

        A generator function returns a generator that records as it is consumed.
        Use :meth:`acall` for async functions.
        """
        _check_approval_options(approved_by, requires_approval, approver)
        kind, args = _kind(fn), dict(args or {})
        if kind in ("async", "agen"):
            raise TypeError("ledger.call is synchronous: use ledger.acall or the @ledger.tool decorator")
        opts, grant = (approved_by, requires_approval, approver), self._current_grant(approval)
        if kind == "gen":
            return self._run_gen(tool_name, lambda: fn(**args), args, opts, grant)
        return self._run(tool_name, lambda: fn(**args), args, opts, grant)

    async def acall(
        self,
        tool_name: str,
        fn: Callable,
        args: dict | None = None,
        *,
        approved_by: str | None = None,
        requires_approval: bool = False,
        approver: Callable | None = None,
        approval: ApprovalGrant | None = None,
    ):
        """Async version of :meth:`call`. ``fn`` may be async or not; approvers may be async."""
        _check_approval_options(approved_by, requires_approval, approver)
        if _kind(fn) in ("gen", "agen"):
            raise TypeError("use the @ledger.tool decorator for generator tools")
        args, grant = dict(args or {}), self._current_grant(approval)
        return await self._arun(tool_name, lambda: fn(**args), args, (approved_by, requires_approval, approver), grant)

    # Each kind of tool goes through the same steps: authorise, log the call,
    # run it, then log the result or the error.

    def _run(self, tool_name, invoke, args, opts, grant=None):
        call = self._log_call(tool_name, args, self._authorise(tool_name, args, opts, grant))
        start = time.perf_counter()
        try:
            result = invoke()
            if inspect.isawaitable(result):
                _discard(result)  # the work never started
                raise AwaitableReturned(
                    f"tool {tool_name!r} returned an awaitable; use an async tool or ledger.acall"
                )
        except Exception as exc:
            self._log_error(tool_name, call, exc, start)
            raise
        self._log_result(tool_name, call, {"result": self._capture(result)}, start)
        return result

    async def _arun(self, tool_name, invoke, args, opts, grant=None):
        call = self._log_call(tool_name, args, await self._aauthorise(tool_name, args, opts, grant))
        start = time.perf_counter()
        try:
            result = invoke()
            if inspect.isawaitable(result):
                result = await result
        except Exception as exc:
            self._log_error(tool_name, call, exc, start)
            raise
        self._log_result(tool_name, call, {"result": self._capture(result)}, start)
        return result

    def _run_gen(self, tool_name, invoke, args, opts, grant=None):
        """Generator that records the call when iteration starts and the outcome when it ends."""
        call = self._log_call(tool_name, args, self._authorise(tool_name, args, opts, grant))
        start, digest, count = time.perf_counter(), hashlib.sha256(), 0
        try:
            gen = invoke()
            value = next(gen)
            while True:
                count += 1
                digest.update(self._item_digest(value))
                try:
                    sent = yield value
                except GeneratorExit:
                    gen.close()
                    raise
                except BaseException as exc:  # forwarded by gen.throw()
                    value = gen.throw(exc)
                else:
                    value = gen.send(sent)
        except StopIteration as stop:
            self._log_stream(tool_name, call, count, digest, False, start)
            return stop.value
        except GeneratorExit:
            self._log_stream(tool_name, call, count, digest, True, start)
            raise
        except Exception as exc:
            self._log_error(tool_name, call, exc, start, items=count)
            raise

    async def _run_agen(self, tool_name, invoke, args, opts, grant=None):
        """Async version of :meth:`_run_gen`."""
        call = self._log_call(tool_name, args, await self._aauthorise(tool_name, args, opts, grant))
        start, digest, count = time.perf_counter(), hashlib.sha256(), 0
        try:
            agen = invoke()
            value = await agen.__anext__()
            while True:
                count += 1
                digest.update(self._item_digest(value))
                try:
                    sent = yield value
                except GeneratorExit:
                    await agen.aclose()
                    raise
                except BaseException as exc:  # forwarded by athrow()
                    value = await agen.athrow(exc)
                else:
                    value = await agen.asend(sent)
        except StopAsyncIteration:
            self._log_stream(tool_name, call, count, digest, False, start)
        except GeneratorExit:
            self._log_stream(tool_name, call, count, digest, True, start)
            raise
        except Exception as exc:
            self._log_error(tool_name, call, exc, start, items=count)
            raise

    def _authorise(self, tool_name, args, opts, grant=None) -> dict | None:
        """Ask the approver, record its decision and return the call's approval field.

        An explicit grant from :meth:`approve` stands in for the approver.
        """
        self._check_usable()
        if grant is not None:
            return self._use_grant(tool_name, args, grant)
        approved_by, requires_approval, approver = opts
        if not requires_approval:
            return {"status": "approved", "by": approved_by, "standing": True} if approved_by else None
        try:
            decision = approver(tool_name, dict(args))
        except Exception as exc:  # an approver that crashes is a "no"
            return self._decide(tool_name, args, None, exc)
        if inspect.isawaitable(decision):
            _discard(decision)
            return self._decide(tool_name, args, None, None, "approver is async; use an async tool or ledger.acall")
        return self._decide(tool_name, args, decision, None)

    async def _aauthorise(self, tool_name, args, opts, grant=None) -> dict | None:
        self._check_usable()
        if grant is not None:
            return self._use_grant(tool_name, args, grant)
        approved_by, requires_approval, approver = opts
        if not requires_approval:
            return {"status": "approved", "by": approved_by, "standing": True} if approved_by else None
        try:
            decision = approver(tool_name, dict(args))
            if inspect.isawaitable(decision):
                decision = await decision
        except Exception as exc:
            return self._decide(tool_name, args, None, exc)
        return self._decide(tool_name, args, decision, None)

    def _decide(self, tool_name, args, decision, error, reason=None) -> dict:
        data = {"tool": tool_name, "args": self._capture(args)}
        if isinstance(decision, Approval) and decision.status == "approved":
            rec = self._append(
                "approval", data, approval={"status": "approved", "by": decision.by, "reason": decision.reason}
            )
            return {"status": "approved", "by": decision.by, "ref_seq": rec["seq"]}
        given = decision if isinstance(decision, Approval) else None
        if reason is None:
            if given is not None:
                reason = given.reason
            elif error is not None:
                reason = f"approver raised {type(error).__name__}"
            else:
                reason = "no approval was given"
        self._append(
            "approval", data, approval={"status": "rejected", "by": given.by if given else None, "reason": reason}
        )
        raise ApprovalRejected(tool_name, given) from error

    def _log_call(self, tool_name, args, approval) -> dict:
        return self._append("tool_call", {"tool": tool_name, "args": self._capture(args)}, approval=approval)

    def _log_result(self, tool_name, call, outcome: dict, start: float) -> None:
        self._append("tool_result", {"tool": tool_name, "call_seq": call["seq"], **outcome, "ms": _ms(start)})

    def _log_stream(self, tool_name, call, count, digest, stopped_early, start) -> None:
        stream = {"items": count, "items_sha256": digest.hexdigest(), "stopped_early": stopped_early}
        self._log_result(tool_name, call, {"stream": stream}, start)

    def _log_error(self, tool_name, call, exc, start, **extra) -> None:
        data = {
            "tool": tool_name,
            "call_seq": call["seq"],
            "error": type(exc).__name__,
            "message": self._capture(str(exc)),
            **extra,
            "ms": _ms(start),
        }
        self._append("tool_error", data)

    def _item_digest(self, value: Any) -> bytes:
        """One line of a stream's items_sha256: the item's own SHA-256 and a newline."""
        return (sha256_hex(canonical(_clean(value, self.redact))) + "\n").encode("ascii")

    # -- privacy ---------------------------------------------------------

    def _capture(self, value: Any) -> Any:
        """Raw (redacted) value in "full" mode; hash plus summary in "hash" mode."""
        clean = _clean(value, self.redact)
        if self.capture == "full":
            return clean
        return {"sha256": sha256_hex(canonical(clean)), "summary": _summary(clean, value)}


# -- helpers -------------------------------------------------------------


def _check_approval_options(approved_by, requires_approval, approver):
    if requires_approval and approver is None:
        raise ValueError("requires_approval=True needs an approver function")
    if requires_approval and approved_by:
        raise ValueError("use either approved_by or requires_approval, not both")


def _kind(fn: Callable) -> str:
    """"async", "agen", "gen" or "sync"."""
    if inspect.isasyncgenfunction(fn):
        return "agen"
    if inspect.iscoroutinefunction(fn):
        return "async"
    if inspect.isgeneratorfunction(fn):
        return "gen"
    return "sync"


def _discard(awaitable: Any) -> None:
    """Close an awaitable that will never be awaited, to avoid a warning."""
    close = getattr(awaitable, "close", None)
    if callable(close):
        close()


def _bind(sig: inspect.Signature, args: tuple, kwargs: dict) -> dict:
    try:
        bound = dict(sig.bind(*args, **kwargs).arguments)
    except TypeError:
        return {"args": list(args), "kwargs": dict(kwargs)}
    first = next(iter(sig.parameters), None)
    if first in ("self", "cls"):  # their repr adds nothing and makes hashes unrepeatable
        bound.pop(first, None)
    return bound


def _ms(start: float) -> int:
    return round((time.perf_counter() - start) * 1000)


def _clean(value: Any, redact: set, depth: int = 0) -> Any:
    """Make a value JSON-safe, dropping any dict key named in ``redact``."""
    if depth > _MAX_DEPTH:
        return "<too deep>"
    if isinstance(value, str):
        return safe_text(value)
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else repr(value)
    if isinstance(value, dict):
        return {
            safe_text(str(k)): _clean(v, redact, depth + 1)
            for k, v in value.items()
            if str(k).lower() not in redact
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        items = sorted(value, key=repr) if isinstance(value, (set, frozenset)) else value
        return [_clean(v, redact, depth + 1) for v in items]
    if isinstance(value, (bytes, bytearray)):
        return {"bytes_sha256": sha256_hex(bytes(value)), "len": len(value)}
    return safe_text(repr(value))


def _summary(clean: Any, original: Any) -> dict:
    summary: dict = {"type": type(original).__name__}
    if isinstance(clean, (str, list, dict)):
        summary["len"] = len(clean)
    if isinstance(clean, dict):
        summary["keys"] = sorted(clean)[:20]
    return summary


def _file_size(path: Path) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _last_entry(path: Path) -> dict | None:
    """The last entry of an existing log, or None for a new or empty file."""
    if not path.exists():
        return None
    last = None
    with open(path, "rb") as f:
        for line in f:
            if line.strip():
                last = line
    if last is None:
        return None
    try:
        entry = parse_json_line(last)
    except ValueError as exc:
        raise ValueError(f"last line of {path} is not valid JSON; refusing to append") from exc
    if not (
        isinstance(entry, dict)
        and isinstance(entry.get("log_id"), str)
        and isinstance(entry.get("seq"), int)
        and not isinstance(entry.get("seq"), bool)
        and isinstance(entry.get("hash"), str)
    ):
        raise ValueError(f"last line of {path} is not a log entry; refusing to append")
    return entry
