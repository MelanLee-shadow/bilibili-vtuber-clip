"""A check's input that exists in principle but cannot be read stops the step, named; it never degrades into "nothing
there" (2010-06-09 行政: 0_290910_trim wrote its title without the published titles, the registry projection having
failed on a permission error; step 8 skipped its speech check with no dictation).  The runner records InputUnreadable as
INPUT_UNREADABLE with what could not be read.  The intro of a successor's published manuscript is not read here: its one
reader is intro_attestation (IntroNotAttested, the upload manifest of the version online), never the original clip's directory.

A file that may legitimately be absent (a clip kind that never writes it, a first run) is told apart by the caller: only
`exists()` decides "absent"; a file that is there and cannot be read or parsed is this error, never "absent".
"""

from __future__ import annotations

import json
from pathlib import Path

INPUT_UNREADABLE = "INPUT_UNREADABLE"


class InputUnreadable(RuntimeError):
    """`what` (the input the check needed) could not be read: `cause` says why."""

    def __init__(self, what: str, cause: BaseException | str) -> None:
        why = f"{type(cause).__name__}: {cause}" if isinstance(cause, BaseException) else cause
        super().__init__(f"{what} 读不到：{why!s:.400}")


def optional_json(path: Path, what: str) -> object | None:
    """The JSON at `path`, or None when there is no such file; InputUnreadable when it is there and cannot be read."""
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InputUnreadable(what, exc) from exc
