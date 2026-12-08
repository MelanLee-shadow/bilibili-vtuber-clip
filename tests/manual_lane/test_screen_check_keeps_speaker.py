"""The speaker has one exit (the review's adoption); the screen check after it only decides what is burned.

926880 (the greentea clip, 2010-06-04): the review and the voiceprint both said host for three sentences, and the
screen check after the review handed them to the video because the words were 'on the screen' by a share that added up
pieces of neighbouring lines.  No model, no network: the frames below are the clip's own readings (cue-readings.json)."""

from __future__ import annotations

import json

import pytest
from test_other_voices_speaker import ANSWERS, G, H, _ctx, _rows

from src.autoslice.manual_lane import lane_rules, preflight, spoken_time, step4_other_voices as ov, step4_speaker, step5_burn, watch_speaker_display
from src.autoslice.manual_lane import stage_impl as si

# (time, the lines the video's own subtitle showed then), as read on 926880
READ = {
    0: [(29.32, ["你会你会觉得这个事情有什么问题吗"]), (30.14, ["赶紧走赶紧走", "你会你会觉得这个事情有什么问题吗"]),
        (33.36, ["你会你会觉得这个事情有什么问题吗"]), (34.16, ["你会你会觉得这个事情有什么问题吗"]),
        (34.97, ["没有什么问题"]), (35.82, ["难怪你之前叫我去爬山呢"]), (36.71, ["难怪你之前叫我去爬山呢"]),
        (37.53, ["你以后都跟李豆沙一起去吧"])],
    1: [(61.44, ["我跟你在一起之后"]), (62.09, ["李豆沙都不知道"]), (63.26, ["那那有点太恐怖了这件事情"])],
    2: [(64.67, ["那那有点太恐怖了这件事情"]), (65.31, ["那那有点太恐怖了这件事情"]), (66.1, ["那那我觉得为什么要谈呢"]),
        (67.04, ["那那我觉得为什么要谈呢"])],
    3: [(213.51, ["那我能说啥了"]), (215.02, ["我说不行"]), (215.77, ["确实说不出啥来", "我不想和你谈恋爱"]),
        (216.35, ["确实说不出啥来", "我不想和你谈恋爱"]), (217.09, ["确实说不出啥来"]), (218.88, ["确实说不出啥来"]),
        (220.67, ["确实说不出啥来"]), (222.16, ["确实说不出啥来"])],
}
CUES = [{"start_s": 32.96, "end_s": 35.37, "text": "你会，你会觉得这个事情有什么问题吗？ 为什么？她不想去爬山吗？"},
        {"start_s": 62.89, "end_s": 64.349, "text": "那，那有点太恐怖了，"},
        {"start_s": 64.349, "end_s": 65.63, "text": "这件事情。 为什么？"},
        {"start_s": 216.64, "end_s": 221.12, "text": "滚。确实说不出啥来。 我，我，我不想和你谈恋爱"}]


def _frames(read=READ):
    return [{"id": f"c{cue}-{k}", "t": t, "ok": True, "video_playing": True, "video_subtitle": " ".join(lines)}
            for cue, seen in read.items() for k, (t, lines) in enumerate(seen)]


def _rows_after_review():
    """What the review ended on for the three sentences: the voiceprint says host (0.99), so does the review."""
    return [{"start_ms": round(c["start_s"] * 1000), "end_ms": round(c["end_s"] * 1000), "speaker": H, "speaker_acoustic": H,
             "speaker_cpa": H, "host_prob": 0.99, "units": 3} for c in CUES]


THE_LINE, GONE = "我不想和你谈恋爱", "确实说不出啥来"


def test_the_sentences_the_review_gave_the_host_stay_hers_when_the_screen_shows_other_words_around_them():
    rows = _rows_after_review()
    step4_speaker._already_on_screen(rows, CUES, _frames(), {2: {"speaker": H, "host_part": "为什么？"}})
    assert [r["speaker"] for r in rows] == [H, H, H, H]                    # the old code: 连线 for the first, third and fourth
    assert rows[0]["burned_text"] == "为什么？她不想去爬山吗？"             # her question; the video's line before it is not burned
    assert rows[2]["burned_text"] == "为什么？" and rows[2].get("watch_display") != "omit"   # 「这件事情」 is the video's, 「为什么」 hers
    assert rows[3]["burned_text"] == "我，我，我不想和你谈恋爱" and rows[3].get("watch_display") != "omit"


