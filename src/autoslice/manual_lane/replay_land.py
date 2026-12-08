"""Landing a rescued piece: no-clobber into the recordings directory, with its danmaku and its provenance (docs/pipeline/10-source-recording.md).

A piece is made in the work directory (replay_rescue.py, replay_rescue_merge.py) and lands only when every gate and seam of its cluster
has passed.  Landing never overwrites a file that is there: a name that already exists refuses the piece, unless the files there are this
tool's own and complete (then the piece is already landed, and is left as it is) or its own and unfinished (then they are removed and the
piece lands again).  The order is the provenance, the danmaku, the video: what the day's listing reads as a recording is the video file, so
a landing that is killed at any step leaves either no recording or a complete one - never a video without its provenance.  Each file is
written under a hidden name and linked into place.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

from .discover_media import COPY_SUFFIX, REPLAY_SUFFIX
from .replay_job import sha256

PROVENANCE_SCHEMA = "replay-gap-fill-provenance.v1"
SUFFIXES = (REPLAY_SUFFIX, COPY_SUFFIX)
STEM = re.compile(r"\d{1,12}_\d{8}-\d{2}-\d{2}-\d{2}")       # the recorder's own file stem: <room>_<YYYYMMDD-HH-MM-SS>


class LandingRefused(Exception):
    """The landing directory already has a file of that name that is not this tool's (or cannot be written): nothing of the piece landed."""


@dataclass(frozen=True)
class Piece:
    stem: str
    flv: Path
    xml: Path
    provenance: dict[str, Any]
    suffix: str                # REPLAY_SUFFIX or COPY_SUFFIX

    def __post_init__(self) -> None:
        if not STEM.fullmatch(self.stem) or self.suffix not in SUFFIXES:     # the name becomes a path in the recordings directory, and what is unlinked there
            raise ValueError(f"{self.stem!r}{self.suffix!r} is not a recording's file stem and one of its provenance suffixes")


class Landed(NamedTuple):
    stems: list[str]           # every piece that is in place when the call returns, in order
    adopted: list[str]         # of them, those that an earlier attempt had already landed completely (nothing was written for them)


def _place(source: Path, target: Path) -> None:
    scratch = target.with_name(f".{target.name}.part")
    try:
        shutil.copyfile(source, scratch)
        os.chmod(scratch, 0o600)
        os.link(scratch, target)        # fails when the name exists: the one no-clobber step
    except FileExistsError as exc:
        raise LandingRefused(f"{target} already exists") from exc
    finally:
        scratch.unlink(missing_ok=True)


def _meta_of(landing: Path, stem: str) -> tuple[Path, dict[str, Any]] | None:
    """The provenance file of `stem` in `landing` and its document, when there is one of this tool's schema."""
    for suffix in SUFFIXES:
        path = landing / f"{stem}{suffix}"
        if path.is_file():
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return path, {}
            return path, doc if isinstance(doc, dict) and doc.get("schema") == PROVENANCE_SCHEMA else {}
    return None


def state_of(landing: Path, stem: str) -> str:
    """What is in `landing` under `stem`: FRESH (nothing), COMPLETE (this tool's video, danmaku and provenance, matching), UNFINISHED (this
    tool's provenance, a landing that stopped before its video), FOREIGN (anything else: a recording of the recorder's, or damage)."""
    flv, xml = landing / f"{stem}.flv", landing / f"{stem}.xml"
    meta = _meta_of(landing, stem)
    if meta is None:
        return "FRESH" if not flv.exists() and not xml.exists() else "FOREIGN"
    doc = meta[1]
    if not doc or doc.get("stem") != stem:
        return "FOREIGN"
    xml_ok = not xml.exists() or sha256(xml) == doc.get("xml_sha256")
    if not flv.exists():
        return "UNFINISHED" if xml_ok else "FOREIGN"
    if flv.is_file() and xml.is_file() and sha256(flv) == doc.get("flv_sha256") and xml_ok:
        return "COMPLETE"
    return "FOREIGN"


def _clear_unfinished(landing: Path, stem: str) -> None:
    """Remove what an interrupted landing of `stem` left (its provenance, its danmaku, hidden scratch names): only after `state_of` proved
    them this tool's own."""
    for name in (f"{stem}.xml", *(f"{stem}{suffix}" for suffix in SUFFIXES)):
        (landing / name).unlink(missing_ok=True)
        (landing / f".{name}.part").unlink(missing_ok=True)
    (landing / f".{stem}.flv.part").unlink(missing_ok=True)


def land(pieces: Sequence[Piece], landing: Path, into: list[str] | None = None) -> Landed:
    """Land every piece, or refuse before writing anything when a name is taken by a file that is not this tool's.  A piece an earlier
    attempt landed completely is adopted as it is; one it left unfinished is cleared and landed again.  `into` is the caller's own list of
    landed stems, filled as each piece is in place: a landing that raises half way still leaves the caller knowing what is already there."""
    landing.mkdir(parents=True, exist_ok=True)
    states = {p.stem: state_of(landing, p.stem) for p in pieces}
    taken = [stem for stem, state in states.items() if state == "FOREIGN"]
    if taken:
        raise LandingRefused("already in the recordings directory: " + ", ".join(taken))
    done: list[str] = into if into is not None else []
    adopted: list[str] = []
    for piece in pieces:
        if states[piece.stem] == "COMPLETE":
            adopted.append(piece.stem)
            done.append(piece.stem) if piece.stem not in done else None
            continue
        if states[piece.stem] == "UNFINISHED":
            _clear_unfinished(landing, piece.stem)
        doc = {**piece.provenance, "stem": piece.stem, "flv_sha256": sha256(piece.flv), "xml_sha256": sha256(piece.xml)}
        meta = piece.flv.with_name(f"{piece.stem}{piece.suffix}")
        meta.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        _place(meta, landing / meta.name)
        _place(piece.xml, landing / f"{piece.stem}.xml")
        _place(piece.flv, landing / f"{piece.stem}.flv")
        done.append(piece.stem) if piece.stem not in done else None
    return Landed(list(done), adopted)


def provenance(*, why: str, source: Mapping[str, Any], cut: Mapping[str, Any], anchor: Mapping[str, Any], danmaku: Mapping[str, Any],
               gates: Mapping[str, Any], made_by: str, attempt: int) -> dict[str, Any]:
    return {"schema": PROVENANCE_SCHEMA, "why": why, "source": dict(source), "cut": dict(cut), "anchor": dict(anchor),
            "danmaku": dict(danmaku), "gates": dict(gates), "made_by": made_by, "attempt": attempt}
