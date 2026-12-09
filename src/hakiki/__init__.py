"""Hakiki: the tech log for AI agents.

A signed, hash-chained record of what an agent did, which model it ran on and
who approved each action.
"""

from ._version import __version__
from .checkpoint import make_checkpoint, read_checkpoints
from .hooks import CheckpointHookError, webhook
from .keys import (
    Signer,
    generate_keypair,
    key_id,
    load_private_key,
    load_public_key,
    save_private_key,
    save_public_key,
)
from .ledger import Approval, ApprovalGrant, ApprovalRejected, Ledger, LogChangedError, LogVerificationError
from .verify import INCOMPLETE, INTACT, TAMPERED, VerifyResult, verify

__all__ = [
    "Ledger",
    "Approval",
    "ApprovalRejected",
    "ApprovalGrant",
    "LogChangedError",
    "LogVerificationError",
    "CheckpointHookError",
    "webhook",
    "generate_keypair",
    "Signer",
    "verify",
    "VerifyResult",
    "INTACT",
    "TAMPERED",
    "INCOMPLETE",
    "key_id",
    "load_private_key",
    "load_public_key",
    "save_private_key",
    "save_public_key",
    "make_checkpoint",
    "read_checkpoints",
    "__version__",
]
