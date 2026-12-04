import pytest
from conftest import dump, load, read_lines, write_lines

from hakiki import Approval, ApprovalRejected, Ledger, verify
from hakiki.report import build_report, render, render_html, render_markdown


@pytest.fixture
def busy_log(keys, log_path):
    ledger = Ledger(log_path, keys[0], agent="invoice-bot", model="model-x", actor="ops")

    @ledger.tool(approved_by="jane@example.com")
    def send_invoice(n):
        return n

    def reject(tool, args):
        return Approval("rejected", "sam@example.com", "<b>too big</b>")

    @ledger.tool(requires_approval=True, approver=reject)
    def refund(amount):
        pass

    @ledger.tool
    def lookup(x):
        raise KeyError(x)

    send_invoice(1)
    send_invoice(2)
    with pytest.raises(ApprovalRejected):
        refund(900)
    with pytest.raises(KeyError):
        lookup("acct")
    ledger.approve("close ticket 7", by="jane@example.com", reason="customer confirmed")
    ledger.note("run | finished")
    return log_path


def test_report_model(busy_log, keys):
    r = build_report(verify(busy_log, keys[1]))
    assert r["verdict"] == "INTACT"
    tools = dict(r["tools"])
    assert tools["send_invoice"] == {"calls": 2, "succeeded": 2, "failed": 0, "blocked": 0}
    assert tools["refund"]["blocked"] == 1
    assert tools["lookup"]["failed"] == 1
    decisions = [(a["what"], a["decision"], a["by"]) for a in r["approvals"]]
    assert ("refund", "rejected", "sam@example.com") in decisions
    assert ("close ticket 7", "approved", "jane@example.com") in decisions
    assert decisions.count(("send_invoice", "approved (standing)", "jane@example.com")) == 2


def test_html_report(busy_log, keys):
    html = render_html(verify(busy_log, keys[1]))
    assert html.startswith("<!doctype html>")
    assert "<script" not in html.lower()  # no JavaScript, and user text is escaped
    assert "&lt;b&gt;too big&lt;/b&gt;" in html
    assert 'class="verdict INTACT"' in html
    assert "@media print" in html
    for heading in ("What the agent did", "Approvals", "Timeline", "does and doesn't prove"):
        assert heading in html
    assert html.index("INTACT") < html.index("What the agent did") < html.index("Approvals") < html.index("Timeline")


def test_markdown_report(busy_log, keys):
    md = render_markdown(verify(busy_log, keys[1]))
    assert md.startswith("# Hakiki report")
    assert "## Verdict: INTACT" in md
    assert "| send_invoice | 2 | 2 | 0 | 0 |" in md
    assert "run \\| finished" in md
    assert "&lt;b&gt;" in md


def test_report_on_tampered_log(busy_log, keys):
    lines = read_lines(busy_log)
    e = load(lines[0])
    e["data"]["tool"] = "nothing_to_see"
    lines[0] = dump(e)
    write_lines(busy_log, lines)
    result = verify(busy_log, keys[1])
    html = render(result, "html")
    assert 'class="verdict TAMPERED"' in html
    assert "Problems found" in html
    assert "may not be trustworthy" in html
    assert "## Verdict: TAMPERED" in render(result, "md")


def test_report_survives_mangled_entries(keys, log_path):
    log_path.write_text('{"seq": "x", "data": [1, 2], "approval": "yes", "type": "approval"}\n')
    result = verify(log_path, keys[1])
    assert result.status == "TAMPERED"
    assert "TAMPERED" in render(result, "html")
    assert "TAMPERED" in render(result, "md")


def test_unknown_format(busy_log, keys):
    with pytest.raises(ValueError):
        render(verify(busy_log, keys[1]), "pdf")


def outcomes(log_path, keys):
    return [(a["what"], a["decision"], a["outcome"]) for a in build_report(verify(log_path, keys[1]))["approvals"]]


