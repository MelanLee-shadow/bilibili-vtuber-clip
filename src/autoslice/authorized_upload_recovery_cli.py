"""Crash-safe completion for manifest-bound uploads.

The uploader process can create a remote archive before local sidecars or the
terminal ledger row are durable.  This module keeps that recovery path out of
the already-large public CLI while preserving its adapters and policy gates.
"""

from __future__ import annotations


class UploadRecoveryError(RuntimeError):
    """An explicit-BVID recovery cannot prove the original upload binding."""


def _complete_response_payload(payload: str) -> bool:
    """An inner closing brace or unterminated string cannot complete a frame."""
    stack = []
    quoted = escaped = False
    for index, character in enumerate(payload):
        if quoted:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                quoted = False
        elif character == '"':
            quoted = True
        elif character in "{([":
            stack.append(character)
        elif character in "})]":
            if not stack or stack.pop() != {"}": "{", ")": "(", "]": "["}[character]:
                return False
            if not stack and index != len(payload) - 1:
                return False
    return not quoted and not stack
