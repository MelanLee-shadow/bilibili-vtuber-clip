"""The visual quote has its own source and never becomes a substitute subtitle."""

import json
from pathlib import Path

import pytest

from src.autoslice.manual_lane import reply_cards, reply_layout


TEXT = "续约了，这里是考点。"
ROW = {"type": "sc", "sender": "匿名测试员", "text": TEXT, "t_s": 1.5}
CUE = {"start_s": 5.0, "end_s": 7.0, "text": TEXT}
LEFT = [0.0, 0.1, 0.37, 0.6]
RIGHT = [0.63, 0.1, 1.0, 0.6]
CENTER = [0.32, 0.05, 0.68, 0.48]
ZONES = {"chat_roi": LEFT, "popup_rois": [LEFT, RIGHT], "person_rois": [[0.43, 0.15, 0.6, 0.76]]}


def _clip(tmp_path, rows, links=()):
    (tmp_path / "subs").mkdir(parents=True, exist_ok=True)
    (tmp_path / "danmaku").mkdir(exist_ok=True)
    (tmp_path / "subs/screen_layout.json").write_text(json.dumps({"available": True, "zones": ZONES}))
    (tmp_path / "danmaku/lines.json").write_text(json.dumps(rows))
    reply_cards.write_links(tmp_path, links)
    return tmp_path


def test_dynamic_placement_uses_all_frames_and_reserves_caption_area():
    assert reply_layout.position(ZONES)["side"] == "left"
    assert reply_layout.position(dict(ZONES, person_rois=[LEFT]))["side"] == "right"
    top = reply_layout.position(dict(ZONES, person_rois=[], popup_rois=[CENTER]))["box"]
    assert 0.31 < top[0] < 0.4 and top[3] <= 0.61
    assert reply_layout.position({}) is None  # no survey at all
    # A paired reply always gets a place (owner): when no free room is left, the card goes where it covers the least.
    for zones, off_limits in (
        (dict(ZONES, person_rois=[LEFT, RIGHT]), []),
        (dict(ZONES, chat_roi=None, popup_rois=[[0.0, 0.62, 1.0, 1.0]]), []),
        (dict(ZONES, chat_roi=[0.0, 0.62, 0.37, 0.95], popup_rois=[[0.0, 0.62, 1.0, 1.0]]), []),
        (dict(ZONES, person_rois=[LEFT], video_player={"video_box": RIGHT}), [RIGHT]),
    ):
        box = reply_layout.position(zones)["box"]
        assert box[3] <= 0.61 and not any(reply_layout._overlap(box, hard) for hard in off_limits)


def test_quote_across_cues_appears_once_and_keeps_the_source_punctuation(tmp_path):
    cues = [dict(CUE, text="续约了"), {"start_s": 7.0, "end_s": 8.2, "text": "这里是考点"}, CUE]
    cards = reply_cards.plan(_clip(tmp_path, [ROW]), cues)
    assert len(cards) == 1 and cards[0]["text"] == TEXT and cards[0]["start_ms"] == 5000
    assert cards[0]["end_ms"] >= 8200 and "匿名测试员" not in str(cards)
    assert not reply_cards.plan(tmp_path, [dict(CUE, speaker="嘉宾")])


def test_reply_without_repeating_needs_real_lookup_and_unchanged_answer(tmp_path):
    cue = dict(CUE, id=1, text="对啊，终于放心啦。")
    ref = {"t_s": 1.5, "text": TEXT}
    answer = dict(id="d001", final_text=cue["text"], confidence="高", reply_to=ref, state="KEEP")
    event = dict(event="tool_result", request={"tool": "danmaku"}, result={"rows": [ROW]})
    assert not reply_cards.agent_links([answer], [cue], [])
    assert not reply_cards.agent_links([dict(answer, confidence="低")], [cue], [event])
    links = reply_cards.agent_links([answer], [cue], [event])
    clip = _clip(tmp_path, [ROW], links)
    assert reply_cards.plan(clip, [cue])[0]["text"] == TEXT
    assert not reply_cards.plan(clip, [dict(cue, text="我想去吃饭了")])
    assert not reply_cards.plan(_clip(tmp_path, [dict(ROW, t_s=2)], links), [cue])


@pytest.mark.parametrize(
    "row",
    [
        dict(ROW, t_s=5),
        dict(ROW, t_s=5.2, clock="screen"),
        dict(ROW, type="gift"),
        dict(ROW, text=TEXT + "@观众"),
        dict(ROW, text=TEXT + r"{\pos(0,0)}"),
        dict(ROW, text="匿名测试员：" + TEXT),
        dict(ROW, t_s="broken"),
    ],
)
def test_never_display_untrusted_or_late_rows(tmp_path, row):
    assert not reply_cards.plan(_clip(tmp_path, [row]), [CUE])