def test_outcome_column(busy_log, keys):
    rows = outcomes(busy_log, keys)
    assert rows[0] == ("send_invoice", "approved (standing)", "Carried out. The tool ran and succeeded (entry 2).")
    assert ("refund", "rejected", "Blocked. No tool call recorded.") in rows
    assert ("close ticket 7", "approved", "No tool call recorded after this approval.") in rows


def test_manual_sign_off_is_not_shown_as_carried_out(keys, log_path):
    """A hand-recorded approval with no call after it must not read as done."""
    ledger = Ledger(log_path, keys[0])
    ledger.approve("refund 950 on A-1002", by="manager@example.com", reason="long-standing customer")
    ledger.note("end of run")
    assert outcomes(log_path, keys) == [
        ("refund 950 on A-1002", "approved", "No tool call recorded after this approval.")
    ]
    html = render_html(verify(log_path, keys[1]))
    assert "<th>Outcome</th>" in html
    assert "No tool call recorded after this approval." in html
    assert "| No tool call recorded after this approval. |" in render_markdown(verify(log_path, keys[1]))


def test_manual_sign_off_followed_by_unlinked_calls(keys, log_path):
    ledger = Ledger(log_path, keys[0])
    ledger.approve("delete account 9", by="sam@example.com", status="rejected")
    ledger.call("lookup", lambda: 1)
    assert outcomes(log_path, keys) == [
        ("delete account 9", "rejected", "Not linked to a tool call. See the timeline for later calls.")
    ]


def test_approved_tool_that_failed(keys, log_path):
    ledger = Ledger(log_path, keys[0])

    @ledger.tool(requires_approval=True, approver=lambda t, a: Approval("approved", by="ops@example.com"))
    def charge(amount):
        raise TimeoutError("payment gateway")

    with pytest.raises(TimeoutError):
        charge(10)
    assert outcomes(log_path, keys) == [
        ("charge", "approved", "Attempted. The tool ran and failed with TimeoutError (entry 3).")
    ]


def test_approved_call_with_no_result_recorded(keys, log_path):
    """For example, the process died while the tool was running."""
    ledger = Ledger(log_path, keys[0])
    data = {"tool": "export", "args": {}}
    ledger._append("approval", data, approval={"status": "approved", "by": "ops", "reason": ""})
    ledger._append("tool_call", data, approval={"status": "approved", "by": "ops", "ref_seq": 0})
    assert outcomes(log_path, keys) == [("export", "approved", "Tool called (entry 2). No result recorded.")]


def test_report_overview_makes_the_report_checkable(busy_log, keys, tmp_path):
    import hashlib

    import hakiki

    cps = tmp_path / "cps.jsonl"
    Ledger(busy_log, keys[0]).checkpoint(cps)
    log_sha = hashlib.sha256(busy_log.read_bytes()).hexdigest()
    cps_sha = hashlib.sha256(cps.read_bytes()).hexdigest()

    result = verify(busy_log, keys[1], cps)
    r = build_report(result)
    overview = dict(r["overview"])
    assert overview["Hakiki version"] == hakiki.__version__
    assert overview["Report generated"].endswith(" UTC")
    assert overview["Log file SHA-256"] == log_sha
    assert overview["Checkpoints file SHA-256"] == cps_sha
    assert any("hakiki verify" in line and "summary" in line for line in r["does_not_prove"])
    for text in (render_html(result), render_markdown(result)):
        assert log_sha in text and cps_sha in text

    without = dict(build_report(verify(busy_log, keys[1]))["overview"])
    assert "Checkpoints file SHA-256" not in without


def test_report_survives_non_numeric_checkpoint_seq(keys, log_path):
    ledger = Ledger(log_path, keys[0])
    ledger.note("x")
    for bad in ("abc", None, [1], {"a": 1}, 1.5):
        ledger._append("checkpoint", {"seq": bad, "head_hash": "0" * 64, "file": "c.jsonl"})
    result = verify(log_path, keys[1])
    assert "Checkpoint taken" in render_html(result)
    assert "Checkpoint taken" in render_markdown(result)
