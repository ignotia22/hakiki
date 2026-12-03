"""Hostile and awkward input: no file content may cause a traceback."""

import asyncio
import functools
import json
import random

import pytest
from conftest import load, read_lines, write_lines

from hakiki import INCOMPLETE, INTACT, TAMPERED, Approval, Ledger, verify
from hakiki.entry import canonical, sha256_hex
from hakiki.report import render_html, render_markdown

# -- hostile files -------------------------------------------------------


def test_deeply_nested_json_is_tampered_not_a_crash(make_log, keys, log_path, tmp_path):
    make_log(1)
    bomb = b"[" * 100_000 + b"\n"
    with open(log_path, "ab") as f:
        f.write(bomb)
    result = verify(log_path, keys[1])
    assert result.status == TAMPERED
    assert any("line 3" in p for p in result.problems)
    render_html(result), render_markdown(result)

    cps = tmp_path / "cps.jsonl"
    cps.write_bytes(bomb)
    write_lines(log_path, read_lines(log_path)[:2])
    result = verify(log_path, keys[1], cps)
    assert result.status == TAMPERED
    assert any("checkpoint 1" in p for p in result.problems)


@pytest.mark.parametrize(
    "last_line",
    [b"[1]\n", b'{"seq": 3}\n', b'"text"\n', b"null\n", b"[" * 100_000 + b"\n",
     b'{"log_id": 5, "seq": "x", "hash": [], "key_id": null}\n'],
)
def test_reopening_a_log_whose_last_line_is_not_an_entry(make_log, keys, log_path, last_line):
    make_log(1)
    with open(log_path, "ab") as f:
        f.write(last_line)
    with pytest.raises(ValueError, match="refusing to append"):
        Ledger(log_path, keys[0])


HOSTILE = ["abc", "", None, True, -1, 1.5, [], [[1]], {}, {"a": {"b": []}}, "\ud800", 10**30, "x" * 500]


def _mutate_bytes(rng, data: bytes) -> bytes:
    lines = data.splitlines(keepends=True)
    kind = rng.randrange(8)
    if kind == 7:  # drop whole lines from the end
        return b"".join(lines[: rng.randrange(len(lines))])
    if kind == 0:  # change one byte
        i = rng.randrange(len(data))
        return data[:i] + bytes([rng.randrange(256)]) + data[i + 1:]
    if kind == 1:  # delete one byte
        i = rng.randrange(len(data))
        return data[:i] + data[i + 1:]
    if kind == 2:  # insert one byte
        i = rng.randrange(len(data))
        return data[:i] + bytes([rng.randrange(256)]) + data[i:]
    if kind == 3:  # delete a line
        del lines[rng.randrange(len(lines))]
    elif kind == 4:  # duplicate a line somewhere else
        lines.insert(rng.randrange(len(lines)), rng.choice(lines))
    elif kind == 5:  # swap two lines
        i, j = rng.randrange(len(lines)), rng.randrange(len(lines))
        lines[i], lines[j] = lines[j], lines[i]
    else:  # cut the file at a random byte
        return data[: rng.randrange(len(data))]
    return b"".join(lines)


def _mutate_fields(rng, data: bytes) -> bytes:
    lines = data.splitlines(keepends=True)
    i = rng.randrange(len(lines))
    entry = load(lines[i])
    target = entry
    if rng.random() < 0.5 and isinstance(entry.get("data"), dict) and entry["data"]:
        target = entry["data"]
    if rng.random() < 0.15 and "approval" in entry:
        target = entry["approval"]
    key = rng.choice(sorted(target))
    if rng.random() < 0.15:
        del target[key]
    else:
        target[key] = rng.choice(HOSTILE)
    lines[i] = (json.dumps(entry, sort_keys=True, separators=(",", ":")) + "\n").encode()
    return b"".join(lines)


def _entries(data: bytes):
    out = []
    for line in data.splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except (ValueError, RecursionError):
                out.append(("unparseable", line))
    return out


def test_fuzzed_logs_never_crash_and_never_verify_intact(keys, tmp_path):
    log, cps = tmp_path / "run.jsonl", tmp_path / "cps.jsonl"
    ledger = Ledger(log, keys[0], agent="fuzz", model="m", actor="a", checkpoint_every=5, checkpoint_path=cps)

    @ledger.tool(approved_by="jane@example.com")
    def add(a, b):
        return a + b

    @ledger.tool(requires_approval=True, approver=lambda t, a: Approval("approved", "ops@example.com", "ok"))
    def pay(amount):
        return amount

    for i in range(4):
        add(i, 1)
        pay(i)
        ledger.note(f"step {i}")
    ledger.approve("close", by="sam@example.com")
    ledger.checkpoint()  # the log now ends with a checkpoint entry
    original = log.read_bytes()
    original_entries = _entries(original)
    assert verify(log, keys[1], cps).status == INTACT

    rng = random.Random(20261203)
    mutated_log = tmp_path / "mutated.jsonl"
    seen = {TAMPERED: 0, INCOMPLETE: 0}
    for n in range(600):
        data = (_mutate_bytes if n % 2 else _mutate_fields)(rng, original)
        mutated_log.write_bytes(data)
        result = verify(mutated_log, keys[1], cps)
        render_html(result).encode("utf-8")
        render_markdown(result).encode("utf-8")
        entries = _entries(data)
        if entries == original_entries:
            continue  # only whitespace changed
        # Dropping only the final checkpoint entry is a truncation after the
        # last checkpoint, which is the documented gap.
        if entries == original_entries[:-1]:
            continue
        assert result.status != INTACT, f"mutation {n} verified as INTACT"
        seen[result.status] += 1
    assert seen[TAMPERED] > 300 and seen[INCOMPLETE] > 10


