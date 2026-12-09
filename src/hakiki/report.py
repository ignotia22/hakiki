"""Plain-English reports (HTML or Markdown) built from a verification result."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from html import escape
from typing import Any

from ._version import __version__
from .entry import safe_text
from .verify import INCOMPLETE, INTACT, TAMPERED, VerifyResult

MAX_TIMELINE = 2000

PROVES = [
    "Every entry was signed by whoever holds the private key that matches the public key "
    "used for this check (fingerprint {key_id}).",
    "Unless the verdict says otherwise, no entry was edited, inserted, removed from the middle "
    "or reordered by anyone who does not hold that key.",
    "If checkpoints were supplied, the log still holds everything up to the latest checkpoint.",
]
DOES_NOT_PROVE = [
    "That this report itself is unaltered. It is a summary that anyone could edit. To confirm "
    "it, run hakiki verify on the log yourself and compare the file's SHA-256 with the one above.",
    "That the agent recorded everything it did. Actions taken outside the recorded tools do "
    "not appear here.",
    "That nothing was deleted from the end of the log after the last checkpoint. Without "
    "checkpoints, entries removed from the end cannot be detected.",
    "That the holder of the private key did not rewrite the log before a checkpoint was taken. "
    "Keep the key away from the agent and keep checkpoints where the operator cannot edit them.",
    "That the times are correct. They come from the computer's own clock.",
    "Who the approvers really are. Names are recorded as the software supplied them.",
    "That an approved action was carried out, unless the Outcome column links the approval to a "
    "tool call. Sign-offs recorded by hand are not linked to any tool call.",
    "What the inputs and outputs were, unless full capture was switched on. By default only "
    "fingerprints (hashes) are kept, which can confirm a value you already have but not reveal it.",
]


def _when(ts) -> str:
    s = str(ts or "")
    return s[:19].replace("T", " ") + " UTC" if len(s) >= 19 else s


def _text(value, limit=200) -> str:
    s = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _dict(value: Any) -> dict:
    """The value if it is a dict, otherwise an empty one. Log content is untrusted."""
    return value if isinstance(value, dict) else {}


def _seq(e: dict) -> int | None:
    """An entry's sequence number, or None if it is not a usable number."""
    seq = e.get("seq")
    return seq if isinstance(seq, int) and not isinstance(seq, bool) else None


def _num(e: dict) -> str:
    """The 1-based entry number shown to readers, or "?"."""
    seq = _seq(e)
    return str(seq + 1) if seq is not None else "?"


def _describe(e: dict) -> str:
    d = _dict(e.get("data"))
    a = _dict(e.get("approval"))
    tool = str(d.get("tool", "?"))
    t = e.get("type")
    if t == "tool_call":
        return f"Called {tool}" + (f", approved by {a.get('by')}" if a.get("by") else "")
    if t == "tool_result":
        stream = _dict(d.get("stream"))
        if stream:
            how = "stopped early" if stream.get("stopped_early") else "finished"
            return f"{tool} {how} after {stream.get('items', '?')} items" + (f" in {d['ms']} ms" if "ms" in d else "")
        return f"{tool} finished" + (f" in {d['ms']} ms" if "ms" in d else "")
    if t == "tool_error":
        after = f" after {d['items']} items" if "items" in d else ""
        return f"{tool} failed with {d.get('error', 'an error')}{after}"
    if t == "approval":
        what = d.get("action") or tool
        who = a.get("by") or "No one"
        out = f"{who} {a.get('status', 'decided on')} {what}"
        return out + (f": {a['reason']}" if a.get("reason") else "")
    if t == "note":
        return "Note: " + _text(d.get("message", ""))
    if t == "checkpoint":
        return f"Checkpoint taken at entry {_num(d)}"
    return _text(d)


