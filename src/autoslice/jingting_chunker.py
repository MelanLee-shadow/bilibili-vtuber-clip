"""Chunk planning for the jingting second-listen (agy refine) stage.

Whole-session contexts (30min / 1.2GB) are exactly where gemini-3.5-flash is
unreliable: >30min videos are a documented empty-response failure mode, and the
practitioner consensus for transcription-accuracy work is 5-10 minute chunks
(antigravity-cli#76, gemini-cli#24290, Gemini video-understanding docs).  This
module splits a context draft SRT into ~5 minute chunks at cue gaps, so each
agy call sees a small clip plus the draft cues that belong to it, and merges
the per-chunk refined texts back onto the untouched original timeline.

Draft timing stays the single authority end to end: chunk drafts keep the
original cue indices, merge only transplants text, and the merged output is
timing-identical to the input draft by construction.
"""

from __future__ import annotations


from .text.jingting_chunker import SrtCue as SrtCue, parse_srt_cues as parse_srt_cues  # noqa: F401


def _format_srt_time(ms: int) -> str:
    seconds, millis = divmod(max(0, ms), 1000)
    minutes, sec = divmod(seconds, 60)
    hours, minute = divmod(minutes, 60)
    return f"{hours:02d}:{minute:02d}:{sec:02d},{millis:03d}"
