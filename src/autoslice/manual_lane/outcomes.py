"""What became of each sentence the pipeline wrote, once the channel owner has decided the subtitles.

Owner a sentence the pipeline was unsure of and got right deserves a high reward; the pipeline should learn
from how its uncertain sentences turned out.  The hold rule is calibrated on such outcomes (doubt_policy.is_hold).  Until
now the outcomes were collected by hand; here every owner-decided import writes them down by itself.

Every import the owner decides writes one row per sentence of <task>/calibration/outcomes.jsonl: what the pipeline had
written, what it knew when it wrote it (the doubt row: confidence, how many runs agreed, the state), what the owner left
there, and whether he changed the words.  The pipeline's text is the subtitles as he saw them: the push's
`subs/baseline.srt`, or without one (a linked session's names, say) what the clip holds when the push comes (`subs/final.srt`,
which the import has not yet rewritten).  What it knew comes from the step-3 run that wrote the text (`step3_run`), never
from the import's own doubt table, which an import rewrites; each row says which (`signals`): "step3" (the run's doubt table),
"trace" (rebuilt from the run's own traces, for a clip an earlier import had already replaced the table of), "no-match" (a
run is on record but no longer holds this sentence) or "absent" (no step-3 run or trace is on record anywhere in the clip's
lineage).  A push that cannot say what he saw (no baseline, and the clip holds no subtitles) records nothing.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import text_overlap
from . import owner_edits, publication_id, sentence_history, subtitle_track
from .state import ClipState, utc_now

FILE = "calibration/outcomes.jsonl"            # under the lane's task directory
KNOWN = ("state", "confidence", "runs_same", "affects_meaning")
RUN_FILE = "subs/step3_run.json"               # what step 3 wrote on this clip and knew while writing it, kept past its import


_doubt_of = sentence_history.doubt_of       # one matching of a sentence to its doubt row (the history uses it too)


def _table_run(clip_dir: Path) -> dict[str, Any] | None:
    """The doubt table step 3 left on a clip no import has replaced it on: the fields of KNOWN, with the text each row was
    written from."""
    table = clip_dir / "subs/doubts.json"
    try:
        rows = json.loads(table.read_text(encoding="utf-8")) if table.is_file() else []
    except (OSError, ValueError):
        return None
    if not isinstance(rows, list) or not rows:
        return None
    return {"from": "table", "doubts": [{"id": r.get("id"), "cue_id": r.get("cue_id"), "final_text": r.get("final_text"), "current": r.get("current"),
                                         "dropped": bool(r.get("dropped")), **{k: r.get(k) for k in KNOWN}}
                                        for r in rows if isinstance(r, dict)]}


def _trace_run(clip_dir: Path) -> dict[str, Any] | None:
    """The same rows rebuilt from the step's own record when the table is gone: the runs the vote counted
    (`subs/agent-vote.json`) each left their rows in `agent-trace[.tag].json`, and `playbook_vote.merge` of them is what
    step 3 made its table from (its `runs_same` is the agreement the hold rule and the risk score read).  The traces are
    read where every sentence's history reads them (`sentence_history.read`)."""
    found = sentence_history.read(clip_dir)
    rows = found["voted"] if found else []
    if not rows:
        return None
    return {"from": "trace", "doubts": [{"id": r.get("id"), "cue_id": sentence_history._cue_of(str(r.get("id"))), "final_text": r.get("final_text"),
                                         "current": None, "dropped": False, **{k: r.get(k) for k in KNOWN}}
                                        for r in rows if not r.get("drop")]}


