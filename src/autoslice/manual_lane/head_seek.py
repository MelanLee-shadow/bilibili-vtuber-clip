"""When an input-side `-ss` into a recorder's FLV is safe: the one decision `source_read` (cuts, the silence probe) and `replay_align.pcm` share.

ffmpeg's FLV seek cannot land in the first fraction of a second.  On the production machine (ffmpeg 4.4.2) a recording whose first video
packet is at pts 0.033 (dts 0) decoded its sound from 0.661 s when asked for 0, 0.033, 0.05 or 0.1 s, and from where it was asked for 0.15 s
and later.  A reader that needs sample n to be the sound at `start + n / rate` on the file's own clock makes no input seek for a start in the
head, decodes from the beginning and drops the part before `start` after decoding (an output-side `-ss`, or a trim); the part decoded for
nothing is at most `HEAD_S` seconds.  (A seek to 0 on a joined FLV, a trim or compilation source, is the same defect: 1677890_trim,,
lost 「那个切」 at its head to the silence `aresample first_pts=0` filled in.)
"""

from __future__ import annotations

HEAD_S = 1.0     # an input-side seek to less than this is not made (measured shifted up to 0.1 s; 0.15 s is exact: ten times the margin)


def seek_point(at_s: float) -> float:
    """Where the input-side seek that reaches `at_s` is made: `at_s`, or 0.0 (no seek) when `at_s` lies in the head of the file.  What
    lies between this point and `at_s` is read and thrown away after decoding."""
    return at_s if at_s >= HEAD_S else 0.0


def input_seek(point_s: float) -> list[str]:
    """The ffmpeg arguments of the input-side seek to a point `seek_point` gave: none for 0."""
    return ["-ss", f"{point_s:.3f}"] if point_s > 0 else []
