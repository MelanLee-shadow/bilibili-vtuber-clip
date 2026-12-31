#!/usr/bin/env python3
"""Build the owner's speaker-labelling page for collab clips, and turn his export into the clip's subtitles.

the channel's request.  The page uses the unified lightweight-list review template (assets/manual_lane/unified_review_page.html,
shared with listen-queue via src/autoslice/manual_lane/review_page.py; one section per clip, every line with its audio,
the prefilled speaker and voiceprint scores, editable text, 收入, notes, keyboard 1-5/0, optional top multi-track
switcher and inline word-doubt candidates, autosave, JSON export).  Only the participants, the title and the storage
key come from the data.  His labels are used twice: imported as the clip's owner-decided subtitles (`manual_lane
import-subtitles --decided-by owner`, whence the session's other clips take them as voice samples, session_voices), and
kept as a set of the speaker truth (`truth`), from which the voiceprint classifier is retrained
(assets/manual_lane/remote/speaker_truth.py add-set --truth; the rule: docs/pipeline/manual-lane-supervision.md
说话人真值与本场样本).

  build:  speaker_label_page.py build --out DIR --clip CID=CLIPDIR [...] [--media CID=PATH.mp4 ...]
          [--track LABEL=PATH ...] [--include-doubts] --people P1,P2 --package NAME
          CLIPDIR holds speaker/single_vod_result.json (preferred) or subs/final.srt + pred.json, plus optional
          speaker/speaker.srt and audio.mp3 (or cut/cut.mp4 / --media for automatic ffmpeg mp3 extraction).
  apply:  speaker_label_page.py apply --export labels.json --page DIR --out DIR2
          writes DIR2/<cid>/subs/final.srt and DIR2/<cid>/speaker/speaker.srt for import-subtitles.
  session: speaker_label_page.py session --task-dir T --day YYYY-MM-DD [--out DIR]
          the session's page, built from the task (default <work_root>/speaker-pages/<day>): only the lines that are
          unsure or where the evidence disagrees are marked to confirm (see `clip_cues`).
  truth:  speaker_label_page.py truth --export labels.json --page DIR --splits S --day D --authority "<his words>" --out F
          his export as one versioned set of the speaker truth (assets/<channel>/speaker_truth/).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from src.autoslice.manual_lane import review_page

TEMPLATE = review_page.TEMPLATE
PLACEHOLDER = review_page.CUES_PLACEHOLDER
TIME = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)")
UNKNOWN = "未知"
GUEST = "连线"
SV_GUEST = "嘉宾"
SV_OTHER = "__other__"
SV_MARGIN_THRESHOLD = 0.75
SV_LOW_MARGIN = "单录播低余量"
SV_REJECT = "S3-Wide拒改"
SV_SPLIT = "S3-Wide拆句"
SV_VS_SRT = "单录播≠成片"


def _ms(t: str) -> int:
    h, m, s, f = (int(x) for x in TIME.match(t.strip()).groups())  # type: ignore[union-attr]
    return ((h * 60 + m) * 60 + s) * 1000 + f


def parse_srt(path: Path) -> list[dict]:
    out = []
    for block in re.split(r"\n\s*\n", path.read_text(encoding="utf-8-sig").strip()):
        lines = block.splitlines()
        if len(lines) < 3 or "-->" not in lines[1]:
            continue
        a, z = lines[1].split("-->")
        out.append({"n": int(lines[0]), "start_ms": _ms(a), "end_ms": _ms(z), "text": "\n".join(lines[2:])})
    return out


def _speaker_of(text: str) -> tuple[str, str]:
    m = re.match(r"^\[([^\]]+)\]\s*", text)
    return (m.group(1), text[m.end():]) if m else ("", text)


def _clip_start_ms(cid: str) -> int:
    """semantictalk_<start ms>_<end ms>_...: the clip's start in the recording (display only)."""
    m = re.match(r"[a-z]+_(\d+)_(\d+)", cid)
    return int(m.group(1)) if m else 0


def _single_vod_path(clip_dir: Path) -> Path | None:
    for cand in (clip_dir / "speaker" / "single_vod_result.json", clip_dir / "single_vod_result.json"):
        if cand.is_file():
            return cand
    return None


def _load_single_vod(clip_dir: Path) -> list[dict] | None:
    path = _single_vod_path(clip_dir)
    if path is None:
        return None
    doc = json.loads(path.read_text(encoding="utf-8"))
    return list(doc.get("rows") or [])