def test_screen_clock_and_conflicts(tmp_path):
    row = dict(ROW, clock="screen", t_s=5.0, type="danmaku")
    assert reply_cards.plan(_clip(tmp_path, [row]), [CUE])[0]["type"] == "danmaku"
    assert not reply_cards.plan(_clip(tmp_path, [row, ROW]), [CUE])


def test_no_guess_from_substrings_spam_or_next_cue(tmp_path):
    clip = _clip(tmp_path, [ROW])
    assert not reply_cards.plan(clip, [dict(CUE, text="不是说" + TEXT)])
    assert not reply_cards.plan(clip, [dict(CUE, text="嗯"), dict(CUE, start_s=7, end_s=8, speaker="嘉宾")])
    spam = "哈哈哈哈哈哈哈"
    assert not reply_cards.plan(_clip(clip, [dict(ROW, text=spam)]), [dict(CUE, text=spam)])


def test_step_five_transports_only_the_anonymous_card_and_preserves_the_srt(tmp_path):
    from fakes import FakeCpa, FakeRemote, make_ctx
    from src.autoslice.manual_lane.adapters import RemoteResult
    from src.autoslice.manual_lane.step5_burn import step5_burn

    def run(name, body, remote):
        remote.files["/r/clip/burn/intro_result.json"] = json.dumps(
            {"status": "PREPENDED", "intro_id": "A", "intro_offset_ms": 1000}
        ).encode()
        return RemoteResult(0, "", "")

    remote = FakeRemote(on_script=run)
    ctx = make_ctx(tmp_path, remote=remote, cpa=FakeCpa([]))
    _clip(ctx.clip_dir, [ROW])
    srt = ctx.clip_dir / "speaker/speaker.srt"
    srt.parent.mkdir(exist_ok=True)
    srt.write_text(f"1\n00:00:05,000 --> 00:00:07,000\n{TEXT}\n")
    assert step5_burn(ctx).ok
    metadata = json.loads(remote.files["/r/clip/burn/speaker.persons.json"])
    assert metadata["reply_cards"][0]["text"] == TEXT
    assert "匿名测试员" not in str(metadata)
    assert remote.files["/r/clip/burn/speaker.srt"] == srt.read_bytes()
    _clip(ctx.clip_dir, [])
    assert step5_burn(ctx).ok
    assert "speaker.persons.json" not in remote.scripts[-1][1]


def test_agent_marks_in_its_normal_final_answer_without_rendering(tmp_path, monkeypatch):
    from agent_fakes import AgentCpa
    from test_step3_cpa_agent import context, row
    from src.autoslice.manual_lane import playbook_evidence, step3_subtitles

    source = dict(ROW, t_s=-5)
    decisions = row("当然是真的")
    decisions[0]["reply_to"] = {"t_s": -5, "text": TEXT}
    cpa = AgentCpa(decisions, tools=[{"tool": "danmaku", "start": -10, "end": 1}])
    ctx = context(tmp_path, monkeypatch, cpa)
    monkeypatch.setattr(playbook_evidence, "danmaku_evidence", lambda *_: ([source], []))
    assert step3_subtitles._step3_body(ctx).ok
    markers = json.loads((ctx.clip_dir / reply_cards.LINKS).read_text())
    assert markers[0]["text"] == TEXT
    assert "当然是真的" in (ctx.clip_dir / "subs/final.srt").read_text()
    assert TEXT not in (ctx.clip_dir / "subs/final.srt").read_text()
    assert not (ctx.clip_dir / "burn/final.ass").exists()


def test_independent_drafts_cannot_borrow_another_writers_lookup(tmp_path):
    from types import SimpleNamespace

    cue = dict(CUE, id=1, text="真的呀")
    answer = dict(id="d001", final_text=cue["text"], confidence="高")
    other = dict(ROW, t_s=1, text="听说明天休息？")

    def draft(seen, claimed):
        event = dict(event="tool_result", request={"tool": "danmaku"}, result=[seen])
        return SimpleNamespace(trace={"events": [event]}), [dict(answer, reply_to=claimed)]

    def cards(*drafts):
        links = reply_cards.agreed_links([answer], [cue], drafts)
        return reply_cards.plan(_clip(tmp_path, [ROW, other], links), [cue])

    assert not cards(draft(other, ROW), draft(ROW, other))
    assert not cards(draft(other, other), draft(ROW, ROW))
    assert cards(draft(other, None), draft(ROW, ROW), draft(ROW, ROW))[0]["text"] == TEXT


