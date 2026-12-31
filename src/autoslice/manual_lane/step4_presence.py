"""Step 4's two checks that run once the lines have their speakers, for every speaker (维护者):

  settle_rows       is anyone but the host really there?  (presence.py: the one definition; a clip with only a few
                    seconds of non-host speech and no evidence in the session has the host's lines back, no model call)
  drop_contentless  a line with no content (a lone 「嗯」, laughter) is not subtitled, whoever says it.  The release check
                    (subtitle_validation) lets a lone interjection stand as a "complete utterance", so step 3's
                    join_lone_chars never saw one: lone_chars was empty in the witness.  The check belongs after the
                    labelling because what is dropped is the line, and a speaker's label decides nothing about it.
Split out of step4_speaker.py; that file does not grow."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, cast

from . import normalize, presence, speaker_v8

if TYPE_CHECKING:
    from .runner import Ctx
    from .srt_text import SrtCue

PREVIOUS = ("speaker", "label_from", "speaker_confidence")


def lines_of(rows: Sequence[speaker_v8.SpeakerDecision], final_cues: Sequence[SrtCue]) -> list[presence.Line]:
    from . import subtitle_track as st      # the importers of this module sit inside stage_impl's import chain

    return [{"index": i, "start_s": r["start_ms"] / 1000, "end_s": r["end_ms"] / 1000,
             "text": st.plain_text(str(c["text"])), "speaker": r["speaker"]}
            for i, (r, c) in enumerate(zip(rows, final_cues, strict=True), 1)]


def settle_rows(ctx: Ctx, final_cues: Sequence[SrtCue], rows: list[speaker_v8.SpeakerDecision], *, video: bool = False,
                ) -> tuple[list[speaker_v8.SpeakerDecision], str]:
    """Settle speaker presence per compilation piece and revert unbacked non-host cues."""
    from . import guest_identity, voice_kind

    seen: list[presence.Evidence] = [{"kind": presence.VIDEO_PLAYING, "start_s": None, "end_s": None, "source": "step 4 route other_voices",
                                      "detail": "画面读到在播放别人做的视频（进这条路线的条件）"}] if video else []
    reviewer_rows = [r for r in rows if r.get("source") == "维护者"]
    if reviewer_rows:
        for r in reviewer_rows:
            seen.append({"kind": presence.OWNER_LABEL, "start_s": round(float(r["start_ms"]) / 1000.0, 3),
                         "end_s": round(float(r["end_ms"]) / 1000.0, 3), "source": "clip state: reviewer_labels / owner speaker rows",
                         "detail": "频道主标注过这条片的说话人，他的标注不改"})
    elif (ctx.state.data.get("reviewer_labels") or {}).get("export_file") or guest_identity.state_owner_rows(ctx.state):
        seen.append({"kind": presence.OWNER_LABEL, "start_s": None, "end_s": None, "source": "clip state: reviewer_labels / owner speaker rows",
                     "detail": "频道主标注过这条片的说话人，他的标注不改"})
    lines = lines_of(rows, final_cues)
    pieces_s = presence.clip_pieces_s(ctx.clip_dir, lines)
    _media_pieces, media_cues = voice_kind.classify_piece_media(
        ctx, "other_voices_video" if video else "", final_cues, rows, pieces_s,
    )
    verdict = presence.settle(ctx.clip_dir, ctx.session, lines, extra=seen, pieces=pieces_s, media_cues=media_cues)
    back = {r["index"] for r in verdict.reverted}
    out: list[speaker_v8.SpeakerDecision] = []
    for i, row in enumerate(rows, 1):
        if i in back:
            row = cast("speaker_v8.SpeakerDecision", {k: v for k, v in row.items() if k not in ("split", "interjections")})
            row["presence_previous"] = {k: cast("str | None", row.get(k)) for k in PREVIOUS}
            row["speaker"], row["label_from"], row["speaker_confidence"] = speaker_v8.HOST, "presence", "高"
            row["speaker_why"] = f"场内没有他人的证据（{verdict.note}）：按主播"
        out.append(row)
    line = (f"场内有没有别人（speaker/presence.json）：{verdict.verdict}；非主播话语共 {verdict.nonhost_total_s:.1f} 秒、"
            f"最长连续 {verdict.nonhost_longest_run_s:.1f} 秒；证据 {len(verdict.evidence)} 条；{verdict.note}"
            + (f"；改回主播 {len(verdict.reverted)} 句：" + "、".join(f"第{r['index']}句「{r['text']}」" for r in verdict.reverted)
               if verdict.reverted else ""))
    return out, line


def ensure_presence(ctx: Ctx) -> str:
    """The routes that give no labels of their own (uniform host) still say what presence found: nobody labelled as
    anyone else.  Written from the track the step wrote; a route that settled its rows has written it already."""
    from . import subtitle_track as st

    if (ctx.clip_dir / presence.PATH).exists():
        return ""
    track = st.read_track(ctx.clip_dir)
    presence.write(ctx.clip_dir, presence.assess(
        [{"index": i, "start_s": float(c["start_s"]), "end_s": float(c["end_s"]), "text": st.plain_text(str(c["text"])),
          "speaker": str(c.get("speaker") or speaker_v8.HOST)} for i, c in enumerate(track, 1)], []))
    return ""


def drop_contentless(ctx: Ctx) -> str:
    """Rewrite final.srt and speaker.srt without the lines that have no content; "" when there is none.  Recorded as the
    isolated characters step 3 leaves out are (subs/lone_dropped.json, the scorer counts them on neither side) and as
    a stretch left out on purpose (subs/unsubtitled.json: step 8 does not stop for it)."""
    from . import package_guards
    from . import subtitle_track as st
    from .step3_adjudicate import record_lone

    track = st.read_track(ctx.clip_dir)
    kept, rows = normalize.drop_contentless(track)
    if not rows:
        return ""
    st.write_track(ctx.clip_dir, kept, speakers=(ctx.clip_dir / "speaker/speaker.srt").exists())
    record_lone(ctx.clip_dir, rows, fresh=False)
    package_guards.record_left_out(ctx.clip_dir, [{"start_s": r["start_s"], "end_s": r["end_s"], "text": r["text"],
                                                   "reason": r["why"]} for r in rows], "第 4 步：无内容的句不出字幕")
    return (f"无内容的句（只有语气词或笑声）不出字幕，任何说话人都一样 {len(rows)} 处：" +
            "；".join(f"{r['start_s']:.2f}s「{r['text']}」" for r in rows))
