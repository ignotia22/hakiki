"""Approval linking: a recorded sign-off authorises specific later tool calls."""

import asyncio
import threading

import pytest

from hakiki import INTACT, Approval, ApprovalRejected, Ledger, generate_keypair, verify
from hakiki.report import build_report


def entries(log_path, keys):
    result = verify(log_path, keys[1])
    assert result.status == INTACT, result.problems
    return result.entries


def test_grant_is_still_the_approval_entry(keys, log_path):
    ledger = Ledger(log_path, keys[0])
    grant = ledger.approve("refund 950 on A-1002", by="manager@example.com", reason="long-standing customer")
    assert grant["seq"] == 0 and grant["approval"]["status"] == "approved"  # 0.1 code keeps working
    assert grant.seq == 0 and grant.by == "manager@example.com" and grant.uses_left == 1
    assert entries(log_path, keys)[0]["data"] == {"action": "refund 950 on A-1002"}


def test_call_with_a_grant_is_linked_and_reported(keys, log_path):
    ledger = Ledger(log_path, keys[0])
    grant = ledger.approve("refund 950 on A-1002", by="manager@example.com", tool="issue_refund")
    assert ledger.call("issue_refund", lambda order, amount: "refunded", {"order": "A-1002", "amount": 950},
                       approval=grant) == "refunded"
    log = entries(log_path, keys)
    assert log[0]["data"] == {"action": "refund 950 on A-1002", "for_tool": "issue_refund"}
    assert log[1]["approval"] == {"status": "approved", "by": "manager@example.com", "ref_seq": 0}
    row = build_report(verify(log_path, keys[1]))["approvals"][0]
    assert row["what"] == "refund 950 on A-1002 (for issue_refund)"
    assert row["outcome"] == "Carried out. The tool ran and succeeded (entry 3)."


def test_using_a_grant_with_decorated_tools(keys, log_path):
    ledger = Ledger(log_path, keys[0])

    @ledger.tool
    def issue_refund(order):
        return order

    grant = ledger.approve("refund A-1", by="manager@example.com")
    with ledger.using(grant):
        issue_refund("A-1")
    issue_refund("A-2")  # outside the block: no approval attached
    log = entries(log_path, keys)
    assert log[1]["approval"]["ref_seq"] == 0
    assert "approval" not in log[3]


def test_grant_is_single_use_by_default(keys, log_path):
    ledger = Ledger(log_path, keys[0])
    ran = []
    grant = ledger.approve("one refund", by="manager@example.com")
    ledger.call("refund", lambda: ran.append(1), approval=grant)
    with pytest.raises(ApprovalRejected, match="already been used"):
        ledger.call("refund", lambda: ran.append(2), approval=grant)
    assert ran == [1]
    blocked = entries(log_path, keys)[-1]
    assert blocked["type"] == "approval" and blocked["approval"]["status"] == "rejected"
    assert blocked["approval"]["reason"] == "the approval at entry 1 has already been used"
    tools = dict(build_report(verify(log_path, keys[1]))["tools"])
    assert tools["refund"]["blocked"] == 1


def test_grant_with_several_uses(keys, log_path):
    ledger = Ledger(log_path, keys[0])
    grant = ledger.approve("three exports", by="ops@example.com", uses=3)
    assert grant["data"] == {"action": "three exports", "uses": 3}
    for _ in range(3):
        ledger.call("export", lambda: None, approval=grant)
    with pytest.raises(ApprovalRejected):
        ledger.call("export", lambda: None, approval=grant)
    row = build_report(verify(log_path, keys[1]))["approvals"][0]
    assert row["outcome"] == "Linked to 3 tool calls (entries 2, 4 and 6)."


def test_rejected_or_wrong_tool_grants_block(keys, log_path):
    ledger = Ledger(log_path, keys[0])
    no = ledger.approve("delete account", by="sam@example.com", status="rejected")
    with pytest.raises(ApprovalRejected, match="rejection"):
        ledger.call("delete_account", lambda: None, approval=no)
    scoped = ledger.approve("refund", by="sam@example.com", tool="issue_refund")
    with pytest.raises(ApprovalRejected, match="for issue_refund"):
        ledger.call("delete_account", lambda: None, approval=scoped)
    assert scoped.uses_left == 1  # a refused use does not spend it
    with pytest.raises(ValueError):
        ledger.approve("x", by="y", uses=0)


def test_grant_from_another_ledger_is_an_error(keys, log_path, tmp_path):
    other = Ledger(tmp_path / "other.jsonl", generate_keypair()[0])
    grant = other.approve("x", by="y")
    ledger = Ledger(log_path, keys[0])
    with pytest.raises(ValueError, match="another log"):
        ledger.call("t", lambda: None, approval=grant)


def test_grant_stands_in_for_the_approver(keys, log_path):
    ledger = Ledger(log_path, keys[0])
    asked = []

    def approver(tool, args):
        asked.append(tool)
        return Approval("rejected", by="policy")

    @ledger.tool(requires_approval=True, approver=approver)
    def pay(amount):
        return amount

    grant = ledger.approve("pay 5000", by="cfo@example.com", tool="pay")
    with ledger.using(grant):
        assert pay(5000) == 5000
    assert asked == []


def test_grant_is_captured_when_a_generator_is_created(keys, log_path):
    ledger = Ledger(log_path, keys[0])

    @ledger.tool
    def rows():
        yield 1

    grant = ledger.approve("export", by="ops@example.com")
    with ledger.using(grant):
        gen = rows()
    assert list(gen) == [1]
    assert entries(log_path, keys)[1]["approval"]["ref_seq"] == 0


def test_grant_with_async_tools(keys, log_path):
    ledger = Ledger(log_path, keys[0])

    @ledger.tool
    async def pay(amount):
        return amount

    grant = ledger.approve("pay", by="cfo@example.com")

    async def main():
        with ledger.using(grant):
            return await pay(10)

    assert asyncio.run(main()) == 10
    assert entries(log_path, keys)[1]["approval"]["ref_seq"] == 0


def test_single_use_grant_under_threads(keys, log_path):
    ledger = Ledger(log_path, keys[0])
    grant = ledger.approve("one payment", by="cfo@example.com")
    outcomes = []

    def attempt():
        try:
            ledger.call("pay", lambda: None, approval=grant)
            outcomes.append("ran")
        except ApprovalRejected:
            outcomes.append("blocked")

    threads = [threading.Thread(target=attempt) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(outcomes) == ["blocked"] * 7 + ["ran"]
    assert verify(log_path, keys[1]).status == INTACT