def test_pieces_of_two_neighbouring_lines_do_not_add_up_to_a_sentence_on_the_screen():
    # 「这件事情」 is the tail of one line, 「为什么」 the middle of the next one: 100% in a share over both lines
    frames = _frames()
    s, e = CUES[2]["start_s"], CUES[2]["end_s"]
    assert ov.shown_on_screen(CUES[2]["text"], s, e, frames) < 0.8
    assert ov.without_shown(CUES[2]["text"], s, e, frames) == "这件事情。 为什么？"      # no cue before it: nothing says whose the head is


def test_the_head_of_a_cue_that_ends_a_line_begun_in_the_cue_before_is_the_videos_and_only_that():
    cue, before = CUES[2], CUES[1]["text"]
    s, e, frames = cue["start_s"], cue["end_s"], _frames()
    assert ov.without_shown(cue["text"], s, e, frames, before) == "为什么？"
    assert ov.without_shown(cue["text"], s, e, frames, "一句不相干的话，") == "这件事情。 为什么？"       # the line's front is not in the cue before
    late = [dict(f, t=f["t"] + 9.0) for f in frames]                                                  # the line was on the screen long after
    assert ov.without_shown(cue["text"], s, e, late, before) == "这件事情。 为什么？"


def test_a_line_that_has_left_the_screen_and_is_said_again_is_her_own_saying():
    # 926880: 「我不想和你谈恋爱」 was on the screen to 216.35 s and is read gone at 217.09 s; she said it at about 218.4 s
    cue = CUES[3]
    s, e, frames = cue["start_s"], cue["end_s"], _frames()
    assert ov.without_shown(cue["text"], s, e, frames) == "我，我，我不想和你谈恋爱"          # the old reading (screen_window_s 4): "我，我，"
    shown_on = [dict(f, video_subtitle=f"{GONE} {THE_LINE}") if 217 < f["t"] < 221 else f for f in frames]   # the line stays on
    assert ov.without_shown(cue["text"], s, e, shown_on) == "我，我，"


def test_a_line_read_a_little_after_the_recogniser_heard_it_is_still_the_videos():
    # 851360: the video's own subtitle appears up to 1.25 s after the words are heard
    cue = "可能还有一个原因， 就是他忘不掉荀彧那双忧郁的眼睛。"
    lines = [(161.4, "就是表明这样一个态度"), (162.2, "所以我觉得曹操终其一生"), (163.7, "最后没有称皇帝"),
             (165.5, "可能还有一个原因"), (167.4, "就是他忘不掉荀彧"), (168.3, "就是他忘不掉荀彧"), (169.13, "那一双忧郁的眼睛"),
             (169.96, "那一双忧郁的眼睛")]
    frames = [{"id": "c0-0", "t": t, "ok": True, "video_playing": True, "video_subtitle": line} for t, line in lines]
    assert ov.without_shown(cue, 164.1, 167.88, frames) == ""
    far = [dict(f, t=f["t"] + 3.0) if f["video_subtitle"] == "那一双忧郁的眼睛" else f for f in frames]     # 3 s late
    assert ov.without_shown(cue, 164.1, 167.88, far) == "那双忧郁的眼睛。"


@pytest.mark.parametrize(("cue", "lines"), [
    ("赶紧走，赶紧走，赶紧走，赶紧走", ["赶紧走赶紧走"]),                                          # a line said twice in the cue
    ("可能还有一个原因， 就是他忘不掉荀彧那双忧郁的眼睛。",
     ["可能还有一个原因", "就是他忘不掉荀彧", "那一双忧郁的眼睛"]),                                  # the recogniser dropped a letter (851360)
    ("我跟你现在在一起了", ["比如说我跟你现在在一起了"]),                                          # a cue that is part of one line
])
def test_a_cue_that_is_wholly_the_videos_lines_is_still_wholly_shown(cue, lines):
    frames = [{"id": "c0-0", "t": 2.0, "ok": True, "video_playing": True, "video_subtitle": " ".join(lines)}]
    assert ov.without_shown(cue, 1.0, 3.0, frames) == "" and ov.shown_on_screen(cue, 1.0, 3.0, frames) >= 0.8