def _load_finals(clip_dir: Path, sv_rows: list[dict] | None) -> list[dict]:
    final_srt = clip_dir / "subs" / "final.srt"
    if final_srt.is_file():
        return parse_srt(final_srt)
    if sv_rows is not None:
        return [{"n": int(r.get("idx", i)) + 1, "start_ms": int(r["start_ms"]), "end_ms": int(r["end_ms"]),
                 "text": str(r.get("text") or "")} for i, r in enumerate(sv_rows)]
    raise FileNotFoundError(final_srt)


def _load_labelled(clip_dir: Path) -> list[dict]:
    for cand in (clip_dir / "speaker" / "speaker.srt", clip_dir / "speaker.srt"):
        if cand.is_file():
            return [dict(c, speaker=_speaker_of(c["text"])[0]) for c in parse_srt(cand)]
    return []


def _match_sv_row(cue: dict, sv_rows: list[dict], pos: int, aligned: bool) -> dict | None:
    if aligned and 0 <= pos < len(sv_rows):
        return sv_rows[pos]
    best, over = None, 0
    for r in sv_rows:
        o = min(cue["end_ms"], int(r["end_ms"])) - max(cue["start_ms"], int(r["start_ms"]))
        if o > over:
            best, over = r, o
    return best


def _sv_probs(sv_row: dict, people: list[str]) -> dict[str, float]:
    raw = sv_row.get("p_graph") or sv_row.get("p_all") or {}
    vp = {k: round(float(raw[k]), 3) for k in people if k in raw}
    missing = [g for g in people[1:] if g not in vp]
    if not missing:
        return vp
    guest_key = SV_GUEST if SV_GUEST in raw else (SV_OTHER if SV_OTHER in raw else "")
    if not guest_key:
        return vp
    mass = float(raw[guest_key])
    if len(missing) == 1:
        vp[missing[0]] = round(mass, 3)
        return vp
    p_all = sv_row.get("p_all") or {}
    all_hits = {g: float(p_all[g]) for g in missing if g in p_all}
    total = sum(all_hits.values())
    for g in missing:
        share = mass * (all_hits[g] / total) if total > 0 and g in all_hits else mass / len(missing)
        vp[g] = round(share, 3)
    return vp


def _sv_speaker(sv_row: dict, people: list[str], vp: dict[str, float], pipeline: str) -> str:
    host, guests = people[0], people[1:]
    raw = str(sv_row.get("speaker") or "")
    if raw in people:
        return raw
    if raw in (SV_GUEST, GUEST):
        if len(guests) == 1:
            return guests[0]
        guest_vp = {g: vp[g] for g in guests if g in vp}
        return max(guest_vp, key=lambda k: guest_vp[k]) if guest_vp else UNKNOWN
    top = max(vp, key=lambda k: vp[k]) if vp else ""
    return top or (host if pipeline == host else UNKNOWN)


def _sv_assess(sv_row: dict, people: list[str], pipeline: str, dur: float) -> tuple[str, dict[str, float], str, str, list[str]]:
    host = people[0]
    vp = _sv_probs(sv_row, people)
    speaker = _sv_speaker(sv_row, people, vp, pipeline)
    top = max(vp, key=lambda k: vp[k]) if vp else ""
    conf_p = vp.get(speaker, vp.get(top, 0.0))
    margin = float(sv_row["margin"]) if sv_row.get("margin") is not None else None
    other_mass = float(sv_row["other_mass"]) if sv_row.get("other_mass") is not None else None
    rev = sv_row.get("review") or {}
    verdict = str(rev.get("verdict") or "")
    conf = "高" if conf_p >= 0.9 and dur >= 1.0 and (margin is None or margin >= SV_MARGIN_THRESHOLD) else "中" if conf_p >= 0.6 else "低"
    parts = [f"流水线标为「{pipeline or '无'}」"]
    parts.append("单录播 " + " ".join(f"{k} {v:.2f}" for k, v in vp.items()) if vp else "单录播无概率分数")
    metrics = [*([] if margin is None else [f"margin={margin:.2f}"]),
               *([] if other_mass is None else [f"other_mass={other_mass:.2f}"])]
    if metrics:
        parts.append(" ".join(metrics))
    if verdict:
        extra = (f"({rev['speaker']})" if verdict == "ADOPT_SPEAKER" and rev.get("speaker")
                 else f"({len(sv_row.get('parts') or [])}段)" if verdict == "ADOPT_SPLIT" and sv_row.get("parts") else "")
        parts.append(f"S3-Wide={verdict}{extra}")
    tags: list[str] = []
    if margin is not None and margin < SV_MARGIN_THRESHOLD:
        tags.append(SV_LOW_MARGIN)
    if verdict == "REJECT_KEEP_S0":
        tags.append(SV_REJECT)
    if verdict == "ADOPT_SPLIT":
        tags.append(SV_SPLIT)
    disagree = bool(pipeline) and (pipeline != speaker if pipeline in people else (pipeline == host) != (speaker == host))
    if disagree:
        tags.append(SV_VS_SRT)
        parts.append("成片字幕与单录播预填不一致")
    return speaker, vp, conf, "；".join(parts), tags


