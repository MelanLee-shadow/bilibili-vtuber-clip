"""A copy that has no recorder journal (the N100 copy) is judged by the wall clock its own files show, not left UNKNOWN.

Witness (carV4 4cbd8cba7): `scan` gave every file of a journal-less copy UNKNOWN, so a continuous second copy could never fill a gap.  A file is
continuous when the next file of the copy opens exactly where its media ends (a rolled recording), or when its mtime is where its media ends;
only then is `recording_continuity.classify` given the wall span.  Anything else stays UNKNOWN.  Synthetic media, no network.
"""

import os

import replay_world as w
from ops.recording import recording_continuity as continuity

from src.autoslice.manual_lane import replay_rescue_merge as rm
from src.autoslice.manual_lane.replay_rescue_config import Copy, HostConfig


def test_a_copy_without_a_journal_is_continuous_where_the_wall_clock_agrees_with_the_media_and_unknown_elsewhere(tmp_path):
    copy_dir = tmp_path / "n100" / w.ROOM / w.DATE
    copy_dir.mkdir(parents=True)
    sig = w.live(60)
    names = {}
    for key, start, seconds in (("rolled", 0, 30), ("closed_by_mtime", 30, 20), ("unproven", 100, 10), ("last", 400, 10)):
        path = copy_dir / f"{w.stem_for(start)}.flv"
        w.write_media(path, sig[: int(seconds * w.SR)])
        names[key] = path
    os.utime(names["closed_by_mtime"], (w.STREAM_START + 50, w.STREAM_START + 50))      # closed at 30 + 20: where its media ends
    cfg = HostConfig(True, (Copy("n100", str(tmp_path / "n100")),), ("fake",), "", None)
    notes: list[str] = []
    found = rm.scan(w.job_for(tmp_path, (), ((60, 400),), config=cfg), None, notes)
    verdicts = {f.path.stem: f.verdict for f in found}
    assert verdicts == {names["rolled"].stem: continuity.CONTINUOUS, names["closed_by_mtime"].stem: continuity.CONTINUOUS,
                        names["unproven"].stem: continuity.UNKNOWN, names["last"].stem: continuity.UNKNOWN}, (verdicts, notes)