def test_three_column_and_stacked_sidebar_layouts_carve_person_clock_and_sc_obstacles(tmp_path):
    three_col_zones = {
        "chat_roi": [0.034, 0.203, 0.258, 0.863],
        "person_rois": [[0.274, 0.0, 0.758, 1.0]],
        "popup_rois": [[0.033, 0.207, 0.28, 0.856], [0.745, 0.026, 0.998, 0.856]],
        "sc_roi": [0.747, 0.026, 0.998, 0.612],
        "ignore_rois": [
            [0.0, 0.048, 0.09, 0.205],
            [0.007, 0.859, 0.299, 0.93],
            [0.752, 0.734, 0.998, 0.995],
        ],
    }
    placed = reply_layout.position(three_col_zones)
    assert placed is not None and placed["side"] == "left"
    box = placed["box"]
    assert box[0] >= 0.02 and box[1] >= 0.215 and box[2] <= 0.264 and box[3] <= 0.61
    for obstacle in [*three_col_zones["person_rois"], *three_col_zones["ignore_rois"], three_col_zones["sc_roi"]]:
        assert not reply_layout._overlap(box, obstacle)

    # Mirrored three-column layout (left pinned SC, center person, right scrolling chat + top-right clock)
    mirrored = {
        "chat_roi": [0.742, 0.19, 0.966, 0.86],
        "person_rois": [[0.242, 0.0, 0.726, 1.0]],
        "popup_rois": [[0.01, 0.03, 0.255, 0.85], [0.72, 0.14, 0.97, 0.86]],
        "sc_roi": [0.01, 0.03, 0.253, 0.61],
        "ignore_rois": [[0.88, 0.02, 0.99, 0.16]],
    }
    right_placed = reply_layout.position(mirrored)
    assert right_placed is not None and right_placed["side"] == "right"
    rbox = right_placed["box"]
    for obstacle in [*mirrored["person_rois"], *mirrored["ignore_rois"], mirrored["sc_roi"]]:
        assert not reply_layout._overlap(rbox, obstacle)

    # Stacked top-SC above scrolling chat in the same right column
    stacked_sc = {
        "chat_roi": [0.69, 0.16, 0.94, 0.85],
        "person_rois": [[0.04, 0.03, 0.62, 0.97]],
        "popup_rois": [[0.68, 0.08, 0.95, 0.85]],
        "sc_roi": [0.69, 0.09, 0.92, 0.155],
        "ignore_rois": [[0.70, 0.0, 0.95, 0.07]],
    }
    below_sc = reply_layout.position(stacked_sc)
    assert below_sc is not None and below_sc["side"] == "right"
    assert not reply_layout._overlap(below_sc["box"], stacked_sc["sc_roi"])

    # When left scrolling chat is unobstructed, a blocked right-only popup guess still lands in left chat
    misguided_right_popup = dict(three_col_zones, popup_rois=[[0.745, 0.026, 0.998, 0.856]])
    rescued = reply_layout.position(misguided_right_popup)
    assert rescued is not None and rescued["side"] == "left"
    for obstacle in [*three_col_zones["person_rois"], *three_col_zones["ignore_rois"], three_col_zones["sc_roi"]]:
        assert not reply_layout._overlap(rescued["box"], obstacle)

    # When only pinned SC and person occupy the stage (no scrolling chat sidebar), the card still never covers the SC text
    only_sc_left = dict(three_col_zones, chat_roi=None, popup_rois=[[0.745, 0.026, 0.998, 0.856]])
    assert not reply_layout._overlap(reply_layout.position(only_sc_left)["box"], only_sc_left["sc_roi"])

    # End-to-end card plan on the three-column layout (matched vs unmatched cues)
    quote = "今天窗台上多了一盆绿萝"
    rows = [{"t_s": 52.7, "end_t_s": 58.7, "text": quote, "clock": "screen", "source": "screen_ocr", "sender": "观众甲"}]
    links = [
        {"t_s": 52.7, "text": quote, "spoken": quote, "start_s": 54.96, "end_s": 57.18},
        {"t_s": 52.7, "text": quote, "spoken": "真好看呀", "start_s": 57.18, "end_s": 58.36},
    ]
    clip = _clip(tmp_path, rows, links)
    (clip / "subs/screen_layout.json").write_text(json.dumps({"available": True, "zones": three_col_zones}))
    cues = [
        {"start_s": 51.71, "end_s": 54.29, "text": "先看看这边吧"},
        {"start_s": 54.96, "end_s": 57.18, "text": quote},
        {"start_s": 57.18, "end_s": 58.36, "text": "真好看呀"},
    ]
    planned = reply_cards.plan(clip, cues)
    assert len(planned) == 1
    assert planned[0]["text"] == quote and planned[0]["type"] == "danmaku"
    assert planned[0]["start_ms"] == 54960 and planned[0]["end_ms"] == 58180
    assert "观众甲" not in str(planned)
    assert reply_cards.plan(clip, [cues[0]]) == []


