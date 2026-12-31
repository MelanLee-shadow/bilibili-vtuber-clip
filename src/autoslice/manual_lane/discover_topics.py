"""`discover`: same-matter grouping (`assign`) and theme-projected trim + 3D cross-time coherence verification (`trim_and_verify_topics`)."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from pathlib import Path
from typing import Any

from . import channel
from .compilation_coherence_gate import (
    CoherencePieceSpec,
    PieceTrimSpec,
    SeamCoherenceSpec,
    compute_partition_durations_ms,
    evaluate_cross_time_coherence,
    validate_compilation_trim,
)
from .discover_media import write_json
from .srt_text import SrtCue, _json_object_from_text, parse_srt

SCHEMA = "manual-lane.discover-topics.v1"
FILE = "topics.json"
PURPOSE = "discover-topics"
COHERENCE_SCHEMA = "manual-lane.discover-topic-coherence.v1"
COHERENCE_FILE = "topic_coherence.json"
TOPIC_COHERENCE_CALL_FAILED = "TOPIC_COHERENCE_CALL_FAILED"
_STAMP = re.compile(r"_\d{8}-(\d{2})-(\d{2})-(\d{2})$")
_TOPIC_KEYS = ("topic", "topic_theme", "topic_why", "topic_cut", "topic_verified_seams")

__all__ = [
    "COHERENCE_FILE",
    "COHERENCE_SCHEMA",
    "CoherencePieceSpec",
    "FILE",
    "PURPOSE",
    "SCHEMA",
    "SeamCoherenceSpec",
    "TOPIC_COHERENCE_CALL_FAILED",
    "TopicsError",
    "assign",
    "evaluate_cross_time_coherence",
    "parse",
    "prompt",
    "trim_and_verify_topics",
]


class TopicsError(ValueError):
    """The grouping or coherence answer is not usable (the day is seated without groups, and the ledger says so)."""


def _clock(entry: Mapping[str, Any]) -> str:
    """When the candidate begins, on the wall clock of the recording's file name (HH:MM), else its minute in the file."""
    stamp = _STAMP.search(str(entry["source"]["name"]))
    seconds = int(entry["start_ms"]) // 1000
    if stamp is None:
        return f"{seconds // 60:02d}:{seconds % 60:02d}"
    total = int(stamp.group(1)) * 3600 + int(stamp.group(2)) * 60 + int(stamp.group(3)) + seconds
    return f"{total // 3600 % 24:02d}:{total % 3600 // 60:02d}"


