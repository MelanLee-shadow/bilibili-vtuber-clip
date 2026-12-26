#!/usr/bin/env python3
"""Read-only public comparison of one package, with a JSON receipt."""
from __future__ import annotations

import argparse
from dataclasses import replace
import datetime as dt
import json
import math
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.autoslice.external_duplicate_check import (
    PublicAudioASR, PublicBilibili, _RecheckDeadline, _within_budget, check, load_package,
)
from src.autoslice.timely_term_crawler import BoundedHttpClient


def _validate_audio_provider(raw: str) -> str:
    value = raw.strip()
    if value == 'auto':
        return 'auto'
    from scripts import free_asr_client as fac
    parts = [p.strip() for p in value.split(',') if p.strip()]
    if not parts:
        raise argparse.ArgumentTypeError("empty --audio-provider value")
    unknown = [p for p in parts if p not in fac.PROVIDERS]
    if unknown:
        allowed = ', '.join(sorted(fac.PROVIDERS))
        raise argparse.ArgumentTypeError(
            f"unknown audio provider(s): {', '.join(unknown)} "
            f"(expected 'auto' or comma-separated subset of: {allowed})"
        )
    return ','.join(parts)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package', type=Path, required=True, help='JSON: candidate_id, recording_date, participants [[streamer aliases],[guest aliases]], source_intervals [{recording,start_seconds,end_seconds}], duration_seconds, srt (relative to JSON), own_uploader_mids, subtitle_stage (final/source_preview), optional search_terms [source-grounded topic terms for undated titles]; at most 8 queries total')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--progress', type=Path, help='Atomic per-candidate progress, bound to the manifest')
    parser.add_argument('--manifest-sha256', help='Upload manifest SHA-256 for progress binding')
    parser.add_argument('--max-seconds', type=float, help='Whole comparison time budget in seconds')
    parser.add_argument('--max-age-seconds', type=float, help='Progress rows older than this are compared again')
    parser.add_argument('--evidence-dir', type=Path, help='Save public JSON responses for offline replay')
    parser.add_argument('--max-videos', type=int, default=20)
    parser.add_argument('--max-requests', type=int, default=100)
    parser.add_argument('--audio-work-dir', type=Path, help='Temporary public audio directory; audio is deleted after transcription')
    parser.add_argument('--asr-cache-dir', type=Path, help='Transcripts of external audio kept by (bvid, cid, audio SHA-256); read before any recogniser is asked')
    parser.add_argument('--no-audio-asr', action='store_true', help='Disable public audio ASR fallback')
    parser.add_argument('--audio-provider', default='auto', type=_validate_audio_provider,
                        help='ASR provider order for external clips lacking public subtitles (default: auto, respects bcut_enabled)')
    parser.add_argument('--upload-account', choices=('required', 'if-configured'),
                        help="Add this host's upload account (lane_publish.json, its login) to own_uploader_mids; "
                             "if-configured skips it on a host without an uploader")
    return parser


def main() -> int:
    parser = _build_parser()
    args = parser.parse_args()
    if not 1 <= args.max_requests <= 200:
        parser.error('--max-requests must be 1..200')
    if args.max_seconds is not None and (not math.isfinite(args.max_seconds) or args.max_seconds <= 0):
        parser.error('--max-seconds must be positive')
    deadline = time.monotonic() + args.max_seconds if args.max_seconds is not None else None
    now = dt.datetime.now(dt.timezone.utc)
    client = BoundedHttpClient(allowed_hosts=frozenset({'bilibili.com', 'hdslb.com'}),
                               max_requests=args.max_requests, timeout_seconds=12, now=now)
    audio = None if args.no_audio_asr else PublicAudioASR(
        work_dir=args.audio_work_dir, cache_dir=args.asr_cache_dir, provider=args.audio_provider,
        evidence_dir=args.evidence_dir / 'audio-asr' if args.evidence_dir else None)
    candidate_id = args.package.stem
    try:
        with _within_budget(deadline):
            package = load_package(args.package)
            candidate_id = package.candidate_id
            if args.upload_account:
                from src.autoslice.lane_publish import bili
                from src.autoslice.lane_publish.common import Config, base
            if args.upload_account == 'required' or (args.upload_account and (base() / 'lane_publish.json').is_file()):
                package = replace(package, own_uploader_mids=tuple(dict.fromkeys((*package.own_uploader_mids, bili.account_mid(Config.load())))))
        remaining = None if deadline is None else deadline - time.monotonic()
        if remaining is not None and remaining <= 0:
            raise _RecheckDeadline
        result = check(package, PublicBilibili(client, now=now, evidence_dir=args.evidence_dir),
                       max_videos=args.max_videos, audio_asr=audio, progress_path=args.progress,
                       manifest_sha256=args.manifest_sha256, budget_seconds=remaining, max_age_seconds=args.max_age_seconds)
    except _RecheckDeadline:
        result = {'candidate_id': candidate_id, 'search_status': 'INCOMPLETE', 'decision': 'INCOMPLETE',
                  'complete': False, 'block_upload': True, 'completed_count': 0, 'remaining_count': None, 'videos': []}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    fields = ('candidate_id', 'search_status', 'decision', 'block_upload', 'completed_count', 'remaining_count',
              'completed_parts', 'stalled_part', 'unfinished_parts', 'progress_reset')
    print(json.dumps({k: result[k] for k in fields if k in result}, ensure_ascii=False))
    if not result['complete']:
        return 9
    return 3 if result['block_upload'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