def test_fuzzed_checkpoint_files_never_crash(make_log, keys, log_path, tmp_path):
    cps = tmp_path / "cps.jsonl"
    make_log(3, checkpoint_every=2, checkpoint_path=cps)
    original = cps.read_bytes()
    rng = random.Random(7)
    for n in range(200):
        cps.write_bytes((_mutate_bytes if n % 2 else _mutate_fields)(rng, original))
        result = verify(log_path, keys[1], cps)
        render_html(result), render_markdown(result)


# -- awkward values ------------------------------------------------------


@pytest.mark.parametrize("capture", ["hash", "full"])
def test_lone_surrogates_do_not_break_logging(keys, log_path, capture):
    """json.loads turns a bad model escape into a lone surrogate."""
    bad = json.loads('"bad \\ud800 text"')
    ledger = Ledger(log_path, keys[0], agent=f"agent {bad}", capture=capture)

    @ledger.tool
    def echo(value):
        return {"said": value, bad: 1}

    assert echo(bad) == {"said": bad, bad: 1}  # the caller still gets the real value
    ledger.note(bad)
    ledger.approve(f"release {bad}", by=bad, reason=bad)
    with pytest.raises(RuntimeError):
        ledger.call("boom", lambda: (_ for _ in ()).throw(RuntimeError(bad)))

    result = verify(log_path, keys[1])
    assert result.status == INTACT, result.problems
    assert [e["type"] for e in result.entries] == [
        "tool_call", "tool_result", "note", "approval", "tool_call", "tool_error",
    ]
    assert b"bad \\\\ud800 text" in log_path.read_bytes()
    stable = "bad \\ud800 text"
    if capture == "full":
        assert result.entries[1]["data"]["result"] == {"said": stable, stable: 1}
    else:  # the hash is over the replaced form, so it can be reproduced
        assert result.entries[0]["data"]["args"]["sha256"] == sha256_hex(canonical({"value": stable}))
    render_html(result).encode("utf-8"), render_markdown(result).encode("utf-8")


# -- two writers ---------------------------------------------------------


def test_second_writer_is_refused(keys, log_path):
    from hakiki import LogChangedError

    first = Ledger(log_path, keys[0])
    second = Ledger(log_path, keys[0])  # both opened on an empty log
    first.note("one")
    with pytest.raises(LogChangedError, match="another writer"):
        second.note("fork")
    third = Ledger(log_path, keys[0])
    third.note("two")
    with pytest.raises(LogChangedError):
        first.note("fork")
    with pytest.raises(LogChangedError):
        first.checkpoint(log_path.with_name("cps.jsonl"))
    assert not log_path.with_name("cps.jsonl").exists()

    result = verify(log_path, keys[1])
    assert result.status == INTACT
    assert [e["data"]["message"] for e in result.entries] == ["one", "two"]


def test_tool_does_not_run_when_the_log_was_changed(keys, log_path):
    from hakiki import LogChangedError

    first = Ledger(log_path, keys[0])
    ran = []

    @first.tool
    def act():
        ran.append(1)

    Ledger(log_path, keys[0]).note("other writer")
    with pytest.raises(LogChangedError):
        act()
    assert ran == []


# -- tools that have not run when they return ----------------------------


def test_generator_tools_are_refused(keys, log_path):
    ledger = Ledger(log_path, keys[0])

    def gen(n):
        yield n

    async def agen(n):
        yield n

    async def coro(n):
        return n

    for fn in (gen, agen, coro, functools.partial(gen, 1), functools.partial(coro, 1)):
        with pytest.raises(TypeError, match="not supported"):
            ledger.tool(fn)
        with pytest.raises(TypeError, match="not supported"):
            ledger.call("t", fn, {})
    assert not log_path.exists()


def test_tool_returning_awaitable_is_recorded_as_error(keys, log_path):
    ledger = Ledger(log_path, keys[0])

    async def later():
        raise AssertionError("must never run")

    @ledger.tool
    def sneaky():
        return later()

    with pytest.raises(TypeError, match="awaitable"):
        sneaky()
    loop = asyncio.new_event_loop()
    with pytest.raises(TypeError, match="awaitable"):
        ledger.call("future", lambda: asyncio.Future(loop=loop))
    loop.close()
    result = verify(log_path, keys[1])
    assert [e["type"] for e in result.entries] == ["tool_call", "tool_error"] * 2
    assert result.entries[1]["data"]["error"] == "AwaitableReturned"


def test_self_and_cls_are_not_captured(keys, log_path):
    ledger = Ledger(log_path, keys[0], capture="full")

    class Mailer:
        @ledger.tool
        def send(self, to):
            return "sent"

        @classmethod
        @ledger.tool
        def build(cls, name):
            return name

    Mailer().send("a@example.com")
    Mailer.build("x")
    entries = verify(log_path, keys[1]).entries
    assert entries[0]["data"]["args"] == {"to": "a@example.com"}
    assert entries[2]["data"]["args"] == {"name": "x"}
    assert b"Mailer" not in log_path.read_bytes()
