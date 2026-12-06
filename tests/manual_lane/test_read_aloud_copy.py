"""Step 3: a read-aloud stretch is written as the chat record has it (read_aloud_copy)."""

import json

from src.autoslice.manual_lane import read_aloud_copy as rac
from src.autoslice.manual_lane import subtitle_track as st

SC = "本来是想对小李说薯ki的，但是感觉这样像在陪主包唱南町歌，就不想了（"


def cue(text, start=140.0, end=144.0):
    return {"start_s": start, "end_s": end, "text": text, "speaker": None}


def test_the_sc_she_reads_is_written_as_the_record_not_as_the_picture_read_it():
    # 1086800_trim 11-18: the picture tool read 町 as 酮 and the agent took it
    # both recognisers heard 唱难听歌 = chàng nán tīng gē, the sound of 南町 and not of 南酮
    cues = [cue("像在陪主包唱南酮歌，\n就不想了（ 咋了？")]
    found = rac.copies(cues, [{"t_s": 120.0, "text": SC, "type": "sc"}], [["像在陪主包唱难听歌", "就不想了"]])
    rac.apply(cues, found)
    assert cues[0]["text"] == "像在陪主包唱南町歌，\n就不想了（ 咋了？"
    assert [(c["written"], c["record_has"]) for c in found] == [("酮", "町")]


def test_without_hearing_the_record_s_sound_a_different_character_is_not_copied():
    cues = [cue("像在陪主包唱南酮歌，\n就不想了（")]
    assert rac.copies(cues, [{"t_s": 120.0, "text": SC, "type": "sc"}]) == []
    assert rac.copies(cues, [{"t_s": 120.0, "text": SC, "type": "sc"}], [["像在陪主包唱南酮歌"]]) == []


def test_she_reads_a_comment_back_in_her_own_words_and_that_stays():
    # 11-18 sweep over 34 lane clips: she changes the pronoun, a word or makes a joke on it while reading
    cases = [("其实你的ID也是小凑吗", "其实我的ID也是小凑吗（", "其实你的ID也是小凑吗"),
             ("冷知识：主播喜欢椰子鸡。", "冷知识，主包喜欢椰子鸡", "冷知识主播喜欢椰子鸡"),
             ("差点看成你吃土的祥子真可爱", "差点看成你吃土的样子真可爱", "差点看成你吃土的祥子真可爱")]
    for written, record, heard in cases:
        assert rac.copies([cue(written, 30.0, 33.0)], [{"t_s": 20.0, "text": record}], [[heard]]) == [], written


def test_her_own_reply_in_other_words_is_left_alone():
    cues = [cue("唱难听歌，你不知道", 144.3, 146.6), cue("好听的也要一起，难听的也要一起", 147.0, 150.0)]
    assert rac.copies(cues, [{"t_s": 120.0, "text": SC, "type": "sc"}]) == []


def test_a_comment_read_with_its_first_character_rewritten_is_copied_too():
    # 11-16: review rewrote the chat's 冲b币换电池 as 充
    cues = [cue("充b币换电池", 30.0, 32.0)]
    found = rac.copies(cues, [{"t_s": 20.0, "text": "冲b币换电池"}])
    assert [(c["written"], c["record_has"]) for c in found] == [("充", "冲")]


def test_a_word_of_her_own_inside_the_reading_does_not_hide_it():
    # 1677890_trim 11-18: she read the SC with 是 added; the trim's agent had no chat and wrote 猪屎
    sc = "那个切片本来想起标题是异食癖，想想攻击性太高了去群里征集，他们提的黑白小猪的猪食"
    cues = [cue("去群里征集，\n他们提的是黑白小猪的猪屎。", 5.5, 9.4)]
    found = rac.copies(cues, [{"t_s": -170.0, "text": sc, "type": "sc"}], [["他们提的是黑白小猪的猪食"]])
    assert [(c["written"], c["record_has"]) for c in found] == [("屎", "食")]


def test_only_records_she_can_be_reading_count():
    later = {"t_s": 33.0, "text": "冲b币换电池"}            # sent after the sentence
    too_early = {"t_s": 30.0 - 91, "text": "冲b币换电池"}     # a comment beyond its 90 s
    gift = {"t_s": 20.0, "text": "冲b币换电池", "type": "gift"}
    assert rac.copies([cue("充b币换电池", 30.0, 32.0)], [later, too_early, gift]) == []


def test_a_short_coincidence_with_a_long_record_does_not_count():
    long_record = "我觉得那个很好，但是今天先不说了，我们下次再聊吧"
    assert rac.copies([cue("我觉得这个很好", 30.0, 32.0)], [{"t_s": 20.0, "text": long_record}]) == []


