"""Record and run tool calls from OpenAI and Anthropic tool-use responses.

Neither SDK is imported: responses can be SDK objects or plain dicts.
``tools`` maps tool names to Python functions. Functions already decorated
with ``@ledger.tool`` keep their approval settings; plain functions are run
through ``ledger.call`` (or ``ledger.acall`` in the async helpers). Errors and
rejections are recorded in the log and returned to the model as error results
rather than raised.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Callable, Mapping
from typing import Any

from .ledger import ApprovalRejected, Ledger


def _get(obj: Any, key: str, default=None):
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _as_text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, default=str)


def _parse_json_args(raw: Any) -> Any:
    """Arguments as a dict, or None if they are not a JSON object.

    Providers send "", whitespace or "null" for a tool with no parameters.
    """
    if raw is None or isinstance(raw, dict):
        return raw or {}
    if isinstance(raw, str) and not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return None
    return {} if parsed is None else parsed


def _lookup(
    ledger: Ledger, tools: Mapping[str, Callable], name: str, args: Any
) -> tuple[Callable | None, tuple[str, bool]]:
    """The tool to run, or an error result (recorded in the log) if there is none."""
    fn = tools.get(name)
    if fn is None or not isinstance(args, dict):
        error = "UnknownTool" if fn is None else "InvalidArguments"
        ledger._append("tool_error", {"tool": name, "error": error})
        return None, (f"Error: {error} for tool {name!r}", True)
    return fn, ("", False)


def _failure(exc: Exception) -> tuple[str, bool]:
    if isinstance(exc, ApprovalRejected):
        return f"Not run: {exc}", True
    return f"Error: {type(exc).__name__}: {exc}", True


def _run_one(ledger: Ledger, tools: Mapping[str, Callable], name: str, args: Any) -> tuple[str, bool]:
    """Run one tool call; return ``(content, is_error)``."""
    fn, error = _lookup(ledger, tools, name, args)
    if fn is None:
        return error
    try:
        if getattr(fn, "__hakiki_ledger__", None) is not None:
            result = fn(**args)
        else:
            result = ledger.call(name, fn, args)
    except Exception as exc:
        return _failure(exc)
    return _as_text(result), False


async def _arun_one(ledger: Ledger, tools: Mapping[str, Callable], name: str, args: Any) -> tuple[str, bool]:
    fn, error = _lookup(ledger, tools, name, args)
    if fn is None:
        return error
    try:
        if getattr(fn, "__hakiki_ledger__", None) is not None:
            result = fn(**args)
            if inspect.isawaitable(result):
                result = await result
        else:
            result = await ledger.acall(name, fn, args)
    except Exception as exc:
        return _failure(exc)
    return _as_text(result), False


def _openai_calls(response: Any) -> tuple[bool, list]:
    """``(is_responses_api, [(call_id, name, args), ...])``."""
    output = _get(response, "output")
    if output is not None:  # Responses API
        calls = [
            (_get(item, "call_id"), _get(item, "name"), _parse_json_args(_get(item, "arguments")))
            for item in output
            if _get(item, "type") == "function_call"
        ]
        return True, calls
    choices = _get(response, "choices")
    message = _get(choices[0], "message") if choices else response
    calls = []
    for call in _get(message, "tool_calls") or []:
        fn = _get(call, "function")
        calls.append((_get(call, "id"), _get(fn, "name"), _parse_json_args(_get(fn, "arguments"))))
    return False, calls


def _openai_message(responses_api: bool, call_id: Any, content: str) -> dict:
    if responses_api:
        return {"type": "function_call_output", "call_id": call_id, "output": content}
    return {"role": "tool", "tool_call_id": call_id, "content": content}


def _anthropic_uses(response: Any) -> list:
    return [
        (_get(block, "id"), _get(block, "name"), _get(block, "input") or {})
        for block in _get(response, "content") or []
        if _get(block, "type") == "tool_use"
    ]


def _anthropic_block(use_id: Any, content: str, is_error: bool) -> dict:
    block = {"type": "tool_result", "tool_use_id": use_id, "content": content}
    if is_error:
        block["is_error"] = True
    return block


def run_openai_tool_calls(ledger: Ledger, response: Any, tools: Mapping[str, Callable]) -> list:
    """Run the tool calls in an OpenAI response through the ledger.

    Accepts a Chat Completions response (or its ``message``) and returns
    ``{"role": "tool", ...}`` messages, or a Responses API response and
    returns ``{"type": "function_call_output", ...}`` items.
    """
    responses_api, calls = _openai_calls(response)
    return [_openai_message(responses_api, cid, _run_one(ledger, tools, name, args)[0]) for cid, name, args in calls]


async def arun_openai_tool_calls(ledger: Ledger, response: Any, tools: Mapping[str, Callable]) -> list:
    """Async version of :func:`run_openai_tool_calls`. Tools may be async or not."""
    responses_api, calls = _openai_calls(response)
    out = []
    for cid, name, args in calls:
        content, _ = await _arun_one(ledger, tools, name, args)
        out.append(_openai_message(responses_api, cid, content))
    return out


def run_anthropic_tool_uses(ledger: Ledger, response: Any, tools: Mapping[str, Callable]) -> list:
    """Run the ``tool_use`` blocks of an Anthropic Messages response through the ledger.

    Returns ``tool_result`` content blocks to send back in the next user message.
    """
    uses = _anthropic_uses(response)
    return [_anthropic_block(uid, *_run_one(ledger, tools, name, args)) for uid, name, args in uses]


async def arun_anthropic_tool_uses(ledger: Ledger, response: Any, tools: Mapping[str, Callable]) -> list:
    """Async version of :func:`run_anthropic_tool_uses`. Tools may be async or not."""
    return [
        _anthropic_block(uid, *(await _arun_one(ledger, tools, name, args)))
        for uid, name, args in _anthropic_uses(response)
    ]


__all__ = ["run_openai_tool_calls", "run_anthropic_tool_uses", "arun_openai_tool_calls", "arun_anthropic_tool_uses"]
