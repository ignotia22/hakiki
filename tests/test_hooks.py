"""Checkpoint hooks: sending each checkpoint somewhere the operator cannot edit."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from hakiki import INTACT, Ledger, verify
from hakiki.checkpoint import append_checkpoint, checkpoint_problem, read_checkpoints
from hakiki.hooks import CheckpointHookError, webhook


def test_hook_receives_every_checkpoint(keys, log_path, tmp_path):
    cps, seen = tmp_path / "cps.jsonl", []
    ledger = Ledger(log_path, keys[0], checkpoint_every=2, checkpoint_path=cps, on_checkpoint=seen.append)
    for i in range(4):
        ledger.note(i)
    ledger.checkpoint()
    assert ledger.close() == []
    assert seen == read_checkpoints(cps)
    assert len(seen) == 3
    assert verify(log_path, keys[1], cps).status == INTACT


def test_hook_without_a_checkpoints_file(keys, log_path, tmp_path):
    """Checkpoints can go straight off the machine, with no local copy."""
    delivered = tmp_path / "elsewhere.jsonl"
    ledger = Ledger(log_path, keys[0], checkpoint_every=3, on_checkpoint=lambda cp: append_checkpoint(cp, delivered))
    for i in range(6):
        ledger.note(i)
    ledger.close()
    assert len(read_checkpoints(delivered)) == 2
    assert verify(log_path, keys[1], delivered).status == INTACT


def test_checkpoint_every_needs_a_path_or_a_hook(keys, log_path):
    with pytest.raises(ValueError, match="checkpoint_path or on_checkpoint"):
        Ledger(log_path, keys[0], checkpoint_every=2)


def test_failing_hook_is_recorded_and_work_continues(keys, log_path, tmp_path):
    def broken(cp):
        raise ConnectionError("https://user:secret@example.com unreachable")

    ledger = Ledger(log_path, keys[0], checkpoint_every=1, checkpoint_path=tmp_path / "c.jsonl", on_checkpoint=broken)
    ledger.note("a")
    ledger.note("b")
    assert len(ledger.close()) >= 2
    result = verify(log_path, keys[1], tmp_path / "c.jsonl")
    assert result.status == INTACT
    assert [e["data"]["message"] for e in result.entries if e["type"] == "note"][:1] == ["a"]
    failed = sorted(e["data"]["checkpoint_seq"] for e in result.entries
                    if e["data"].get("event") == "checkpoint_hook_failed")
    assert failed[0] == 0 and len(failed) >= 2
    assert b"secret" not in log_path.read_bytes()  # the exception text is not stored


def test_failing_hook_can_raise(keys, log_path, tmp_path):
    cps = tmp_path / "c.jsonl"

    def broken(cp):
        raise ConnectionError("down")

    ledger = Ledger(log_path, keys[0], checkpoint_path=cps, on_checkpoint=broken, on_checkpoint_error="raise")
    ledger.note("a")
    ledger.checkpoint()
    with pytest.raises(CheckpointHookError) as info:
        ledger.close()
    assert isinstance(info.value.__cause__, ConnectionError)
    assert len(read_checkpoints(cps)) == 1  # the checkpoint itself was still written
    assert verify(log_path, keys[1], cps).status == INTACT


def test_bad_hook_options(keys, log_path):
    with pytest.raises(ValueError):
        Ledger(log_path, keys[0], on_checkpoint=print, on_checkpoint_error="ignore")
    with pytest.raises(TypeError):
        Ledger(log_path, keys[0], on_checkpoint="https://example.com")


class _Receiver(BaseHTTPRequestHandler):
    received: list = []
    status = 200

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        type(self).received.append((dict(self.headers), body))
        self.send_response(type(self).status)
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def receiver():
    _Receiver.received, _Receiver.status = [], 200
    server = HTTPServer(("127.0.0.1", 0), _Receiver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/checkpoints", _Receiver
    server.shutdown()
    server.server_close()


def test_webhook_posts_each_checkpoint(keys, log_path, receiver):
    url, handler = receiver
    hook = webhook(url, headers={"Authorization": "Bearer test-token"})
    ledger = Ledger(log_path, keys[0], checkpoint_every=2, on_checkpoint=hook)
    for i in range(4):
        ledger.note(i)
    assert ledger.close() == []
    assert len(handler.received) == 2
    headers, body = handler.received[0]
    assert headers["Content-Type"] == "application/json"
    assert headers["Authorization"] == "Bearer test-token"
    cp = json.loads(body)
    assert checkpoint_problem(cp, keys[1]) is None


def test_webhook_error_status_is_a_failure(keys, log_path, receiver):
    url, handler = receiver
    handler.status = 500
    ledger = Ledger(log_path, keys[0], on_checkpoint=webhook(url))
    ledger.note("a")
    ledger.checkpoint()
    assert len(ledger.close()) == 1
    entries = verify(log_path, keys[1]).entries
    assert entries[-1]["data"]["event"] == "checkpoint_hook_failed"
    assert entries[-1]["data"]["error"] == "HTTPError"


def test_webhook_needs_an_http_url():
    with pytest.raises(ValueError):
        webhook("file:///etc/passwd")