def _pred_assess(p: dict | None, people: list[str], pipeline: str, dur: float) -> tuple[str, dict[str, float], str, str, list[str]]:
    host = people[0]
    vp = {k: round(float(v), 3) for k, v in (p or {}).get("probs", {}).items() if k in people} if p and p.get("ok") else {}
    top = max(vp, key=lambda k: vp[k]) if vp else ""
    conf_p = vp.get(top, 0.0)
    # the prefill is the voiceprint's most likely person (10-30: take the maximum posterior, no rule over it);
    # without a score, the pipeline's host/guest label (a guest as 未知)
    speaker = top or (host if pipeline == host else UNKNOWN)
    conf = "高" if conf_p >= 0.9 and dur >= 1.0 else "中" if conf_p >= 0.6 else "低"
    basis = (f"流水线标为「{pipeline or '无'}」；声纹逐句 " + " ".join(f"{k} {v:.2f}" for k, v in vp.items())
             if vp else f"流水线标为「{pipeline or '无'}」；这句没有声纹分数")
    disagree = bool(pipeline) and (pipeline == host) != (speaker == host)
    if disagree:
        basis += "；成片字幕的颜色和这里预填的不一致（成片按主播把握≥0.9 才标主播）"
    return speaker, vp, conf, basis, ([COLOUR_VS_VOICE] if disagree else [])


def clip_cues(cid: str, clip_dir: Path, q: int, people: list[str], *, evidence: dict | None = None,
              owner: dict[int, str] | None = None) -> list[dict]:
    """The page's lines of one clip.  Prefers speaker/single_vod_result.json when present; otherwise falls back to
    pred.json.  `evidence` (arrival.load) and `owner` ({line number: name}) are the session page's (`session`)."""
    host = people[0]
    sv_rows = _load_single_vod(clip_dir)
    finals = _load_finals(clip_dir, sv_rows)
    arrived, settled = {}, {}
    if evidence is not None:
        from src.autoslice.manual_lane import arrival
        from src.autoslice.manual_lane.session_voices import arrival_high

        lines = [{"start_ms": c["start_ms"], "end_ms": c["end_ms"], "text": _speaker_of(c["text"])[1]} for c in finals]
        arrived = {c["n"]: r for c, r in zip(finals, arrival.line_words(lines, evidence["segments"], evidence["persons"],
                                                                      evidence.get("letters") or {}), strict=True)}
        settled = {finals[i]["n"]: who for i, who in arrival_high(lines, evidence).items()}
    labelled = _load_labelled(clip_dir)
    pred_path = clip_dir / "pred.json"
    preds = ({p["id"]: p for p in json.loads(pred_path.read_text(encoding="utf-8"))["predictions"]}
             if sv_rows is None and pred_path.exists() else {})
    sv_aligned = (sv_rows is not None and len(sv_rows) == len(finals)
                  and all(abs(int(r["start_ms"]) - c["start_ms"]) <= 150 and abs(int(r["end_ms"]) - c["end_ms"]) <= 150
                          for r, c in zip(sv_rows, finals, strict=True)))
    base = _clip_start_ms(cid)
    out = []
    for pos, c in enumerate(finals):
        pipeline, over = "", 0
        for s in labelled:
            o = min(c["end_ms"], s["end_ms"]) - max(c["start_ms"], s["start_ms"])
            if o > over:
                pipeline, over = s["speaker"], o
        dur = (c["end_ms"] - c["start_ms"]) / 1000
        sv_row = _match_sv_row(c, sv_rows, pos, sv_aligned) if sv_rows is not None else None
        if sv_row is not None:
            speaker, vp, conf, basis, tags = _sv_assess(sv_row, people, pipeline, dur)
        else:
            speaker, vp, conf, basis, tags = _pred_assess(preds.get(f"{cid}:{c['n']}"), people, pipeline, dur)
        top = max(vp, key=lambda k: vp[k]) if vp else ""
        a = arrived.get(c["n"])
        if a is not None:
            basis += f"；到达时间：{a['heard']}"
            who = a["person"]
            if a["parts"] or a["mixed"]:
                tags.append(TWO_IN_ONE)
            elif who and top and (who != top if who in people else (top == host) != (who == host)):
                tags.append(ARRIVAL_VS_VOICE)
        row = dict(id=f"{cid}:{c['n']}", q=q, seg=cid, seg_start_ms=c["start_ms"], seg_end_ms=c["end_ms"],
                   start_ms=base + c["start_ms"], end_ms=base + c["end_ms"], text=_speaker_of(c["text"])[1],
                   speaker=speaker, conf=conf, in_cut=True, role="、".join(dict.fromkeys(tags)), basis=basis, vp=vp,
                   todo=(conf == "低" and c["n"] not in settled) or bool(tags))
        if c["n"] in settled:     # the arrival settles it beyond doubt (session_voices.arrival_high): a weak voiceprint is no doubt
            row["basis"] += f"；到达时间高把握：{settled[c['n']]}"
        if owner and owner.get(c["n"]):
            row.update(speaker=owner[c["n"]], 维护者=True, todo=False, role="", basis=f"你之前标过：{owner[c['n']]}；{basis}")
        out.append(row)
    return out


