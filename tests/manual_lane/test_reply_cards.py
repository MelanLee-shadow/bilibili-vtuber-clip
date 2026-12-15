"""The visual quote has its own source and never becomes a substitute subtitle."""

import json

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
    for zones in (
        {},
        dict(ZONES, person_rois=[LEFT, RIGHT]),
        dict(ZONES, popup_rois=[[0.0, 0.62, 1.0, 1.0]]),
        dict(ZONES, person_rois=[LEFT], video_player={"video_box": RIGHT}),
    ):
        assert reply_layout.position(zones) is None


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

    # When only pinned SC and person occupy the stage, never place a card over SC or person
    only_sc_left = dict(three_col_zones, popup_rois=[[0.745, 0.026, 0.998, 0.856]])
    assert reply_layout.position(only_sc_left) is None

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