def test_two_records_that_disagree_leave_the_character_as_written():
    rows = [{"t_s": 20.0, "text": "冲b币换电池"}, {"t_s": 21.0, "text": "宠b币换电池"}]
    assert rac.copies([cue("充b币换电池", 30.0, 32.0)], rows) == []


def test_settle_rewrites_the_decided_subtitles_and_records_it(tmp_path):
    (tmp_path / "subs").mkdir()
    (tmp_path / "danmaku").mkdir()
    (tmp_path / "subs/final.srt").write_text(st.format_blocks([cue("像在陪主包唱南酮歌，\n就不想了（")], labels=True),
                                             encoding="utf-8")
    (tmp_path / "danmaku/lines.json").write_text(json.dumps([{"t_s": 120.0, "text": SC, "type": "sc"}]),
                                                 encoding="utf-8")
    (tmp_path / "asr").mkdir()
    (tmp_path / "asr/bcut.srt").write_text(st.format_blocks([cue("像在陪主包唱难听歌", 139.0, 143.0)], labels=False),
                                           encoding="utf-8")
    process: list[str] = []
    rac.settle(tmp_path, process)
    assert "南町歌" in (tmp_path / "subs/final.srt").read_text(encoding="utf-8")
    assert "「酮」→「町」" in process[0]
    assert json.loads((tmp_path / "subs/read_aloud_copy.json").read_text(encoding="utf-8"))[0]["record_has"] == "町"


def test_a_near_sound_the_recognisers_heard_as_written_is_her_own_word():
    # 785950 (11-20): she kept saying 「李豆沙从未认证过」; a viewer punned 「李豆沙从未认真过」 just before.  zhen and
    # zheng are one sound only under the blur; both recognisers heard 认证, so the sentence stays as written.
    cues = [cue("李豆沙从未认证过", 138.4, 140.1)]
    assert rac.copies(cues, [{"t_s": 127.6, "text": "李豆沙从未认真过"}], [["牛仔从未认证过", "刘莎从未认证过"]]) == []


# ----- a reading is its own sentence (REQUIREMENTS §3 「念读…独占一cue」) -------------------------------------------
MAPO = {"t_s": 31.49, "text": "赶紧点个麻婆豆腐热饮"}      # 12-05 semantictalk_042750_937220_12052208, recording.xml 874.243 s
MAPO_LETTERS = {      # asr/bcut.json and asr/jianying.json over 58-61 s, as arrival.recognised_letters reads them
    "bcut": [["点", 58290, 58570], ["个", 58570, 58730], ["麻", 58770, 58970], ["婆", 59010, 59250], ["豆", 59250, 59450],
             ["腐", 59450, 59610], ["热", 59650, 59850], ["饮", 59850, 60050], ["不", 60050, 60250], ["要", 60290, 60810]],
    "jianying": [["点", 58280, 58480], ["个", 58560, 58720], ["麻", 58800, 58960], ["婆", 58960, 59120], ["豆", 59320, 59420],
                 ["腐", 59420, 59520], ["热", 59680, 59840], ["饮", 59840, 60000], ["不", 60120, 60540], ["要", 60540, 60960]]}