def _outcomes(entries: list):
    """Return a function giving the Outcome text for an approval row.

    Outcomes state only what the log shows: the tool call an approval is
    linked to and its result, or that no such call was recorded.
    """
    calls_by_approval: dict = {}
    results_by_call: dict = {}
    for e in entries:
        d = _dict(e.get("data"))
        a = _dict(e.get("approval"))
        ref, call_seq = _seq({"seq": a.get("ref_seq")}), _seq({"seq": d.get("call_seq")})
        if e.get("type") == "tool_call" and ref is not None:
            calls_by_approval.setdefault(ref, []).append(e)
        if e.get("type") in ("tool_result", "tool_error") and call_seq is not None:
            results_by_call.setdefault(call_seq, e)
    call_seqs = [n for e in entries if e.get("type") == "tool_call" for n in [_seq(e)] if n is not None]

    def of_call(call: dict) -> str:
        res = results_by_call.get(_seq(call))
        if res is None:
            return f"Tool called (entry {_num(call)}). No result recorded."
        if res.get("type") == "tool_result":
            return f"Carried out. The tool ran and succeeded (entry {_num(res)})."
        err = _dict(res.get("data")).get("error", "an error")
        return f"Attempted. The tool ran and failed with {err} (entry {_num(res)})."

    def of_approval(e: dict) -> str:
        d = _dict(e.get("data"))
        a = _dict(e.get("approval"))
        seq = _seq(e)
        if "tool" in d:  # decided before a tool call
            if a.get("status") != "approved":
                return "Blocked. No tool call recorded."
            linked = calls_by_approval.get(seq)
            return of_call(linked[0]) if linked else "No tool call recorded after this approval."
        # recorded by hand with ledger.approve(): linked to calls that used it, if any
        linked = calls_by_approval.get(seq) if a.get("status") == "approved" else None
        if linked and len(linked) == 1:
            return of_call(linked[0])
        if linked:
            numbers = [_num(c) for c in linked]
            listed = ", ".join(numbers[:-1]) + " and " + numbers[-1]
            return f"Linked to {len(linked)} tool calls (entries {listed})."
        word = "approval" if a.get("status") == "approved" else "decision"
        if seq is not None and any(s > seq for s in call_seqs):
            return "Not linked to a tool call. See the timeline for later calls."
        return f"No tool call recorded after this {word}."

    return of_approval, of_call


def build_report(result: VerifyResult, generated: datetime | None = None) -> dict:
    """Collect everything a report shows into a plain dictionary."""
    entries = [e for e in result.entries if isinstance(e, dict)]
    generated = generated or datetime.now(timezone.utc)
    files = [("Log file SHA-256", result.log_sha256)]
    if result.checkpoints_sha256:
        files.append(("Checkpoints file SHA-256", result.checkpoints_sha256))
    tools: dict = {}
    approvals = []
    of_approval, of_call = _outcomes(entries)
    for e in entries:
        d = _dict(e.get("data"))
        a = _dict(e.get("approval"))
        tool = str(d.get("tool", "?"))
        t = e.get("type")
        if t in ("tool_call", "tool_result", "tool_error"):
            row = tools.setdefault(tool, {"calls": 0, "succeeded": 0, "failed": 0, "blocked": 0})
            row[{"tool_call": "calls", "tool_result": "succeeded", "tool_error": "failed"}[t]] += 1
        if t == "approval":
            if a.get("status") == "rejected" and "tool" in d:
                tools.setdefault(tool, {"calls": 0, "succeeded": 0, "failed": 0, "blocked": 0})
                tools[tool]["blocked"] += 1
            approvals.append({
                "when": _when(e.get("ts")),
                "what": str(d.get("action") or tool) + (f" (for {d['for_tool']})" if d.get("for_tool") else ""),
                "decision": str(a.get("status", "?")),
                "by": str(a.get("by") or "—"),
                "reason": str(a.get("reason") or ""),
                "outcome": of_approval(e),
            })
        elif t == "tool_call" and a.get("standing"):
            approvals.append({
                "when": _when(e.get("ts")), "what": tool, "decision": "approved (standing)",
                "by": str(a.get("by")), "reason": "", "outcome": of_call(e),
            })

    def distinct(field):
        return ", ".join(sorted({str(e.get(field)) for e in entries if e.get(field)})) or "—"

    return {
        "verdict": result.status,
        "explanation": result.explanation,
        "problems": result.problems,
        "warnings": list(result.warnings),
        "overview": [
            ("Agent", distinct("agent")),
            ("Model", distinct("model")),
            ("Run by", distinct("actor")),
            ("First entry", _when(entries[0].get("ts")) if entries else "—"),
            ("Last entry", _when(entries[-1].get("ts")) if entries else "—"),
            ("Entries", str(len(entries))),
            ("Checkpoints matched", str(result.checkpoints_checked)),
            ("Log ID", distinct("log_id")),
            ("Key fingerprint", result.key_id),
            *[(k, v) for k, v in files if v],
            ("Report generated", generated.strftime("%Y-%m-%d %H:%M:%S UTC")),
            ("Hakiki version", __version__),
        ],
        "tools": sorted(tools.items()),
        "approvals": approvals,
        "timeline": [
            (_num(e),
             _when(e.get("ts")), str(e.get("type", "?")).replace("_", " "), _describe(e))
            for e in entries[:MAX_TIMELINE]
        ],
        "timeline_truncated": max(0, len(entries) - MAX_TIMELINE),
        "proves": [p.format(key_id=result.key_id) for p in PROVES],
        "does_not_prove": DOES_NOT_PROVE,
    }


