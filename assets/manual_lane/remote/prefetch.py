"""Ask independent questions at once, take their answers in order.

pick_frame.py asks its per-frame questions (is the frame clean, is her face in it) for the candidate frames one after
another and stops at the first frame that will do.  What one frame is asked does not depend on another frame, so up to
`workers` frames are asked ahead of the one being decided on (the first one alone, so that a provider that is down is
found out by one frame).  The answers are taken in the frames' own order, so the frame chosen, the rows recorded and the
questions asked of it are what the one-by-one loop gave.  Only the frames already running when the decision fell are
asked for nothing: at most `workers`, each recorded with its call.  Antigravity keeps its own limit on how many of
them it takes at once (agy_cli.py), so this adds no pressure on it."""
from concurrent.futures import ThreadPoolExecutor

_END = object()


class Prefetch:
    """`with Prefetch(items, work, workers) as results: for item, result in results: ...`.  `work(item)` runs in a
    thread; a failure in it is raised where its result is taken.  `workers` of 1 asks nothing ahead (no thread at all).
    Leaving the block drops the frames not started and waits for those running, so their calls are on record."""

    def __init__(self, items, work, workers):
        self.items, self.work, self.workers = list(items), work, max(1, int(workers))
        self.pool = ThreadPoolExecutor(max_workers=self.workers) if self.workers > 1 else None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if self.pool is not None:
            self.pool.shutdown(wait=True, cancel_futures=True)

    def __iter__(self):
        if self.pool is None:
            for item in self.items:
                yield item, self.work(item)
            return
        later, pending = iter(self.items), []

        def ask_ahead(count):
            while len(pending) < count and (item := next(later, _END)) is not _END:
                pending.append((item, self.pool.submit(self.work, item)))
        ask_ahead(1)                  # the first frame alone: a provider that is down is found out by one frame, not by `workers`
        while pending:
            head, future = pending.pop(0)
            result = future.result()
            ask_ahead(self.workers)   # its answer is in: the next frames are asked before this one is decided on
            yield head, result


def parallel_map(work, items, workers):
    """[work(item) for item in items], for questions that are all asked whatever the answers are (the sheets of the signature
    move, the frames of the host-face search): the first alone, then the rest up to `workers` at once, so nothing more is
    asked than one by one.  A failure is raised where its turn comes."""
    items = list(items)
    if int(workers) <= 1 or len(items) <= 1:
        return [work(item) for item in items]
    first = work(items[0])
    with ThreadPoolExecutor(max_workers=int(workers)) as pool:
        return [first, *pool.map(work, items[1:])]