def test_short_native_danmaku_and_long_screen_sc_both_render_without_dedup_collision(tmp_path):
    from src.autoslice.manual_lane.reply_popup_ass import append_popups
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location('_trpa', Path(__file__).resolve().parents[1] / 'test_reply_popup_ass.py')
    _mod = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    FONT, _subtitle = _mod.FONT, _mod._subtitle

    short_plain = {"t_s": 14.31, "text": "就要团子"}
    long_sc_text = "就要团子" * 10
    long_sc = {
        "t_s": 53.0,
        "end_t_s": 59.0,
        "type": "sc",
        "clock": "screen",
        "source": "screen_ocr",
        "sender": "松果邮差",
        "text": long_sc_text,
    }
    cues = [
        {"id": 8, "start_s": 22.12, "end_s": 23.38, "text": "团子，团子"},
        {"id": 20, "start_s": 59.09, "end_s": 63.53, "text": "就要团子，就要团子！就要团子，就要团子，嗯，团子"},
    ]
    answers = [
        dict(id="d008", final_text=cues[0]["text"], confidence="高", reply_to={"t_s": 14.31, "text": "就要团子"}, state="KEEP"),
    ]
    events = [dict(event="tool_result", request={"tool": "danmaku"}, result={"rows": [short_plain, long_sc]})]
    links = reply_cards.agent_links(answers, cues, events)
    assert len(links) == 1 and links[0]["t_s"] == short_plain["t_s"]

    zones = {
        "chat_roi": [0.099, 0.148, 0.304, 0.692],
        "person_rois": [[0.443, 0.075, 0.802, 0.944]],
        "popup_rois": [[0.095, 0.146, 0.432, 0.516]],
        "sc_roi": None,
        "ignore_rois": [[0.017, 0.028, 0.205, 0.092]],
    }
    clip = _clip(tmp_path, [short_plain, long_sc], links)
    (clip / "subs/screen_layout.json").write_text(json.dumps({"available": True, "zones": zones}))
    cards = reply_cards.plan(clip, cues)
    assert [c["type"] for c in cards] == ["danmaku", "sc"]
    assert [c["text"] for c in cards] == ["就要团子", long_sc_text]
    assert "松果邮差" not in json.dumps(cards, ensure_ascii=False)

    visual_ass = append_popups(_subtitle(), cards, FONT)
    popup_lines = [ln for ln in visual_ass.splitlines() if ",ReplyPopup," in ln]
    assert any("}弹幕" in ln for ln in popup_lines) and any("}醒目留言" in ln for ln in popup_lines)
    assert "就要团子" in visual_ass and "松果邮差" not in visual_ass
    sc_body = "".join(
        ln.split("}", 1)[-1]
        for ln in popup_lines
        if "0:00:59.09" in ln and r"\p1" not in ln and not ln.endswith("}醒目留言")
    )
    assert sc_body == long_sc_text


@pytest.mark.parametrize("phrase", ["好", "再来", "再来点", "哈哈哈哈", "是的没错", "嗯啊哦呀", "1234"])
def test_partial_repeats_ignore_short_words_and_assent(tmp_path, phrase):
    row = dict(ROW, text=phrase * 8)
    assert not reply_cards.plan(_clip(tmp_path, [row]), [dict(CUE, text=phrase * 3)])


