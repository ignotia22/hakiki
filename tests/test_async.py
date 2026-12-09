"""Async tools, generator tools and the async integration helpers."""

import asyncio
import hashlib
from types import SimpleNamespace as NS

import pytest

from hakiki import INTACT, Approval, ApprovalRejected, Ledger, verify
from hakiki.entry import canonical, sha256_hex
from hakiki.integrations import arun_anthropic_tool_uses, arun_openai_tool_calls


def log(log_path, keys):
    result = verify(log_path, keys[1])
    assert result.status == INTACT, result.problems
    return result.entries


def items_sha256(items):
    h = hashlib.sha256()
    for item in items:
        h.update((sha256_hex(canonical(item)) + "\n").encode("ascii"))
    return h.hexdigest()


# -- async functions ------------------------------------------------------


def test_async_tool(keys, log_path):
    ledger = Ledger(log_path, keys[0])

    @ledger.tool
    async def fetch(x):
        await asyncio.sleep(0)
        return x * 2

    assert asyncio.run(fetch(21)) == 42
    entries = log(log_path, keys)
    assert [e["type"] for e in entries] == ["tool_call", "tool_result"]
    assert entries[1]["data"]["call_seq"] == 0


def test_async_tool_error_is_recorded_and_reraised(keys, log_path):
    ledger = Ledger(log_path, keys[0])

    @ledger.tool
    async def fail():
        raise TimeoutError("upstream")

    with pytest.raises(TimeoutError):
        asyncio.run(fail())
    entries = log(log_path, keys)
    assert [e["type"] for e in entries] == ["tool_call", "tool_error"]
    assert entries[1]["data"]["error"] == "TimeoutError"


def test_async_approver_approves_and_rejects(keys, log_path):
    ledger = Ledger(log_path, keys[0])

    async def approver(tool, args):
        await asyncio.sleep(0)
        if args["amount"] <= 100:
            return Approval("approved", by="policy")
        return Approval("rejected", by="policy", reason="too large")

    ran = []

    @ledger.tool(requires_approval=True, approver=approver)
    async def pay(amount):
        ran.append(amount)
        return amount

    assert asyncio.run(pay(50)) == 50
    with pytest.raises(ApprovalRejected):
        asyncio.run(pay(500))
    assert ran == [50]
    types = [(e["type"], e.get("approval", {}).get("status")) for e in log(log_path, keys)]
    assert types == [
        ("approval", "approved"), ("tool_call", "approved"), ("tool_result", None), ("approval", "rejected"),
    ]


def test_sync_tool_with_async_approver_is_blocked(keys, log_path):
    ledger = Ledger(log_path, keys[0])

    async def approver(tool, args):
        return Approval("approved", by="policy")

    @ledger.tool(requires_approval=True, approver=approver)
    def pay(amount):
        raise AssertionError("must not run")

    with pytest.raises(ApprovalRejected):
        pay(1)
    entry = log(log_path, keys)[0]
    assert entry["approval"]["status"] == "rejected"
    assert "async" in entry["approval"]["reason"]


def test_acall_runs_async_and_sync_functions(keys, log_path):
    ledger = Ledger(log_path, keys[0])

    async def double(x):
        return x * 2

    def triple(x):
        return x * 3

    async def main():
        return await ledger.acall("double", double, {"x": 2}), await ledger.acall("triple", triple, {"x": 2})

    assert asyncio.run(main()) == (4, 6)
    assert len(log(log_path, keys)) == 4


def test_call_refuses_async_functions(keys, log_path):
    ledger = Ledger(log_path, keys[0])

    async def double(x):
        return x * 2

    with pytest.raises(TypeError, match="acall"):
        ledger.call("double", double, {"x": 1})


# -- generators -----------------------------------------------------------


def test_generator_tool(keys, log_path):
    ledger = Ledger(log_path, keys[0])

    @ledger.tool
    def rows(n):
        for i in range(n):
            yield {"row": i}

    gen = rows(3)
    assert not log_path.exists()  # nothing happens until it is iterated
    assert list(gen) == [{"row": 0}, {"row": 1}, {"row": 2}]
    entries = log(log_path, keys)
    assert [e["type"] for e in entries] == ["tool_call", "tool_result"]
    assert entries[1]["data"]["stream"] == {
        "items": 3,
        "items_sha256": items_sha256([{"row": 0}, {"row": 1}, {"row": 2}]),
        "stopped_early": False,
    }
    assert "result" not in entries[1]["data"]