def test_a_host_cue_that_is_wholly_a_line_of_the_video_is_not_burned_and_stays_hers():
    cues = [{"start_s": 1.0, "end_s": 3.0, "text": "我跟你现在在一起了"}, {"start_s": 3.0, "end_s": 5.0, "text": "她自己的话"}]
    rows = [{"speaker": H, "speaker_acoustic": H, "speaker_cpa": H, "start_ms": 1000, "end_ms": 3000},
            {"speaker": H, "speaker_acoustic": H, "speaker_cpa": H, "start_ms": 3000, "end_ms": 5000}]
    frames = [{"id": "c0-0", "t": 2.0, "ok": True, "video_playing": True, "video_subtitle": "比如说我跟你现在在一起了"},
              {"id": "c1-0", "t": 4.0, "ok": True, "video_playing": True, "video_subtitle": "另外一行台词"}]
    step4_speaker._already_on_screen(rows, cues, frames)
    assert [r["speaker"] for r in rows] == [H, H] and [r.get("watch_display") for r in rows] == ["omit", None]


@pytest.mark.parametrize("answers", [ANSWERS, [], [{"n": 2, "speaker": H, "evidence": "声音", "quote": "", "reason": "x"}]])
@pytest.mark.parametrize("host_probs", [(0.95, 0.95, 0.95, 0.95), (0.95, 0.10, 0.95, 0.42)])
def test_nothing_after_the_review_rewrites_the_speaker(tmp_path, monkeypatch, answers, host_probs):
    """The one exit: the speakers when the review ends are the speakers in decision.json and in speaker.srt.  The one
    later writer (a confirmed solo session adopting the review's own verbatim host quote) says so in speaker_how."""
    seen = {}
    real = step4_speaker._already_on_screen

    def spy(fused, *args, **kwargs):
        seen["exit"] = [r["speaker"] for r in fused]
        return real(fused, *args, **kwargs)

    monkeypatch.setattr(step4_speaker, "_already_on_screen", spy)
    ctx, _, _ = _ctx(tmp_path, host_probs=host_probs, answers=answers)
    assert si.step4_speaker(ctx).ok
    rows = _rows(ctx)
    for row, before in zip(rows, seen["exit"], strict=True):
        assert row["speaker"] == before or row.get("speaker_how") == "复核逐字确认主播插话"
    labels = [r["speaker"] for r in rows]
    assert [line.split("] ")[0][1:] for line in (ctx.clip_dir / "speaker/speaker.srt").read_text(encoding="utf-8").splitlines()
            if line.startswith("[")] == labels
    assert json.loads((ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8"))["video_subtitled"] is True


# ----- the review is unsure: no strong evidence for the video -------------------------------------------------------

def test_a_review_that_is_unsure_about_words_the_screen_does_not_show_leaves_them_with_the_host():
    # 926880 #7 「出去玩就出去玩呗」: heard, not on the screen, the review answered 不确定 (listened: the host over the video)
    unsure = {"n": 8, "speaker": "不确定", "evidence": "语境", "quote": "", "reason": "混音声纹无法区分"}
    row = {"speaker": G, "speaker_acoustic": G, "unshown": "出去玩就出去玩呗", "units": 0}
    assert watch_speaker_display.adopt_video(row, unsure, "出去玩就出去玩呗", [])["speaker"] == H     # the old code: 连线
    assert watch_speaker_display.adopt_video({**row, "unshown": ""}, unsure, "出去玩就出去玩呗", [])["speaker"] == G
    video = {**row, "unshown": "", "v8_mid": "tie"}      # nothing unshown: the guest colour stays, as before
    assert watch_speaker_display.adopt_video(video, unsure, "出去玩就出去玩呗", [])["speaker"] == G


def test_a_review_that_clearly_says_the_video_keeps_the_cue_with_the_video():
    said = {"n": 8, "speaker": G, "evidence": "画面字幕", "quote": "出去玩就出去玩呗", "reason": "字幕对应"}
    row = {"speaker": G, "speaker_acoustic": G, "unshown": "", "host_prob": 0.05, "units": 3}
    assert watch_speaker_display.adopt_video(row, said, "出去玩就出去玩呗", [])["speaker"] == G


# ----- a scrap nobody vouches for ---------------------------------------------------------------------------------

def _scrap_case(host_part):
    """926880 #58: the screen shows 「然后下一题吧」, one recogniser heard 「然后，或者下一题吧」; the review said host."""
    cues = [{"start_s": 105.0, "end_s": 107.0, "text": "没有了不是"}, {"start_s": 107.0, "end_s": 109.7, "text": "这也不是裸照了"},
            {"start_s": 109.75, "end_s": 111.43, "text": "然后，或者下一题吧"}]
    shown = [(105.2, "没有了不是"), (105.9, "你们俩拍的"), (106.5, "两个人一起"), (107.6, "果照吗"), (108.5, "这也不是裸照了"),
             (109.2, "不是不是"), (110.17, "然后下一题吧"), (111.01, "然后下一题吧")]
    frames = [{"id": f"c{2 if t > 109.7 else 0 if t < 107 else 1}-{k}", "t": t, "ok": True, "video_playing": True, "video_subtitle": line}
              for k, (t, line) in enumerate(shown)]
    rows = [{"start_ms": round(c["start_s"] * 1000), "end_ms": round(c["end_s"] * 1000), "speaker": H, "speaker_acoustic": H,
             "speaker_cpa": H, "host_prob": 0.76, "units": 3} for c in cues]
    answers = {2: {"n": 3, "speaker": H, "evidence": "声音", "quote": "", "host_part": host_part, "reason": "跟读"}}
    step4_speaker._already_on_screen(rows, cues, frames, answers)
    return rows[2]


def test_a_scrap_of_fewer_than_four_letters_the_review_did_not_single_out_is_neither_burned_nor_dropped():
    row = _scrap_case("然后，或者下一题吧")      # the review claimed the whole cue, the video's line included
    assert "burned_text" not in row and row["watch_display"] == "omit"                # the old code: burned 「或者」
    assert row["keep_screen_uncertain"] and row["screen_scrap"] == "或者" and row["speaker"] == H


def test_a_scrap_the_review_singled_out_is_still_burned():
    row = _scrap_case("或者")
    assert row["burned_text"] == "或者" and not row.get("keep_screen_uncertain")


# ----- the review's quote reaches only part of a cue ----------------------------------------------------------------

def _half_quoted(front, back, back_line, front_read=None, quote=None):
    """926880 #71: the review quotes the screen line of the second half and answers 连线 on a voiceprint tie; the front
    half is read on no frame (`front_read` puts it on a frame of the cue that is too early to have shown it)."""
    cue = {"start_s": 138.08, "end_s": 140.76, "text": f"{front} {back}"}
    seen = [(136.4, "你们在聊什么呢"), (137.2, "你说呢"), (139.4, back_line), (140.1, back_line), (140.8, back_line)]
    if front_read:
        seen.insert(0, (137.0, front_read))
    frames = [{"id": f"c1-{k}", "t": t, "ok": True, "video_playing": True, "video_subtitle": line} for k, (t, line) in enumerate(seen)]
    row = {"start_ms": 138080, "end_ms": 140760, "speaker": G, "speaker_acoustic": G, "host_prob": 0.04, "units": 2, "unshown": front}
    answer = {"n": 2, "speaker": G, "evidence": "画面字幕", "quote": quote or back_line, "host_part": "", "reason": "字幕对应"}
    took = watch_speaker_display.adopt_video(row, answer, cue["text"], frames)
    return cue, frames, row, answer, took


def test_words_the_screen_does_not_show_stay_the_hosts_when_the_review_quotes_only_the_other_half():
    front = "虽然是异性，但只能是朋友。"
    cue, frames, row, answer, took = _half_quoted(front, "我感觉你俩一股茶味呢。", "怎么感觉你俩一股茶味呢")
    assert took["speaker"] == H and took["unshown"] == front                      # the old code: 连线, the whole cue the video's
    rows = [{**row, "speaker": took["speaker"], "unshown": took["unshown"], "speaker_cpa": G}]
    step4_speaker._already_on_screen(rows, [cue], [{**f, "id": f["id"].replace("c1", "c0")} for f in frames], {0: answer})
    assert rows[0]["burned_text"] == front                                         # the video's half is not burned


def test_words_a_frame_of_the_cue_does_read_stay_with_the_review_even_when_they_were_read_too_early():
    # 1542160 #103: the front half is read in an earlier frame of the cue; the review said so, and the code can see it
    cue, frames, row, answer, took = _half_quoted("这些嗑……不嗑甜甜甜的人，", "就是已经啊没得聊了。", "就是已经啊没得聊了",
                                                  front_read="我跟你们这些磕 不磕甜甜甜的人")
    assert took["speaker"] == G and "unshown" not in took


def test_a_number_spelt_with_digits_is_not_a_word_the_screen_lacks():
    # 851360_r3 #59: the recogniser's 「他20多岁」 is the video's 「他二十多岁」
    cue, frames, row, answer, took = _half_quoted("他20多岁， 一直干到50岁，", "就来到曹操身边", "就来到曹操身边",
                                                  front_read="他二十多岁 一直干到五十岁")
    assert took["speaker"] == G and "unshown" not in took


def test_a_review_that_quotes_nothing_it_can_show_leaves_the_unshown_words_to_the_host():
    front = "虽然是异性，但只能是朋友。"
    assert _half_quoted(front, "我感觉你俩一股茶味呢。", "怎么感觉你俩一股茶味呢", quote="完全没有的话")[4]["speaker"] == H


# ----- her repeat of a line of the video has its own time -----------------------------------------------------------

def _cue(start, end, text):
    return {"id": 0, "start_s": start, "end_s": end, "text": text}


BCUT = [_cue(35.48, 36.64, "我不想和你谈恋爱"), _cue(36.64, 38.22, "我说不出啥来"),
        _cue(38.22, 41.12, "我我，我不想和你谈恋爱"), _cue(41.12, 43.19, "我不想和你谈恋爱")]


def test_a_line_heard_twice_in_the_window_is_read_where_the_list_has_it():
    line = "我不想和你谈恋爱"
    assert spoken_time.spoken_span(line, [BCUT], 36.12, 48.0) == (35.48, 43.19)               # the old reading: from the video's saying
    assert spoken_time.spoken_span(line, [BCUT], 36.12, 48.0, near=(41.12, 43.19)) == (41.12, 43.19)
    assert spoken_time.spoken_span(line, [BCUT], 36.12, 48.0, near=(38.0, 41.0)) == (38.22, 41.12)     # the other saying


def test_a_burned_host_line_does_not_move_back_onto_the_video_line_that_says_the_same_words(tmp_path):
    ctx, _, _ = _ctx(tmp_path, host_probs=(0.95, 0.95, 0.95, 0.95))
    assert si.step4_speaker(ctx).ok
    heard = [_cue(0.2, 1.8, "大家好呀"), _cue(2.2, 3.4, "这动画好奇怪"), _cue(4.1, 5.7, "这动画好奇怪"), _cue(6.1, 7.9, "谢谢你呀")]
    (ctx.clip_dir / "asr/jianying.srt").write_text(si.format_srt(heard), encoding="utf-8")
    burned = si.parse_srt(step5_burn._burned_lines(ctx).read_text(encoding="utf-8"))
    line = next(c for c in burned if "好奇怪" in c["text"])
    assert (line["start_s"], line["end_s"]) == (4.1, 5.7)                                    # the old code: starts at 2.2


# ----- every starting value says where it was measured ---------------------------------------------------------------

def test_every_screen_subtitle_number_names_the_clips_it_was_measured_on():
    block = lane_rules.rules("other_voices")
    measured = block["measured_on"]
    assert set(measured) == {"cue_frame_every_s", "cue_frames_max", "own_subtitles_share", "screen_window_s", "on_screen_min",
                             "static_text_share", "unshown_min_letters", "unshown_max_shown", "own_time_reach_s",
                             "display_slack_s"}
    assert all(key in block and clips and all(isinstance(c, str) for c in clips) for key, clips in measured.items())


def test_the_preflight_lists_the_numbers_measured_on_fewer_than_two_clips():
    report = preflight.Report()
    preflight._thinly_measured_numbers(report)
    assert len(report.lines) == 1 and report.lines[0].startswith("提示") and "on_screen_min（851360）" in report.lines[0]
    assert lane_rules.thinly_measured("other_voices", at_least=1) == {}


def test_the_review_prompt_says_which_way_a_voice_the_screen_cannot_match_goes():
    text = (si.PROMPTS / "speaker_video.md").read_text(encoding="utf-8")
    assert "默认方向" in text and "默认是主播说的" in text and "强证据只有三种" in text
