"""Non-fatal warnings from verify, and refusing to continue a log that does not verify."""

import json

import pytest
from conftest import read_lines, write_lines

from hakiki import INTACT, TAMPERED, Ledger, verify
from hakiki.cli import main
from hakiki.entry import sign_entry
from hakiki.report import render_html, render_markdown


def rewrite(log_path, keys, change):
    """Apply change(entry) to every entry and re-sign the whole chain with the real key."""
    prev, out = "0" * 64, []
    for line in read_lines(log_path):
        e = json.loads(line)
        change(e)
        e["prev_hash"] = prev
        sign_entry(e, keys[0])
        prev = e["hash"]
        out.append((json.dumps(e, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode())
    write_lines(log_path, out)


def test_clean_log_has_no_warnings(make_log, keys, log_path):
    make_log(3)
    assert verify(log_path, keys[1]).warnings == []


def test_clock_going_backwards_is_a_warning_not_a_verdict(make_log, keys, log_path):
    make_log(2)

    def backdate(e):
        if e["seq"] == 2:
            e["ts"] = "2020-01-01T00:00:00.000000Z"

    rewrite(log_path, keys, backdate)
    result = verify(log_path, keys[1])
    assert result.status == INTACT and result.exit_code == 0
    assert result.warnings == ["entry 3: its time is earlier than entry 2's (the clock may have gone backwards)"]


def test_unreadable_timestamp_is_a_warning(make_log, keys, log_path):
    make_log(1)

    def garble(e):
        if e["seq"] == 0:
            e["ts"] = "yesterday"

    rewrite(log_path, keys, garble)
    result = verify(log_path, keys[1])
    assert result.status == INTACT
    assert result.warnings == ["entry 1: its time 'yesterday' cannot be read"]


def test_entries_after_the_last_checkpoint(keys, log_path, tmp_path):
    cps = tmp_path / "cps.jsonl"
    ledger = Ledger(log_path, keys[0], checkpoint_path=cps)
    ledger.note("a")
    ledger.checkpoint()
    assert verify(log_path, keys[1], cps).warnings == []  # the checkpoint entry itself does not count
    ledger.note("b")
    ledger.note("c")
    result = verify(log_path, keys[1], cps)
    assert result.status == INTACT
    assert result.warnings == [
        "2 entries come after the last checkpoint (entry 1), so deleting them would not be detected"
    ]


def test_warnings_in_cli_and_reports(make_log, keys, log_path, tmp_path, capsys, monkeypatch):
    from hakiki import save_public_key

    make_log(2)

    def backdate(e):
        if e["seq"] == 3:
            e["ts"] = "2020-01-01T00:00:00.000000Z"

    rewrite(log_path, keys, backdate)
    save_public_key(keys[1], tmp_path / "k.pub")
    assert main(["verify", str(log_path), "--pubkey", str(tmp_path / "k.pub")]) == 0
    assert "Warning: entry 4: its time is earlier" in capsys.readouterr().out
    assert main(["verify", str(log_path), "--pubkey", str(tmp_path / "k.pub"), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["warnings"][0].startswith("entry 4")
    result = verify(log_path, keys[1])
    html, md = render_html(result), render_markdown(result)
    assert "<h2>Warnings</h2>" in html and "entry 4: its time is earlier" in html
    assert "## Warnings" in md


# -- verify_on_open --------------------------------------------------------


def test_verify_on_open_continues_a_good_log(make_log, keys, log_path, tmp_path):
    make_log(2)
    ledger = Ledger(log_path, keys[0], verify_on_open=True)
    ledger.note("more")
    assert verify(log_path, keys[1]).status == INTACT
    Ledger(tmp_path / "new.jsonl", keys[0], verify_on_open=True).note("a new log is fine")


def test_verify_on_open_refuses_a_tampered_log(make_log, keys, log_path):
    from hakiki import LogVerificationError

    make_log(3)
    lines = read_lines(log_path)
    e = json.loads(lines[1])
    e["data"]["tool"] = "changed"
    lines[1] = (json.dumps(e, sort_keys=True, separators=(",", ":")) + "\n").encode()
    write_lines(log_path, lines)
    Ledger(log_path, keys[0])  # without the option, the ledger only reads the last line
    with pytest.raises(LogVerificationError) as info:
        Ledger(log_path, keys[0], verify_on_open=True)
    assert info.value.result.status == TAMPERED
    assert isinstance(info.value, ValueError)


def test_verify_on_open_uses_the_checkpoints_file(keys, log_path, tmp_path):
    from hakiki import LogVerificationError

    cps = tmp_path / "cps.jsonl"
    ledger = Ledger(log_path, keys[0], checkpoint_path=cps)
    for i in range(4):
        ledger.note(i)
    ledger.checkpoint()
    write_lines(log_path, read_lines(log_path)[:2])  # cut back behind the checkpoint
    with pytest.raises(LogVerificationError, match="INCOMPLETE"):
        Ledger(log_path, keys[0], checkpoint_path=cps, verify_on_open=True)
