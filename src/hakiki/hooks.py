"""Checkpoint hooks: send each checkpoint somewhere the agent's operator cannot edit.

Pass a hook to ``Ledger(on_checkpoint=...)``. It is called with each
checkpoint as a dict, in order, on a background thread, so a slow hook never
holds up a tool call. Call ``ledger.close()`` to wait for deliveries.
"""

from __future__ import annotations

import urllib.error
import urllib.request
from collections.abc import Callable, Mapping

from ._version import __version__
from .entry import canonical


class CheckpointHookError(RuntimeError):
    """Raised when a checkpoint hook fails and the ledger was told to raise."""


def webhook(url: str, *, headers: Mapping[str, str] | None = None, timeout: float = 10.0) -> Callable[[dict], None]:
    """A hook that POSTs each checkpoint as JSON to ``url``.

    Any network error or non-2xx response raises, so the ledger records the
    failure (and raises on its next call, with ``on_checkpoint_error="raise"``).
    """
    if not url.startswith(("https://", "http://")):
        raise ValueError("webhook needs an http:// or https:// URL")
    base = {"Content-Type": "application/json", "User-Agent": f"hakiki/{__version__}"}
    all_headers = {**base, **dict(headers or {})}

    def send(checkpoint: dict) -> None:
        request = urllib.request.Request(url, data=canonical(checkpoint), headers=all_headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - scheme checked above
                response.read()
        except urllib.error.HTTPError as exc:
            exc.close()  # release the connection before the ledger records the failure
            raise

    return send


__all__ = ["CheckpointHookError", "webhook"]