def test_partial_repeats_require_unique_recent_sc_and_continuous_whole_phrases(tmp_path):
    phrase = "再唱一首"
    cue = dict(CUE, start_s=30, end_s=33, text=phrase * 3)
    sc = dict(ROW, t_s=26, text=(phrase + "！") * 8)
    screen = dict(sc, clock="screen", t_s=5, end_t_s=29)
    assert reply_cards.plan(_clip(tmp_path, [sc]), [cue])[0]["text"] == sc["text"]
    assert reply_cards.plan(_clip(tmp_path, [screen]), [cue])[0]["text"] == screen["text"]
    for rows in (
        [dict(sc, type="danmaku")], [dict(sc, t_s=1)], [dict(sc, t_s=29.9)],
        [dict(screen, end_t_s=24)], [dict(screen, t_s=31, end_t_s=34)],
        [dict(screen, text=phrase * 8 + "吧")], [screen, dict(sc, text=phrase * 7)],
        [screen, {"t_s": 23, "text": phrase}], [screen, dict(sc, sender="另一人")],
    ):
        assert not reply_cards.plan(_clip(tmp_path, rows), [cue])
    for spoken in (phrase * 2, phrase * 2 + "然后" + phrase, phrase * 3 + "别发了"):
        assert not reply_cards.plan(_clip(tmp_path, [screen]), [dict(cue, text=spoken)])
    explicit = dict(t_s=23, text="换个话题吧", spoken=cue["text"], start_s=30, end_s=33)
    plain = {"t_s": 23, "text": explicit["text"]}
    assert reply_cards.plan(_clip(tmp_path, [screen, plain], [explicit]), [cue])[0]["text"] == plain["text"]


def test_chat_sidebar_priority_and_utterance_matching_across_goldfish_layouts(tmp_path):
    from types import SimpleNamespace
    from src.autoslice.manual_lane.reply_popup_ass import append_popups
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location('_trpa', Path(__file__).resolve().parents[1] / 'test_reply_popup_ass.py')
    _mod = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    FONT, _subtitle = _mod.FONT, _mod._subtitle

    # 1. Narrow inner-text chat_roi (width 0.198) + unusable far-right curtain popup_rois (Miting 1215 failure mode)
    miting_zones = {
        "chat_roi": [0.103, 0.15, 0.301, 0.69],
        "person_rois": [[0.444, 0.074, 0.805, 0.945]],
        "popup_rois": [[0.799, 0.085, 1.0, 0.65]],
        "sc_roi": None,
        "ignore_rois": [[0.015, 0.034, 0.207, 0.098]],
    }
    m_pos = reply_layout.position(miting_zones)
    assert m_pos is not None and m_pos["side"] == "left"
    assert not reply_layout._overlap(m_pos["box"], miting_zones["person_rois"][0])
    assert not reply_layout._overlap(m_pos["box"], miting_zones["ignore_rois"][0])

    # 2. Left chat column sandwiched between top-left watermark (y1=0.192) and mid-left pinned SC (y0=0.45) (Pako 1215 failure mode)
    pako_zones = {
        "chat_roi": [0.108, 0.278, 0.364, 0.906],
        "person_rois": [[0.237, 0.0, 0.904, 0.917]],
        "popup_rois": [[0.025, 0.19, 0.28, 0.45], [0.02, 0.575, 0.225, 0.84]],
        "sc_roi": [0.11, 0.45, 0.36, 0.57],
        "ignore_rois": [[0.02, 0.03, 0.125, 0.192]],
    }
    p_pos = reply_layout.position(pako_zones)
    assert p_pos is not None and p_pos["side"] == "left"
    assert not reply_layout._overlap(p_pos["box"], pako_zones["sc_roi"])
    assert not reply_layout._overlap(p_pos["box"], pako_zones["ignore_rois"][0])

    # Both danmaku and SC headers render inside both rescued boxes
    for pos in (m_pos, p_pos):
        for kind, msg in (("danmaku", "什么，有美团码了吗"), ("sc", "主要你这套衣服不是跟唱歌不共存吗")):
            ass_out = append_popups(
                _subtitle(),
                [{"start_ms": 13190, "end_ms": 17190, "type": kind, "text": msg, **pos}],
                FONT,
            )
            body = "".join(
                ln.split("}", 1)[-1]
                for ln in ass_out.splitlines()
                if ",ReplyPopup," in ln and r"\p1" not in ln and not ln.endswith("}弹幕") and not ln.endswith("}醒目留言")
            )
            assert body == msg

    # 3. Utterance matching survives Step 3 stutter vote difference, Step 9 edge filler addition, 1-char homophone polish, and clause splitting
    bcut = [{"id": 1, "start_s": 13.19, "end_s": 15.15}, {"id": 2, "start_s": 59.09, "end_s": 63.53}]
    voted = [
        {"id": "d001", "final_text": "可，可以跟唱歌共存啊", "confidence": "高", "state": "KEEP"},
        {"id": "d002", "final_text": "就要企鹅，就要企鹅，就要企鹅，就要企鹅，嗯，企鹅。", "confidence": "高", "state": "KEEP"},
    ]
    r1 = {"t_s": 0.48, "text": "主要你这套衣服不是跟唱歌不共存吗"}
    r2 = {"t_s": 52.7, "text": "就要企鹅，就要企鹅"}
    ev = [{"event": "tool_result", "request": {"tool": "danmaku"}, "result": [r1, r2]}]
    draft = (
        SimpleNamespace(trace={"events": ev}),
        [
            {"id": "d001", "final_text": "可以跟唱歌共存啊", "confidence": "高", "state": "KEEP", "reply_to": r1},
            {"id": "d002", "final_text": voted[1]["final_text"], "confidence": "高", "state": "KEEP", "reply_to": r2},
        ],
    )
    links = reply_cards.agreed_links(voted, bcut, [draft])
    assert len(links) == 2

    clip = _clip(tmp_path, [r1, r2], links)
    (clip / "subs/screen_layout.json").write_text(json.dumps({"available": True, "zones": miting_zones}), encoding="utf-8")
    # Step 9 splits d001 into an unrelated filler cue + the reply clause, and appends trailing "嗯。" to d002
    final_cues = [
        {"start_s": 13.19, "end_s": 13.80, "text": "先等一下"},
        {"start_s": 13.80, "end_s": 15.15, "text": "可以跟唱歌共存啊"},
        {"start_s": 59.09, "end_s": 63.53, "text": "就要企鹅，就要企鹅，就要企鹅，就要企鹅，嗯，企鹅。嗯。"},
    ]
    planned = reply_cards.plan(clip, final_cues)
    assert [c["text"] for c in planned] == [r1["text"], r2["text"]]
    assert planned[0]["start_ms"] == 13800  # triggers on the reply clause, NOT on "先等一下"
    assert planned[1]["start_ms"] == 59090


