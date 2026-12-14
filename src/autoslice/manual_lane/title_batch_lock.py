"""The batch's title lock, held only where a title is claimed.

The clips of one batch write their titles so that each sees the titles the others have already written
(title_history.recent_titles reads title/title.txt; 11-23: ten clips reached step 6 together, each saw only the batch's
old titles, and ten titles opened 「游戏里」).  What that needs is one read-check-write: read the batch's written titles,
check the pick's opener against them, write title/title.txt.  Reading the clip, the writer, the blind read and the judges
touch nothing the other clips share, so they run outside the lock (12-12: a batch of six waited 15-35 minutes on one
another's model time).

If the pick clashes with a title another clip wrote while this one was being made, the pick is made again inside the
lock, as it was when the whole title half ran under it: `claim` raises OpenerClash and `pick_title` runs `_pick_title`
once more with the lock held, so every check sees the batch as it then is."""
from __future__ import annotations

import contextlib
import fcntl
import threading
from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .runner import Ctx
    from .state import CpaEvent

LOCK_NAME = ".title-batch.lock"


class OpenerClash(Exception):
    """The pick opens like a title written since its checks ran.  `cpa` and `process` are what the first pass spent and
    said: the second pass's record starts with them."""

    def __init__(self, alike: str, title: str, cpa: list[CpaEvent], process: list[str]) -> None:
        super().__init__(f"标题「{title}」的开头和本批刚写定的「{alike}」一样")
        self.cpa, self.process = cpa, [*process, f"选定的标题「{title}」的开头和本批刚写定的「{alike}」一样：在批锁内重选"]


@contextlib.contextmanager
def held(ctx: Ctx) -> Iterator[bool]:
    """The batch's title lock, re-entrant within a thread; yields whether the thread already held it (the whole pick
    is being made under it)."""
    if getattr(ctx, "_title_batch_lock_owner", None) == threading.get_ident():
        yield True
        return
    with open(ctx.state.path.parent / LOCK_NAME, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        ctx._title_batch_lock_owner = threading.get_ident()
        try:
            yield False
        finally:
            del ctx._title_batch_lock_owner


def claim(ctx: Ctx, names: Sequence[str], title: str, *, check: bool,
          cpa: list[CpaEvent], process: list[str]) -> None:
    """Write `title` to title/title.txt (what the batch's other clips read) under the lock.  `check`: the title
    came out of the checks and judges (not a published title kept, not the owner's), so the batch_opener rule is
    checked once more against the batch as it is now, unless the lock was already held for the whole pick."""
    from . import title_history
    from .step6_title import batch_alike
    from .step_io import _local

    with held(ctx) as whole:
        if check and not whole:
            history = title_history.recent_titles(ctx.state.path, ctx.clip_dir, str(ctx.state.data["clip"].get("cid") or ""), ctx=ctx)
            if alike := batch_alike(title, names, history.batch):
                raise OpenerClash(alike[0], title, cpa, process)
        _local(ctx, "title/title.txt").write_text(title + "\n", encoding="utf-8")
