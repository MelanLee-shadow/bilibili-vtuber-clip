#!/usr/bin/env python3
"""Build the owner's speaker-labelling page for collab clips, and turn his export into the clip's subtitles.

the channel's request.  The page is the 10-30 truth page itself (assets/manual_lane/speaker_review_page.html, restored from the
10-30 build; one section per clip, every line with its audio, the prefilled speaker and voiceprint scores, editable
text, 收入, notes, keyboard 1/2/3/0, autosave, JSON export).  Only the participants, the title and the storage key come
from the data.  His labels are used twice: imported as the clip's owner-decided subtitles (`manual_lane
import-subtitles --decided-by owner`, whence the session's other clips take them as voice samples, session_voices), and
kept as a set of the speaker truth (`truth`), from which the voiceprint classifier is retrained
(assets/manual_lane/remote/speaker_truth.py add-set --truth; the rule: docs/pipeline/manual-lane-supervision.md
说话人真值与本场样本).

  build:  speaker_label_page.py build --out DIR --clip CID=CLIPDIR [...] --people 李豆沙,礼墨Sumi,安晚awa --package NAME
          CLIPDIR holds subs/final.srt, speaker/speaker.srt (the pipeline's labels), audio.mp3 (the cut's audio) and
          optionally pred.json (the v8 classifier on each final line, unit id "<cid>:<n>": the named prefill).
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
TEMPLATE = ROOT / "assets" / "manual_lane" / "speaker_review_page.html"
PLACEHOLDER = "__CUES_JSON__"
TIME = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)")
UNKNOWN = "未知"
GUEST = "连线"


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


def clip_cues(cid: str, clip_dir: Path, q: int, people: list[str], *, evidence: dict | None = None,
              owner: dict[int, str] | None = None) -> list[dict]:
    """The page's lines of one clip.  `evidence` (the clip's arrival evidence, arrival.load) and `owner` ({line number:
    the name he gave it before}) are the session page's (`session`): a line he labelled is prefilled with his label and
    marked 「维护者 已确认」; a line whose arrival evidence disagrees with the voiceprint, or puts two people in it, is to
    confirm, with the reason as its tag; a line the arrival settles beyond doubt (session_voices.arrival_high) is not to
    confirm for a weak voiceprint alone."""
    host = people[0]
    finals = parse_srt(clip_dir / "subs" / "final.srt")
    arrived, settled = {}, {}
    if evidence is not None:
        from src.autoslice.manual_lane import arrival
        from src.autoslice.manual_lane.session_voices import arrival_high

        lines = [{"start_ms": c["start_ms"], "end_ms": c["end_ms"], "text": _speaker_of(c["text"])[1]} for c in finals]
        arrived = {c["n"]: r for c, r in zip(finals, arrival.line_words(lines, evidence["segments"], evidence["persons"],
                                                                      evidence.get("letters") or {}), strict=True)}
        settled = {finals[i]["n"]: who for i, who in arrival_high(lines, evidence).items()}
    labelled = [dict(c, speaker=_speaker_of(c["text"])[0]) for c in parse_srt(clip_dir / "speaker" / "speaker.srt")]
    pred_path = clip_dir / "pred.json"
    preds = ({p["id"]: p for p in json.loads(pred_path.read_text(encoding="utf-8"))["predictions"]}
             if pred_path.exists() else {})
    base = _clip_start_ms(cid)
    out = []
    for c in finals:
        pipeline, over = "", 0
        for s in labelled:
            o = min(c["end_ms"], s["end_ms"]) - max(c["start_ms"], s["start_ms"])
            if o > over:
                pipeline, over = s["speaker"], o
        p = preds.get(f"{cid}:{c['n']}")
        vp = {k: round(float(v), 3) for k, v in (p or {}).get("probs", {}).items() if k in people} if p and p.get("ok") else {}
        top = max(vp, key=lambda k: vp[k]) if vp else ""
        conf_p = vp.get(top, 0.0)
        dur = (c["end_ms"] - c["start_ms"]) / 1000
        # the prefill is the voiceprint's most likely person (10-30: take the maximum posterior, no rule over it);
        # without a score, the pipeline's host/guest label (a guest as 未知)
        speaker = top or (host if pipeline == host else UNKNOWN)
        conf = "高" if conf_p >= 0.9 and dur >= 1.0 else "中" if conf_p >= 0.6 else "低"
        basis = (f"流水线标为「{pipeline or '无'}」；声纹逐句 " + " ".join(f"{k} {v:.2f}" for k, v in vp.items())
                 if vp else f"流水线标为「{pipeline or '无'}」；这句没有声纹分数")
        disagree = bool(pipeline) and (pipeline == host) != (speaker == host)
        if disagree:
            basis += "；成片字幕的颜色和这里预填的不一致（成片按主播把握≥0.9 才标主播）"
        tags = [COLOUR_VS_VOICE] if disagree else []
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


def build(args: argparse.Namespace) -> None:
    people = args.people.split(",")
    out = Path(args.out)
    (out / "audio").mkdir(parents=True, exist_ok=True)
    questions, cues = [], []
    for q, (cid, d) in enumerate(_clips(args.clip), start=1):
        cs = clip_cues(cid, d, q, people)
        cues += cs
        questions.append(_question(q, cid, d, cs))
        shutil.copy(d / "audio.mp3", out / "audio" / f"{cid}.mp3")
    _write_page(out, args.package, args.title or args.package, people, questions, cues)


def _question(q: int, cid: str, d: Path, cs: list[dict]) -> dict:
    title = (d / "title.txt").read_text(encoding="utf-8").strip() if (d / "title.txt").exists() else cid
    return dict(q=q, title=f"片 {q}：{title}", start_ms=cs[0]["start_ms"] if cs else 0, end_ms=cs[-1]["end_ms"] if cs else 0)


def _write_page(out: Path, package: str, title: str, people: list[str], questions: list[dict], cues: list[dict]) -> None:
    payload = dict(version=package, replaced_qs=[], audio_dir="audio",
                   built_at=dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M"), source=package,
                   title=title, people=people, storage_key=f"reviewer_speaker_{package}",
                   questions=questions, cues=cues)
    (out / "cues.json").write_text(json.dumps(payload, ensure_ascii=False, indent=0), encoding="utf-8")
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/").replace("<!--", "<\\!--")
    tpl = TEMPLATE.read_text(encoding="utf-8")
    assert tpl.count(PLACEHOLDER) == 1
    (out / "index.html").write_text(tpl.replace(PLACEHOLDER, data), encoding="utf-8")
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
        shutil.copy(clip_dir / "subs" / "final.srt", d / "subs" / "final.srt")
        shutil.copy(clip_dir / "speaker" / "speaker.srt", d / "speaker" / "speaker.srt")
        cut = Path(f"{st.data['clip']['remote_dir']}/cut/cut.mp4")
        if not cut.is_file():
            print(cid, f"skipped: its cut is gone ({cut}), nothing to listen to")
            continue
        finals = parse_srt(d / "subs" / "final.srt")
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
        owner = {c["n"]: n for c, n in zip(finals, names) if n and n != UNKNOWN}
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
