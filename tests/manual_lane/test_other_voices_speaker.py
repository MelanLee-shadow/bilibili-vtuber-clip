"""Step 4 for a single-participant clip with other voices (the streamer watching a video or an animation, 维护者):
a few frames over the clip say whether a video someone else made is playing; if so every cue gets frames read for the
watched video's own burned-in subtitle, the v8 voiceprint runs, and one CPA review labels each cue host or not-host from
both.  A clip that shows no video keeps uniform host, byte for byte.  No ssh, no network, no model: fakes only."""

from __future__ import annotations

import json
import re

import pytest
from fakes import SESSION, make_ctx, rules_with, screen_remote

from src.autoslice.manual_lane import speaker_v8 as sv
from src.autoslice.manual_lane import step4_other_voices as ov
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.layout import layout

H, G = sv.HOST, sv.GUEST_LABEL
TEXTS = ["大家好呀", "不行不行", "这动画好奇怪", "谢谢你呀"]
SINGLE = dict(SESSION, participants=[["李豆沙"]])


def _srt(texts, step=2.0):
    return "\n\n".join(f"{i}\n{si.fmt_ts((i - 1) * step)} --> {si.fmt_ts(i * step)}\n{t}"
                       for i, t in enumerate(texts, 1)) + "\n"


class Cpa:
    """Scripted speaker-review answers; keeps every prompt with the effort and purpose it was asked at."""

    def __init__(self, answers, rc=0):
        self.answers, self.rc, self.asked = answers, rc, []

    def ask(self, *, call_id, prompt_text, model, effort, remote_dir, tries=None, max_output_tokens=None):
        self.asked.append({"call_id": call_id, "prompt": prompt_text, "effort": effort})
        answer = {"anchors": []} if call_id == "guest-identity" else self.answers    # step 4 names the guests: no citation
        return {"call_id": call_id, "model": model, "effort": effort, "rc": self.rc, "elapsed_s": 0.1,
                "response_text": json.dumps(answer, ensure_ascii=False) if self.rc == 0 else "",
                "stderr_tail": "boom" if self.rc else ""}


def _v8(host_probs, step=2.0):
    return [{"id": f"clip-{round(i * step * 1000)}", "ok": True,
             "probs": {"李豆沙": p, "礼墨Sumi": 0.0, "安晚awa": 1 - p}} for i, p in enumerate(host_probs)]


def _ctx(tmp_path, *, host_probs=(0.95, 0.95, 0.95, 0.42), answers=(), subtitles=None, cpa_rc=0, step=2.0, **screen):
    def other(name, body, remote):
        if name == "s4-speaker-v8":
            return RemoteResult(0, "SPEAKER_V8_DONE\n", "")
        return RemoteResult(0, "", "")

    remote = screen_remote(subtitles=subtitles if subtitles is not None else {1: "不行不行 だめだめ", 3: "谢谢你 ありがとう"},
                           on_other=other, **screen)
    remote.files[f"{layout().speaker_v8_root}/clip/out/pred.json"] = json.dumps({"predictions": _v8(host_probs, step)}).encode()
    cpa = Cpa(list(answers), rc=cpa_rc)
    ctx = make_ctx(tmp_path, remote=remote, cpa=cpa, session=SINGLE, bcut_text=_srt(TEXTS, step))
    (ctx.clip_dir / "asr").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "asr/bcut.srt").write_text(_srt(TEXTS, step), encoding="utf-8")
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(_srt(TEXTS, step), encoding="utf-8")
    return ctx, remote, cpa


def _labels(ctx):
    return [m.group(1) for m in re.finditer(r"^\[([^\]]+)\] ", (ctx.clip_dir / "speaker/speaker.srt").read_text(
        encoding="utf-8"), re.M)]


