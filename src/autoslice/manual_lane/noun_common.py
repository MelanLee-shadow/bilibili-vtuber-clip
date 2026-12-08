"""Is a heard spelling an ordinary word of the language - decided in code, for the noun settlement (administrator 2010-06-09).

Two data, their union, no dependency added:
  (a) the pinyin library's phrase dictionary (acoustic_pinyin.phrase_words): the word is in it, or a part of one of its phrases
      (理解 in 「肌劈理解」, 道是 in 「有道是」);
  (b) the corpus of the subtitles of clips already published (assets/manual_lane/published_subtitle_corpus.v1.json, made by
      scripts/build_published_subtitle_corpus.py from their producers): the word stands as plain text in one of them.  Who it meant
      there is not asked; a nickname is a registered alias and settles by its own spelling (`seen`), so it is not killed by this.
A word that hits either is common: a graph spelling written over it needs `seen`, the spelling ITSELF found in the clip
(its subtitles, an SC, a record read aloud, the screen, the recorded chat); another name of the same object does not count.
A word that hits neither is not judged (`judged` False): the prompt alone stands, and the process record says so.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from src.autoslice.text import acoustic_pinyin

CORPUS = Path(__file__).resolve().parents[3] / "assets/manual_lane/published_subtitle_corpus.v1.json"


@lru_cache(maxsize=1)
def corpus_text() -> str:
    """The corpus runs joined by newlines; empty when the asset is absent (the public export strips it: its sources are private)."""
    if not CORPUS.is_file():
        return ""
    return "\n".join(json.loads(CORPUS.read_text(encoding="utf-8"))["runs"])


def in_phrase_dict(word: str) -> bool:
    return len(word) >= 2 and any(word in phrase for phrase in acoustic_pinyin.phrase_words())


def in_published(word: str) -> bool:
    return len(word) >= 2 and word in corpus_text()


@lru_cache(maxsize=4096)
def is_common(word: str) -> bool:
    """The word hits the phrase dictionary or the published subtitles (two characters at least)."""
    return in_phrase_dict(word) or in_published(word)


def seen(spelling: str, standalone: list[tuple[str, str, str]], chat: list[tuple[str, str]], masked: list[str]) -> str:
    """Where this spelling itself stands in the clip, or "": the clip's subtitles (`masked`: the asked places taken out, so the
    heard word does not count for itself), an SC / read-aloud / screen text (`standalone`), the recorded chat (`chat`)."""
    if any(spelling in t for t in masked):
        return "subtitle"
    if (row := next((r for r in standalone if spelling in r[2]), None)) is not None:
        return row[0]
    return "danmaku" if any(spelling in r[1] for r in chat) else ""