# -- Markdown ------------------------------------------------------------


_WARNINGS_NOTE = "These do not change the verdict, but are worth a look."


def _md_cell(s) -> str:
    s = str(s).replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ")
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _md_table(headers, rows) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    out += ["| " + " | ".join(_md_cell(c) for c in row) + " |" for row in rows]
    return "\n".join(out)


def render_markdown(result: VerifyResult) -> str:
    r = build_report(result)
    parts = ["# Hakiki report", f"## Verdict: {r['verdict']}", _md_cell(r["explanation"])]
    if r["problems"]:
        parts.append("**Problems found:**\n\n" + "\n".join(f"- {_md_cell(p)}" for p in r["problems"][:50]))
    if r["warnings"]:
        parts += ["## Warnings", _md_cell(_WARNINGS_NOTE)]
        parts.append("\n".join(f"- {_md_cell(w)}" for w in r["warnings"][:50]))
    parts += ["## Overview", _md_table(["", ""], r["overview"])]
    parts.append("## What the agent did")
    parts.append(
        _md_table(["Tool", "Calls", "Succeeded", "Failed", "Blocked"],
                  [(n, c["calls"], c["succeeded"], c["failed"], c["blocked"]) for n, c in r["tools"]])
        if r["tools"] else "No tool calls were recorded."
    )
    parts.append("## Approvals")
    parts.append(
        _md_table(["When", "Action", "Decision", "By", "Reason", "Outcome"],
                  [(a["when"], a["what"], a["decision"], a["by"], a["reason"], a["outcome"])
                   for a in r["approvals"]])
        if r["approvals"] else "No approvals were recorded."
    )
    parts += ["## Timeline", _md_table(["#", "When", "Type", "What happened"], r["timeline"])]
    if r["timeline_truncated"]:
        parts.append(f"_{r['timeline_truncated']} later entries are not shown._")
    parts += [
        "## What this report does and doesn't prove",
        "**It shows:**\n\n" + "\n".join(f"- {_md_cell(p)}" for p in r["proves"]),
        "**It does not show:**\n\n" + "\n".join(f"- {_md_cell(p)}" for p in r["does_not_prove"]),
    ]
    return safe_text("\n\n".join(parts) + "\n")


# -- HTML ----------------------------------------------------------------

_CSS = """
body{font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:#1f2328;
background:#fff;max-width:960px;margin:0 auto;padding:24px 16px}
h1{font-size:1.1rem;color:#57606a;margin:0 0 12px;font-weight:600}
h2{font-size:1.25rem;margin:32px 0 8px;border-bottom:1px solid #d0d7de;padding-bottom:4px}
.verdict{border-radius:8px;padding:20px 24px;border:2px solid}
.verdict strong{display:block;font-size:2.6rem;letter-spacing:.04em;line-height:1.1}
.verdict p{margin:8px 0 0;font-size:1.1rem}
.INTACT{background:#dafbe1;border-color:#1a7f37;color:#0f5323}
.TAMPERED{background:#ffebe9;border-color:#cf222e;color:#82071e}
.INCOMPLETE{background:#fff8c5;border-color:#9a6700;color:#6b4700}
table{border-collapse:collapse;width:100%;font-size:.92rem}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid #d0d7de;vertical-align:top}
th{background:#f6f8fa}
.n{text-align:right;font-variant-numeric:tabular-nums}
.overview th{width:30%;background:none;font-weight:600}
.wrap{overflow-x:auto}
code,.mono{font-family:ui-monospace,Consolas,monospace;font-size:.85em;word-break:break-all}
.rejected{color:#cf222e;font-weight:600}
.muted{color:#57606a}
ul{padding-left:20px}
@media print{body{padding:0;max-width:none}.verdict{-webkit-print-color-adjust:exact;
print-color-adjust:exact}tr{break-inside:avoid}h2{break-after:avoid}}
"""