def test_carry_trim_context_rebases_screen_ocr_chat_and_layout(tmp_path):
    import json
    from src.autoslice.manual_lane import reply_cards

    src = tmp_path / "orig"
    push = tmp_path / "push"
    dst = tmp_path / "trimmed"
    (src / "subs").mkdir(parents=True)
    (src / "danmaku").mkdir(parents=True)
    layout_doc = {
        "available": True,
        "zones": {
            "chat_roi": [0.026, 0.205, 0.257, 0.849],
            "person_rois": [[0.28, 0.0, 0.875, 1.0]],
            "popup_rois": [[0.028, 0.211, 0.255, 0.844]],
            "sc_roi": [0.749, 0.0, 1.0, 0.301],
        },
    }
    (src / "subs/screen_layout.json").write_text(json.dumps(layout_doc), encoding="utf-8")
    (src / "danmaku/lines.json").write_text(
        json.dumps([
            {"t_s": -5.0, "type": "sc", "text": "开场前的醒目留言"},
            {"t_s": 50.0, "text": "被剪掉中段里的弹幕"},
            {"t_s": 100.7, "end_t_s": 108.7, "source": "screen_ocr", "text": "还有动态版"},
        ]),
        encoding="utf-8",
    )
    reply_cards.write_links(src, [
        {"t_s": -5.0, "text": "开场前的醒目留言", "spoken": "谢谢你的SC", "start_s": 2.0, "end_s": 5.0},
        {"t_s": 100.7, "text": "还有动态版", "spoken": "我看看。还有动态版", "start_s": 99.7, "end_s": 101.7},
    ])
    windows = [(0.0, 40.0), (48.44, 150.0)]
    # wait: windows in carry_trim are on source clip clock: [(0.0, 40.0), (48.44, 160.0)] -> let's use [(0.0, 40.0), (48.44, 160.0)]
    windows = [(0.0, 40.0), (48.44, 160.0)]
    reply_cards.carry_trim(src, push, windows, offset=0.0)
    reply_cards.carry_trim_context(src, dst, windows, offset=0.0)
    # Copy pushed links into dst/subs/reply_links.json as step_import does
    (dst / "subs/reply_links.json").write_bytes((push / "subs/reply_links.json").read_bytes())

    cards = reply_cards.plan(
        dst,
        [
            {"start_s": 2.0, "end_s": 5.0, "speaker": "李豆沙", "text": "谢谢你的SC"},
            {"start_s": 91.26, "end_s": 93.26, "speaker": "李豆沙", "text": "我看看。还有动态版？"},
        ],
    )
    assert [c["text"] for c in cards] == ["开场前的醒目留言", "还有动态版"]


