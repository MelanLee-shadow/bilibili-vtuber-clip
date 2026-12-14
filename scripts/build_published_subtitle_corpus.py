#!/usr/bin/env python3
"""Export the published subtitle corpus: the Han-character runs of the clean final subtitles of the clips already published.

The noun settlement (noun_common) asks whether a heard word is a plain word of the language.  Besides the pinyin library's phrase
dictionary it reads this corpus: a word that stands as ordinary text in a published subtitle is a plain word, whoever it meant
there.  Sources, followed from their producers and nothing else:

  reports/publication-evidence-*/BV*/final.srt        the final subtitles the publication evidence keeps for each published clip
  assets/lidousha/**/<id>.reviewed.srt                the owner-reviewed subtitles of a candidate the publication registry
                                                      (assets/lidousha/publication_registry.v1.json) marks published or released_for_upload

Output assets/manual_lane/published_subtitle_corpus.v1.json: the sorted, de-duplicated runs of two or more consecutive Han
characters (punctuation, spaces, Latin and line ends break a run), no timing, no speaker, no id.  `--check` exits 1 when the
committed asset is not what the sources give.  The public export strips the asset, this script and its test (the sources are private).

  python3 scripts/build_published_subtitle_corpus.py [--write | --check]
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from src.autoslice.manual_lane import subtitle_track, writing_canon

OUT = "assets/manual_lane/published_subtitle_corpus.v1.json"
SCHEMA = "published-subtitle-corpus.v1"
REGISTRY = "assets/lidousha/publication_registry.v1.json"
RELEASED = ("published", "released_for_upload")
EVIDENCE_GLOB = "reports/publication-evidence-*/BV*/final.srt"
REVIEWED_GLOB = "assets/lidousha/**/*.reviewed.srt"
RUN = re.compile(r"[一-鿿]{2,}")


def tracked(root: Path, pattern: str) -> list[str]:
    """The committed files matching `pattern` as a git pathspec matches it (`*` crosses `/`: the evidence glob takes
    BV*/pkg/final.srt too): `git ls-files` in a checkout (an untracked local file is no source); a tree without .git is an
    archive of the commit (the CI tree, scripts/_export_oss_drift.list_tracked_files), every file of it committed."""
    if not (root / ".git").exists():
        files = (p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
        return sorted(f for f in files if fnmatch.fnmatchcase(f, pattern))
    out = subprocess.run(["git", "-C", str(root), "ls-files", pattern], capture_output=True, text=True, check=True).stdout
    return sorted(out.split("\n")[:-1])


def sources(root: Path) -> list[str]:
    """The subtitle files the corpus is made of: relative paths, sorted."""
    registry = json.loads((root / REGISTRY).read_text(encoding="utf-8"))["entries"]
    released = {e["candidate_id"] for e in registry if e["status"] in RELEASED}
    reviewed = [p for p in tracked(root, REVIEWED_GLOB) if Path(p).name.split(".")[0] in released]
    return sorted({*tracked(root, EVIDENCE_GLOB), *reviewed})


def build(root: Path) -> dict[str, object]:
    files = sources(root)
    runs: set[str] = set()
    for rel in files:
        for cue in subtitle_track.parse_blocks((root / rel).read_text(encoding="utf-8")):
            runs.update(RUN.findall(writing_canon.join_lines(str(cue["text"]))))
    return {"schema": SCHEMA, "sources": {"evidence": EVIDENCE_GLOB, "reviewed": REVIEWED_GLOB, "registry_statuses": list(RELEASED),
                                          "files": len(files)}, "runs": sorted(runs)}


def render(doc: dict[str, object]) -> str:
    return json.dumps(doc, ensure_ascii=False, indent=0) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    text = render(build(ROOT))
    path = ROOT / OUT
    if args.write:
        path.write_text(text, encoding="utf-8")
        return 0
    if args.check and path.read_text(encoding="utf-8") != text:
        print(f"{OUT} is not what its sources give; run with --write", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