ARRIVAL_VS_VOICE = "到达时间≠声纹"
TWO_IN_ONE = "一句里两个人"
COLOUR_VS_VOICE = "成片颜色≠声纹"


def _clips(specs: list[str]) -> list[tuple[str, Path]]:
    out = []
    for s in specs:
        cid, _, d = s.partition("=")
        out.append((cid, Path(d)))
    return out


def _convert_or_copy_audio(src: Path, dest: Path) -> None:
    if src.suffix.lower() == ".mp3":
        shutil.copy(src, dest)
        return
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", str(src), "-vn", "-ac", "1",
                    "-b:a", "96k", str(dest)], check=True)


def _prepare_audio(cid: str, clip_dir: Path, dest: Path, media: Path | None = None) -> None:
    if (clip_dir / "audio.mp3").is_file():
        shutil.copy(clip_dir / "audio.mp3", dest)
        return
    src = media if media is not None else (clip_dir / "cut" / "cut.mp4")
    if not src.is_file():
        raise FileNotFoundError(f"{cid}: missing audio.mp3 and media ({src})")
    _convert_or_copy_audio(src, dest)


def _prepare_tracks(out: Path, track_specs: list[str]) -> list[dict]:
    if not track_specs:
        return []
    tracks_root = out / "tracks"
    tracks_root.mkdir(parents=True, exist_ok=True)
    tracks: list[dict] = [{"id": "mix", "label": "混音", "dir": "audio"}]
    for idx, raw in enumerate(track_specs, start=1):
        label, sep, path_str = raw.partition("=")
        label, path_str = label.strip(), path_str.strip()
        if not sep or not label or not path_str:
            raise ValueError(f"invalid --track spec (expected LABEL=PATH): {raw!r}")
        src = Path(path_str)
        if not src.exists():
            raise FileNotFoundError(f"track {label!r} not found: {src}")
        tid = f"t{idx}"
        if src.is_dir():
            sub_dir = tracks_root / tid
            sub_dir.mkdir(parents=True, exist_ok=True)
            for item in sorted(src.iterdir()):
                if item.is_file() and item.suffix.lower() in (".mp3", ".wav", ".m4a"):
                    _convert_or_copy_audio(item, sub_dir / f"{item.stem}.mp3")
            tracks.append({"id": tid, "label": label, "dir": f"tracks/{tid}"})
        else:
            dest = tracks_root / f"{tid}.mp3"
            _convert_or_copy_audio(src, dest)
            tracks.append({"id": tid, "label": label, "src": f"tracks/{tid}.mp3"})
    return tracks


def _attach_clip_doubts(clip_dir: Path, cues: list[dict]) -> list[dict]:
    doubts_path = clip_dir / "subs" / "doubts.json"
    if not doubts_path.is_file():
        return cues
    raw_doubts = json.loads(doubts_path.read_text(encoding="utf-8"))
    by_cue: dict[int, dict] = {}
    for d in raw_doubts:
        if not isinstance(d, dict) or d.get("cue_id") is None:
            continue
        cue_id = int(d["cue_id"])
        readings = {str(k): str(v) for k, v in (d.get("readings") or {}).items() if v}
        cands: list[dict] = []
        seen: set[str] = set()
        for src_label, txt in [("现稿", str(d.get("current") or "")), ("CPA 裁决", str(d.get("final_text") or "")), *readings.items()]:
            txt = txt.strip()
            if not txt or txt in seen:
                continue
            seen.add(txt)
            cands.append({"text": txt, "sources": [src_label]})
        by_cue[cue_id] = {
            "doubt_id": str(d.get("id") or f"d{cue_id:03d}"),
            "reason_key": str(d.get("reason_key") or ""),
            "cpa_state": str(d.get("state") or ""),
            "candidates": cands,
            "readings": readings,
            "danmaku": [str(x) for x in (d.get("danmaku") or [])[:12]],
        }
    return review_page.attach_cue_doubts(cues, by_cue)  # type: ignore[arg-type]