def test_split_short_clause_disambiguation_and_two_writer_consensus(tmp_path):
    from types import SimpleNamespace

    # 1. A5 real failure: two links recorded on unsplit d028 [58.02, 61.34], then own_sentences splits out 3-char "大刀肉"
    rows = [
        {"t_s": 48.08, "text": "大刀肉"},
        {"t_s": 52.91, "text": "从小就不吃辣条"},
    ]
    combined = "大刀肉。\n从小就……还有从小就不吃辣条的。"
    links = [
        {"t_s": 48.08, "text": "大刀肉", "spoken": combined, "start_s": 58.02, "end_s": 61.34},
        {"t_s": 52.91, "text": "从小就不吃辣条", "spoken": combined, "start_s": 58.02, "end_s": 61.34},
    ]
    clip = _clip(tmp_path / "a5", rows, links)
    split_cues = [
        {"start_s": 58.02, "end_s": 60.18, "text": "大刀肉。 从小就……还有"},
        {"start_s": 60.18, "end_s": 61.34, "text": "从小就不吃辣条的。"},
    ]
    cards = reply_cards.plan(clip, split_cues)
    assert [c["text"] for c in cards] == ["大刀肉", "从小就不吃辣条"]

    # 2. B05 real failure: low-confidence prefix cue where 2+ writers agree on the same danmaku reply_to
    bcut = [{"id": 16, "start_s": 42.94, "end_s": 44.54}]
    voted = [{"id": "d016", "final_text": "和我说，点歌 ヒバリ", "confidence": "低", "state": "FIT_CONTEXT"}]
    dm_row = {"t_s": 30.69, "text": "点歌 ヒバリ"}
    dm_ev = [{"event": "tool_result", "request": {"tool": "danmaku"}, "result": [dm_row]}]
    d1 = (SimpleNamespace(trace={"events": dm_ev}), [{"id": "d016", "final_text": "和我说，点歌 ヒバリ", "confidence": "高", "reply_to": dm_row}])
    d2 = (SimpleNamespace(trace={"events": dm_ev}), [{"id": "d016", "final_text": "课文说，点歌 ヒバリ", "confidence": "低", "reply_to": dm_row}])
    agreed = reply_cards.agreed_links(voted, bcut, [d1, d2])
    assert len(agreed) == 1 and agreed[0]["text"] == "点歌 ヒバリ"

    # 3. A2 real failure: screen OCR truncated a 3-line bubble, 2 writers independently inspected frame and agreed on reply_to
    clip_a2 = _clip(tmp_path / "a2", [{"t_s": 126.2, "text": "理，降本增笑", "clock": "screen", "source": "screen_ocr"}])
    bcut_a2 = [{"id": 45, "start_s": 130.55, "end_s": 134.07}]
    voted_a2 = [{"id": "d045", "final_text": "本来就是需要人工核实一下的付费内容，", "confidence": "高", "state": "KEEP"}]
    full_quote = {"t_s": 126.2, "text": "本来就是需要人工核实一下的付费内容，阿B希望能线上自动处理，降本增笑"}
    fr_ev = [{"event": "tool_result", "request": {"tool": "frame"}, "result": {"frames": [{"t": 127.4, "attached_to_agent": True}]}}]
    w1 = (SimpleNamespace(ctx=SimpleNamespace(clip_dir=clip_a2), bcut=bcut_a2, trace={"events": fr_ev}),
          [{"id": "d045", "final_text": voted_a2[0]["final_text"], "confidence": "高", "reply_to": full_quote}])
    w2 = (SimpleNamespace(ctx=SimpleNamespace(clip_dir=clip_a2), bcut=bcut_a2, trace={"events": fr_ev}),
          [{"id": "d045", "final_text": voted_a2[0]["final_text"], "confidence": "高", "reply_to": full_quote}])
    reply_cards.save_agreed(w1[0], voted_a2, [w1, w2])
    cards_a2 = reply_cards.plan(clip_a2, [dict(bcut_a2[0], text=voted_a2[0]["final_text"])])
    clip_b01 = _clip(tmp_path / "b01", [{"t_s": 97.18, "text": "为什么能大一圈不能踢一脚"}])
    assert len(reply_cards.plan(clip_b01, [{"start_s": 122.07, "end_s": 125.0, "text": "为什么能大一圈但不能踢一脚"}])) == 1
    assert len(cards_a2) == 1 and cards_a2[0]["text"] == full_quote["text"]


