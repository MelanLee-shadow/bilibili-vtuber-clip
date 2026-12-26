"""How each sentence's text was decided: one pure reading of what a step-3 clip directory already holds.

Facts only (owner, Fable ruling h1213-sentence-history).  For one sentence the history says what the two free
recognisers wrote (bcut, jianying), what each draft the vote counted wrote (text, whether the draft's plan listed it as
doubtful, its state and its own confidence, the first draft before its final), every block the drafts had listened to
that holds the sentence (the cues asked, the reason given, and for each round the listeners' whole-block texts with
their success: production's Hydrogen hearing, the second sample the rule asked for, MAI's attached reading, and the
recognisers that stood in when Hydrogen failed; `second_request` is only for the hybrid mode's first round), the text after the
vote and which draft led, the whole-clip hearing's majority text (hybrid mode), and every later stage that changed it
(stage, before, after).  Nothing here judges: "whom the text followed" and "at which stage the error came from" are
computed from a history and the owner's text by `followed` and `error_stage`, never stored.

Where it reads (no step records anything new): subs/agent-vote.json, subs/agent-trace[.tag].json, subs/doubts.json (or the
copy `outcomes.keep_step3_run` made), subs/hybrid-draft-vote.json, asr/bcut.srt + asr/jianying.srt (the readings, cut
by the same `evidence_attach.attach_asr` step 3 uses), and the stages' own records (name_consistency.json,
read_aloud_copy.json, game_sound.json, entity_settle.json, writing_canon.json).  `read` is the one place that turns a
clip's traces into rows; `outcomes._trace_run` takes its voted rows from it.
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

from . import evidence_attach, playbook_vote, subtitle_track, text_overlap
from .srt_text import parse_srt

SCREEN = "SCREEN_TEXT_ALREADY_VERIFIED"


def _json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def label(tag: str) -> str:
    """The run's name in a history: its trace tag, the first run's being empty on disk."""
    return tag or "a"


def trace_path(clip_dir: Path, tag: str) -> Path:
    return clip_dir / f"subs/agent-trace{'.' + tag if tag else ''}.json"


def doubt_of(text: str, doubts: list[dict[str, Any]]) -> dict[str, Any]:
    """The doubt row this sentence was written from: the one whose decided text holds it (or is held by it); of several that
    fit, the one with the same text, else the nearest in length, else the first (short sentences sit inside long ones)."""
    want = text_overlap.key(text)
    fits = [(row, got) for row in doubts
            if want and (got := text_overlap.key(row.get("final_text") or row.get("current") or "")) and (want in got or got in want)]
    return min(fits, key=lambda f: (f[1] != want, abs(len(f[1]) - len(want))))[0] if fits else {}


# ---------------------------------------------------------------- the clip's runs, as their own records have them
def read(clip_dir: Path) -> dict[str, Any] | None:
    """The runs the vote counted and what they voted: {"vote": agent-vote.json, "counted": [tag], "traces": {tag: trace},
    "voted": the merged rows (`playbook_vote.merge`, which step 3 made its table from)}; None when any record is missing."""
    try:
        vote = json.loads((clip_dir / "subs/agent-vote.json").read_text(encoding="utf-8"))
        counted = [str(r.get("tag") or "") for r in vote["runs"] if r.get("status") == "COMPLETE"]
        traces = {tag: json.loads(trace_path(clip_dir, tag).read_text(encoding="utf-8")) for tag in counted}
        samples = [copy.deepcopy(traces[tag]["final_rows"]) for tag in counted]
        voted, _record = playbook_vote.merge(samples) if samples else ([], {})
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return {"vote": vote, "counted": counted, "traces": traces, "voted": voted}


def _response(event: dict[str, Any]) -> dict[str, Any]:
    try:
        doc = json.loads(event["response"])
    except (KeyError, TypeError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _plan_and_draft(trace: dict[str, Any]) -> tuple[set[int] | None, dict[str, dict[str, Any]]]:
    """The cue ids the run's plan listed as doubtful (its first plan; None: the run made none) and the rows of its last draft, by id."""
    plan: set[int] | None = None
    draft: dict[str, dict[str, Any]] = {}
    for event in trace.get("events") or []:
        if event.get("event") != "cpa_result":
            continue
        doc = _response(event)
        if doc.get("action") == "plan" and plan is None:
            plan = {c for d in doc.get("doubts") or [] if isinstance(d, dict) for c in d.get("cue_ids") or [] if isinstance(c, int)}
        elif doc.get("action") == "draft":
            draft = {r["id"]: r for r in doc.get("rows") or [] if isinstance(r, dict) and "id" in r}
    return plan, draft