def build(args: argparse.Namespace) -> None:
    people = args.people.split(",")
    out = Path(args.out)
    (out / "audio").mkdir(parents=True, exist_ok=True)
    media_map = dict(_clips(getattr(args, "media", None) or []))
    include_doubts = bool(getattr(args, "include_doubts", False))
    questions, cues = [], []
    for q, (cid, d) in enumerate(_clips(args.clip), start=1):
        cs = clip_cues(cid, d, q, people)
        if include_doubts:
            cs = _attach_clip_doubts(d, cs)
        cues += cs
        questions.append(_question(q, cid, d, cs))
        _prepare_audio(cid, d, out / "audio" / f"{cid}.mp3", media_map.get(cid))
    tracks = _prepare_tracks(out, list(getattr(args, "track", None) or []))
    _write_page(out, args.package, args.title or args.package, people, questions, cues, tracks=tracks)


def _question(q: int, cid: str, d: Path, cs: list[dict]) -> dict:
    title = (d / "title.txt").read_text(encoding="utf-8").strip() if (d / "title.txt").exists() else cid
    return dict(q=q, title=f"片 {q}：{title}", start_ms=cs[0]["start_ms"] if cs else 0, end_ms=cs[-1]["end_ms"] if cs else 0)


def _write_page(out: Path, package: str, title: str, people: list[str], questions: list[dict], cues: list[dict], *,
                tracks: list[dict] | None = None) -> None:
    payload: dict = dict(version=package, replaced_qs=[], audio_dir="audio",
                         built_at=dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M"), source=package,
                         title=title, people=people, storage_key=f"reviewer_speaker_{package}",
                         questions=questions, cues=cues)
    if tracks:
        payload["tracks"] = tracks
    payload["mode"] = review_page.detect_mode(payload)  # type: ignore[arg-type]
    (out / "cues.json").write_text(json.dumps(payload, ensure_ascii=False, indent=0), encoding="utf-8")
    html_text = review_page.render_review_page(payload, template_path=TEMPLATE)  # type: ignore[arg-type]
    (out / "index.html").write_text(html_text, encoding="utf-8")
    n_todo = sum(1 for c in cues if c["todo"])
    print(f"wrote {out / 'index.html'}: {len(questions)} clips, {len(cues)} lines, {n_todo} to confirm")


def _line_preds(cid: str, finals: list[dict], chunk_dir: Path | None) -> list[dict]:
    """The voiceprint per final line from step 3/4's ~1.2 s chunks (speaker/chunks-units.json, chunks-pred.json: every
    class's probability per chunk): the chunks a line overlaps, weighted by the overlap, as step 4 weighs them
    (speaker_v8.cue_speakers).  A line no chunk overlaps, or a clip without chunks, has no score (把握低)."""
    if chunk_dir is None:
        return []
    units = json.loads((chunk_dir / "speaker" / "chunks-units.json").read_text(encoding="utf-8"))["units"]
    preds = {p["id"]: p for p in json.loads((chunk_dir / "speaker" / "chunks-pred.json").read_text(encoding="utf-8"))["predictions"]}
    out = []
    for c in finals:
        acc: dict[str, float] = {}
        total = 0.0
        for u in units:
            p = preds.get(u["id"])
            ov = min(c["end_ms"], int(u["e"])) - max(c["start_ms"], int(u["s"]))
            if ov <= 0 or not p or not p.get("ok", True) or not p.get("probs"):
                continue
            total += ov
            for k, v in p["probs"].items():
                acc[k] = acc.get(k, 0.0) + ov * float(v)
        out.append({"id": f"{cid}:{c['n']}", "ok": total > 0, "probs": {k: v / total for k, v in acc.items()} if total else {}})
    return out