def _rows(ctx):
    return json.loads((ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8"))["cues"]


# ----- a clip that shows no video is unchanged ------------------------------------------------------------------

def test_a_clip_without_a_playing_video_keeps_uniform_host_byte_for_byte(tmp_path):
    ctx, remote, cpa = _ctx(tmp_path, playing=False)
    out = si.step4_speaker(ctx)
    final = ctx.clip_dir / "subs/final.srt"
    assert out.ok and out.note == "speaker_mode=uniform_host"
    assert (ctx.clip_dir / "speaker/speaker.srt").read_text(encoding="utf-8") == si._label_host_lines(final)
    assert (ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8") == json.dumps(
        {"speaker_mode": "uniform_host", "enablement_evidence": None, "rule": None}, ensure_ascii=False, indent=2)
    assert out.process[0] == "uniform host：每句都是主播，不加说话人标签（无分色开启记录）"
    assert [n for n, _ in remote.scripts] == ["s4-screen-screen"] and cpa.asked == []   # no v8 run, no text call
    assert len(out.cpa) == 6 and {c.get("kind") for c in out.cpa} == {"vision"}               # the paid reads are recorded


def test_with_the_screen_reading_off_nothing_is_asked_and_the_output_is_the_old_one(tmp_path, monkeypatch):
    rules_with(tmp_path, monkeypatch, other_voices={"screen_frames": 0})
    ctx, remote, cpa = _ctx(tmp_path / "c", playing=True)
    out = si.step4_speaker(ctx)
    assert out.ok and out.note == "speaker_mode=uniform_host" and out.cpa == [] and out.process == [
        "uniform host：每句都是主播，不加说话人标签（无分色开启记录）"]
    assert remote.scripts == [] and cpa.asked == []


def test_a_linked_session_never_reads_the_picture(tmp_path):
    ctx, remote, _ = _ctx(tmp_path)
    ctx.session["participants"] = [["李豆沙"], ["雾深Girimi"]]
    si.step4_speaker(ctx)
    assert not [n for n, _ in remote.scripts if n.startswith("s4-screen-")]


# ----- a clip with a video playing ------------------------------------------------------------------------------

ANSWERS = [{"n": 1, "speaker": H, "evidence": "声音", "quote": "", "reason": "声纹明确"},
           {"n": 2, "speaker": G, "evidence": "画面字幕", "quote": "不行不行", "reason": "与画面字幕吻合"},
           {"n": 3, "speaker": H, "evidence": "声音", "quote": "", "reason": "评论动画"},
           {"n": 4, "speaker": "不确定", "evidence": "无", "quote": "", "reason": "声纹打平，字幕也没有"}]


def test_a_playing_video_sends_the_cues_to_the_review_with_the_screen_subtitles_and_colours_by_its_answer(tmp_path):
    ctx, remote, cpa = _ctx(tmp_path, answers=ANSWERS)
    out = si.step4_speaker(ctx)
    assert out.ok, out.note
    assert _labels(ctx) == [H, G, H, G]                                  # The pre-burn labels retain the original review route.
    rows = _rows(ctx)
    assert [r["speaker_how"] for r in rows] == ["与声音证据一致", "画面字幕", "与声音证据一致", "拿不准，按本句显示证据处理"]
    assert rows[1]["speaker_acoustic"] == H and set(rows[1]["screen_subtitles"]) == {"不行不行 だめだめ"}
    assert rows[1]["screen_match"] == 1.0 and rows[0]["screen_match"] == 0.0
    assert json.loads((ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8"))["mode"] == "other_voices_video"
    assert out.note.startswith("other_voices host=2 guest=2")
    assert [n for n, _ in remote.scripts] == ["s4-screen-screen", "s4-speaker-v8", "s4-screen-cue"]
    prompt = cpa.asked[0]["prompt"]
    assert "2「不行不行」" in prompt and "字幕（中文）「不行不行 だめだめ」" in prompt and "吻合度 100%" in prompt
    assert "s 无被看视频画面" not in prompt and "[?] 谢谢你呀" in prompt           # the tie cue shows no v8 label
    assert cpa.asked[0]["effort"] == "high" and cpa.asked[0]["call_id"] == "speaker-video"


def test_the_paid_calls_are_all_recorded_with_their_tier(tmp_path):
    ctx, _, _ = _ctx(tmp_path, answers=ANSWERS)
    out = si.step4_speaker(ctx)
    ids = [c["call_id"] for c in out.cpa]
    cue_frames = len(ov.cue_requests(si.parse_srt(_srt(TEXTS))))                  # three frames in each two-second cue
    assert cue_frames == 12 and ids == ([f"speaker-screen-{i}" for i in range(1, 7)]
                                        + [f"speaker-cue-{i}" for i in range(1, cue_frames + 1)] + ["speaker-video"])
    assert {c["effort"] for c in out.cpa if c.get("kind") == "vision"} == {"low"}
    assert out.cpa[-1]["effort"] == "high" and out.cpa[-1]["purpose"] == "speaker-video"


@pytest.mark.parametrize("answer, host_probs, cue, label, refused", [
    # the voiceprint says host; a quote that is not in this cue's frames cannot overturn it (its words are on the screen,
    # so no subtitle of ours is burned for the cue, but the speaker stays the one the review ended on)
    ({"n": 2, "speaker": G, "evidence": "画面字幕", "quote": "完全没有的字幕", "reason": "x"}, (0.95, 0.95, 0.95, 0.95), 1, H,
     "摘抄的画面字幕不在本句取到的帧里"),
    # a cue with no screen subtitle at all
    ({"n": 3, "speaker": G, "evidence": "画面字幕", "quote": "这动画", "reason": "x"}, (0.95, 0.95, 0.95, 0.95), 2, H,
     "摘抄的画面字幕不在本句取到的帧里"),
    # the screen subtitle only shows the line came from the video: it can never make a cue the host
    ({"n": 2, "speaker": H, "evidence": "画面字幕", "quote": "不行不行", "reason": "x"}, (0.95, 0.10, 0.95, 0.95), 1, G,
     "画面字幕只能证明这句来自被看视频，不能证明是主播"),
    # tone and address are not content evidence
    ({"n": 3, "speaker": G, "evidence": "语境", "quote": "", "reason": "口吻像别人"}, (0.95, 0.95, 0.95, 0.95), 2, H,
     "依据不是明确的内容证据（语境）"),
])
def test_the_review_cannot_overturn_the_voiceprint_without_evidence_the_code_can_check(
        tmp_path, answer, host_probs, cue, label, refused):
    ctx, _, _ = _ctx(tmp_path, host_probs=host_probs, answers=[answer])
    assert si.step4_speaker(ctx).ok
    row = _rows(ctx)[cue]
    assert row["speaker"] == label and row["speaker_cpa_refused"] == refused


def test_on_a_voiceprint_tie_the_review_decides_and_a_missing_answer_keeps_the_voiceprint(tmp_path):
    answers = [{"n": 4, "speaker": G, "evidence": "语境", "quote": "", "reason": "回应动画人物"}]
    ctx, _, _ = _ctx(tmp_path, answers=answers)
    assert si.step4_speaker(ctx).ok
    rows = _rows(ctx)
    assert rows[3]["speaker"] == G and rows[3]["speaker_how"] == "声纹打平，按画面字幕与语境"
    assert [r["speaker_how"] for r in rows[:3]] == ["CPA 未答，按声音证据"] * 3     # the screen check leaves this alone
    assert rows[1]["watch_display"] == "omit"                                         # ...it only keeps the shown line unburned
    assert _labels(ctx) == [H, H, H, G]


def test_a_cue_is_never_cut_because_no_engine_hears_a_switch_inside_it(tmp_path):
    answer = dict(ANSWERS[2], split={"first": "这动画", "first_speaker": H, "second": "好奇怪", "second_speaker": G})
    ctx, _, _ = _ctx(tmp_path, answers=[answer])
    assert si.step4_speaker(ctx).ok
    row = _rows(ctx)[2]
    assert "split" not in row and row["split_refused"] == "标签引擎在本句里没有换人时刻"
    assert len(_labels(ctx)) == 4


# ----- failures follow the step's existing rule: a failed tool stops it, never a silent default -----------------

@pytest.mark.parametrize("fault", [{"no_output": ("screen",)}, {"broken": ("screen",)}])
def test_a_failed_screen_reading_stops_the_step(tmp_path, fault):
    ctx, remote, cpa = _ctx(tmp_path, answers=ANSWERS, **fault)
    out = si.step4_speaker(ctx)
    assert not out.ok and out.reason == "SPEAKER_SCREEN_FAILED"
    assert "speaker/speaker.srt" not in {p.relative_to(ctx.clip_dir).as_posix() for p in ctx.clip_dir.rglob("*") if p.is_file()}
    assert cpa.asked == [] and "s4-speaker-v8" not in [n for n, _ in remote.scripts]


def test_a_failed_cue_reading_stops_the_step_before_the_review(tmp_path):
    ctx, remote, cpa = _ctx(tmp_path, answers=ANSWERS, broken=("cue",))
    out = si.step4_speaker(ctx)
    assert not out.ok and out.reason == "SPEAKER_SCREEN_FAILED" and cpa.asked == []
    assert len([c for c in out.cpa if c.get("kind") == "vision"]) == 18          # the paid reads are still on the record


def test_a_failed_review_call_stops_the_step_as_for_a_linked_clip(tmp_path):
    ctx, _, _ = _ctx(tmp_path, answers=ANSWERS, cpa_rc=1)
    out = si.step4_speaker(ctx)
    assert not out.ok and out.reason == "CPA_CALL_FAILED"


def test_a_failed_v8_run_stops_the_step(tmp_path):
    ctx, remote, _ = _ctx(tmp_path, answers=ANSWERS)
    remote.on_script = lambda name, body, r: (RemoteResult(1, "SPEAKER_EMBED_FAILED\n", "") if name == "s4-speaker-v8"
                                              else screen_remote(subtitles={}).on_script(name, body, r))
    out = si.step4_speaker(ctx)
    assert not out.ok and out.reason == "SPEAKER_V8_FAILED"


def test_the_same_frames_are_not_read_twice(tmp_path):
    ctx, remote, _ = _ctx(tmp_path, answers=ANSWERS)
    assert si.step4_speaker(ctx).ok
    again = si.step4_speaker(ctx)
    assert again.ok and [n for n, _ in remote.scripts].count("s4-screen-screen") == 1
    assert [n for n, _ in remote.scripts].count("s4-screen-cue") == 1
    assert [c for c in again.cpa if c.get("kind") == "vision"] == []             # nothing asked, nothing to record


# ----- the evidence helpers -------------------------------------------------------------------------------------

def test_cue_frames_follow_the_cue_length_and_the_screen_frames_spread_over_the_clip():
    cues = [{"start_s": 0.0, "end_s": 1.0}, {"start_s": 2.0, "end_s": 4.6}, {"start_s": 5.0, "end_s": 10.2},
            {"start_s": 11.0, "end_s": 31.0}]
    got = ov.cue_requests(cues)
    assert [f["id"] for f in got] == ["c0-0", "c0-1", "c1-0", "c1-1", "c1-2", *(f"c2-{k}" for k in range(6)),
                                      *(f"c3-{k}" for k in range(6))]          # one a second and one more, six at most
    assert all(c["start_s"] < f["t"] < c["end_s"] for f in got for c in [cues[int(f["id"][1])]])
    screen = ov.screen_requests(cues)
    assert len(screen) == 6 and screen[0]["t"] > 0 and screen[-1]["t"] < 31.0
    assert [f["t"] for f in screen] == sorted(f["t"] for f in screen)


def test_coverage_is_the_share_of_the_cue_found_in_order_in_the_screen_subtitle():
    assert ov.coverage("谢谢你", "谢谢你 ありがとう") == 1.0
    assert ov.coverage("ありがとう", "谢谢你 ありがとう") == 1.0
    assert 0.0 < ov.coverage("谢谢你呀", "谢谢你 ありがとう") < 1.0
    assert ov.coverage("大家好", "") == 0.0 and ov.coverage("", "谢谢") == 0.0


def test_only_a_readable_playing_frame_counts_as_a_video(tmp_path):
    frame = {"id": "s0", "t": 1.0, "ok": True, "video_playing": True}
    # P7: a single subtitle-less frame cannot hijack a clip into video mode;
    # requires >= 2 readable playing frames OR >= 1 frame with video_subtitle / synced_lyrics.
    assert not ov.video_playing([frame])
    assert ov.video_playing([frame, dict(frame, id="s1", t=2.0)])
    assert ov.video_playing([dict(frame, video_subtitle="画面字幕")])
    assert not ov.video_playing([dict(frame, video_playing=False), dict(frame, ok=False)])
    assert not ov.video_playing([])


def test_the_review_prompt_carries_the_rule_and_names_the_two_labels():
    text = (si.PROMPTS / "speaker_video.md").read_text(encoding="utf-8")
    assert "{host}" in text and "{guest}" in text and "画面字幕" in text and "主播有时会跟着念" in text
    assert "{lines}" in text and "{pending}" in text



# ----- a watched video that carries its own subtitles (owner) ----------------------------------------

def test_words_the_video_already_shows_are_the_videos_line_and_its_lines_are_not_burned(tmp_path):
    from src.autoslice.manual_lane import step5_burn

    ctx, _, _ = _ctx(tmp_path, host_probs=(0.95, 0.95, 0.95, 0.95))     # her voice on every cue: she reads one line along
    assert si.step4_speaker(ctx).ok
    rows = _rows(ctx)
    # she reads the line along: the voice is hers (the review's exit), its words are the screen's, so it is not burned
    assert [r["speaker"] for r in rows] == [H, H, H, H] and rows[1]["watch_display"] == "omit"
    assert rows[1]["on_screen"] == 1.0 and rows[3]["on_screen"] < 0.8           # 谢谢你呀: one character is not on the screen
    # 谢谢你呀: what the screen does not show is one letter, a scrap the review did not single out: undecided, not burned
    assert [r.get("watch_display") == "omit" for r in rows] == [False, True, False, True]
    assert rows[3]["keep_screen_uncertain"] and rows[3]["screen_scrap"] == "呀"
    decision = json.loads((ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8"))
    assert decision["video_subtitled"] is True
    burned = step5_burn._burned_lines(ctx).read_text(encoding="utf-8")
    assert "不行不行" not in burned and burned.count(f"[{H}]") == 2
    assert "不行不行" in (ctx.clip_dir / "speaker/speaker.srt").read_text(encoding="utf-8")      # the cue list is whole


def test_a_video_without_its_own_subtitles_is_labelled_and_burned_as_before(tmp_path):
    from src.autoslice.manual_lane import step5_burn

    ctx, _, _ = _ctx(tmp_path, host_probs=(0.95, 0.95, 0.95, 0.95), subtitles={1: "不行不行"})   # one frame in four shows a line
    assert si.step4_speaker(ctx).ok
    assert [r["speaker"] for r in _rows(ctx)] == [H, H, H, H] and "video_subtitled" not in _rows(ctx)[1]
    assert [r["text"] for r in si.parse_srt(step5_burn._burned_lines(ctx).read_text())] == [f"[{H}] {t}" for t in TEXTS]


def test_a_sentence_is_compared_with_the_frames_around_it_too():
    frames = [{"id": "c0-0", "t": 1.0, "ok": True, "video_playing": True, "video_subtitle": "最后没有称皇帝"},
              {"id": "c1-0", "t": 4.5, "ok": True, "video_playing": True, "video_subtitle": "就是他忘不掉 那双眼睛"},
              {"id": "c2-0", "t": 30.0, "ok": True, "video_playing": True, "video_subtitle": "很久以后的一句"}]
    assert ov.shown_on_screen("就是他忘不掉那双眼睛", 2.0, 4.0, frames) == 1.0      # its words are on the next cue's frame
    assert ov.shown_on_screen("很久以后的一句", 2.0, 4.0, frames) == 0.0            # too far away in time
    assert ov.shown_on_screen("有", 0.0, 2.0, [dict(frames[0], video_subtitle="没有 有")]) == 1.0
    assert ov.shown_on_screen("经典出处", 2.0, 4.0, frames) == 0.0




def test_only_the_unshown_part_of_a_sentence_is_burned_and_a_stray_syllable_goes_with_the_removed_line():
    frames = [{"id": "c0-0", "t": 1.0, "ok": True, "video_playing": True, "video_subtitle": "最美好的事情好不好"},
              {"id": "c0-1", "t": 2.0, "ok": True, "video_playing": True, "video_subtitle": "你称帝了吗"}]
    assert ov.without_shown("最美好的事情，好不好啊？又不止他一个人。", 0.0, 3.0, frames) == "又不止他一个人。"
    assert ov.without_shown("终其一生没有称帝。", 0.0, 3.0, frames) == "终其一生没有称帝。"     # two letters shared with another line stay
    assert ov.without_shown("完全是她自己的话", 0.0, 3.0, frames) == "完全是她自己的话"



def test_words_a_self_subtitled_video_does_not_show_are_decided_by_what_is_said_not_by_the_voiceprint(tmp_path):
    # her line said over the video: the voiceprint (0.10) gives it to the video, the video's own subtitles do not show it
    said = [{"n": 3, "speaker": H, "evidence": "语境", "quote": "", "reason": "站在视频外面评论"}]
    ctx, _, cpa = _ctx(tmp_path, host_probs=(0.95, 0.95, 0.10, 0.95), answers=said)
    assert si.step4_speaker(ctx).ok
    row = _rows(ctx)[2]
    assert row["speaker"] == H and row["speaker_how"] == "画面字幕里没有，按内容" and row["unshown"] == "这动画好奇怪"
    prompt = cpa.asked[0]["prompt"]
    assert "3 [?] 这动画好奇怪" in prompt and "本句不在画面字幕里的字：「这动画好奇怪」" in prompt
    evidence = next(line for line in prompt.splitlines() if line.startswith("3「"))
    assert "声纹被视频的声音盖住，不给方向" in evidence and "0.10" not in evidence        # no number to follow
    # the review may say the video clearly: then it is not hers.  Unsure is not strong evidence for the video: hers
    for answer, speaker, how in (({"n": 3, "speaker": G, "evidence": "语境", "quote": "", "reason": "x"}, G, "画面字幕里没有，按内容"),
                                 ({"n": 3, "speaker": "不确定", "evidence": "无", "quote": "", "reason": "x"}, H, "拿不准，画面字幕里没有，默认主播")):
        ctx, _, _ = _ctx(tmp_path / how, host_probs=(0.95, 0.95, 0.10, 0.95), answers=[answer])
        assert si.step4_speaker(ctx).ok
        assert _rows(ctx)[2]["speaker"] == speaker and _rows(ctx)[2]["speaker_how"] == how


def test_a_video_without_its_own_subtitles_keeps_the_voiceprint_on_words_the_screen_does_not_show(tmp_path):
    said = [{"n": 3, "speaker": H, "evidence": "语境", "quote": "", "reason": "x"}]
    ctx, _, cpa = _ctx(tmp_path, host_probs=(0.95, 0.95, 0.10, 0.95), answers=said, subtitles={1: "不行不行"})
    assert si.step4_speaker(ctx).ok
    assert _rows(ctx)[2]["speaker"] == G and "unshown" not in _rows(ctx)[2]
    assert "3 [连线] 这动画好奇怪" in cpa.asked[0]["prompt"] and "声纹被视频的声音盖住" not in cpa.asked[0]["prompt"]


def test_a_burned_line_stands_where_its_own_words_were_said(tmp_path):
    from src.autoslice.manual_lane import spoken_time, step5_burn

    cue = lambda start, end, text: {"id": 0, "start_s": start, "end_s": end, "text": text}
    fine = [cue(1.0, 3.0, "视频里的人先说一句"), cue(3.2, 4.0, "她插的话"), cue(4.1, 5.0, "她接着说完"), cue(5.2, 7.0, "视频里的人说完")]
    coarse = [cue(1.0, 3.5, "视频里的人先说一句"), cue(3.5, 7.0, "她插的话她接着说完视频里的人说完")]
    assert spoken_time.spoken_span("她插的话，她接着说完。", [fine, coarse], 0.0, 9.0) == (3.2, 5.0)   # the finer hearing
    assert spoken_time.spoken_span("她插的话，她接着说完。", [coarse], 0.0, 9.0) == (3.5, 7.0)         # all there is
    assert spoken_time.spoken_span("她插的话，她接着说完。", [fine], 6.0, 9.0) is None                # not said there
    assert spoken_time.spoken_span("谁也没听到的一句", [fine, coarse], 0.0, 9.0) is None

    # the list put her line after the video's line it overlaps; the video's line is not burned, so hers moves back
    ctx, _, _ = _ctx(tmp_path, host_probs=(0.95, 0.95, 0.95, 0.95))
    assert si.step4_speaker(ctx).ok
    lines = si.parse_srt((ctx.clip_dir / "speaker/speaker.srt").read_text(encoding="utf-8"))
    assert [(c["start_s"], c["end_s"]) for c in lines][2] == (4.0, 6.0)
    heard = [cue(0.2, 1.8, "大家好呀"), cue(2.0, 3.4, "不行不行"), cue(3.0, 4.6, "这动画好奇怪"), cue(6.1, 7.9, "谢谢你呀")]
    (ctx.clip_dir / "asr/jianying.srt").write_text(si.format_srt(heard), encoding="utf-8")
    burned = si.parse_srt(step5_burn._burned_lines(ctx).read_text(encoding="utf-8"))
    # the last line is only the syllable the screen does not show, a scrap nobody singled out: not burned, undecided
    assert [c["text"] for c in burned] == [f"[{H}] 大家好呀", f"[{H}] 这动画好奇怪"]
    assert [(c["start_s"], c["end_s"]) for c in burned] == [(0.2, 1.8), (3.0, 4.6)]


def test_of_the_unshown_words_only_the_part_the_review_gives_the_host_is_burned():
    # a recogniser wrote a line of the video under another spelling, so it stayed among the unshown words
    assert ov.host_part("请坐请坐。这个，这个歌。", "这个，这个歌") == "这个，这个歌。"
    assert ov.host_part("请坐请坐。这个，这个歌。", "这个这个歌。") == "这个，这个歌。"            # letters decide, marks do not
    assert ov.host_part("请坐请坐。这个，这个歌。", "") == "请坐请坐。这个，这个歌。"                # nothing quoted: all of them
    assert ov.host_part("请坐请坐。这个，这个歌。", "完全不是这句里的字") == "请坐请坐。这个，这个歌。"
    assert ov.host_part("白月光来了", "白月光来了") == "白月光来了"
    frames = [{"id": "c0-0", "t": 1.0, "ok": True, "video_playing": True, "video_subtitle": "有请我们的调解员入场"}]
    assert ov.without_shown("请坐请坐。有请我们的调解员入场。这个，这个歌。", 0.0, 3.0, frames) == "请坐请坐。这个，这个歌。"   # no doubled mark


def test_the_part_the_review_names_is_what_is_burned_of_that_sentence(tmp_path):
    from src.autoslice.manual_lane import step5_burn

    said = [{"n": 3, "speaker": H, "evidence": "语境", "quote": "", "host_part": "好奇怪", "reason": "后半句是她的评论"}]
    ctx, _, _ = _ctx(tmp_path, host_probs=(0.95, 0.95, 0.10, 0.95), answers=said)
    assert si.step4_speaker(ctx).ok
    row = _rows(ctx)[2]
    assert row["speaker"] == H and row["unshown"] == "好奇怪" and row["burned_text"] == "好奇怪"
    burned = step5_burn._burned_lines(ctx).read_text(encoding="utf-8")
    assert f"[{H}] 好奇怪" in burned and "这动画" not in burned


# ----- U453 : no guest named, no video, but the voiceprint hears others talk ----------------------------

def _heard(ctx, share, run):
    (ctx.clip_dir / "subs/voices.json").write_text(json.dumps(
        {"others": share >= 0.05 or run >= 3, "share": share, "longest_run": run, "basis": f"不像主播的占 {share:.1%}"}),
        encoding="utf-8")


def test_a_clip_whose_voiceprint_hears_guests_separates_them_although_the_session_names_none(tmp_path):
    # 897000 (11-23, a three-person collab the session did not record): 72.8 % not the host, 22 chunks in a row; the
    # whole clip had been labelled the host and its title gave a guest's line to her.  Here the guest talks for 24 s of
    # the clip's 48 (presence.py: that is more than a stray mishearing, so the labels stand)
    ctx, _, _ = _ctx(tmp_path, playing=False, host_probs=(0.95, 0.05, 0.95, 0.05), step=12.0)
    _heard(ctx, 0.728, 22)
    out = si.step4_speaker(ctx)
    assert out.ok, out.reason
    assert _labels(ctx) == [H, G, H, G]
    decision = json.loads((ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8"))
    assert decision["mode"] == "guests_heard_v8" and decision["heard"]["share"] == 0.728


def test_a_voiceprint_answer_that_cannot_be_read_stops_step_4_instead_of_meaning_nobody_else_talks(tmp_path):
    """an unreadable subs/voices.json was taken for "no other voices" and the clip labelled all host."""
    from src.autoslice.manual_lane.input_guard import InputUnreadable

    ctx, _, _ = _ctx(tmp_path, playing=False, host_probs=(0.95, 0.05, 0.95, 0.05))
    (ctx.clip_dir / "subs/voices.json").write_text('{"others": tr', encoding="utf-8")
    with pytest.raises(InputUnreadable, match="subs/voices.json"):
        si.step4_speaker(ctx)


def test_the_guests_the_day_already_knows_are_named_before_the_speakers_are_told_apart(tmp_path):
    # 11-24: the guests were named at step 6, after step 4 had told the host from "the others" as two people (host
    # threshold 0.5 for a trio, no arrival evidence looked for); the day's record is read here first
    from src.autoslice.manual_lane import collab_guests

    ctx, _, cpa = _ctx(tmp_path, playing=False, host_probs=(0.95, 0.05, 0.75, 0.05))
    _heard(ctx, 0.728, 22)
    cache = tmp_path / collab_guests.CACHE.format(date=ctx.session["recording_date"])
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({"date": "d", "chat_guests": ["礼墨Sumi", "安晚awa"],
                                 "guests": ["礼墨Sumi", "安晚awa"],
                                 "dynamics": {"linked": {"礼墨Sumi": ["矿工"], "安晚awa": ["矿工"]}}}, ensure_ascii=False),
                     encoding="utf-8")
    out = si.step4_speaker(ctx)
    assert out.ok, out.reason
    assert [g[0] for g in ctx.session["participants"]] == ["李豆沙", "礼墨Sumi", "安晚awa"]
    decision = json.loads((ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8"))
    assert decision["mode"].startswith("linked_v8") and "(3 people" in decision["rule"] and "p>=0.8" in decision["rule"]
    assert _labels(ctx) == [H, G, G, G]                 # 0.75: the host's for two people, not for a trio the classifier knows
    assert any("本场连线：本片场次写进 礼墨Sumi（整场弹幕与动态的判断＋动态或直播间标题关联）、安晚awa（整场弹幕与动态的判断＋动态或直播间标题关联）" in line for line in out.process)
    assert not [a for a in cpa.asked if a["call_id"] == "collab-guests"]      # the day was asked before: not again


def test_a_day_that_names_nobody_keeps_the_host_and_the_others_and_remembers_it_asked(tmp_path):
    ctx, _, _ = _ctx(tmp_path, playing=False, host_probs=(0.95, 0.05, 0.75, 0.05), step=12.0)
    _heard(ctx, 0.728, 22)
    assert si.step4_speaker(ctx).ok and _labels(ctx) == [H, G, H, G]
    assert ctx.session["guest_evidence"]["guests"] == [] and [g[0] for g in ctx.session["participants"]] == ["李豆沙"]


def test_a_clip_with_a_few_chunks_unlike_the_host_stays_uniform_host(tmp_path):
    # the solo clips measured 0-3.4 %, one chunk in a row: noise, not a guest
    ctx, _, _ = _ctx(tmp_path, playing=False, host_probs=(0.95, 0.05, 0.95, 0.05))
    _heard(ctx, 0.034, 1)
    assert si.step4_speaker(ctx).ok
    assert set(_labels(ctx)) <= {H} and json.loads(
        (ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8")).get("mode") is None


def test_uncertain_screen_preserves_host_tail_and_keeps_ambiguous_line_visible():
    from src.autoslice.burned_subtitles import burn_rule, burned_selection
    from src.autoslice.manual_lane import step4_speaker

    text = "山下有座白桥，哇！"
    cues = [{"start_s": 2., "end_s": 3., "text": text},
            {"start_s": 4., "end_s": 5., "text": "你看呀"},
            {"start_s": 6., "end_s": 7., "text": "山下有座白桥"}]
    rows = [{"start_ms": 2000, "end_ms": 3000, "speaker": H},
            {"start_ms": 4000, "end_ms": 5000, "speaker": G, "speaker_cpa": "不确定"},
            {"start_ms": 6000, "end_ms": 7000, "speaker": H}]
    frames = [{"id": "c0-0", "t": 3., "ok": True, "source": "local_ocr", "video_playing": True, "video_subtitle": "山下有座白桥"},
              {"id": "c1-0", "t": 4., "ok": False, "source": "unresolved", "error": "spatial_unresolved"},
              {"id": "c2-0", "t": 6.5, "ok": True, "source": "local_ocr", "video_playing": True, "video_subtitle": "山下有座白桥"}]
    step4_speaker._unshown(rows, cues, frames)
    assert "unshown" not in rows[1]
    step4_speaker._already_on_screen(rows, cues, frames)
    assert rows[0]["speaker"] == H and rows[0]["burned_text"] == "哇！"
    assert rows[2]["speaker"] == H and rows[2]["watch_display"] == "omit"      # shown line for line: not burned, still hers
    # a decision written before the screen check kept the speaker out of it: the shown line was handed to the video
    old_rows = [dict(r) for r in rows]
    old_rows[2].pop("watch_display"), old_rows[2].update(speaker=G)
    rule = burn_rule({"video_subtitled": True, "cues": old_rows})
    labelled = [dict(c, text=f"[{r['speaker']}] {c['text']}") for c, r in zip(cues, old_rows, strict=True)]
    # Identical guest words at a later time must not acquire this interval's exemption.
    labelled.append({"start_s": 8., "end_s": 9., "text": f"[{G}] 你看呀"})
    assert burned_selection(labelled, rule, host=H, guest=G) == [dict(labelled[0], text=f"[{H}] 哇！"), labelled[1]]
    # a new decision: the same lines, the shown one left out by its display and not by a speaker rewrite
    rule = burn_rule({"mode": "other_voices_video", "video_subtitled": True, "cues": rows})
    labelled = [dict(c, text=f"[{r['speaker']}] {c['text']}") for c, r in zip(cues, rows, strict=True)]
    assert burned_selection(labelled, rule, host=H, guest=G) == [dict(labelled[0], text=f"[{H}] 哇！"),
                                                                  dict(labelled[1], text="你看呀")]


@pytest.mark.parametrize(("changes", "trimmed"), [
    ({}, "她不知道！"),
    ({"video_subtitle": "他不知道事情"}, None),
    ({"video_subtitle": "*他不知道"}, None),
    ({"id": "c1-0"}, None),
    ({"id": "s0"}, None),
    ({"t": 1.9}, None),
    ({"source": "vision"}, None),
    ({"source": "vision", "subtitle_regions": [{"text": "他不知道", "box": [.4, .7, .6, .75]}]}, "她不知道！"),
    ({"source": "vision", "video_subtitle": "*他不知道",
      "subtitle_regions": [{"text": "他不知道", "box": [.4, .7, .6, .75]}]}, None),
    ({"source": "vision", "video_subtitle": "他不知道",
      "subtitle_regions": [{"text": "她不知道", "box": [.4, .7, .6, .75]}]}, None),
    ({"video_subtitle": "他不 知道"}, None),
])
def test_unresolved_only_removes_exact_dialogue_bound_to_this_cue(changes, trimmed):
    from src.autoslice.manual_lane import step4_speaker

    cue = {"start_s": 2., "end_s": 3., "text": "他不知道。她不知道！"}
    row = {"start_ms": 2000, "end_ms": 3000, "speaker": H}
    frame = {"id": "c0-0", "t": 2.5, "ok": True, "source": "local_ocr", "video_playing": True,
             "video_subtitle": "他不知道"}
    frames = [dict(frame, **changes),
              {"id": "c0-1", "t": 2.8, "ok": False, "source": "unresolved", "error": "spatial_unresolved"}]
    step4_speaker._already_on_screen([row], [cue], frames)
    assert row["speaker"] == H and row.get("burned_text") == trimmed


@pytest.mark.parametrize(("text", "lines", "remaining"), [
    ("「没有吧，文若？」啊！", ["没有吧文若"], "啊！"),
    ("「你说，末尾的五个字。」我听见了。", ["末尾的五个字"], "「你说，」我听见了。"),
    ("他不知道。他不知道。好！", ["他不知道"], "他不知道。他不知道。好！"),
    ("他不♥知道。好！", ["他不知道"], "他不♥知道。好！"),
    ("他不知道！", ["他不知道"], "他不知道！"),
    ("我真的很 tired 啊。", ["red"], "我真的很 tired 啊。"),
])
def test_exact_display_subtraction_retains_unmatched_characters_and_marks(text, lines, remaining):
    from src.autoslice.manual_lane.screen_subtitle_display import _without_confirmed_dialogue

    assert _without_confirmed_dialogue(text, 2., 3., [(2.5, lines)]) == remaining


def test_repeated_screen_title_is_not_confirmed_dialogue():
    frame = {"t": 2.5, "ok": True, "source": "local_ocr", "video_playing": True, "video_subtitle": "今晚节目标题"}
    frames = [dict(frame, id=f"c{i}-0", t=2.5 + i) for i in range(5)]
    frames[1] = dict(frames[1], video_subtitle="今晚节目标题 这句确实说了")
    assert ov.confirmed_dialogue(frames) == {1: [(3.5, ["这句确实说了"])]}


@pytest.mark.parametrize(("replacement", "complete"), [
    ({}, True),
    ({"verified_subtitle_absence": False}, False),
    ({"verified_subtitle_absence": 1}, False),
    ({"source": "vision"}, False),
    ({"video_playing": False}, False),
    ({"video_subtitle": "山下有座白桥"}, False),
    ({"ok": False, "source": "unresolved", "error": "spatial_unresolved"}, False),
    ({"t": 3.44}, False),
    ({"id": "c0-0"}, False),
    ({"id": "c0-4"}, False),
    (None, False),
])
def test_complete_same_cue_evidence_requires_every_distinct_requested_sample(replacement, complete):
    from src.autoslice.manual_lane import step4_speaker

    cues = [{"start_s": 2., "end_s": 3.8, "text": "山下有座白桥。然后再去！"},
            {"start_s": 4., "end_s": 5., "text": "这句附近读不清"}]
    first, second, *_ = ov.cue_requests(cues)
    frame = {"ok": True, "source": "local_ocr", "video_playing": True, "video_subtitle": "山下有座白桥"}
    missing = {"id": "c1-0", "t": 4.25, "ok": False, "source": "unresolved", "error": "spatial_unresolved"}
    frames = [dict(first, **frame), missing]
    if replacement is not None:
        empty = dict(second, **frame)
        empty.update(video_subtitle="", verified_subtitle_absence=True)
        frames.append(dict(empty, **replacement))
    observed = ov.confirmed_dialogue(frames)
    assert (0 in ov.completely_read_cues(cues, frames, observed)) is complete
    rows = [{"speaker": G, "speaker_cpa": "不确定"}, {"speaker": H}]
    step4_speaker._unshown(rows, cues, frames)
    assert rows[0].get("unshown") == ("然后再去！" if complete else None)
    assert "unshown" not in rows[1]


@pytest.mark.parametrize(("visual_lines", "tail", "show_later", "burned", "omitted"), [
    (["山下有座白桥", ""], "，哇！", False, "哇！", False),
    (["山下有座白桥", ""], "。然后再去！", True, "然后再去！", False),
    (["山下有座白桥", "山下有座白桥"], "。", False, None, True),
    (["山下有座", "白桥等你"], "等你。", False, None, True),
    (["白桥等你", "山下有座"], "等你。", False, None, False),
    (["山下有座 白桥等你", ""], "等你。", False, None, False),
])
def test_complete_same_cue_keeps_residuals_and_omits_only_a_whole_exact_caption(
    visual_lines, tail, show_later, burned, omitted,
):
    from src.autoslice.manual_lane import step4_speaker

    cues = [{"start_s": 2., "end_s": 3.8, "text": f"山下有座白桥{tail}"},
            {"start_s": 4., "end_s": 5., "text": "另外一个句子"}]
    rows = [{"speaker": H}, {"speaker": H}]
    frames = [dict(r, ok=True, source="local_ocr", video_playing=True, video_subtitle=line,
                   verified_subtitle_absence=not line)
              for r, line in zip(ov.cue_requests(cues)[:2], visual_lines, strict=True)]
    frames.append({"id": "c1-0", "t": 4.25, "ok": False, "source": "unresolved", "error": "spatial_unresolved"})
    if show_later:
        frames.append({"id": "c1-1", "t": 4.75, "ok": True, "source": "local_ocr", "video_playing": True,
                       "video_subtitle": "然后再去"})
        assert ov.shown_on_screen(cues[0]["text"], 2., 3.8, frames) == 1.
    assert 0 in ov.completely_read_cues(cues, frames, ov.confirmed_dialogue(frames))
    step4_speaker._unshown(rows, cues, frames)
    assert rows[0].get("unshown") == burned
    step4_speaker._already_on_screen(rows, cues, frames)
    assert (rows[0]["speaker"], rows[0].get("burned_text"), rows[0].get("watch_display") == "omit") == (H, burned, omitted)


@pytest.mark.parametrize(("box", "tail"), [
    ([.4, .7, .6, .75], "怎么还没回来？"),
    (None, None),
    ([.6, .7, .4, .75], None),
])
def test_two_characters_need_a_located_dialogue_box_to_be_removed(box, tail):
    from src.autoslice.manual_lane import step4_speaker

    cues = [{"start_s": 2., "end_s": 3.8, "text": "文若，怎么还没回来？"},
            {"start_s": 4., "end_s": 5.0, "text": "这句附近读不清"}]
    rows = [{"speaker": H}, {"speaker": H}]
    first, second, *_ = ov.cue_requests(cues)
    positive = dict(first, ok=True, source="local_ocr", video_playing=True, video_subtitle="文若")
    if box is not None:
        positive["subtitle_regions"] = [{"text": "文若", "box": box}]
    empty = dict(second, ok=True, source="local_ocr", video_playing=True, video_subtitle="", verified_subtitle_absence=True)
    unknown = {"id": "c1-0", "t": 4.25, "ok": False, "source": "unresolved", "error": "spatial_unresolved"}
    frames = [positive, empty, unknown]
    step4_speaker._unshown(rows, cues, frames)
    step4_speaker._already_on_screen(rows, cues, frames)
    assert rows[0]["speaker"] == H and rows[0].get("burned_text") == rows[0].get("unshown") == tail


def test_full_subtitle_absence_at_only_one_point_cannot_resolve_a_cue():
    cues = [{"start_s": 2., "end_s": 2.7, "text": "我们先走一步"}]
    requests = ov.cue_requests(cues)
    assert len(requests) == 1
    frames = [dict(requests[0], ok=True, source="local_ocr", video_playing=True, video_subtitle="",
                   verified_subtitle_absence=True)]
    assert ov.completely_read_cues(cues, frames, {}) == set()


@pytest.mark.parametrize(("other_words", "expected"), [
    (["", ""], "听说马上就要下雨"),
    (["现在请大家就坐", "活动马上就要开始"], None),
])
def test_complete_same_cue_only_submits_all_words_as_unshown_for_verified_empty_frames(other_words, expected):
    from src.autoslice.manual_lane import step4_speaker

    cues = [{"start_s": 2., "end_s": 3.8, "text": "听说马上就要下雨"},
            {"start_s": 4., "end_s": 6.2, "text": "然后再去搬东西"}]
    rows = [{"speaker": G}, {"speaker": G}]
    new = [{"ok": True, "source": "local_ocr", "video_playing": True, "video_subtitle": line,
            "verified_subtitle_absence": not line}
           for line in [*other_words, "今晚要放映老电影", "先叫他们出来"]]
    requests = ov.cue_requests(cues)
    frames = [dict(req, **extra) for req, extra in zip(requests[:4], new, strict=True)]
    frames.append(dict(requests[4], ok=False, source="unresolved", error="spatial_unresolved"))

    assert 0 in ov.completely_read_cues(cues, frames, ov.confirmed_dialogue(frames))
    step4_speaker._unshown(rows, cues, frames)
    assert rows[0].get("unshown") == expected


@pytest.mark.parametrize(("host_part", "expected"), [
    ("你别忙着吵", "你别忙着吵！"),
    ("", None),
    ("你别忙着走", None),
    ("现在大家都请坐", None),
    ("大家都请坐。你别忙", None),
])
def test_own_unresolved_frame_keeps_only_a_verbatim_unshown_host_quote_in_host_colour(tmp_path, host_part, expected):
    from src.autoslice.manual_lane import step4_speaker

    text = "现在大家都请坐。你别忙着吵！"
    cues = [{"start_s": 2., "end_s": 3.8, "text": text}]
    decided = [{"start_ms": 2000, "end_ms": 3800, "speaker": G, "host_prob": .15, "units": 1}]
    a, b = ov.cue_requests(cues)
    frames = [
        dict(a, ok=True, source="local_ocr", video_playing=True, video_subtitle="现在大家都请坐"),
        dict(b, ok=False, source="unresolved", error="spatial_unresolved"),
    ]
    answers = [{"n": 1, "speaker": H, "evidence": "语境", "quote": "", "host_part": host_part, "reason": "主播回应"}]
    ctx, _, _ = _ctx(tmp_path, answers=answers)
    rows, _, _ = step4_speaker._speaker_video_review(ctx, cues, decided,
                                                     ov.VideoEvidence(ov.Readings(), ov.Readings(frames=frames)))
    row, = rows
    assert (row["speaker_acoustic"], row["speaker"]) == (G, H if expected else G)
    assert row.get("burned_text") == expected and not row.get("keep_screen_uncertain")
    if expected:
        from src.autoslice.burned_subtitles import burn_rule, burned_selection

        rule = burn_rule({"video_subtitled": True, "cues": rows})
        cue = dict(cues[0], text=f"[{H}] {text}")
        assert burned_selection([cue], rule, host=H, guest=G) == [dict(cue, text=f"[{H}] {expected}")]


@pytest.mark.parametrize("variant", [
    "exact", "classifier", "host_tail", "negation", "new_position", "no_bridge", "one_frame",
    "too_late", "one_recogniser", "wrong_next_utterance", "dual_column", "unread",
])
def test_delayed_display_requires_continuous_pictured_words_and_two_early_transcripts(tmp_path, variant):
    from src.autoslice.manual_lane.subtitle_continuation import displayed_ending

    before, bridge, tail = "我们才刚开门", "门口站着小张", "那本小说还在桌上"
    text = before + bridge + tail + ("呀" if variant == "host_tail" else "")
    shown = {"classifier": "那一本小说还在桌上", "negation": "那本小说还不在桌上"}.get(variant, tail)
    cue = {"start_s": 0., "end_s": 4.}
    following = {"start_s": 4., "end_s": 8.}
    box = [.2, .7, .55, .75]

    def reading(t, value):
        return {"ok": True, "t": t, "source": "local_ocr", "video_playing": True, "video_subtitle": value,
                "subtitle_regions": [{"text": value, "box": box}]}

    own = [reading(1., before), reading(3., bridge)]
    after = [reading(4.1, bridge), reading(5., shown), reading(6.5, shown)]
    if variant == "new_position":
        after[1]["subtitle_regions"][0]["box"] = [.2, .5, .55, .55]
    if variant == "no_bridge":
        after[0] = reading(4.1, shown)
    if variant == "one_frame":
        after.pop()
    if variant == "too_late":
        after[2]["t"] = 7.1
    if variant == "dual_column":
        after[1]["subtitle_regions"].append({"text": "另一列", "box": box})
    if variant == "unread":
        own[0]["ok"] = False
    for name in ("jianying", "bcut"):
        if name == "bcut" and variant == "one_recogniser":
            continue
        words = "别的台词" if variant == "wrong_next_utterance" else "听我解释"
        (tmp_path / f"{name}.srt").write_text(f"1\n00:00:03,400 --> 00:00:04,800\n{words}\n", encoding="utf-8")
    assert displayed_ending(text, "听我解释一下", cue, following, own, after, tmp_path, 4.) == (variant in {"exact", "classifier"})


@pytest.mark.parametrize(("frame_kind", "kind", "expect"), [
    ("checked_empty", "画内角色对白", "guest"),
    ("video_has_no_captions", "画内角色对白", "guest"),
    ("plain_empty", "画内角色对白", "default"),
    ("failed", "画内角色对白", "default"),


    ("checked_empty", "声音", "guest"),
    ("no_video_on_screen", "声音", "guest"),
    ("plain_empty", "声音", "default"),
    ("failed", "声音", "default"),
    ("covered", "声音", "omit"),
    ("checked_empty", "不确定", "default"),
    ("covered", "画内角色对白", "omit"),
    ("translated", "画面字幕", "omit"),
])
def test_solo_watch_guest_colour_requires_media_attribution_and_reliable_missing_captions(tmp_path, frame_kind, kind, expect):
    from src.autoslice.burned_subtitles import burn_rule, burned_selection
    from src.autoslice.manual_lane import step4_speaker

    text = "これは言い伝えです" if frame_kind == "translated" else "这是我们村的传说"
    cues = [{"start_s": 2., "end_s": 3.8, "text": text}]
    answer = {"n": 1, "speaker": "不确定" if kind == "不确定" else G, "evidence": kind, "quote": text, "reason": "片中角色交谈"}
    frame = {"ok": True, "source": "local_ocr", "video_playing": True, "video_subtitle": ""}
    if frame_kind == "checked_empty":
        frame["verified_subtitle_absence"] = True
    elif frame_kind == "video_has_no_captions":
        frame.update(source="vision", has_burned_subtitles=False)
    elif frame_kind == "failed":
        frame = {"ok": False, "source": "unresolved", "error": "spatial_unresolved"}
    elif frame_kind == "no_video_on_screen":
        frame = {"ok": True, "video_playing": False, "video_subtitle": ""}
    elif frame_kind == "covered":
        frame["video_subtitle"] = text
    elif frame_kind == "translated":
        frame.update(video_subtitle="这是村里的传说", subtitle_language="中文")
        answer.update(quote="这是村里的传说", caption_scope="整句")
    frames = [dict(req, **frame) for req in ov.cue_requests(cues)]
    ctx, _, _ = _ctx(tmp_path, answers=[answer])
    decisions = [{"start_ms": 2000, "end_ms": 3800, "speaker": G, "host_prob": .1, "units": 2}]
    rows, _, _ = step4_speaker._speaker_video_review(ctx, cues, decisions,
                                                     ov.VideoEvidence(ov.Readings(), ov.Readings(frames=frames)))
    row, = rows
    assert row["watch_display"] == expect
    if kind == "不确定":
        assert row["watch_speech_source"] == "unknown"
    elif expect == "guest" or kind == "声音":
        assert row["watch_speech_source"] == "source_media"
    cue = dict(cues[0], text=f"[{row['speaker']}] {text}")
    kept = burned_selection([cue], burn_rule({"cues": rows}), host=H, guest=G)
    expected = {"guest": [dict(cue, text=f"[{G}] {text}")], "default": [dict(cue, text=text)], "omit": []}[expect]
    assert kept == expected


@pytest.mark.parametrize("decision", [{"host_prob": .5, "units": 2, "v8_mid": "tie"}, {"host_prob": .5, "units": 0}])
def test_a_voice_the_voiceprint_cannot_place_is_not_given_the_guest_colour_by_the_voiceprint(tmp_path, decision):
    # the other half of the 12-12 rule: a tie (or no unit to embed) is not "a voice that is not hers"; the review's own
    # word 「声音」 is then no attribution, and nothing quotes in-picture dialogue: the channel's default style stays
    from src.autoslice.burned_subtitles import burn_rule, burned_selection
    from src.autoslice.manual_lane import step4_speaker

    text = "这是我们村的传说"
    cues = [{"start_s": 2., "end_s": 3.8, "text": text}]
    answer = {"n": 1, "speaker": G, "evidence": "声音", "quote": "", "reason": "声音不像主播"}
    frame = {"ok": True, "video_playing": False, "video_subtitle": ""}
    frames = [dict(req, **frame) for req in ov.cue_requests(cues)]
    ctx, _, _ = _ctx(tmp_path, answers=[answer])
    rows, _, _ = step4_speaker._speaker_video_review(
        ctx, cues, [{"start_ms": 2000, "end_ms": 3800, "speaker": G, **decision}],
        ov.VideoEvidence(ov.Readings(), ov.Readings(frames=frames)))
    row, = rows
    assert row["watch_display"] == "default"
    cue = dict(cues[0], text=f"[{row['speaker']}] {text}")
    assert burned_selection([cue], burn_rule({"cues": rows}), host=H, guest=G) == [dict(cue, text=text)]


def test_linked_session_does_not_activate_solo_watch_display(tmp_path):
    ctx, _, _ = _ctx(tmp_path, playing=True, host_probs=(.95,.05,.95,.05))
    ctx.session["participants"] = [[H], ["礼墨Sumi"]]
    outcome = si.step4_speaker(ctx)
    assert outcome.ok
    assert all("watch_display" not in row for row in _rows(ctx))


def test_a_no_video_frame_is_no_absence_of_subtitle_when_the_watched_video_carries_its_own_subtitles(tmp_path):
    # the 12-12 rule gives the guest colour to a voice with no subtitle on the screen, a played song's included; but where
    # the watched video does carry subtitles, a frame that read "no video" may be a misread of it: not guest-coloured
    from src.autoslice.manual_lane import step4_speaker

    cues = [{"start_s": 2., "end_s": 3.8, "text": "这是我们村的传说"}, {"start_s": 6., "end_s": 7.8, "text": "后来他走了"}]
    shows = {"ok": True, "video_playing": True, "video_subtitle": "这是我们村的传说", "subtitle_language": "中文"}
    nothing = {"ok": True, "video_playing": False, "video_subtitle": ""}
    frames = [dict(req, **(shows if req["id"].startswith("c0") else nothing)) for req in ov.cue_requests(cues)]
    answers = [{"n": n, "speaker": G, "evidence": "声音", "quote": "", "reason": "声音不像主播"} for n in (1, 2)]
    ctx, _, _ = _ctx(tmp_path, answers=answers)
    decisions = [{"start_ms": 2000, "end_ms": 3800, "speaker": G, "host_prob": .1, "units": 3},
                 {"start_ms": 6000, "end_ms": 7800, "speaker": G, "host_prob": .1, "units": 3}]
    rows, _, _ = step4_speaker._speaker_video_review(ctx, cues, decisions, ov.VideoEvidence(ov.Readings(), ov.Readings(frames=frames)))
    assert rows[1]["watch_display"] != "guest"


def test_quote_in_readings_accepts_multiline_quotes_across_consecutive_cue_frames():
    frames = [
        {"id": "c0-0", "t": 1.0, "ok": True, "video_playing": True, "video_subtitle": "在广东"},
        {"id": "c0-1", "t": 2.0, "ok": True, "video_playing": True, "video_subtitle": "每月十五"},
        {"id": "c0-2", "t": 3.0, "ok": False, "video_playing": True, "video_subtitle": "未读出的一行"},
    ]
    assert ov.quote_in_readings("在广东\n每月十五", frames) is True
    assert ov.quote_in_readings("楼上住友\n楼下开档", [
        {"id": "c0-0", "t": 1.0, "ok": True, "video_playing": True, "video_subtitle": "楼上住友"},
        {"id": "c0-1", "t": 2.0, "ok": True, "video_playing": True, "video_subtitle": "楼下开档"},
    ]) is True
    assert ov.quote_in_readings("  在广东 \n\n 每月十五！ ", frames) is True
    assert ov.quote_in_readings("在广东", frames) is True
    assert ov.quote_in_readings("在广东\n未读出的一行", frames) is False
    assert ov.quote_in_readings("在广东\n完全不在画面里", frames) is False
    assert ov.quote_in_readings("\n  ... \n", frames) is False


def test_tie_beyond_quote_narrows_unshown_with_host_part_and_burns_in_host_style(tmp_path):
    from src.autoslice.burned_subtitles import burn_rule, burned_selection
    from src.autoslice.manual_lane import step4_speaker

    cues = [
        {"start_s": 0.0, "end_s": 2.0, "text": "街坊叫它双马尾。 啊！"},
        {"start_s": 2.0, "end_s": 4.0, "text": "下一句视频旁白"},
    ]
    frames = [
        dict(req, ok=True, source="local_ocr", video_playing=True,
             video_subtitle="双马尾" if req["id"].startswith("c0") else "下一句视频旁白")
        for req in ov.cue_requests(cues)
    ]
    decisions = [
        {"start_ms": 0, "end_ms": 2000, "speaker": G, "host_prob": 0.50, "units": 2, "v8_mid": "tie"},
        {"start_ms": 2000, "end_ms": 4000, "speaker": G, "host_prob": 0.10, "units": 2},
    ]
    answers = [
        {"n": 1, "speaker": G, "evidence": "画面字幕", "quote": "双马尾", "caption_scope": "",
         "host_part": "啊！", "reason": "前半是旁白，末尾啊是主播惊叹"},
        {"n": 2, "speaker": G, "evidence": "画面字幕", "quote": "下一句视频旁白", "caption_scope": "整句",
         "host_part": "", "reason": "整句旁白"},
    ]
    ctx, _, _ = _ctx(tmp_path, answers=answers)
    rows, _, _ = step4_speaker._speaker_video_review(
        ctx, cues, decisions, ov.VideoEvidence(ov.Readings(), ov.Readings(frames=frames)),
    )
    assert rows[0]["unshown"] == "啊！"
    assert rows[0]["speaker"] == H
    assert rows[0]["speaker_how"] == "复核逐字确认主播插话"
    assert rows[0]["watch_display"] == "host" and rows[0]["watch_speech_source"] == "host"
    assert rows[0]["burned_from"] == "街坊叫它双马尾。 啊！" and rows[0]["burned_text"] == "啊！"
    assert rows[1]["watch_display"] == "omit"

    rule = burn_rule({"mode": "other_voices_video", "video_subtitled": True, "cues": rows})
    labelled = [dict(c, text=f"[{r['speaker']}] {c['text']}") for c, r in zip(cues, rows, strict=True)]
    assert burned_selection(labelled, rule, host=H, guest=G) == [
        dict(labelled[0], text=f"[{H}] 啊！"),
    ]


def test_mixed_narrator_and_host_cues_with_guest_verdict_extract_host_part_in_host_style(tmp_path):
    from src.autoslice.burned_subtitles import burn_rule, burned_selection
    from src.autoslice.manual_lane import step4_speaker

    cues = [
        {"start_s": 0.0, "end_s": 2.0, "text": "铁锅炖自己。 渔民收网。"},
        {"start_s": 2.0, "end_s": 4.0, "text": "火山供暖。 它人的上半身"},
        {"start_s": 4.0, "end_s": 6.0, "text": "火候代代相传。 自己做自己吗？"},
        {"start_s": 6.0, "end_s": 8.6, "text": "在广东，每月十五， 老广出来说话！"},
    ]
    reqs = ov.cue_requests(cues)
    frames = []
    for req in reqs:
        cid = int(req["id"][1:].split("-")[0])
        k = int(req["id"].split("-")[1])
        if cid == 0:
            sub = "渔民收网"
        elif cid == 1:
            sub = "火山供暖"
        elif cid == 2:
            sub = "火候代代相传"
        else:
            sub = "在广东" if k == 0 else "每月十五"
        frames.append(dict(req, ok=True, source="local_ocr", video_playing=True, video_subtitle=sub))
    decisions = [
        {"start_ms": 0, "end_ms": 2000, "speaker": G, "host_prob": 0.12, "units": 2},
        {"start_ms": 2000, "end_ms": 4000, "speaker": G, "host_prob": 0.18, "units": 2},
        {"start_ms": 4000, "end_ms": 6000, "speaker": H, "host_prob": 0.85, "units": 2},
        {"start_ms": 6000, "end_ms": 8600, "speaker": H, "host_prob": 0.88, "units": 2},
    ]
    answers = [
        {"n": 1, "speaker": G, "evidence": "画面字幕", "quote": "渔民收网", "caption_scope": "",
         "host_part": "铁锅炖自己。", "reason": "前半句是主播吐槽，后半句是视频旁白"},
        {"n": 2, "speaker": G, "evidence": "画面字幕", "quote": "火山供暖", "caption_scope": "",
         "host_part": "它人的上半身", "reason": "前半是视频字幕，后半是主播评论"},
        {"n": 3, "speaker": G, "evidence": "画面字幕", "quote": "火候代代相传", "caption_scope": "",
         "host_part": "自己做自己吗？", "reason": "主播反问"},
        {"n": 4, "speaker": G, "evidence": "画面字幕", "quote": "在广东\n每月十五", "caption_scope": "",
         "host_part": "老广出来说话！", "reason": "跨帧字幕加主播互动"},
    ]
    ctx, _, _ = _ctx(tmp_path, answers=answers)
    rows, _, _ = step4_speaker._speaker_video_review(
        ctx, cues, decisions, ov.VideoEvidence(ov.Readings(), ov.Readings(frames=frames)),
    )
    expected_parts = ["铁锅炖自己。", "它人的上半身", "自己做自己吗？", "老广出来说话！"]
    assert [r["speaker"] for r in rows] == [H, H, H, H]
    assert [r["watch_display"] for r in rows] == ["host"] * 4
    assert [r["burned_text"] for r in rows] == expected_parts

    rule = burn_rule({"mode": "other_voices_video", "video_subtitled": True, "cues": rows})
    labelled = [dict(c, text=f"[{r['speaker']}] {c['text']}") for c, r in zip(cues, rows, strict=True)]
    assert [c["text"] for c in burned_selection(labelled, rule, host=H, guest=G)] == [
        f"[{H}] {part}" for part in expected_parts
    ]


@pytest.mark.parametrize(("bad_answer", "host_prob", "expected_display"), [
    # caption_scope == "整句" means the whole cue is covered by the video's subtitle -> must omit
    ({"n": 1, "speaker": G, "evidence": "画面字幕", "quote": "渔民收网", "caption_scope": "整句",
      "host_part": "铁锅炖自己。", "reason": "翻译覆盖整句"}, 0.88, "omit"),
    ({"n": 1, "speaker": G, "evidence": "画面字幕", "quote": "渔民收网", "caption_scope": "整句",
      "host_part": "铁锅炖自己。", "reason": "翻译覆盖整句"}, 0.12, "omit"),
    # host_part overlaps a 2+ character run of screen_subtitles / quote -> rejected (never promoted to host style)
    ({"n": 1, "speaker": G, "evidence": "画面字幕", "quote": "渔民收网", "caption_scope": "",
      "host_part": "铁锅炖自己。渔民", "reason": "误抄画面字幕"}, 0.88, "omit"),
    ({"n": 1, "speaker": G, "evidence": "画面字幕", "quote": "渔民收网", "caption_scope": "",
      "host_part": "铁锅炖自己。渔民", "reason": "误抄画面字幕"}, 0.12, "default"),
    # host_part equals the full cue text -> rejected (never promoted to host style)
    ({"n": 1, "speaker": G, "evidence": "画面字幕", "quote": "渔民收网", "caption_scope": "",
      "host_part": "铁锅炖自己。 渔民收网。", "reason": "误抄整句"}, 0.88, "omit"),
    ({"n": 1, "speaker": G, "evidence": "画面字幕", "quote": "渔民收网", "caption_scope": "",
      "host_part": "铁锅炖自己。 渔民收网。", "reason": "误抄整句"}, 0.12, "default"),
])
def test_guest_mixed_host_part_rejects_full_caption_or_overlapping_subtitle_runs(
    tmp_path, bad_answer, host_prob, expected_display,
):
    from src.autoslice.manual_lane import step4_speaker

    cues = [{"start_s": 0.0, "end_s": 2.0, "text": "铁锅炖自己。 渔民收网。"}]
    frames = [
        dict(req, ok=True, source="vision", video_playing=True, video_subtitle="渔民收网")
        for req in ov.cue_requests(cues)
    ]
    speaker = H if host_prob >= 0.7 else G
    decisions = [{"start_ms": 0, "end_ms": 2000, "speaker": speaker, "host_prob": host_prob, "units": 2}]
    ctx, _, _ = _ctx(tmp_path, answers=[bad_answer])
    rows, _, _ = step4_speaker._speaker_video_review(
        ctx, cues, decisions, ov.VideoEvidence(ov.Readings(), ov.Readings(frames=frames)),
    )
    assert rows[0]["watch_display"] == expected_display
    assert rows[0]["watch_display"] != "host"
    if host_prob >= 0.7:
        assert "burned_text" not in rows[0]