def _listener(slug: Any, sample: int, record: dict[str, Any]) -> dict[str, Any]:
    lines = [str(line.get("text") or "") for line in record.get("lines") or [] if isinstance(line, dict)]
    return {"listener": record.get("slug") or slug, "sample": sample, "ok": record.get("status") == "OK",
            "status": record.get("status"), "text": "\n".join(lines)}


def _block(entry: dict[str, Any], request: dict[str, Any], first_round: bool, run: str) -> dict[str, Any]:
    """One block of one listening answer: its cues, the cues asked, the reason, and every listener's answer to it (the
    sampled listening model, a second sample of it, the other recognisers beside)."""
    record, window = entry.get("record") or {}, entry.get("window") or {}
    screened = record.get("status") == SCREEN
    listeners = [] if screened or not record else [_listener(request.get("model"), 0, record)]
    second = entry.get("second_sample")
    if isinstance(second, dict) and isinstance(second.get("record"), dict):
        listeners.append({**_listener(request.get("model"), 1, second["record"]), "why": second.get("reason")})
    listeners += [{"listener": o.get("recogniser"), "sample": 0, "ok": o.get("status") == "OK", "status": o.get("status"),
                   "text": o.get("text") or ""} for o in entry.get("other_recognisers") or [] if isinstance(o, dict)]
    return {"run": run, "cue_ids": entry.get("cue_ids") or window.get("cue_ids") or [], "asked": entry.get("asked") or sorted({c for t in window.get("triggers") or [] if isinstance(t, dict) for c in t.get("cue_ids") or []}),
            "audio": window.get("audio") or record.get("audio"), "reason": request.get("reason"),
            "round": "asr" if first_round else "screen" if screened else "heard", "listeners": listeners,
            **({"screen": entry["prelisten"]} if screened and entry.get("prelisten") else {})}


def _blocks(trace: dict[str, Any], run: str) -> list[dict[str, Any]]:
    out = []
    for event in trace.get("events") or []:
        request, result = event.get("request"), event.get("result")
        if event.get("event") == "tool_result" and isinstance(request, dict) and request.get("tool") == "listen" and isinstance(result, dict):
            entries = result.get("blocks") if "blocks" in result else [result] if isinstance(result.get("window"), dict) else []
            out += [_block(b, request, result.get("stage") == "asr_first", run) for b in entries or [] if isinstance(b, dict)]
    out += _windows_of_older_traces(trace, run, {tuple(b["audio"] or ()) for b in out if b["round"] != "asr"})
    for at, block in enumerate(out):    # a first-round answer is "asked again" when the same audio is heard by a later request
        if block["round"] == "asr":
            block["second_request"] = any(later["round"] == "heard" and later["audio"] == block["audio"] for later in out[at + 1:])
    return out


def _windows_of_older_traces(trace: dict[str, Any], run: str, known: set[tuple[Any, ...]]) -> list[dict[str, Any]]:
    """Before listening was done in fixed blocks a run's tool answers did not carry the windows; each `listen_result` event
    does (the window, who triggered it for which cues and why, the hearing, the recognisers beside it): one block per
    window the tool answers above do not already hold, a second sample of the same window a second listener entry."""
    out: dict[tuple[Any, ...], dict[str, Any]] = {}
    for event in trace.get("events") or []:
        result = event.get("result")
        if event.get("event") != "listen_result" or not isinstance(result, dict) or not isinstance(result.get("window"), dict):
            continue
        window, record = result["window"], result.get("record") or {}
        key = tuple(window.get("audio") or ())
        if key in known:
            continue
        triggers = [t for t in window.get("triggers") or [] if isinstance(t, dict)]
        block = out.setdefault(key, {"run": run, "cue_ids": window.get("cue_ids") or [], "audio": window.get("audio"),
                                     "asked": sorted({c for t in triggers for c in t.get("cue_ids") or []}),
                                     "reason": triggers[0].get("reason") if triggers else None, "round": "heard", "listeners": []})
        block["listeners"].append(_listener(record.get("slug"), int(event.get("sample") or 0), record))
        block["listeners"] += [{"listener": o.get("recogniser"), "sample": 0, "ok": o.get("status") == "OK", "status": o.get("status"),
                                "text": o.get("text") or ""} for o in result.get("other_recognisers") or [] if isinstance(o, dict)]
    return list(out.values())


