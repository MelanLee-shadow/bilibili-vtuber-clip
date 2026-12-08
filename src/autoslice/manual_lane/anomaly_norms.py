"""The norm of the anomaly sheet: the clips that went online and that nobody changed afterwards (anomaly_sheet.py).

Sources (the committed evidence of what was published, and nothing else):
  reports/publication-evidence-*/BV*/{pkg/,}final.srt   the final subtitles of a published clip; {pkg/,}speaker.srt and
                                                         pkg/final.ass beside it, when the evidence kept them
A clip is *changed* (and so no norm) when the channel's review_findings.jsonl names it, or when a revision of it
(`BV…-rN`) is in the evidence: the account of what 维护者 or the review changed after the lane passed it
(manual_lane.review_streak).  A revision itself is no norm either.  The kind is `collab` when the title's envelope names
more than one person (`【李豆沙×安晚awa】`), `talk` otherwise; a clip of her watching a video cannot be told from the
evidence (step 4's decision is not kept there) and a song has no such evidence here, so those kinds have no clips and the
sheet says so.  Attributes the evidence did not keep (no speaker.srt, no ASS) are not counted for that clip.

  python -m src.autoslice.manual_lane.anomaly_sheet --build-norms [ROOT]    writes assets/manual_lane/anomaly_norms.v1.json
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import anomaly_sheet, channel, review_streak

_REVISION = re.compile(r"-r\d+$")
_ENVELOPE = re.compile(r"^【([^】]+)】")
_CUT = re.compile(r"\d+_\d+")


def _first(base: Path, *rels: str) -> Path | None:
    return next((base / r for r in rels if (base / r).is_file()), None)


def clip_id(base: Path) -> str:
    """The lane's clip id of an evidence directory: clip_id.txt, or the id upload/online.json carries."""
    own = base / "clip_id.txt"
    if own.is_file():
        return own.read_text(encoding="utf-8").strip()
    online = base / "upload/online.json"
    found = re.search(r"semantictalk_[0-9_]+", online.read_text(encoding="utf-8")) if online.is_file() else None
    return found.group(0) if found else ""


def changed_ids(root: Path) -> set[str]:
    """The `start_end` cut ids (e.g. 583860_806500) of every clip the account of changes names."""
    return {m.group(0) for row in review_streak.load(root / channel.ASSETS_REL / review_streak.LEDGER) for clip in row["clips"] for m in [_CUT.search(str(clip))] if m}


def _cut_id(cid: str) -> str:
    m = _CUT.search(cid)
    return m.group(0) if m else cid


def kind_of_title(title: str) -> str:
    m = _ENVELOPE.match(title.strip())
    return "collab" if m and "×" in m.group(1) else "talk"


def normal_clips(root: Path) -> tuple[list[tuple[str, str, Path]], list[str]]:
    """([(kind, clip id, evidence dir)], what was left out and why) of the published, unchanged clips under root."""
    changed = changed_ids(root)
    dirs = sorted(d for d in root.glob("reports/publication-evidence-*/BV*") if d.is_dir())
    revised = {_REVISION.sub("", d.name) for d in dirs if _REVISION.search(d.name)}
    keep, left = [], []
    for d in dirs:
        cid = clip_id(d)
        if _first(d, "pkg/final.srt", "final.srt") is None:
            continue
        why = ("is a revision" if _REVISION.search(d.name) else "was revised later" if d.name in revised
               else "is named in review_findings" if _cut_id(cid) in changed else "has no clip id" if not cid else "")
        if why:
            left.append(f"{d.parent.name}/{d.name}: {why}")
            continue
        title = _first(d, "pkg/title.txt", "title.txt")
        keep.append((kind_of_title(title.read_text(encoding="utf-8")) if title else "talk", cid, d))
    return keep, left


def cues_of(base: Path) -> list[anomaly_sheet.Cue]:
    """The evidence directory's cues, read the one way clips are read (a temporary clip layout of its files)."""
    final, speaker = _first(base, "pkg/final.srt", "final.srt"), _first(base, "speaker.srt", "pkg/speaker.srt")
    with tempfile.TemporaryDirectory(prefix="anomaly-norm-") as tmp:
        clip = Path(tmp)
        (clip / "subs").mkdir()
        shutil.copyfile(final, clip / "subs/final.srt")                                    # type: ignore[arg-type]
        if speaker is not None:
            (clip / "speaker").mkdir()
            shutil.copyfile(speaker, clip / "speaker/speaker.srt")
        return anomaly_sheet.read_cues(clip, ass=_first(base, "pkg/final.ass"))


def build(root: Path) -> dict[str, Any]:
    keep, left = normal_clips(root)
    rows: dict[str, list[Mapping[str, Any]]] = {k: [] for k in anomaly_sheet.KINDS}
    for kind, _cid, base in keep:
        cues = cues_of(base)
        if len(cues) >= anomaly_sheet.MIN_CUES:
            rows[kind].append(anomaly_sheet.norm_row(cues))
    return {"schema": anomaly_sheet.NORMS_SCHEMA,
            "source": "reports/publication-evidence-*/BV*: published clips with no row in review_findings.jsonl and no revision",
            "left_out": len(left), "kinds": {k: anomaly_sheet.build_norm(v) for k, v in rows.items()}}


def write_norms(root: Path) -> None:
    doc = build(root)
    path = root / "assets/manual_lane/anomaly_norms.v1.json"
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    for kind, norm in doc["kinds"].items():
        print(f"{kind}: {norm['clips']} clips", {k: v["clips"] for k, v in norm["attrs"].items()})
