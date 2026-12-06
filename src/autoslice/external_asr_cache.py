"""Transcripts of other people's clips, kept across clips and rounds by what the audio is.

The transcript of one part of an external video depends on the audio alone, never on which of our clips asked for it.  An
entry is therefore keyed by (bvid, cid, SHA-256 of the audio bytes that were actually fetched), written only for a complete,
successful transcription, and read by every later check that fetches the same bytes: the external side of a duplicate check
costs one ASR call per audio, not one per clip per round (12-06: three clips re-transcribed the same two videos every round
and kept the free recognisers throttled).  An unreadable or mismatched entry is a miss with a note in the receipt, never a
silent one.  Nothing here decides a duplicate: our own subtitles are compared again every time."""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import math
import os
from pathlib import Path
import re

from src.autoslice.public_bilibili_search import Json, JsonMap, obj

SCHEMA = 'external-asr-cache.v1'
_SHA256 = re.compile(r'[0-9a-f]{64}\Z')


class ExternalAsrCache:
    """`root` is the directory of the entries; None disables the cache (every load misses, nothing is stored)."""

    def __init__(self, root: Path | None) -> None:
        self.root = root

    def path(self, bvid: str, cid: int, media_sha256: str) -> Path:
        if self.root is None or not _SHA256.fullmatch(media_sha256):
            raise ValueError('cache entry needs a root and a SHA-256 media fingerprint')
        return self.root / f'{bvid}-{cid}-{media_sha256}.json'

    def load(self, bvid: str, cid: int, media_sha256: str) -> tuple[JsonMap | None, JsonMap | None]:
        """(entry, note): the entry when it holds a complete transcript of exactly this audio; `note` is the receipt line for a
        hit, or for an entry that was there but could not be used (it is then a miss)."""
        if self.root is None:
            return None, None
        path = self.path(bvid, cid, media_sha256)
        try:
            text = path.read_text(encoding='utf-8')
        except FileNotFoundError:
            return None, {'status': 'MISS'}
        except OSError as exc:
            return None, {'status': 'UNUSABLE', 'file': path.name, 'reason': f'{type(exc).__name__}: {exc}'}
        try:
            entry = obj(json.loads(text), 'cache entry')
            if (entry.get('schema') != SCHEMA or entry.get('bvid') != bvid
                    or entry.get('cid') != cid or entry.get('media_sha256') != media_sha256):
                raise ValueError('entry is not for this audio')
            utterances = entry.get('utterances')
            if not isinstance(utterances, list) or not utterances or not all(_utterance_ok(u) for u in utterances):
                raise ValueError('entry holds no complete transcript')
        except ValueError as exc:
            return None, {'status': 'UNUSABLE', 'file': path.name, 'reason': f'{type(exc).__name__}: {exc}'}
        return entry, {'status': 'HIT', 'file': path.name, 'provider': entry.get('provider'),
                       'transcribed_at': entry.get('transcribed_at')}

    def store(self, bvid: str, cid: int, media_sha256: str, result: JsonMap, now: dt.datetime) -> JsonMap | None:
        """Write the entry for `result`, a complete free-ASR answer (atomic replace).  Returns None when the cache is off, the
        receipt note otherwise; a failed write is noted, not raised: the transcript itself is good and is still used."""
        if self.root is None:
            return None
        path = self.path(bvid, cid, media_sha256)
        entry: JsonMap = {'schema': SCHEMA, 'bvid': bvid, 'cid': cid, 'media_sha256': media_sha256, 'provider': result.get('provider'),
                 'elapsed_s': result.get('elapsed_s'), 'transcribed_at': now.isoformat(), 'utterances': result.get('utterances')}
        tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(entry, ensure_ascii=False) + '\n', encoding='utf-8')
            os.replace(tmp, path)
        except OSError as exc:
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)
            return {'status': 'STORE_FAILED', 'file': path.name, 'reason': f'{type(exc).__name__}: {exc}'}
        return {'status': 'STORED', 'file': path.name}


def _utterance_ok(value: Json) -> bool:
    if not isinstance(value, dict):
        return False
    start, end, text = value.get('start_time'), value.get('end_time'), value.get('transcript')
    return (all(isinstance(t, (int, float)) and not isinstance(t, bool) and math.isfinite(t) for t in (start, end))
            and isinstance(text, str) and bool(text.strip()))