# ---------------------------------------------------------------- what the stages after the vote changed
def _final_cue_of(clip_dir: Path, doubts: list[dict[str, Any]]) -> dict[int, str]:
    """{number of a subtitle in the step's subs/final.srt: id of the doubt row whose recogniser cue it overlaps most in time}
    (the stages' records number sentences as that file does, the doubt table as the recogniser's cues; a stage that
    rewrote a sentence's words cannot be followed by its text)."""
    from .lane_rules import primary_asr_srt_path

    path = clip_dir / "subs/final.srt"
    try:
        cues = subtitle_track.parse_blocks(path.read_text(encoding="utf-8"))
        bcut = parse_srt(primary_asr_srt_path(clip_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    ids = {int(d["cue_id"]): str(d["id"]) for d in doubts if d.get("id") and d.get("cue_id") is not None}
    out = {}
    for n, cue in enumerate(cues, 1):
        best = max(bcut, key=lambda c: min(c["end_s"], float(cue["end_s"])) - max(c["start_s"], float(cue["start_s"])), default=None)
        if best is not None and best["id"] in ids and min(best["end_s"], float(cue["end_s"])) > max(best["start_s"], float(cue["start_s"])):
            out[n] = ids[best["id"]]
    return out


def stage_changes(clip_dir: Path, doubts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every change the stages after the vote recorded, in the order step 3 runs them: {stage, id (the doubt row), before,
    after}.  The records of name_consistency (which carries the gift names) key a change by the recogniser's cue; the
    others by the number of the subtitle in final.srt."""
    by_final, by_cue = _final_cue_of(clip_dir, doubts), {int(d["cue_id"]): str(d["id"]) for d in doubts if d.get("id") and d.get("cue_id") is not None}
    out: list[dict[str, Any]] = []

    def add(stage: str, doc: Any, keyed: dict[int, str], pick: Any) -> None:
        for item in doc if isinstance(doc, list) else []:
            if isinstance(item, dict) and (got := pick(item)) is not None and (did := keyed.get(got[0])):
                out.append({"stage": stage, "id": did, "before": got[1], "after": got[2], **got[3]})

    sub = clip_dir / "subs"
    nc = _json(sub / "name_consistency.json")
    add("name_consistency", (nc or {}).get("changes") if isinstance(nc, dict) else None, by_cue,
        lambda c: (c.get("cue_id"), c.get("from"), c.get("to"), {"group": c.get("group")}))
    add("read_aloud_copy", _json(sub / "read_aloud_copy.json"), by_final, lambda c: (c.get("cue"), c.get("written"), c.get("record_has"), {}))
    add("game_sound", _json(sub / "game_sound.json"), by_final,
        lambda c: (c.get("cue"), c.get("text"), None, {"removed": c["removed"]}) if c.get("removed") else None)
    es = _json(sub / "entity_settle.json")
    es = es if isinstance(es, dict) else {}
    add("entity_pronoun", es.get("changes"), by_final, lambda c: (c.get("cue"), c.get("from"), c.get("to"), {"binding": c.get("binding")}))
    add("noun_settle", (es.get("nouns") or {}).get("changes"), by_final,
        lambda c: (c.get("cue"), c.get("from"), c.get("to"), {"binding": c.get("binding")}))
    wc = _json(sub / "writing_canon.json")
    add("writing_canon", [c for c in (wc or {}).get("conclusions") or [] if c.get("verdict") == "rewritten"] if isinstance(wc, dict) else None,
        by_final, lambda c: (c.get("cue"), c.get("written"), c.get("canonical"), {"where": c.get("where")}))
    return out


# ---------------------------------------------------------------- one history per doubt row
def _free_readings(clip_dir: Path) -> Any:
    """{cue id: {primary, secondary}} cut the way step 3 cuts them: primary cue's own text, secondary words attached to it."""
    from .lane_rules import asr_roles

    p1, p2 = asr_roles(clip_dir)
    try:
        primary = parse_srt((clip_dir / f"asr/{p1}.srt").read_text(encoding="utf-8"))
        secondary = parse_srt((clip_dir / f"asr/{p2}.srt").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    sec = evidence_attach.attach_asr(primary, evidence_attach.segments_from_srt_cues(secondary), source=p2)
    return {c["id"]: {p1: c["text"], p2: sec.text(c["id"])} for c in primary}


def _cue_of(did: str) -> int | None:
    found = re.fullmatch(r"d(\d+)", did)
    return int(found.group(1)) if found else None


def histories(clip_dir: Path, run: dict[str, Any], doubts: list[dict[str, Any]], *, stages: bool) -> dict[str, dict[str, Any]]:
    """{doubt id: history} for the doubt rows (each with its `id`); `run` is `read(clip_dir)`.  `stages` False when the
    stage records no longer describe step 3's run (an import has rewritten them): the history then says so."""
    voted, vote = {r["id"]: r for r in run["voted"]}, run["vote"]
    lead, counted = label(str(vote.get("lead") or "")), [label(t) for t in run["counted"]]
    per_run = {label(tag): (run["traces"][tag], *_plan_and_draft(run["traces"][tag])) for tag in run["counted"]}
    finals = {name: {r["id"]: r for r in trace.get("final_rows") or [] if isinstance(r, dict)} for name, (trace, _p, _d) in per_run.items()}
    blocks = [b for name, (trace, _p, _d) in per_run.items() for b in _blocks(trace, name)]
    free = _free_readings(clip_dir)
    hybrid = _json(clip_dir / "subs/hybrid-draft-vote.json")
    hybrid_rows = {r.get("id"): r for r in (hybrid or {}).get("rows") or []} if isinstance(hybrid, dict) else None
    changes = stage_changes(clip_dir, doubts) if stages else None
    out: dict[str, dict[str, Any]] = {}
    for doubt in doubts:
        did, cue = str(doubt["id"]), doubt.get("cue_id", _cue_of(str(doubt["id"])))
        row = voted.get(did)
        drafts = []
        for name, (_trace, planned, first) in per_run.items():
            final = finals[name].get(did)
            if final is not None:
                drafts.append({"run": name, "text": "" if final.get("drop") else final.get("final_text"), "drop": bool(final.get("drop")),
                               "planned_doubtful": None if planned is None else cue in planned, "state": final.get("state"), "confidence": final.get("confidence"),
                               "affects_meaning": final.get("affects_meaning"), "reason": final.get("reason"),
                               "first_draft": None if did not in first else "" if first[did].get("drop") else first[did].get("final_text")})
        out[did] = {"id": did, "cue_id": cue,
                    "free": (free or {}).get(cue) if free is not None else None,
                    "drafts": drafts,
                    "blocks": [b for b in blocks if cue in b["cue_ids"]],
                    "vote": None if row is None else {"text": "" if row.get("drop") else row.get("final_text"), "lead": lead, "counted": counted,
                                                      **({"fallback_to_lead": vote["fallback_to_lead"]} if vote.get("fallback_to_lead") else {})},
                    "hybrid_draft": None if hybrid_rows is None or did not in hybrid_rows else
                    "" if hybrid_rows[did].get("drop") else hybrid_rows[did].get("final_text"),
                    "table_text": "" if doubt.get("dropped") else doubt.get("final_text"),
                    "stages": None if changes is None else [{k: v for k, v in c.items() if k != "id"} for c in changes if c["id"] == did]}
        if changes is None:
            out[did]["stages_missing"] = "the stage records were rewritten by the import; this run's were not kept"
    return out


def with_ids(doubts: list[dict[str, Any]], voted: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The doubt rows of a copy made before rows carried their `id`: the copy keeps the table's rows in order and the voted
    rows are that table's rows in order, so row k is voted row k when their numbers agree; otherwise each row takes the id of
    the voted row its text came from."""
    out = []
    for k, d in enumerate(doubts):
        got = voted[k] if len(voted) == len(doubts) else doubt_of(str(d.get("final_text") or d.get("current") or ""), voted)
        out.append(d if d.get("id") else {**d, "id": got["id"]} if got.get("id") else d)
    return out


def of_run(run: dict[str, Any]) -> tuple[str, dict[str, dict[str, Any]]]:
    """(where the histories came from, {doubt id: history}) of a run `outcomes.step3_run` found: "kept" (stored in its kept
    copy), "clip" (computed now from its clip directory), or why none: "no-traces" (the directory holds no vote and
    traces, and the copy no histories)."""
    if isinstance(run.get("history"), dict):
        return "kept", run["history"]
    clip_dir = Path(str(run.get("clip_dir") or ""))
    found = read(clip_dir) if run.get("clip_dir") else None
    if found is None:
        return "no-traces", {}
    doubts = with_ids([d for d in run.get("doubts") or [] if isinstance(d, dict)], found["voted"])
    run["doubts"] = doubts
    return "clip", histories(clip_dir, found, [d for d in doubts if d.get("id")], stages=not run.get("replaced"))


# ---------------------------------------------------------------- the judgements, computed from a history (never stored)
def _same(source: str, text: str) -> bool:
    a, b = text_overlap.key(source), text_overlap.key(text)
    return bool(a and b and (a == b or (len(b) >= 2 and b in a and len(a) <= 3 * len(b))))


def followed(history: dict[str, Any], pipeline: str) -> list[str]:
    """Which sources wrote the sentence the pipeline wrote: bcut, jianying, "draft:<run>", "block:<run>:<listener>", "hybrid"."""
    sources: dict[str, Any] = dict(history.get("free") or {})
    sources.update({f"draft:{d['run']}": d.get("text") or "" for d in history.get("drafts") or []})
    sources.update({f"block:{b['run']}:{s['listener']}": s["text"] for b in history.get("blocks") or [] for s in b["listeners"] if s["ok"]})
    if history.get("hybrid_draft"):
        sources["hybrid"] = history["hybrid_draft"]
    return sorted(name for name, text in sources.items() if _same(str(text), pipeline))


def _heard(history: dict[str, Any]) -> list[dict[str, Any]]:
    return [b for b in history.get("blocks") or [] if b["round"] == "heard" or b.get("second_request")]


def error_stage(history: dict[str, Any], pipeline: str, owner: str, *, heard_truth: bool = False) -> str:
    """Where a sentence that differs from the owner's text came from, by its history and his text.  Right or wrong is only
    whether the pipeline's text matches his final; following the context or the danmaku against a recogniser is a normal
    way to settle a text and is named neutrally.  The classes are Fable's of 12-13: "right" (matches his text),
    "owner-heard-truth" (he replaced it after hearing the truth, U768: counted as neither right nor wrong of the pipeline),
    "not-listening" (戊: digits or their writing differ), "never-doubted" (甲: no draft listened to a block holding it),
    "first-round" (乙: its blocks only had the first round, never a hearing; only a hybrid-mode run can show this, the
    production `sol` mode hears at the first request), "context-all-sources-right" (丙1: the text was set by context or
    danmaku and every source asked wrote the owner's text), "context-some-sources-right" (丙2: some sources asked wrote it,
    others did not), "no-source-right" (丁: none did)."""
    if heard_truth:
        return "owner-heard-truth"
    if text_overlap.key(pipeline) == text_overlap.key(owner):
        return "right"
    if re.search(r"[0-9零〇一二三四五六七八九十百千两]", pipeline + owner):
        return "not-listening"
    blocks = history.get("blocks") or []
    if not blocks:
        return "never-doubted"
    if not _heard(history):
        return "first-round"
    texts = [t for t in [s["text"] for b in blocks for s in b["listeners"] if s["ok"]] + [str(v or "") for v in (history.get("free") or {}).values()] if t]
    right = [t for t in texts if _same(t, owner)]
    return "no-source-right" if not right else "context-all-sources-right" if len(right) == len(texts) else "context-some-sources-right"
