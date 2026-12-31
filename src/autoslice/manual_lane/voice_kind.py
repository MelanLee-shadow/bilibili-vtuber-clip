"""Single definition separating in-room / on-call live humans from played media voices across steps 4, 5, and 6.

Crucial invariant: ordinary `linked_v8*` and live-person `guests_heard_v8` clips emit NO extra CPA calls and keep their
`speaker/decision.json` byte-for-byte identical (`other_voice_kind` is written only when `"played_media"`).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import publication_id, speaker_v8

if TYPE_CHECKING:
    from . import step4_other_voices as ov
    from .runner import Ctx
    from .srt_text import SrtCue
    from .subtitle_track import TrackCue

FIELD = "other_voice_kind"
LIVE_PERSON = "live_person"
PLAYED_MEDIA = "played_media"
PLAYED_MEDIA_LABEL = "播放声源"


def game_sound_video_cues(clip_dir: Path) -> set[int]:
    """1-based final.srt cue numbers where Step 3's game_sound heard >=2 passes confirm `video` (played song/video/recording)."""
    path = clip_dir / "subs/game_sound.json"
    if not path.is_file():
        return set()
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if not isinstance(rows, list):
        return set()
    out: set[int] = set()
    for r in rows:
        if isinstance(r, dict) and r.get("video") and isinstance(r.get("cue"), int):
            removed = set(r.get("removed") or ())
            if any(idx not in removed for idx in r["video"]):
                out.add(int(r["cue"]))
    return out


def _listen_obs_sung_cues(clip_dir: Path, final_cues: Sequence[SrtCue]) -> set[int]:
    """1-based cues in `final_cues` backed by `listen/obs` or `listen/out` `【唱】`/`【哼唱】` blind-listen records."""
    from . import evidence_attach

    if not final_cues:
        return set()
    numbered: list[SrtCue] = [
        {"id": idx, "start_s": float(c.get("start_s") or 0.0), "end_s": float(c.get("end_s") or 0.0), "text": str(c.get("text") or "")}
        for idx, c in enumerate(final_cues, 1)
    ]
    attached = evidence_attach.attach_observations(numbered, evidence_attach.load_clip_observations(clip_dir))
    return {
        idx for idx, by_src in attached.items()
        if any("【唱】" in txt or "【哼唱】" in txt for txt in by_src.values())
    }