def session(args: argparse.Namespace) -> None:
    """One page per session (broadcast day) for the owner: every linked clip of the day that has a line to confirm —
    the voiceprint unsure, or the evidence disagreeing (arrival vs voiceprint, two people in one line, the burnt colour
    vs the voiceprint) — with the lines he labelled before prefilled and marked as his.  Read from the task (each clip
    family by its live revision); the page is the same page as `build` (the template, untouched)."""
    from src.autoslice.manual_lane import arrival
    from src.autoslice.manual_lane import session_voices as sv
    from src.autoslice.manual_lane.config import participant_names
    from src.autoslice.manual_lane.guest_identity import names_by_overlap
    from src.autoslice.manual_lane.layout import layout
    from src.autoslice.manual_lane.speaker_v8 import HOST
    from src.autoslice.manual_lane.state import ClipState

    task = Path(args.task_dir)
    out = Path(args.out or f"{layout().work_root}/speaker-pages/{args.day}")
    if out.exists():
        raise SystemExit(f"{out} exists (he may be labelling it: his marks are kept by the page's storage key; move it away first)")
    live: dict[str, ClipState] = {}
    for path in sorted((task / "state").glob("*.json")):
        st = ClipState.load(path)
        sess = st.data["session"]
        if (sess.get("recording_date") == args.day and len(sess.get("participants") or []) >= 2
                and st.data["clip"].get("status") != "SUPERSEDED"):
            live[sv.family(str(st.data["clip"]["cid"]))] = st
    people: list[str] = []
    stage = out / "clips"
    questions, cues = [], []
    for st in live.values():
        cid = str(st.data["clip"]["cid"])
        clip_dir = task / "clips" / cid
        if not (clip_dir / "speaker" / "speaker.srt").is_file():
            print(cid, "skipped: step 4 has not run")
            continue
        people = people or [HOST, *[p for p in participant_names(st.data["session"]) if p != HOST]]
        d = stage / cid
        (d / "subs").mkdir(parents=True, exist_ok=True)
        (d / "speaker").mkdir(parents=True, exist_ok=True)
        if (clip_dir / "subs" / "final.srt").is_file():
            shutil.copy(clip_dir / "subs" / "final.srt", d / "subs" / "final.srt")
        shutil.copy(clip_dir / "speaker" / "speaker.srt", d / "speaker" / "speaker.srt")
        sv_src = _single_vod_path(clip_dir)
        if sv_src is not None:
            shutil.copy(sv_src, d / "speaker" / "single_vod_result.json")
        cut = Path(f"{st.data['clip']['remote_dir']}/cut/cut.mp4")
        if not cut.is_file():
            print(cid, f"skipped: its cut is gone ({cut}), nothing to listen to")
            continue
        finals = _load_finals(d, _load_single_vod(d))
        if sv_src is None:
            # a revision has no chunk run of its own: its first clip's (same clock, revise_run)
            chunk_dir = next((task / "clips" / c for c in (cid, sv.family(cid))
                              if (task / "clips" / c / "speaker" / "chunks-pred.json").is_file()), None)
            (d / "pred.json").write_text(json.dumps({"predictions": _line_preds(cid, finals, chunk_dir)}, ensure_ascii=False),
                                         encoding="utf-8")
        # his labels as the session samples read them (guest_identity.state_owner_rows: the import's, then the truth store's)
        owner_rows = [{"start_s": x["start_ms"] / 1000, "end_s": x["end_ms"] / 1000, "speaker": x["person"]}
                      for x in sv.owner_samples(st)]
        names = names_by_overlap([{"start_s": c["start_ms"] / 1000, "end_s": c["end_ms"] / 1000} for c in finals],
                                 owner_rows) if owner_rows else []
        owner = {c["n"]: n for c, n in zip(finals, names, strict=False) if n and n != UNKNOWN}
        cs = clip_cues(cid, d, len(questions) + 1, people, evidence=arrival.load(clip_dir), owner=owner)
        if not any(c["todo"] for c in cs):
            print(cid, "skipped: nothing to confirm")
            continue
        (out / "audio").mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", str(cut), "-vn", "-ac", "1", "-b:a", "96k",
                        str(out / "audio" / f"{cid}.mp3")], check=True)
        cues += cs
        questions.append(_question(len(questions) + 1, cid, d, cs))
    if not questions:
        raise SystemExit(f"{args.day}: no linked clip with a line to confirm")
    _write_page(out, f"session-{args.day}", f"{args.day} 联动片说话人待确认", people, questions, cues)


def _fmt(ms: int) -> str:
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


KEEP = "keep"


def undecided(page: dict, labels: dict, splits: dict) -> list[str]:
    """Lines that carry a note of his, or that he left 未知 with words in them, and have no decision in the splits file.

    the channel's request — his notes said 系统音 / 效果音 /
    没有人说话 on five lines that were labelled 未知; apply read only the label and turned them into guest-coloured
    subtitles.  His notes are part of the truth (他审校即定稿，备注优先), so every noted line needs a decision written down
    (split, [] = not a person speaking, or "keep") before any subtitle is made from the export."""
    out = []
    for c in page["cues"]:
        lab = labels.get(c["id"], {})
        text = str(lab.get("text", c["text"])).strip()
        unknown = lab.get("speaker", c["speaker"]) == UNKNOWN and bool(text) and lab.get("in_cut", c["in_cut"])
        if (str(lab.get("note") or "").strip() or unknown) and c["id"] not in splits:
            out.append(c["id"])
    return out