def _own_run(clip_dir: Path, imported: bool) -> dict[str, Any] | None:
    """What step 3 wrote on this clip and knew while writing it: the copy `keep_step3_run` made; for a clip no import has
    replaced, its doubt table; else what its traces say.  None when none of them exists."""
    if (clip_dir / RUN_FILE).is_file():
        try:
            run = json.loads((clip_dir / RUN_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return run if isinstance(run, dict) else None
    return (None if imported else _table_run(clip_dir)) or _trace_run(clip_dir)


def keep_step3_run(state: ClipState, clip_dir: Path) -> bool:
    """Keep the doubt table step 3 wrote on this clip before an import replaces it: an import rewrites it, and a later import into the clip, or a successor made from it, would find only the import's.  Done once, for a
    clip no import has touched yet; returns whether it wrote."""
    if state.data.get("imported") is not None or (clip_dir / RUN_FILE).exists() or (run := _table_run(clip_dir)) is None:
        return False
    if (traces := sentence_history.read(clip_dir)) is not None:      # how each sentence was decided, kept with the table it belongs to
        run["history"] = sentence_history.histories(clip_dir, traces, [d for d in run["doubts"] if d.get("id")], stages=True)
    (clip_dir / RUN_FILE).write_text(json.dumps(run, ensure_ascii=False, indent=1), encoding="utf-8")
    return True


def step3_run(state: ClipState, clip_dir: Path) -> dict[str, Any] | None:
    """The step-3 run the text of this clip came from: the nearest clip of its lineage
    (itself, then what it was cut or revised from: publication_id.lineage) that has one (`_own_run`).  A successor is born
    from an import and never runs step 3 itself, so its writer is the clip it descends from.  None: no run on record."""
    cid, task = state.data["clip"]["cid"], clip_dir.parent.parent
    for name in sorted(publication_id.lineage(cid), key=len, reverse=True):
        path = task / "state" / f"{name}.json"
        known = state if name == cid else ClipState.load(path) if path.is_file() else None      # no state: only a kept copy counts
        imported = known is None or known.data.get("imported") is not None
        run = _own_run(task / "clips" / name, imported)
        if run is not None:      # where its records are, and whether an import has rewritten the stage records beside them
            return {**run, "clip_dir": str(task / "clips" / name), "replaced": imported}
    return None


def record(state: ClipState, clip_dir: Path, push: Path) -> int:
    """Append this clip's outcomes; returns how many sentences were written (0 when the push cannot say what he saw)."""
    cid = state.data["clip"]["cid"]
    found = step3_run(state, clip_dir)
    baseline, final, held = push / "subs/baseline.srt", push / "subs/final.srt", clip_dir / "subs/final.srt"
    seen_file = baseline if baseline.is_file() else held        # what he saw: his baseline, else what the clip holds now
    if not final.is_file() or not seen_file.is_file():
        return 0
    seen = subtitle_track.parse_blocks(seen_file.read_text(encoding="utf-8"))
    speaker = push / "speaker/speaker.srt"
    decided = owner_edits.pushed_cues(final, speaker if speaker.is_file() else None)
    source, by_id = sentence_history.of_run(found) if found else ("absent", {})      # before the doubts: it gives a copy's old rows their ids
    doubts = found.get("doubts") if found else None
    doubts = doubts if isinstance(doubts, list) else []
    tag = {"table": "step3", "trace": "trace"}.get(str(found.get("from", "table")), "step3") if found else ""
    rows = []
    for n, cue in enumerate(seen, 1):
        at = owner_edits.best_match(cue, decided)
        owner = str(decided[at]["text"]) if at is not None else ""
        doubt = _doubt_of(str(cue["text"]), doubts)
        rows.append({"cid": cid, "recorded_at": utc_now(), "n": n,
                     "start_s": float(cue["start_s"]), "end_s": float(cue["end_s"]), "pipeline": str(cue["text"]),
                     "owner": owner, "text_changed": text_overlap.key(cue["text"]) != text_overlap.key(owner),
                     "signals": tag if doubt else "no-match" if found else "absent",
                     **{key: doubt.get(key) for key in KNOWN},
                     "history": _history(source, by_id, doubt)})
    path = clip_dir.parent.parent / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = _not_yet_written(path, cid, rows)
    with path.open("a", encoding="utf-8") as fh:
        fh.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    return len(rows)


def _history(source: str, by_id: dict[str, dict[str, Any]], doubt: dict[str, Any]) -> dict[str, Any]:
    """How this sentence's text was decided (sentence_history), or why it cannot be said: "absent" (no step-3 run on
    record), "no-traces" (the run's clip holds no traces and its copy no histories), "no-match" (a run is on record but
    no longer holds this sentence); `from` says where a history came from: "kept" (stored with the run's copy) or "clip"
    (computed now from its clip directory)."""
    if source in ("absent", "no-traces"):
        return {"from": source}
    found = by_id.get(str(doubt.get("id"))) if doubt else None
    return {"from": source, **found} if found else {"from": "no-match"}


def _not_yet_written(path: Path, cid: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`rows` less those this clip's ledger already holds (the same sentence, pipeline text and owner text: the same
    decision imported or marked again says nothing new)."""
    def key(row: dict[str, Any]) -> tuple[Any, ...]:
        return (row.get("n"), row.get("start_s"), row.get("end_s"), row.get("pipeline"), row.get("owner"))

    held: set[tuple[Any, ...]] = set()
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("cid") == cid:
                held.add(key(row))
    return [r for r in rows if key(r) not in held]


SPEAKER_FILE = "calibration/speaker-outcomes.jsonl"   # beside FILE: the same moment, the speaker of each line


def record_speakers(state: ClipState, clip_dir: Path, push: Path) -> int:
    """Append what became of each line's speaker when an owner-decided push brings his names (speaker/speakers.json):
    what step 4 had said (decision.json: the label, its confidence, which route gave it, the voiceprint's host
    probability) and the name he gave the line, so the speaker rules can be calibrated on outcomes as the hold rule is
    (consult plan-draft B2.7).  Written by the same import that records the text outcomes, to a file of its own so the
    text rows' readers keep their rows.  Returns how many lines were written (0 without his names or without step 4's decision)."""
    from . import speaker_v8
    from .guest_identity import names_by_overlap

    names, decision = push / "speaker/speakers.json", clip_dir / "speaker/decision.json"
    if not names.is_file() or not decision.is_file():
        return 0
    cues = json.loads(decision.read_text(encoding="utf-8")).get("cues") or []
    owner = names_by_overlap([{"start_s": c["start_ms"] / 1000, "end_s": c["end_ms"] / 1000} for c in cues],
                             json.loads(names.read_text(encoding="utf-8")))
    rows = [{"cid": state.data["clip"]["cid"], "recorded_at": utc_now(), "n": n, "start_s": c["start_ms"] / 1000,
             "end_s": c["end_ms"] / 1000, "pipeline": c["speaker"], "confidence": c.get("speaker_confidence"),
             "label_from": c.get("label_from"), "host_prob": c.get("host_prob"), "owner": name,
             "host_guest_changed": (c["speaker"] == speaker_v8.HOST) != (name == speaker_v8.HOST)}
            for n, (c, name) in enumerate(zip(cues, owner, strict=True), 1) if name and name != "未知"]
    path = clip_dir.parent.parent / SPEAKER_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    return len(rows)