def step3_sung_or_video_cues(clip_dir: Path, final_cues: Sequence[SrtCue]) -> set[int]:
    """1-based cues in `final_cues` backed by Step-3 audio evidence of retained song (`【唱】`) or `game_sound` `video`."""
    found = {n for n in game_sound_video_cues(clip_dir) if 1 <= n <= len(final_cues)}
    found |= _listen_obs_sung_cues(clip_dir, final_cues)
    doubts_path = clip_dir / "subs/doubts.json"
    if not doubts_path.is_file():
        return found
    try:
        doubts = json.loads(doubts_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return found
    sung_texts: set[str] = set()
    for d in doubts if isinstance(doubts, list) else ():
        if not isinstance(d, dict) or d.get("drop"):
            continue
        readings = d.get("readings") or {}
        if any(str(k).startswith("audio:") and "【唱】" in str(v) for k, v in readings.items()):
            ft = " ".join(str(d.get("final_text") or "").split())
            if ft:
                sung_texts.add(ft)
    if not sung_texts:
        return found
    for idx, cue in enumerate(final_cues, 1):
        txt = " ".join(str(cue.get("text") or "").split())
        if txt and any(s in txt or txt in s for s in sung_texts):
            found.add(idx)
    return found


def audio_only_video_evidence(ctx: Ctx, screen: ov.Readings) -> ov.VideoEvidence | None:
    """When no video plays on screen in a solo stream, route retained Step-3 played song/media cues through `other_voices`."""
    from . import step4_other_voices as ov
    from .srt_text import parse_srt
    from .step_io import linked_session

    if linked_session(ctx.session):
        return None
    final_path = ctx.clip_dir / "subs/final.srt"
    if not final_path.is_file():
        return None
    final_cues = parse_srt(final_path.read_text(encoding="utf-8"))
    if not step3_sung_or_video_cues(ctx.clip_dir, final_cues):
        return None
    frames: list[ov.FrameReading] = [
        {"id": req["id"], "t": req["t"], "ok": True, "source": "audio_media_no_screen_video",
         "video_playing": False, "video_subtitle": ""}  # type: ignore[typeddict-item]
        for req in ov.cue_requests(final_cues)
    ]
    cue_readings = ov.Readings(frames=frames, calls=[], line="画面无视频播放器，按第 3 步检出的前景播放音频声源逐句核对（画面无内嵌字幕）")
    return ov.VideoEvidence(screen, cue_readings, False)


def precheck_solo_played_media(ctx: Ctx) -> bool:
    """Before Step 4 asks `collab_guests` on an unlinked clip, check if non-host speech is song/BGM media."""
    from . import bgm_lyrics, presence, text_overlap
    from .srt_text import parse_srt
    from .step_io import linked_session

    if linked_session(ctx.session):
        return False
    final_path = ctx.clip_dir / "subs/final.srt"
    if not final_path.is_file():
        return False
    final_cues = parse_srt(final_path.read_text(encoding="utf-8"))
    if not final_cues:
        return False
    media_cues = step3_sung_or_video_cues(ctx.clip_dir, final_cues)
    units_path, preds_path = ctx.clip_dir / "speaker/chunks-units.json", ctx.clip_dir / "speaker/chunks-pred.json"
    if not (units_path.is_file() and preds_path.is_file()):
        units_path, preds_path = ctx.clip_dir / "speaker/units.json", ctx.clip_dir / "speaker/pred.json"
    if not (units_path.is_file() and preds_path.is_file()):
        return bool(media_cues)
    try:
        raw_units = json.loads(units_path.read_text(encoding="utf-8")).get("units") or []
        raw_preds = json.loads(preds_path.read_text(encoding="utf-8")).get("predictions") or []
    except (OSError, ValueError):
        return bool(media_cues)
    cues: list[speaker_v8.MillisecondSpan] = [
        {"start_ms": round(float(c["start_s"]) * 1000), "end_ms": round(float(c["end_s"]) * 1000)}
        for c in final_cues
    ]
    spans: list[speaker_v8.SpeakerUnit] = [
        {"id": str(u["id"]), "start_ms": int(u["s"]), "end_ms": int(u["e"])}
        for u in raw_units if isinstance(u, Mapping) and "id" in u and "s" in u and "e" in u
    ]
    preds = {str(r["id"]): r for r in raw_preds if isinstance(r, Mapping) and "id" in r}
    prelim = speaker_v8.cue_speakers(cues, spans, preds, host_min=0.5)
    guest_indices = [i for i, d in enumerate(prelim) if d.get("speaker") == speaker_v8.GUEST_LABEL]
    if not guest_indices:
        return False
    bcast_lines = {
        int(ev["line"])
        for ev in presence.broadcast_evidence(
            ctx.clip_dir,
            [{"index": i + 1, "start_s": float(final_cues[i]["start_s"]), "end_s": float(final_cues[i]["end_s"]),
              "text": str(final_cues[i]["text"]), "speaker": str(prelim[i].get("speaker") or "")}
             for i in range(min(len(final_cues), len(prelim)))],
        )
        if "line" in ev
    }
    backed = media_cues | bcast_lines
    if all((i + 1) in backed for i in guest_indices) or (
        media_cues and sum(1 for i in guest_indices if (i + 1) in backed) * 2 >= len(guest_indices)
    ):
        return True
    unexplained = [i for i in guest_indices if (i + 1) not in backed]
    all_texts = [" ".join(str(c.get("text") or "").split()) for c in final_cues]
    guest_texts = [all_texts[i] for i in unexplained if len(text_overlap.letters(all_texts[i])) >= 4]
    if not guest_texts:
        return False
    doc = bgm_lyrics.resolve_offscreen_for_cues(ctx, guest_texts, all_texts)
    if not doc.get("matched"):
        return False
    lyric_cues = {i + 1 for i in unexplained if bgm_lyrics.matches_canonical_lyric(all_texts[i], doc["lines"])}
    backed |= lyric_cues
    return bool(lyric_cues) and sum(1 for i in guest_indices if (i + 1) in backed) * 2 >= len(guest_indices)


def classify_piece_media(
    ctx: Ctx,
    mode: str,
    final_cues: Sequence[SrtCue],
    decided: Sequence[Mapping[str, Any]],
    pieces_s: Sequence[tuple[float, float]],
) -> tuple[set[int], set[int]]:
    """Classify per-piece played-media cues without cross-piece pollution: returns (media_piece_indices, media_cues)."""
    from . import arrival, bgm_lyrics, presence
    from .step_io import linked_session

    if linked_session(ctx.session) or mode.startswith("linked_v8"):
        return set(), set()
    if any(d.get("label_from") == arrival.ENGINE for d in decided):
        return set(), set()
    n = min(len(final_cues), len(decided))
    if n == 0 or not pieces_s:
        return set(), set()
    media_all = step3_sung_or_video_cues(ctx.clip_dir, final_cues)
    bcast_lines = {
        int(ev["line"])
        for ev in presence.broadcast_evidence(
            ctx.clip_dir,
            [{"index": i + 1, "start_s": float(final_cues[i]["start_s"]), "end_s": float(final_cues[i]["end_s"]),
              "text": str(final_cues[i]["text"]), "speaker": str(decided[i].get("speaker") or "")}
             for i in range(n)],
        )
        if "line" in ev
    }
    media_pieces: set[int] = set()
    media_cues_out: set[int] = set()
    for p_idx in range(len(pieces_s)):
        guest_r = [
            i for i in range(n)
            if decided[i].get("speaker") == speaker_v8.GUEST_LABEL
            and presence._owner_piece_idx(float(final_cues[i]["start_s"]), float(final_cues[i]["end_s"]), pieces_s) == p_idx
        ]
        if not guest_r:
            continue
        if mode == "other_voices_video":
            media_pieces.add(p_idx)
            media_cues_out.update(i + 1 for i in guest_r)
            continue
        m_r = {i + 1 for i in guest_r if (i + 1) in media_all}
        b_r = {i + 1 for i in guest_r if (i + 1) in bcast_lines}
        if all((i + 1) in (m_r | b_r) for i in guest_r):
            if m_r:
                media_pieces.add(p_idx)
                media_cues_out.update(i + 1 for i in guest_r if (i + 1) not in b_r)
            continue
        lyric_r = bgm_lyrics.settle_offscreen_bgm_cues(ctx, final_cues, decided, guest_r, bcast_lines=b_r)
        pos_r = m_r | lyric_r
        backed_r = pos_r | b_r
        if pos_r and (all((i + 1) in backed_r for i in guest_r) or sum(1 for i in guest_r if (i + 1) in backed_r) * 2 >= len(guest_r)):
            media_pieces.add(p_idx)
            media_cues_out.update(i + 1 for i in guest_r if (i + 1) not in b_r)
    return media_pieces, media_cues_out


def decide_step4_kind(
    ctx: Ctx,
    mode: str,
    final_cues: Sequence[SrtCue],
    decided: Sequence[Mapping[str, Any]],
) -> str | None:
    """Return `'played_media'` ONLY when every piece with non-host cues is played media/broadcast; `None` otherwise."""
    from . import arrival, presence
    from .step_io import linked_session

    if linked_session(ctx.session) or mode.startswith("linked_v8"):
        return None
    guest_indices = [i for i, d in enumerate(decided) if d.get("speaker") == speaker_v8.GUEST_LABEL]
    if not guest_indices:
        return None
    if mode == "other_voices_video":
        return PLAYED_MEDIA
    if any(d.get("label_from") == arrival.ENGINE for d in decided):
        return None
    lines = [{"index": i + 1, "start_s": float(final_cues[i]["start_s"]), "end_s": float(final_cues[i]["end_s"]),
              "text": str(final_cues[i]["text"]), "speaker": str(decided[i].get("speaker") or "")}
             for i in range(min(len(final_cues), len(decided)))]
    pieces_s = presence.clip_pieces_s(ctx.clip_dir, lines)
    media_pieces, _ = classify_piece_media(ctx, mode, final_cues, decided, pieces_s)
    bcast_lines = {int(ev["line"]) for ev in presence.broadcast_evidence(ctx.clip_dir, lines) if "line" in ev}
    for p_idx in range(len(pieces_s)):
        g_r = [i for i in guest_indices if presence._owner_piece_idx(float(final_cues[i]["start_s"]), float(final_cues[i]["end_s"]), pieces_s) == p_idx]
        if not g_r:
            continue
        if p_idx not in media_pieces and not all((i + 1) in bcast_lines for i in g_r):
            return None
    return PLAYED_MEDIA


def _read_decision(clip_dir: Path) -> dict[str, Any]:
    path = clip_dir / "speaker/decision.json"
    if not path.is_file():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def inherited_import_fields(ctx: Ctx, rec: Mapping[str, Any]) -> dict[str, Any]:
    """Carry `other_voice_kind='played_media'` from origin clip onto a trim/revise imported `speaker/decision.json`."""
    candidates: list[Path] = []
    src = str(rec.get("from") or "").strip()
    if src:
        src_p = Path(src)
        candidates.extend([src_p, src_p.parent.parent])
    cid = str((ctx.state.data.get("clip") or {}).get("cid") or "")
    base_cid = publication_id.publication_cid(cid)
    if base_cid and base_cid != cid:
        candidates.append(ctx.clip_dir.parent / base_cid)
    for cdir in candidates:
        doc = _read_decision(cdir)
        if doc.get(FIELD) == PLAYED_MEDIA or doc.get("mode") == "other_voices_video":
            return {FIELD: PLAYED_MEDIA}
    return {}


def clip_other_voice_kind(ctx: Ctx) -> str | None:
    """Resolve authoritative `other_voice_kind` (`'played_media'` or `'live_person'`), following trim/revise lineage."""
    doc = _read_decision(ctx.clip_dir)
    if doc.get(FIELD) in (LIVE_PERSON, PLAYED_MEDIA):
        return str(doc[FIELD])
    mode = str(doc.get("mode") or "")
    if mode == "other_voices_video" or any(isinstance(r, Mapping) and r.get("watch_display") for r in (doc.get("cues") or ())):
        return PLAYED_MEDIA
    if mode == "import":
        cid = str((ctx.state.data.get("clip") or {}).get("cid") or "")
        base_cid = publication_id.publication_cid(cid)
        if base_cid and base_cid != cid:
            orig = _read_decision(ctx.clip_dir.parent / base_cid)
            if orig.get(FIELD) in (LIVE_PERSON, PLAYED_MEDIA):
                return str(orig[FIELD])
            if orig.get("mode") == "other_voices_video":
                return PLAYED_MEDIA
    return LIVE_PERSON if (mode == "guests_heard_v8" or mode.startswith("linked_v8")) else None


def is_played_media(ctx: Ctx, rule: Mapping[str, Any] | None = None) -> bool:
    from .step_io import linked_session

    if linked_session(ctx.session):
        return False
    if rule and rule.get("watch_projection"):
        return True
    return clip_other_voice_kind(ctx) == PLAYED_MEDIA


def solo_played_media_for_title(ctx: Ctx, track: Sequence[TrackCue]) -> bool:
    from .config import participant_names

    if [n for n in participant_names(ctx.session) if n != speaker_v8.HOST]:
        return False
    return any(c.get("speaker") == speaker_v8.GUEST_LABEL for c in track) and is_played_media(ctx)