def test_generator_stopped_early(keys, log_path):
    ledger = Ledger(log_path, keys[0])

    @ledger.tool
    def rows():
        yield from range(100)

    gen = rows()
    assert next(gen) == 0 and next(gen) == 1
    gen.close()
    stream = log(log_path, keys)[1]["data"]["stream"]
    assert stream["items"] == 2 and stream["stopped_early"] is True


def test_generator_error(keys, log_path):
    ledger = Ledger(log_path, keys[0])

    @ledger.tool
    def rows():
        yield 1
        raise ValueError("bad row")

    with pytest.raises(ValueError):
        list(rows())
    entries = log(log_path, keys)
    assert entries[1]["type"] == "tool_error"
    assert entries[1]["data"]["error"] == "ValueError"
    assert entries[1]["data"]["items"] == 1


def test_generator_send_is_forwarded(keys, log_path):
    ledger = Ledger(log_path, keys[0])

    @ledger.tool
    def echo():
        received = yield "ready"
        while received is not None:
            received = yield f"got {received}"

    gen = echo()
    assert next(gen) == "ready"
    assert gen.send("a") == "got a"
    with pytest.raises(StopIteration):
        gen.send(None)
    assert log(log_path, keys)[1]["data"]["stream"]["items"] == 2


def test_rejected_generator_never_starts(keys, log_path):
    ledger = Ledger(log_path, keys[0])
    started = []

    @ledger.tool(requires_approval=True, approver=lambda t, a: None)
    def rows():
        started.append(1)
        yield 1

    with pytest.raises(ApprovalRejected):
        next(rows())
    assert started == []


def test_call_with_generator_function(keys, log_path):
    ledger = Ledger(log_path, keys[0])

    def rows(n):
        yield from range(n)

    assert list(ledger.call("rows", rows, {"n": 4})) == [0, 1, 2, 3]
    assert log(log_path, keys)[1]["data"]["stream"]["items"] == 4


def test_async_generator_tool(keys, log_path):
    ledger = Ledger(log_path, keys[0])

    @ledger.tool
    async def ticks(n):
        for i in range(n):
            await asyncio.sleep(0)
            yield i

    async def consume_all():
        return [i async for i in ticks(3)]

    async def consume_one():
        gen = ticks(10)
        first = await gen.__anext__()
        await gen.aclose()
        return first

    assert asyncio.run(consume_all()) == [0, 1, 2]
    assert asyncio.run(consume_one()) == 0
    entries = log(log_path, keys)
    assert [e["data"].get("stream") for e in entries if e["type"] == "tool_result"] == [
        {"items": 3, "items_sha256": items_sha256([0, 1, 2]), "stopped_early": False},
        {"items": 1, "items_sha256": items_sha256([0]), "stopped_early": True},
    ]


# -- async integrations ---------------------------------------------------


def test_async_openai_helper(keys, log_path):
    ledger = Ledger(log_path, keys[0])

    async def weather(city):
        return {"city": city}

    @ledger.tool
    async def decorated(x):
        return x

    def plain(y):
        return y

    calls = [
        {"id": "a", "function": {"name": "weather", "arguments": '{"city": "Nairobi"}'}},
        {"id": "b", "function": {"name": "decorated", "arguments": '{"x": 1}'}},
        {"id": "c", "function": {"name": "plain", "arguments": '{"y": 2}'}},
    ]
    tools = {"weather": weather, "decorated": decorated, "plain": plain}
    out = asyncio.run(arun_openai_tool_calls(ledger, {"choices": [{"message": {"tool_calls": calls}}]}, tools))
    assert [o["content"] for o in out] == ['{"city": "Nairobi"}', "1", "2"]
    assert len(log(log_path, keys)) == 6


def test_async_anthropic_helper(keys, log_path):
    ledger = Ledger(log_path, keys[0])

    async def boom():
        raise RuntimeError("nope")

    response = NS(content=[NS(type="tool_use", id="t1", name="boom", input={})])
    out = asyncio.run(arun_anthropic_tool_uses(ledger, response, {"boom": boom}))
    assert out[0]["is_error"] is True and "RuntimeError" in out[0]["content"]
    assert [e["type"] for e in log(log_path, keys)] == ["tool_call", "tool_error"]


def test_report_describes_streams(keys, log_path):
    from hakiki.report import build_report

    ledger = Ledger(log_path, keys[0])

    @ledger.tool
    def rows():
        yield from range(5)

    gen = rows()
    next(gen)
    gen.close()
    list(rows())
    timeline = [row[3] for row in build_report(verify(log_path, keys[1]))["timeline"]]
    assert timeline[1].startswith("rows stopped early after 1 items")
    assert timeline[3].startswith("rows finished after 5 items")
