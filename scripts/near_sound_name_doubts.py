#!/usr/bin/env python3
"""Dry run of the near-sound name doubt (src/autoslice/manual_lane/near_sound_terms.py) on final subtitles.

    python scripts/near_sound_name_doubts.py FINAL.srt [FINAL.srt ...] [--table proper_nouns.json]

Prints, per file, the sentences the step-3 pass would mark as spelling doubts: the sentence, the established term and
the near-sound variant.  No model call, no relisten, no network, nothing is written.  The proper-noun table is the
shipped one unless --table names another file.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("srt", nargs="+", type=Path)
    parser.add_argument("--table", type=Path, help="a proper-noun table file instead of assets/manual_lane/proper_nouns.json")
    args = parser.parse_args(argv)
    from src.autoslice.manual_lane import name_match, near_sound_terms
    from src.autoslice.manual_lane.srt_text import parse_srt

    if args.table:
        name_match.PROPER_NOUNS = args.table
        for fn in (name_match.table_rows, name_match.sound_key):
            fn.cache_clear()
    table = near_sound_terms.table_terms()
    total = 0
    for path in args.srt:
        cues = parse_srt(path.read_text(encoding="utf-8"))
        texts = {c["id"]: c["text"] for c in cues}
        hits = near_sound_terms.scan(texts, table=table)
        total += len(hits)
        print(f"{path}: {len(cues)} cues, {len(hits)} doubt(s)")
        for h in hits:
            print(f"  cue {h.cue_id}: 「{texts[h.cue_id]}」  term 「{h.term}」({h.source}, {h.term_cues} cues)  variant 「{h.written}」")
    print(f"total {total} doubt(s) in {len(args.srt)} file(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
