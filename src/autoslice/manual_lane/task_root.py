"""The run writes only under the task root it was started on (invariant of a sandbox: h1213-sandbox-abs-path-fix).

A clip's state records absolute paths (the clip's work directory on the media host, a retitle plan directory ...).  A task
copied into another root carries them unchanged, so a run on the copy would write into the directory of the task it was
copied from.  The relation checked here: every write target of a command lies under the command's task directory or the
work root it runs with (layout.write_roots; a sandbox's work root is `<task>/.work-root`).  `confine` is called at the
write primitives (the remotes' script directory and `put`, a recorded plan directory before it is removed or written), so a
member that enters later reaches the check without being listed.  Shared inputs (source recordings, caches, the shared
assets) are read, never written, through these primitives, so they need no exemption.  Before a command is bound
(library use, tests) there is no task root and nothing is checked.  Paths are compared as normalised text: a symlink
inside a root is the owner's choice.
"""

from __future__ import annotations

import os
from pathlib import PurePath

from .layout import write_roots
from .state import StateError


class WriteOutsideTaskRoot(StateError):
    """A write target lies outside the task root the command was started on (WRITE_OUTSIDE_TASK_ROOT)."""


def confine(path: str | PurePath, what: str) -> str:
    """`path` as given, when it lies under one of this run's write roots (or no task is bound); else refused loudly."""
    roots = write_roots()
    target = os.path.normpath(str(path))
    if roots and not any(target == root or target.startswith(root.rstrip("/") + "/") for root in roots):
        raise WriteOutsideTaskRoot(
            f"WRITE_OUTSIDE_TASK_ROOT: {what} {target} lies outside this run's task root ({' and '.join(roots)}); a copied "
            "task's recorded path points into the task it was copied from. Nothing was written there.")
    return str(path)