def _ordered(pool: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return sorted((e for e in pool if e.get("kind") == "talk"), key=lambda e: (str(e["source"]["name"]), int(e["start_ms"])))


def prompt(candidates: Sequence[Mapping[str, Any]]) -> str:
    blocks = []
    for number, entry in enumerate(candidates, start=1):
        peaks = "\n".join(f"- 「{' '.join(str(p['quote']).split())}」" + (f"（{p['why']}）" if p.get("why") else "")
                          for p in entry.get("peaks") or [])
        blocks.append(f"候选 {number}（{_clock(entry)} 开始）\n选片理由：{entry.get('hook', '')}"
                      + (f"\n最关键的几句：\n{peaks}" if peaks else ""))
    return channel.prompt("discover_topics.md").replace("{candidates}", "\n\n".join(blocks))


def parse(raw: str, count: int) -> list[dict[str, Any]]:
    try:
        doc = _json_object_from_text(raw)
    except ValueError as exc:
        raise TopicsError(f"not JSON: {exc}") from exc
    rows = doc.get("groups") if isinstance(doc, dict) else None
    if not isinstance(rows, list):
        raise TopicsError("no `groups` list")
    groups, used = [], set()
    for row in rows:
        members = row.get("members") if isinstance(row, dict) else None
        theme = str(row.get("theme") or "").strip() if isinstance(row, dict) else ""
        if (not isinstance(members, list) or len(set(members)) < 2 or len(set(members)) != len(members) or not theme
                or not all(isinstance(m, int) and not isinstance(m, bool) and 1 <= m <= count for m in members)
                or used & set(members)):
            raise TopicsError(f"bad group {str(row)[:200]}")
        used |= set(members)
        groups.append({"members": sorted(members), "theme": theme[:120], "why": str(row.get("why") or "").strip()[:300]})
    return groups


def assign(pool: list[dict[str, Any]], day_dir: Path, ask: Callable[[str], str]) -> dict[str, Any]:
    """Set `topic`, `topic_theme`, `topic_why` on candidates of `pool` that belong to one matter."""
    for entry in pool:
        for key in _TOPIC_KEYS:
            entry.pop(key, None)
    candidates = _ordered(pool)
    cids = [str(e["cid"]) for e in candidates]
    path = day_dir / FILE
    if len(candidates) < 2:
        return {"schema": SCHEMA, "candidates": cids, "groups": []}
    text = prompt(candidates)
    fingerprint = hashlib.sha256(text.encode("utf-8")).hexdigest()
    kept = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    if kept is not None and kept.get("schema") == SCHEMA and kept.get("prompt_sha256") == fingerprint:
        record = kept
    else:
        groups = parse(ask(text), len(candidates))
        record = {"schema": SCHEMA, "prompt_sha256": fingerprint, "candidates": cids,
                  "groups": [{"members": [cids[m - 1] for m in g["members"]], "theme": g["theme"], "why": g["why"]} for g in groups]}
        write_json(path, record)
    by_cid = {str(e["cid"]): e for e in pool}
    for group in record["groups"]:
        for cid in group["members"]:
            by_cid[cid].update(topic=group["members"][0], topic_theme=group["theme"], topic_why=group["why"])
    return record


def _load_member_cues(day_dir: Path, entry: Mapping[str, Any], cache: dict[str, dict[str, SrtCue]]) -> dict[str, SrtCue]:
    src = entry.get("source")
    seg = str(src.get("name") or "") if isinstance(src, Mapping) else ""
    if seg in cache:
        return cache[seg]
    raw_dir = src.get("directory") if isinstance(src, Mapping) else None
    seg_dir = Path(str(raw_dir)) if raw_dir and Path(str(raw_dir)).is_dir() else (day_dir / seg)
    srt_path = seg_dir / "bcut.srt"
    cues = {str(c["id"]): c for c in parse_srt(srt_path.read_text(encoding="utf-8"))} if srt_path.is_file() else {}
    cache[seg] = cues
    return cues


def _clear_topic(members: Sequence[MutableMapping[str, Any]]) -> None:
    for m in members:
        for key in _TOPIC_KEYS:
            m.pop(key, None)


def _coherence_prompt(groups: Sequence[tuple[str, list[MutableMapping[str, Any]]]], cues_by_rec: Mapping[str, Mapping[str, SrtCue]]) -> str:
    blocks: list[str] = []
    for topic_id, members in groups:
        theme = str(members[0].get("topic_theme") or "")
        why = str(members[0].get("topic_why") or "")
        lines = [f"=== 合集组 {topic_id}｜共同主题：{theme}｜初筛理由：{why} ==="]
        for idx, m in enumerate(members, 1):
            rec = str(m["source"]["name"])
            cmap = cues_by_rec.get(rec) or {}
            cids = [int(c) for c in (m.get("cue_ids") or [])]
            sc = m.get("selection_scorecard")
            ev = [int(c) for c in (sc.get("tier_evidence_cues") or [])] if isinstance(sc, Mapping) else []
            peaks = "；".join(f"「{' '.join(str(p.get('quote') or '').split())}」" for p in (m.get("peaks") or []) if isinstance(p, Mapping))
            lines.append(f"--- 成员 {idx} cid={m['cid']}（{_clock(m)}，原窗口 #{cids[0] if cids else 0}..#{cids[-1] if cids else 0}）---")
            lines.append(f"看点：{m.get('hook', '')}｜主峰：{peaks or '无'}｜准入证据句：{ev}")
            for cid_num in cids:
                cue = cmap.get(str(cid_num))
                if cue is None:
                    continue
                s = float(cue["start_s"])
                lines.append(f"#{cid_num} [{int(s // 60):02d}:{int(s % 60):02d}] {' '.join(str(cue['text']).split())}")
        blocks.append("\n".join(lines))
    return channel.fill(channel.prompt("discover_topic_trim.md")).replace("{groups}", "\n\n".join(blocks))


def _parse_coherence_response(raw: str) -> dict[str, dict[str, Any]]:
    try:
        doc = _json_object_from_text(raw)
    except ValueError as exc:
        raise TopicsError(f"topic coherence not JSON: {exc}") from exc
    rows = doc.get("groups") if isinstance(doc, dict) else None
    if not isinstance(rows, list):
        raise TopicsError("topic coherence missing `groups` list")
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict) or not str(row.get("topic_id") or "").strip():
            raise TopicsError(f"bad topic coherence group: {str(row)[:200]}")
        out[str(row["topic_id"]).strip()] = row
    return out