def _load(args: argparse.Namespace) -> tuple[dict, dict, dict]:
    page = json.loads((Path(args.page) / "cues.json").read_text(encoding="utf-8"))
    labels = json.loads(Path(args.export).read_text(encoding="utf-8"))["labels"]
    # a line his notes give to several people ("什么是礼墨说的，这个CP是什么是李豆沙说的") becomes one line per part:
    # {"<id>": [[text, speaker, start_ms, end_ms], ...]} on the cut timeline; [] = no person speaks there (系统音、
    # 效果音、没有人说话: dropped); "keep" = his label as it stands (a note that needs nothing more, e.g. 多人混说不用区分)
    splits = ({k: v for k, v in json.loads(Path(args.splits).read_text(encoding="utf-8")).items()
               if not k.startswith("_")} if args.splits else {})
    ids = {c["id"] for c in page["cues"]}
    assert set(splits) <= ids, f"split ids not on the page: {sorted(set(splits) - ids)}"
    if missing := undecided(page, labels, splits):
        notes = "\n".join(f"  {i}: {labels.get(i, {}).get('note') or '(未知，无备注)'}" for i in missing)
        raise SystemExit(f"these lines have a note or 未知 and no decision in --splits:\n{notes}")
    return page, labels, splits


def resolved(page: dict, labels: dict, splits: dict) -> tuple[dict[str, list[dict]], dict[str, list[dict]]]:
    """({clip: rows}, {clip: lines no person speaks}): each line with 维护者's label where he touched it, else the page's
    prefill (`touched`), split into its parts where --splits says so (`part`: 1, 2 ... of the line)."""
    by_clip: dict[str, list[dict]] = {}
    unsaid: dict[str, list[dict]] = {}       # [] lines: no subtitle by his decision, with his note (step 8 is told)
    for c in page["cues"]:
        lab = labels.get(c["id"], {})
        row = dict(c, speaker=lab.get("speaker", c["speaker"]), in_cut=lab.get("in_cut", c["in_cut"]),
                   text=lab.get("text", c["text"]), touched=c["id"] in labels, note=str(lab.get("note") or ""), part=0)
        if splits.get(c["id"]) == KEEP:
            by_clip.setdefault(c["seg"], []).append(row)
            continue
        if splits.get(c["id"]) == []:
            unsaid.setdefault(c["seg"], []).append({"start_s": c["seg_start_ms"] / 1000, "end_s": c["seg_end_ms"] / 1000,
                                                    "text": c["text"], "reason": lab.get("note") or "未知"})
        if c["id"] in splits:
            for k, (text, speaker, a, z) in enumerate(splits[c["id"]], start=1):
                assert c["seg_start_ms"] <= a < z <= c["seg_end_ms"], f"{c['id']}: part {text!r} outside the line"
                by_clip.setdefault(c["seg"], []).append(dict(row, text=text, speaker=speaker, seg_start_ms=a,
                                                             seg_end_ms=z, part=k))
            by_clip.setdefault(c["seg"], [])
            continue
        by_clip.setdefault(c["seg"], []).append(row)
    return by_clip, unsaid


def apply(args: argparse.Namespace) -> None:
    """Each line: 维护者's label where he touched it, else the page's prefill; 收入 off drops the line; his text edits are
    kept.  Host -> host label; any guest or 未知 -> the guest colour (unsure = guest, U114).  Every line he wrote a note
    on or left 未知 must have a decision in --splits (see `undecided`), else nothing is written."""
    page, labels, splits = _load(args)
    host = page["people"][0]
    by_clip, unsaid = resolved(page, labels, splits)
    for cid, rows in by_clip.items():
        d = Path(args.out) / cid
        (d / "subs").mkdir(parents=True, exist_ok=True)
        (d / "speaker").mkdir(parents=True, exist_ok=True)
        kept = [r for r in rows if r["in_cut"] and r["text"].strip()]
        final, spk = [], []
        for i, r in enumerate(kept, start=1):
            t = f"{_fmt(r['seg_start_ms'])} --> {_fmt(r['seg_end_ms'])}"
            final.append(f"{i}\n{t}\n{r['text']}\n")
            spk.append(f"{i}\n{t}\n[{host if r['speaker'] == host else GUEST}] {r['text']}\n")
        (d / "subs" / "final.srt").write_text("\n".join(final), encoding="utf-8")
        (d / "speaker" / "speaker.srt").write_text("\n".join(spk), encoding="utf-8")
        # who he says said each line, by name (speaker.srt keeps only host / guest colour): step 6 names the guests from it
        # (guest_identity.owner_lines; U467: a title's 「我」 must be a person the viewer can tell)
        (d / "speaker" / "speakers.json").write_text(json.dumps(
            [{"start_s": r["seg_start_ms"] / 1000, "end_s": r["seg_end_ms"] / 1000, "text": r["text"], "speaker": r["speaker"]}
             for r in kept], ensure_ascii=False, indent=1), encoding="utf-8")
        decided = d / "subs" / "not_subtitled.json"      # step_import / package_guards.record_owner_decided read it
        decided.unlink(missing_ok=True)
        if unsaid.get(cid):
            decided.write_text(json.dumps(unsaid[cid], ensure_ascii=False, indent=1), encoding="utf-8")
        print(cid, f"{len(kept)} lines ({len(rows) - len(kept)} dropped), {sum(r['touched'] for r in rows)} touched by 维护者")


