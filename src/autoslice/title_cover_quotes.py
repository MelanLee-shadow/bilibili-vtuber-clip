"""Final-subtitle quote and candidate checks; no media, ASR or title-as-source."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

from .title_quote_check import QUOTES as QUOTES
from .title_quote_check import check_title_quotes as check_title_quotes  # noqa: F401
from .title_quote_check import final_cues as final_cues, find_condensed as find_condensed, find_quote as find_quote


def aligned_quote_subtitles(record: Mapping, final_srt: str) -> str:
    """Accept an existing speaker SRT only when every final cue still matches."""
    if not final_cues(final_srt):
        raise ValueError("TITLE_FINAL_SUBTITLES_REQUIRED")
    raw_path = record.get("speaker_review_srt_path")
    if not raw_path:
        return final_srt
    path = Path(str(raw_path))
    if path.is_symlink() or not path.is_file():
        raise ValueError("TITLE_SPEAKER_SUBTITLES_MISSING")
    speaker_text = path.read_text(encoding="utf-8")

    def identity(text):
        return [(r["cue"], r["timing"], r["text"]) for r in final_cues(text)]

    if identity(speaker_text) != identity(final_srt):
        raise ValueError("TITLE_SPEAKER_SUBTITLES_NOT_ALIGNED")
    return speaker_text


def check_cover_quotes(lines: list[str], final_srt: str) -> list[dict]:
    result = []
    for line in lines:
        body = re.split(r"[：:]", line, maxsplit=1)[-1]
        quoted = any(QUOTES.findall(line))
        match = find_quote(body, final_srt) or (find_condensed(body, final_srt) if quoted else None)
        result.append(
            {
                "line": line,
                "status": "VERBATIM" if match else "MISSING_QUOTE" if quoted else "PARAPHRASE",
                "match": match,
                "semantic_review_required": not bool(match),
            }
        )
    return result