def trim_and_verify_topics(
    pool: Sequence[MutableMapping[str, Any]],
    day_dir: Path,
    ask: Callable[[str], str],
    *,
    say: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run P3.2 theme-trim and P3.3 3D coherence verification on every grouped topic in `pool`.
    Passing groups get non-destructive `topic_cut` on each member; failing groups are dissolved to standalone."""
    by_topic: dict[str, list[MutableMapping[str, Any]]] = {}
    for entry in sorted((e for e in pool if e.get("topic")), key=lambda e: (str(e["source"]["name"]), int(e["start_ms"]))):
        by_topic.setdefault(str(entry["topic"]), []).append(entry)
    groups = [(tid, ms) for tid, ms in by_topic.items() if len(ms) >= 2]
    if not groups:
        return {"status": "OK", "kept": [], "dissolved": []}

    cues_by_rec: dict[str, dict[str, SrtCue]] = {}
    for _tid, members in groups:
        for m in members:
            _load_member_cues(day_dir, m, cues_by_rec)

    text = _coherence_prompt(groups, cues_by_rec)
    fp = hashlib.sha256(text.encode("utf-8")).hexdigest()
    path = day_dir / COHERENCE_FILE
    kept_doc = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    if isinstance(kept_doc, dict) and kept_doc.get("schema") == COHERENCE_SCHEMA and kept_doc.get("prompt_sha256") == fp:
        raw_groups = kept_doc.get("raw_groups")
        if not isinstance(raw_groups, dict):
            raise TopicsError("cached topic_coherence.json missing raw_groups")
    else:
        raw_groups = _parse_coherence_response(ask(text))
        write_json(path, {"schema": COHERENCE_SCHEMA, "prompt_sha256": fp, "raw_groups": raw_groups})

    kept_ids: list[str] = []
    dissolved: list[dict[str, str]] = []
    for tid, members in groups:
        row = raw_groups.get(tid)
        if not isinstance(row, Mapping) or row.get("merge_recommended") is not True:
            _clear_topic(members)
            dissolved.append({"topic_id": tid, "reason": "MERGE_NOT_RECOMMENDED"})
            continue
        raw_pieces = row.get("pieces")
        raw_trans = row.get("transitions")
        if not isinstance(raw_pieces, list) or not isinstance(raw_trans, list) or len(raw_pieces) != len(members) or len(raw_trans) != len(members) - 1:
            _clear_topic(members)
            dissolved.append({"topic_id": tid, "reason": "COHERENCE_SHAPE_INVALID"})
            continue

        piece_by_cid = {str(p.get("cid") or ""): p for p in raw_pieces if isinstance(p, Mapping)}
        trim_specs: list[PieceTrimSpec] = []
        coh_pieces: list[CoherencePieceSpec] = []
        coh_seams: list[SeamCoherenceSpec] = []
        cuts: list[dict[str, Any]] = []
        bad_reason: str | None = None

        for m in members:
            mcid = str(m["cid"])
            p = piece_by_cid.get(mcid)
            if p is None:
                bad_reason = "PIECE_OUTSIDE_MEMBER_WINDOW"
                break
            rec = str(m["source"]["name"])
            cmap = cues_by_rec.get(rec) or {}
            member_cues = [int(c) for c in (m.get("cue_ids") or [])]
            s_c, e_c = p.get("start_cue"), p.get("end_cue")
            if not isinstance(s_c, int) or isinstance(s_c, bool) or not isinstance(e_c, int) or isinstance(e_c, bool):
                bad_reason = "PIECE_OUTSIDE_MEMBER_WINDOW"
                break
            peaks = [int(x) for x in (p.get("theta_peak_cues") or []) if isinstance(x, int) and not isinstance(x, bool)]
            deps = [
                (int(d[0]), int(d[1]))
                for d in (p.get("setup_deps") or [])
                if isinstance(d, Sequence) and len(d) == 2
                and isinstance(d[0], int) and not isinstance(d[0], bool)
                and isinstance(d[1], int) and not isinstance(d[1], bool)
            ]
            unrel = [int(x) for x in (p.get("unrelated_cues") or []) if isinstance(x, int) and not isinstance(x, bool)]
            trim_specs.append(PieceTrimSpec(rec, member_cues, s_c, e_c, peaks, deps, unrel))
            kept_cues = [c for c in member_cues if s_c <= c <= e_c]
            if not kept_cues or str(s_c) not in cmap or str(e_c) not in cmap:
                bad_reason = "PIECE_OUTSIDE_MEMBER_WINDOW"
                break
            s_ms = round(float(cmap[str(s_c)]["start_s"]) * 1000)
            e_ms = round(float(cmap[str(e_c)]["end_s"]) * 1000)
            coh_pieces.append(CoherencePieceSpec(kept_cues, peaks, max(0, e_ms - s_ms)))
            cuts.append({"start_cue": s_c, "end_cue": e_c, "start_ms": s_ms, "end_ms": e_ms, "why": str(p.get("why") or m.get("hook", ""))[:240]})

        if bad_reason is None:
            v_trim = validate_compilation_trim(trim_specs, cues_by_rec)
            if not v_trim.ok:
                bad_reason = str(v_trim.reason_code or "PIECE_OUTSIDE_MEMBER_WINDOW")

        if bad_reason is None:
            for idx, tr in enumerate(raw_trans):
                if not isinstance(tr, Mapping):
                    bad_reason = "COHERENCE_SHAPE_INVALID"
                    break
                curr_m = members[idx + 1]
                cmap = cues_by_rec.get(str(curr_m["source"]["name"])) or {}
                s_cues = [int(x) for x in (tr.get("extraneous_setup_cues") or []) if isinstance(x, int) and not isinstance(x, bool)]
                e_cues = [int(x) for x in (tr.get("engage_theta_cues") or []) if isinstance(x, int) and not isinstance(x, bool)]
                try:
                    _p_ms, s_dur, e_dur = compute_partition_durations_ms(coh_pieces[idx + 1].cues, s_cues, e_cues, cmap)
                except ValueError:
                    bad_reason = "COHERENCE_PARTITION_INVALID"
                    break
                coh_seams.append(SeamCoherenceSpec(
                    relation_kind=str(tr.get("relation_kind") or ""),
                    prev_anchor_cue=tr.get("prev_anchor_cue") if isinstance(tr.get("prev_anchor_cue"), int) and not isinstance(tr.get("prev_anchor_cue"), bool) else -1,
                    curr_anchor_cue=tr.get("curr_anchor_cue") if isinstance(tr.get("curr_anchor_cue"), int) and not isinstance(tr.get("curr_anchor_cue"), bool) else -1,
                    seam_self_orienting=bool(tr.get("seam_self_orienting")) if isinstance(tr.get("seam_self_orienting"), bool) else False,
                    unresolved_opening_referent=bool(tr.get("unresolved_opening_referent")) if isinstance(tr.get("unresolved_opening_referent"), bool) else True,
                    extraneous_setup_cues=s_cues,
                    engage_theta_cues=e_cues,
                    setup_dur_ms=s_dur,
                    engage_dur_ms=e_dur,
                ))

        if bad_reason is None:
            v_coh = evaluate_cross_time_coherence(coh_pieces, coh_seams)
            if not v_coh.ok:
                bad_reason = str(v_coh.reason_code or "COHERENCE_SHAPE_INVALID")

        if bad_reason is not None:
            _clear_topic(members)
            dissolved.append({"topic_id": tid, "reason": bad_reason})
            if say is not None:
                say(f"[topic-coherence] 归并组 {tid} 未通过连贯/裁剪门禁（{bad_reason}），已拆回独立单条")
        else:
            verified_seams = [[str(members[i]["cid"]), str(members[i + 1]["cid"])] for i in range(len(members) - 1)]
            for m, cut in zip(members, cuts, strict=True):
                m["topic_cut"] = cut
                m["topic_verified_seams"] = verified_seams
            kept_ids.append(tid)

    return {"status": "OK", "kept": kept_ids, "dissolved": dissolved}