def truth(args: argparse.Namespace) -> None:
    """His export as one set of the speaker truth (owner tier): every line whose label is his, by name, on the clip's
    clock, with where the label comes from (`basis`: "export" = he set or confirmed it in this export; "page_owner" =
    the prefill was his own earlier label, the page's 「维护者 已确认」) and his note word for word.  A line whose label
    is the pipeline's prefill and that he did not touch is not his: it is listed in `unconfirmed`, not truth (11-25:
    the page did not ask him about 26 such lines of 443680).  未知 and dropped lines are not truth.  The set is
    written once: a later export of the same lines is a new set that names this one in `supersedes`."""
    page, labels, splits = _load(args)
    by_clip, _ = resolved(page, labels, splits)
    exported = json.loads(Path(args.export).read_text(encoding="utf-8"))
    rows, unconfirmed = [], []
    for cid, rs in by_clip.items():
        for r in rs:
            if not r["in_cut"] or not r["text"].strip() or r["speaker"] in ("", UNKNOWN):
                continue
            rid = r["id"] + (f".{r['part']}" if r["part"] else "")
            if not r["touched"] and not r.get("维护者"):
                unconfirmed.append(rid)
                continue
            rows.append({"id": rid, "clip": cid, "start_ms": r["seg_start_ms"], "end_ms": r["seg_end_ms"],
                         "text": r["text"], "speaker": r["speaker"], "basis": "export" if r["touched"] else "page_owner",
                         **({"note": r["note"]} if r["note"] else {})})
    out = Path(args.out)
    if out.exists():
        raise SystemExit(f"{out} exists: a truth set is written once (a new export is a new set)")
    doc = {"schema": "speaker-truth.v1", "set": out.name.removesuffix(".json"), "tier": "owner",
           "day": args.day, "people": page["people"], "authority": args.authority,
           "source": {"export": Path(args.export).name, "exported_at": exported.get("exported_at"),
                      "page": page.get("version"), "splits": Path(args.splits).name if args.splits else None},
           "supersedes": args.supersedes or None, "unconfirmed": unconfirmed, "rows": rows}
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {out}: {len(rows)} lines ({sum(r['basis'] == 'export' for r in rows)} from his export), "
          f"{len(unconfirmed)} prefilled lines he was not asked about left out")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(required=True)
    b = sub.add_parser("build")
    b.add_argument("--out", required=True)
    b.add_argument("--clip", action="append", required=True)
    b.add_argument("--media", action="append", default=[], help="optional CID=PATH.mp4 to extract audio/<cid>.mp3")
    b.add_argument("--track", action="append", default=[], help="optional LABEL=PATH (.mp3/.wav/.m4a or dir) for top multi-track switcher")
    b.add_argument("--include-doubts", action="store_true", help="attach subs/doubts.json candidates for combined review mode")
    b.add_argument("--people", required=True)
    b.add_argument("--package", required=True)
    b.add_argument("--title", default="")
    b.set_defaults(fn=build)
    a = sub.add_parser("apply")
    a.add_argument("--export", required=True)
    a.add_argument("--page", required=True, help="the page directory (its cues.json holds the prefill)")
    a.add_argument("--out", required=True)
    a.add_argument("--splits", default="", help="the decision on every line he noted or left 未知: split / [] / keep (see apply)")
    a.set_defaults(fn=apply)
    se = sub.add_parser("session", help="the session's page: every linked clip of the day with a line to confirm")
    se.add_argument("--task-dir", required=True)
    se.add_argument("--day", required=True, help="the broadcast day (recording_date), YYYY-MM-DD")
    se.add_argument("--out", default="", help="default <work_root>/speaker-pages/<day> (layout)")
    se.set_defaults(fn=session)
    t = sub.add_parser("truth", help="his export as one set of the speaker truth (owner tier)")
    t.add_argument("--export", required=True)
    t.add_argument("--page", required=True)
    t.add_argument("--splits", default="")
    t.add_argument("--day", required=True, help="the session's broadcast day (recording_date)")
    t.add_argument("--authority", required=True, help="his words that make the export final, verbatim")
    t.add_argument("--supersedes", default="", help="the earlier set of the same lines this export replaces")
    t.add_argument("--out", required=True, help="assets/<channel>/speaker_truth/<day>.<export>.json")
    t.set_defaults(fn=truth)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
