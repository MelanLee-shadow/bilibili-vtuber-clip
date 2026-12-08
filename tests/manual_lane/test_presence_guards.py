"""Guards for the 12-06 witness's two holes (维护者 2010-06-11), through step 4's public entry and nothing of the new
modules: they fail on the code before the repair (labels, files) and pass on it, and the controls pass on both.

  1. a lone sub-second sound the voiceprint calls not-the-host, in a clip where nothing in the session says anyone else is
     there, is the host's; the share of not-host-like voice alone does not make anyone else present;
  2. a line with no content is checked once the lines have their speakers, whoever says it."""

from __future__ import annotations

import json
import re

from test_other_voices_speaker import _ctx, _heard, _labels

from src.autoslice.manual_lane import speaker_v8 as sv
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane import subtitle_track as st

H, G = sv.HOST, sv.GUEST_LABEL
TEXTS = ["大家好呀", "不行不行", "好的呀", "谢谢你呀"]


def _srt(rows):
    return "\n".join(f"{i}\n{si.fmt_ts(a)} --> {si.fmt_ts(b)}\n{t}\n" for i, (a, b, t) in enumerate(rows, 1))


def lone_clip(tmp_path, texts=TEXTS):
    """Four lines, the third 0.68 s long and scored 0.013 for the host; 23.6 % of the clip's voice is not host-like (past
    step 4's trigger); no video, nobody registered, no cluster of another voice."""
    ctx, _, _ = _ctx(tmp_path, playing=False, host_probs=(0.95, 0.95, 0.013, 0.95), step=12.0)
    (ctx.clip_dir / "subs/final.srt").write_text(
        _srt(zip((0.0, 12.0, 24.0, 36.0), (11.0, 23.0, 24.68, 47.0), texts, strict=True)), encoding="utf-8")
    _heard(ctx, 0.236, 3)
    return ctx


# ----- guard 1: who else is there is the session's evidence, not a share of voice -----------------------------------------

def test_a_lone_sub_second_sound_scored_not_host_is_the_host_s_when_nothing_in_the_session_says_others_are_there(tmp_path):
    ctx = lone_clip(tmp_path)
    assert si.step4_speaker(ctx).ok
    assert _labels(ctx) == [H, H, H, H]
    assert json.loads((ctx.clip_dir / "speaker/presence.json").read_text(encoding="utf-8"))["verdict"] == "HOST_ONLY"


def test_the_share_of_not_host_like_voice_alone_never_makes_anyone_else_present(tmp_path):
    for share, run in ((0.236, 3), (0.728, 22)):
        ctx = lone_clip(tmp_path / f"{share}")
        _heard(ctx, share, run)
        assert si.step4_speaker(ctx).ok and _labels(ctx) == [H, H, H, H]


# ----- guard 2: a line with no content is not subtitled, after the labelling, for every speaker -------------------------------

def test_a_line_with_no_content_is_dropped_once_the_lines_have_their_speakers_whoever_says_it(tmp_path):
    ctx, _, _ = _ctx(tmp_path / "solo", playing=False)                                        # a single host clip
    (ctx.clip_dir / "subs/final.srt").write_text(_srt([(0.0, 2.0, "大家好呀"), (2.0, 2.5, "嗯"), (4.0, 6.0, "谢谢你呀")]), encoding="utf-8")
    assert si.step4_speaker(ctx).ok
    assert [c["text"] for c in st.parse_blocks((ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8"))] == ["大家好呀", "谢谢你呀"]
    ctx, _, _ = _ctx(tmp_path / "linked", playing=False, host_probs=(0.95, 0.05, 0.95, 0.05), step=12.0)     # a guest's lone sound too
    ctx.session["participants"] = [["李豆沙"], ["雾深Girimi"]]
    (ctx.clip_dir / "subs/final.srt").write_text(_srt([(0.0, 11.0, "大家好呀"), (12.0, 23.0, "不行不行"), (24.0, 35.0, "这动画好奇怪"),
                                                       (36.0, 36.5, "嗯")]), encoding="utf-8")
    assert si.step4_speaker(ctx).ok
    assert _labels(ctx) == [H, G, H] and "嗯" not in (ctx.clip_dir / "speaker/speaker.srt").read_text(encoding="utf-8")


# ----- the controls: what must not change ---------------------------------------------------------------------------------

def test_control_a_guest_who_talks_for_a_while_keeps_her_lines_with_or_without_evidence(tmp_path):
    ctx, _, _ = _ctx(tmp_path, playing=False, host_probs=(0.95, 0.05, 0.95, 0.05), step=12.0)                # 12 s lines: 897000's shape
    _heard(ctx, 0.728, 22)
    assert si.step4_speaker(ctx).ok and _labels(ctx) == [H, G, H, G]


def test_control_a_registered_collab_keeps_a_small_guest_part(tmp_path):
    ctx = lone_clip(tmp_path)
    ctx.session["participants"] = [["李豆沙"], ["雾深Girimi"]]                                              # a guest is known for the day
    assert si.step4_speaker(ctx).ok and _labels(ctx)[2] == G


def test_control_a_clip_the_owner_labelled_keeps_his_labels(tmp_path):
    ctx = lone_clip(tmp_path)
    export = tmp_path / "reviewer_labels.json"
    start = ctx.state.data["clip"]["start_ms"]                   # his label for the third line, on the source clock
    export.write_text(json.dumps({"labels": {f"{ctx.state.data['clip']['cid']}:x": {
        "speaker": "雾深Girimi", "abs_start_ms": start + 24_000, "abs_end_ms": start + 24_680}}}), encoding="utf-8")
    ctx.state.data["reviewer_labels"] = {"export_file": str(export)}
    assert si.step4_speaker(ctx).ok and _labels(ctx)[2] == G


def test_control_a_line_that_lines_up_with_an_sc_broadcast_keeps_its_non_host_label(tmp_path):
    ctx = lone_clip(tmp_path)
    (ctx.clip_dir / "danmaku").mkdir()
    (ctx.clip_dir / "danmaku/lines.json").write_text(json.dumps([{"t_s": 23.0, "text": "加油", "type": "sc", "sender": "某人"}]), encoding="utf-8")
    assert si.step4_speaker(ctx).ok and _labels(ctx)[2] == G


def test_control_an_ordinary_single_host_clip_is_unchanged_byte_for_byte(tmp_path):
    ctx, _, _ = _ctx(tmp_path, playing=False)
    before = (ctx.clip_dir / "subs/final.srt").read_bytes()
    assert si.step4_speaker(ctx).ok
    assert (ctx.clip_dir / "subs/final.srt").read_bytes() == before
    assert not (ctx.clip_dir / "subs/lone_dropped.json").exists() and set(_labels(ctx)) == {H}
    assert not re.search(r"\[连线\]", (ctx.clip_dir / "speaker/speaker.srt").read_text(encoding="utf-8"))