def _table(headers, rows, numeric=()) -> str:
    head = "".join(
        f'<th class="n">{escape(h)}</th>' if i in numeric else f"<th>{escape(h)}</th>"
        for i, h in enumerate(headers)
    )
    body = "".join(
        "<tr>" + "".join(
            f'<td class="n">{escape(str(c))}</td>' if i in numeric else f"<td>{c}</td>"
            for i, c in enumerate(row)
        ) + "</tr>"
        for row in rows
    )
    return f'<div class="wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


_MONO = ("Log ID", "Key fingerprint", "Log file SHA-256", "Checkpoints file SHA-256")


def render_html(result: VerifyResult) -> str:
    r = build_report(result)
    e = escape
    out = [
        "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">",
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>Hakiki report: {e(r['verdict'])}</title><style>{_CSS}</style></head><body>",
        "<h1>Hakiki report</h1>",
        f'<div class="verdict {e(r["verdict"])}"><strong>{e(r["verdict"])}</strong>'
        f"<p>{e(r['explanation'])}</p></div>",
    ]
    if r["problems"]:
        items = "".join(f"<li>{e(p)}</li>" for p in r["problems"][:50])
        more = len(r["problems"]) - 50
        out.append(f"<h2>Problems found</h2><ul>{items}</ul>")
        if more > 0:
            out.append(f'<p class="muted">…and {more} more.</p>')
    if r["warnings"]:
        items = "".join(f"<li>{e(w)}</li>" for w in r["warnings"][:50])
        out.append(f'<h2>Warnings</h2><p class="muted">{e(_WARNINGS_NOTE)}</p><ul>{items}</ul>')
    out.append('<h2>Overview</h2><div class="wrap"><table class="overview"><tbody>')
    out += [
        f"<tr><th>{e(k)}</th><td{' class=mono' if k in _MONO else ''}>{e(v)}</td></tr>"
        for k, v in r["overview"]
    ]
    out.append("</tbody></table></div><h2>What the agent did</h2>")
    if r["tools"]:
        tool_rows = [(e(n), c["calls"], c["succeeded"], c["failed"], c["blocked"]) for n, c in r["tools"]]
        out.append(_table(["Tool", "Calls", "Succeeded", "Failed", "Blocked"], tool_rows, numeric=(1, 2, 3, 4)))
    else:
        out.append("<p>No tool calls were recorded.</p>")
    out.append("<h2>Approvals</h2>")
    if r["approvals"]:
        rows = [
            (e(a["when"]), e(a["what"]),
             f'<span class="rejected">{e(a["decision"])}</span>' if a["decision"] == "rejected" else e(a["decision"]),
             e(a["by"]), e(a["reason"]), e(a["outcome"]))
            for a in r["approvals"]
        ]
        out.append(_table(["When", "Action", "Decision", "By", "Reason", "Outcome"], rows))
    else:
        out.append("<p>No approvals were recorded.</p>")
    out.append("<h2>Timeline</h2>")
    if r["verdict"] != INTACT:
        out.append('<p class="muted">Entries are shown as they appear in the file and may not be trustworthy.</p>')
    out.append(_table(["#", "When", "Type", "What happened"],
                      [tuple(e(c) for c in row) for row in r["timeline"]], numeric=()))
    if r["timeline_truncated"]:
        out.append(f'<p class="muted">{r["timeline_truncated"]} later entries are not shown.</p>')
    out.append("<h2>What this report does and doesn't prove</h2><p><strong>It shows:</strong></p><ul>")
    out += [f"<li>{e(p)}</li>" for p in r["proves"]]
    out.append("</ul><p><strong>It does not show:</strong></p><ul>")
    out += [f"<li>{e(p)}</li>" for p in r["does_not_prove"]]
    out.append("</ul></body></html>\n")
    return safe_text("".join(out))


def render(result: VerifyResult, fmt: str = "html") -> str:
    if fmt == "html":
        return render_html(result)
    if fmt in ("md", "markdown"):
        return render_markdown(result)
    raise ValueError('format must be "html" or "md"')


__all__ = ["build_report", "render", "render_html", "render_markdown", "INTACT", "TAMPERED", "INCOMPLETE"]
