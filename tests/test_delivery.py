"""Checkpoint hooks are delivered in the background and never block a tool call."""

import asyncio
import threading
import time

import pytest

from hakiki import INTACT, CheckpointHookError, Ledger, verify
from hakiki.checkpoint import read_checkpoints

STALL_LIMIT = 0.05  # seconds the event loop may be held up by one ledger write
WORKER = "hakiki-checkpoints"


def workers():
    return [t for t in threading.enumerate() if t.name == WORKER]


def wait_until(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.01)
    return condition()


class SlowHook:
    """A hook that takes 2 seconds unless the test releases it early."""

    def __init__(self):
        self.release = threading.Event()
        self.seen = []

    def __call__(self, cp):
        self.release.wait(2.0)
        self.seen.append(cp)


def test_slow_hook_never_stalls_the_event_loop(keys, log_path):
    hook = SlowHook()
    ledger = Ledger(log_path, keys[0], checkpoint_every=1, on_checkpoint=hook)

    @ledger.tool
    async def fetch(x):
        await asyncio.sleep(0.01)
        return x

    async def main():
        gaps, running = [], True

        async def heartbeat():
            last = time.perf_counter()
            while running:
                await asyncio.sleep(0.001)
                now = time.perf_counter()
                gaps.append(now - last)
                last = now

        beat = asyncio.create_task(heartbeat())
        started = time.perf_counter()
        for i in range(3):  # each call writes two entries, so sends two checkpoints
            assert await fetch(i) == i
        elapsed = time.perf_counter() - started
        running = False
        await beat
        return max(gaps), elapsed

    try:
        worst, elapsed = asyncio.run(main())
    finally:
        hook.release.set()
    assert worst < STALL_LIMIT, f"the event loop stalled for {worst:.3f} s"
    assert elapsed < 1.0
    assert ledger.close() == []
    assert len(hook.seen) == 6


def test_slow_hook_does_not_block_a_sync_tool(keys, log_path):
    hook = SlowHook()
    ledger = Ledger(log_path, keys[0], checkpoint_every=1, on_checkpoint=hook)
    started = time.perf_counter()
    try:
        ledger.call("add", lambda a: a + 1, {"a": 1})
        elapsed = time.perf_counter() - started
    finally:
        hook.release.set()
    assert elapsed < 1.0
    ledger.close()


def test_checkpoints_arrive_in_order(keys, log_path, tmp_path):
    cps, seen = tmp_path / "cps.jsonl", []

    def uneven(cp):
        time.sleep(0.02 if cp["seq"] % 3 == 0 else 0)
        seen.append(cp)

    ledger = Ledger(log_path, keys[0], checkpoint_every=1, checkpoint_path=cps, on_checkpoint=uneven)
    for i in range(15):
        ledger.note(i)
    assert ledger.close() == []
    assert seen == read_checkpoints(cps)
    assert [c["seq"] for c in seen] == sorted(c["seq"] for c in seen) and len(seen) == 15
    assert verify(log_path, keys[1], cps).status == INTACT


def test_failed_delivery_is_recorded_in_the_log(keys, log_path):
    def broken(cp):
        time.sleep(0.2)
        raise ConnectionError("https://user:secret@example.com unreachable")

    ledger = Ledger(log_path, keys[0], on_checkpoint=broken)
    ledger.note("a")
    started = time.perf_counter()
    cp = ledger.checkpoint()
    assert time.perf_counter() - started < 0.15  # the failure happens later, in the background
    assert ledger.close() == [cp]  # close reports what did not go
    result = verify(log_path, keys[1])
    assert result.status == INTACT
    failures = [e["data"] for e in result.entries if e["data"].get("event") == "checkpoint_hook_failed"]
    assert failures == [{
        "message": "checkpoint hook failed",
        "event": "checkpoint_hook_failed",
        "error": "ConnectionError",
        "checkpoint_seq": 0,
    }]
    assert b"secret" not in log_path.read_bytes()


def test_close_sends_the_final_checkpoint_and_waits(keys, log_path):
    seen = []

    def slow(cp):
        time.sleep(0.3)
        seen.append(cp)

    ledger = Ledger(log_path, keys[0], on_checkpoint=slow)
    ledger.note("a")
    ledger.note("b")
    assert ledger.close() == []
    assert [c["seq"] for c in seen] == [1]  # sent before close returned, and covers the last entry
    entries = verify(log_path, keys[1]).entries
    assert [e["type"] for e in entries] == ["note", "note", "checkpoint"]


def test_with_block_closes_the_ledger(keys, log_path, tmp_path):
    cps = tmp_path / "cps.jsonl"
    with Ledger(log_path, keys[0], checkpoint_path=cps) as ledger:
        ledger.note("a")
    assert len(read_checkpoints(cps)) == 1
    result = verify(log_path, keys[1], cps)
    assert result.status == INTACT and result.warnings == []
    with pytest.raises(ValueError, match="closed"):
        ledger.note("too late")