def _clip(tmp_path, cues, rows, heard=()):
    (tmp_path / "subs").mkdir()
    (tmp_path / "danmaku").mkdir()
    (tmp_path / "asr").mkdir()
    (tmp_path / "subs/final.srt").write_text(st.format_blocks(cues, labels=True), encoding="utf-8")
    (tmp_path / "danmaku/lines.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "asr/bcut.srt").write_text(st.format_blocks(list(heard), labels=False), encoding="utf-8")


def _final(tmp_path):
    return [(c["start_s"], c["end_s"], c["text"]) for c in st.parse_blocks((tmp_path / "subs/final.srt").read_text(encoding="utf-8"))]


def test_witness_the_comment_she_reads_and_her_answer_are_two_sentences(tmp_path):
    # 12-05 pkg/final.srt #18: the recogniser's one sentence was kept, and step 9 did not see it
    _clip(tmp_path, [cue("奖励你一瓶拿铁蛋白粉", 53.15, 56.47), cue("点个麻婆豆腐热饮。不要", 58.09, 61.01),
                     cue("我要喝那个", 62.13, 63.43)], [MAPO])
    process: list[str] = []
    rac.settle(tmp_path, process, lambda: MAPO_LETTERS)
    assert _final(tmp_path)[1:3] == [(58.09, 60.05, "点个麻婆豆腐热饮。"), (60.05, 61.01, "不要")]   # 不 at 60.05 s (BCUT)
    assert _final(tmp_path)[0][2] == "奖励你一瓶拿铁蛋白粉" and _final(tmp_path)[3][2] == "我要喝那个"
    assert "拆 1 句" in process[1] and "按字的时间" in process[1]
    made = json.loads((tmp_path / "subs/read_aloud_split.json").read_text(encoding="utf-8"))
    assert [(c["cue"], c["parts"], c["by"]) for c in made] == [(2, ["点个麻婆豆腐热饮。", "不要"], "letters")]


def test_witness_without_letter_times_is_cut_at_its_mark(tmp_path):
    _clip(tmp_path, [cue("点个麻婆豆腐热饮。不要", 58.09, 61.01)], [MAPO])
    rac.settle(tmp_path, [])
    assert _final(tmp_path) == [(58.09, 60.426, "点个麻婆豆腐热饮。"), (60.426, 61.01, "不要")]   # 8 of 10 letters


def test_witness_without_a_mark_is_cut_only_where_a_letter_time_says(tmp_path):
    # jianying's writing of the same sentence: no mark.  The reading ends on the comment's last letter, so the
    # recognised time of 不 cuts it; with no letter time it stays whole and PROCESS says why
    _clip(tmp_path, [cue("点个麻婆豆腐热饮不要", 58.09, 61.01)], [MAPO])
    process: list[str] = []
    rac.settle(tmp_path, process)
    assert _final(tmp_path) == [(58.09, 61.01, "点个麻婆豆腐热饮不要")]
    assert "没拆 1 句" in process[1]
    (tmp_path / "subs/final.srt").write_text(st.format_blocks([cue("点个麻婆豆腐热饮不要", 58.09, 61.01)], labels=True),
                                             encoding="utf-8")
    rac.settle(tmp_path, [], lambda: MAPO_LETTERS)
    assert _final(tmp_path) == [(58.09, 60.05, "点个麻婆豆腐热饮"), (60.05, 61.01, "不要")]


def test_unseen_member_a_comment_read_and_her_denial(tmp_path):
    # 11-21 semantictalk_0191160_1390360 #44, not looked at when the rule was written: the comment read out (two display
    # lines, one once cut off her denial), then 「我没有啊」; BCUT times 我 at 148.21 s
    letters = {"bcut": [[ch, a, b] for ch, a, b in (
        ("你", 146090, 146250), ("也", 146250, 146410), ("随", 146450, 146650), ("意", 146650, 146810), ("揣", 146810, 147010),
        ("测", 147010, 147290), ("直", 147290, 147450), ("播", 147450, 147610), ("间", 147610, 147810), ("人", 147810, 147850),
        ("的", 147850, 148010), ("兴", 148010, 148090), ("趣", 148090, 148210), ("我", 148210, 148330), ("没", 148330, 148450),
        ("有", 148450, 148650), ("啊", 148650, 148890))]}
    _clip(tmp_path, [cue("你也随意揣测直播间的\n人的性取向。我没有啊", 145.89, 149.09)],
          [{"t_s": 138.73, "text": "你也随意揣测直播间的人的性取向"}])
    rac.settle(tmp_path, [], lambda: letters)
    assert _final(tmp_path) == [(145.89, 148.21, "你也随意揣测直播间的人的性取向。"), (148.21, 149.09, "我没有啊")]


def test_her_own_two_sentences_are_not_cut(tmp_path):
    # control: nothing in the chat is read, and two answers in her own words to comments are hers alone
    rows = [MAPO, {"t_s": 80.0, "text": "APEX是你的吗"}, {"t_s": 85.0, "text": "给你买一瓶东方树叶"}]
    cues = [cue("我觉得东方树叶是好喝的。我要喝那个", 70.0, 74.0), cue("《APEX》是我的，有什么问题吗", 86.0, 89.0),
            cue("可以买一瓶东方树叶", 90.02, 91.34)]
    _clip(tmp_path, cues, rows, [cue("APEX是我的有什么问题吗", 86.0, 89.0)])
    process: list[str] = []
    rac.settle(tmp_path, process, lambda: MAPO_LETTERS)
    assert [t for _a, _b, t in _final(tmp_path)] == [c["text"] for c in cues]
    assert "拆 0 句" in process[1] or "没有念读" in process[1]


def test_a_false_start_of_the_reading_stays_with_it_and_a_title_keeps_its_marks():
    cases = [("奖励，奖励你一瓶拿铁蛋白粉", "奖励你一瓶拿铁蛋白粉", ["奖励，奖励你一瓶拿铁蛋白粉"]),
             ("白色，白色相册老师", "白色相册老师吗", ["白色，白色相册老师"]),
             ("好像确实是。对，《绯弹的亚里亚》。", "绯弹的亚里亚？", ["好像确实是。对，", "《绯弹的亚里亚》。"]),
             ("我觉得Do，Doro也很可爱", "[Doro_Doro]", ["我觉得Do，Doro也很可爱"])]     # a sticker is no message
    for text, record, parts in cases:
        out, _made = rac.own_sentences([cue(text, 30.0, 33.0)], [{"t_s": 25.0, "text": record}])
        assert [c["text"] for c in out] == parts, text