def test_same_session_queued_sc_beyond_fifteen_minutes_keeps_card_without_matching_short_or_danmaku(tmp_path):
    queued_text = "众所周知，三人组是甲乙丙，以及宠物位丁"
    queued_sc = {"t_s": -2433.5, "type": "sc", "sender": "匿名观众", "text": queued_text}
    cue_read = {"start_s": 0.0, "end_s": 5.5, "text": queued_text}

    # 1. Explicit Step-3 reply_links binding on a 40.5-min earlier session SC (both reply and verbatim readout)
    reply_cue = {"start_s": 5.5, "end_s": 8.0, "text": "对呀，一直都是这个固定阵容"}
    explicit_link = [
        {"t_s": -2433.5, "text": queued_text, "spoken": reply_cue["text"], "start_s": 5.5, "end_s": 8.0}
    ]
    linked_cards = reply_cards.plan(_clip(tmp_path / "explicit_sc", [queued_sc], explicit_link), [reply_cue])
    assert len(linked_cards) == 1
    assert linked_cards[0]["type"] == "sc" and linked_cards[0]["text"] == queued_text
    assert "匿名观众" not in json.dumps(linked_cards, ensure_ascii=False)

    # 2. Unlinked >=6-char verbatim readout of a 40.5-min earlier session SC
    verbatim_cards = reply_cards.plan(_clip(tmp_path / "verbatim_sc", [queued_sc]), [cue_read])
    assert len(verbatim_cards) == 1
    assert verbatim_cards[0]["type"] == "sc" and verbatim_cards[0]["text"] == queued_text

    # 3. Short 3-char unlinked SC from 40.5 min earlier is NOT matched; explicit link on short SC still works
    short_sc = {"t_s": -2433.5, "type": "sc", "sender": "匿名观众", "text": "晚安啦"}
    short_cue = {"start_s": 0.0, "end_s": 2.2, "text": "晚安啦"}
    assert reply_cards.plan(_clip(tmp_path / "short_unlinked_sc", [short_sc]), [short_cue]) == []
    short_link = [{"t_s": -2433.5, "text": "晚安啦", "spoken": "晚安啦", "start_s": 0.0, "end_s": 2.2}]
    assert reply_cards.plan(_clip(tmp_path / "short_linked_sc", [short_sc], short_link), [short_cue])[0]["type"] == "sc"

    # 4. Ordinary danmaku or screen-clock row at t_s = -2433.5, or future SC, is NEVER matched
    old_danmaku = {"t_s": -2433.5, "type": "danmaku", "sender": "匿名观众", "text": queued_text}
    assert reply_cards.plan(_clip(tmp_path / "old_dm", [old_danmaku]), [cue_read]) == []
    assert reply_cards.plan(_clip(tmp_path / "old_dm_linked", [old_danmaku], explicit_link), [reply_cue]) == []
    old_screen_sc = dict(queued_sc, clock="screen", end_t_s=-2420.0)
    assert reply_cards.plan(_clip(tmp_path / "old_screen_sc", [old_screen_sc]), [cue_read]) == []
    future_sc = dict(queued_sc, t_s=10.0)
    assert reply_cards.plan(_clip(tmp_path / "future_sc", [future_sc]), [cue_read]) == []


def test_stacked_right_sidebar_chat_above_corner_avatar_in_watched_video_layout(tmp_path):
    watched_zones = {
        "chat_roi": [0.795, 0.216, 0.986, 0.574],
        "person_rois": [[0.77, 0.598, 0.984, 1.0]],
        "video_player": {"video_box": [0.05, 0.197, 0.758, 0.894]},
        "popup_rois": [[0.782, 0.125, 1.0, 0.601]],
        "ignore_rois": [[0.808, 0.146, 0.984, 0.235], [0.804, 0.518, 0.854, 0.568]],
    }
    for ceiling in (0.61, 0.54):
        placed = reply_layout.position(watched_zones, ceiling=ceiling)
        assert placed is not None and placed["side"] == "right"
        box = placed["box"]
        assert box[2] - box[0] >= 0.20 and box[3] - box[1] >= 0.215 and box[3] <= ceiling
        for obstacle in [
            watched_zones["video_player"]["video_box"],
            *watched_zones["person_rois"],
            *watched_zones["ignore_rois"],
        ]:
            assert not reply_layout._overlap(box, obstacle)

    clip = _clip(tmp_path / "watched_stacked", [ROW])
    (clip / "subs/screen_layout.json").write_text(
        json.dumps({"available": True, "zones": watched_zones}), encoding="utf-8"
    )
    cards = reply_cards.plan(clip, [CUE, {"start_s": 8.0, "end_s": 10.0, "speaker": "视频", "text": "画外音"}])
    assert len(cards) == 1 and cards[0]["side"] == "right" and cards[0]["text"] == TEXT