def test_with_block_does_not_hide_an_exception(keys, log_path):
    def broken(cp):
        raise ConnectionError

    with pytest.raises(KeyError):
        with Ledger(log_path, keys[0], on_checkpoint=broken, on_checkpoint_error="raise") as ledger:
            ledger.note("a")
            raise KeyError("the real problem")
    assert verify(log_path, keys[1]).status == INTACT


def test_close_reports_deliveries_that_did_not_finish_in_time(keys, log_path):
    hook = SlowHook()
    ledger = Ledger(log_path, keys[0], on_checkpoint=hook)
    ledger.note("a")
    try:
        left = ledger.close(timeout=0.1)
    finally:
        hook.release.set()
    assert [c["seq"] for c in left] == [0]
    assert wait_until(lambda: not workers())


def test_closing_twice_is_safe(keys, log_path, tmp_path):
    cps = tmp_path / "cps.jsonl"
    ledger = Ledger(log_path, keys[0], checkpoint_path=cps, on_checkpoint=lambda cp: None)
    ledger.note("a")
    assert ledger.close() == []
    size = log_path.stat().st_size
    assert ledger.close() == []
    assert log_path.stat().st_size == size and len(read_checkpoints(cps)) == 1
    for write in (lambda: ledger.note("x"), lambda: ledger.call("t", lambda: None), ledger.checkpoint,
                  lambda: ledger.approve("x", by="y")):
        with pytest.raises(ValueError, match="closed"):
            write()
    assert log_path.stat().st_size == size


def test_close_with_nothing_to_checkpoint(keys, log_path, tmp_path):
    assert Ledger(log_path, keys[0], checkpoint_path=tmp_path / "c.jsonl").close() == []  # empty log
    assert not log_path.exists()
    plain = Ledger(tmp_path / "plain.jsonl", keys[0])  # no checkpoint path or hook
    plain.note("a")
    assert plain.close() == []
    assert len(verify(tmp_path / "plain.jsonl", keys[1]).entries) == 1


def test_threads_sharing_one_ledger_are_still_safe(keys, log_path, tmp_path):
    cps, hook = tmp_path / "cps.jsonl", SlowHook()
    ledger = Ledger(log_path, keys[0], checkpoint_every=1, checkpoint_path=cps, on_checkpoint=hook)

    def work(n):
        for i in range(5):
            ledger.call("add", lambda a: a + 1, {"a": n * 10 + i})

    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(1.5)
    stuck = [t for t in threads if t.is_alive()]
    hook.release.set()
    for t in threads:
        t.join()
    assert not stuck, "writers were blocked behind the checkpoint hook"
    assert ledger.close(timeout=30) == []
    result = verify(log_path, keys[1], cps)
    assert result.status == INTACT, result.problems
    assert sum(e["type"] == "tool_call" for e in result.entries) == 40
    assert hook.seen == read_checkpoints(cps)


def test_no_worker_thread_is_left_running(keys, tmp_path):
    assert not workers()
    plain = Ledger(tmp_path / "plain.jsonl", keys[0], checkpoint_path=tmp_path / "c.jsonl")
    plain.note("a")
    plain.close()
    assert not workers()  # no hook, no thread

    for call in range(20):  # one ledger per call, as a voice agent would
        with Ledger(tmp_path / f"call{call}.jsonl", keys[0], checkpoint_every=2, on_checkpoint=lambda cp: None) as led:
            for i in range(4):
                led.note(i)
        assert not workers(), "a worker thread outlived close()"

    idle = Ledger(tmp_path / "idle.jsonl", keys[0], on_checkpoint=lambda cp: None)
    idle.note("a")
    idle.checkpoint()
    assert wait_until(lambda: not workers()), "the worker did not exit once delivery finished"
    idle.close()


def test_raise_mode_raises_on_the_next_call(keys, log_path):
    def broken(cp):
        raise ConnectionError("down")

    ledger = Ledger(log_path, keys[0], on_checkpoint=broken, on_checkpoint_error="raise")
    ledger.note("a")
    ledger.checkpoint()  # returns: the failure happens in the background
    assert wait_until(lambda: not workers())
    ran = []
    with pytest.raises(CheckpointHookError) as info:
        ledger.call("act", lambda: ran.append(1))
    assert isinstance(info.value.__cause__, ConnectionError) and ran == []
    ledger.call("act", lambda: ran.append(2))  # raised once per failure
    assert ran == [2]
    with pytest.raises(CheckpointHookError):
        ledger.close()  # the final checkpoint could not be delivered either
    result = verify(log_path, keys[1])
    assert result.status == INTACT
    assert sum(e["data"].get("event") == "checkpoint_hook_failed" for e in result.entries) == 2


def test_hook_that_writes_to_the_ledger_does_not_cascade(keys, log_path):
    box = {}

    def chatty(cp):
        box["ledger"].note(f"delivered checkpoint at {cp['seq']}")

    ledger = box["ledger"] = Ledger(log_path, keys[0], checkpoint_every=1, on_checkpoint=chatty)
    ledger.note("a")
    assert wait_until(lambda: not workers())
    assert len(verify(log_path, keys[1]).entries) == 3  # the note, its checkpoint, the hook's note
    ledger.close()
