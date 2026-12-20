"""A viewer quote the host answered gets its card; a card that is not drawn is said so, with the reason (
「安晚被冷暴力了」 was paired and read aloud, and the clip burned without any card and without a word about it)."""

import json
from pathlib import Path

import pytest

from src.autoslice.manual_lane import reply_cards, reply_layout
from src.autoslice.manual_lane import reply_popup_ass
from src.autoslice.manual_lane.reply_popup_ass import append_popups

# What the renderer needs of a surveyed rectangle: 280 px of text plus the tail, the slide and the margin, in 1920 px.
NEEDED_W = (280 + 30 + 18 + 34) / 1920
FONT = Path(__file__).resolve().parents[2] / "assets/manual_lane/fonts/ResourceHanRoundedCN-Heavy.ttf"
BASE_ASS = "[Script Info]\nPlayResX: 1920\nPlayResY: 1080\n\n[V4+ Styles]\nStyle: Default,x\n\n[Events]\nDialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,x\n"

# Real surveys of (zones as the survey wrote them; the ignore list without its repeats).
CLOSE_UP_1271350 = {
    "chat_roi": [0.028, 0.274, 0.129, 0.657],
    "person_rois": [[0.113, 0.0, 0.849, 1.0]],
    "popup_rois": [[0.0, 0.248, 0.202, 0.669]],
    "sc_roi": None,
    "ignore_rois": [[0.868, 0.118, 0.973, 0.361], [0.0, 0.957, 0.268, 1.0], [0.589, 0.957, 0.901, 1.0], [0.901, 0.834, 0.998, 0.996],
                    [0.863, 0.108, 0.946, 0.158], [0.025, 0.453, 0.075, 0.503], [0.927, 0.944, 0.982, 0.994]],
}
CLOSE_UP_848140 = {
    "chat_roi": [0.027, 0.274, 0.209, 0.659],
    "person_rois": [[0.098, 0.0, 0.91, 1.0]],
    "popup_rois": [[0.006, 0.252, 0.217, 0.68]],
    "sc_roi": None,
    "ignore_rois": [[0.0, 0.958, 0.268, 1.0], [0.606, 0.96, 0.903, 1.0], [0.9, 0.836, 0.998, 0.996], [0.869, 0.149, 0.971, 0.36],
                    [0.862, 0.139, 0.946, 0.189], [0.927, 0.944, 0.982, 0.994]],
}
CLOSE_UP_508510 = {
    "chat_roi": [0.018, 0.303, 0.148, 0.698],
    "person_rois": [[0.13, 0.0, 0.82, 1.0]],
    "popup_rois": [[0.008, 0.305, 0.21, 0.69], [0.795, 0.58, 0.998, 0.825]],
    "sc_roi": None,
    "ignore_rois": [[0.0, 0.0, 0.336, 0.056], [0.008, 0.059, 0.123, 0.283], [0.872, 0.184, 0.993, 0.234], [0.0, 0.961, 0.26, 1.0],
                    [0.899, 0.831, 0.997, 0.994], [0.929, 0.863, 0.979, 0.913]],
}
SURVEYS = {"1271350": CLOSE_UP_1271350, "848140": CLOSE_UP_848140, "508510": CLOSE_UP_508510}


def _overlaps(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _face(person):
    """A close-up's middle half: face, eyes and body."""
    w = person[2] - person[0]
    return [person[0] + 0.25 * w, person[1], person[2] - 0.25 * w, person[3]]


@pytest.mark.parametrize("clip", SURVEYS)
def test_close_up_with_chat_column_always_gets_a_card_that_the_renderer_can_draw(clip):
    zones = SURVEYS[clip]
    placed = reply_layout.position(zones)
    assert placed, clip
    box = placed["box"]
    assert box[2] - box[0] >= NEEDED_W
    assert not _overlaps(box, _face(zones["person_rois"][0]))
    for obstacle in (zones["sc_roi"],):
        assert obstacle is None
    card = {"start_ms": 0, "end_ms": 3000, "type": "danmaku", "text": "安晚被冷暴力了", **placed}
    assert ",ReplyPopup," in append_popups(BASE_ASS, [card], FONT)


def test_the_narrowest_rectangle_the_layout_accepts_is_one_the_renderer_draws():
    # One definition: the layout's minimum is the renderer's need, so a box of exactly that width draws.
    assert reply_layout._MIN_W == reply_popup_ass.MIN_BOX_W
    for left in (0.02, 0.0123, 0.3077):
        box = [left, 0.2, left + reply_layout._MIN_W, 0.6]
        card = {"start_ms": 0, "end_ms": 3000, "type": "sc", "text": "好", "side": "left", "box": box}
        assert ",ReplyPopup," in append_popups(BASE_ASS, [card], FONT), left


def test_chat_column_is_not_a_person_and_the_hair_not_the_face_is_what_a_card_may_cover():
    zones = CLOSE_UP_848140
    box = reply_layout.position(zones)["box"]
    assert box[2] <= _face(zones["person_rois"][0])[0]
    # Only the middle of the face is offered: the card still goes to the side, not onto the face.
    offered = reply_layout.position(dict(zones, popup_rois=[[0.3, 0.25, 0.7, 0.68]], chat_roi=None))["box"]
    assert offered[2] <= _face(zones["person_rois"][0])[0] or offered[0] >= _face(zones["person_rois"][0])[2]


def test_positions_that_already_worked_do_not_move():
    # The relaxed search only runs when the first finds nothing: 508510 was one pixel row from failing and keeps its place.
    assert reply_layout.position(CLOSE_UP_508510) == {"side": "left", "box": pytest.approx([0.02, 0.293001, 0.229999, 0.61], abs=1e-5)}


# ----- the host reads a quote after a filler word: no TypeError, no card dragged to the next line -----

QUOTE = {"type": "danmaku", "text": "安晚被冷暴力了", "t_s": 1.0}


def _clip(tmp_path, zones=CLOSE_UP_1271350, rows=(QUOTE,)):
    (tmp_path / "subs").mkdir(parents=True, exist_ok=True)
    (tmp_path / "danmaku").mkdir(exist_ok=True)
    if zones is not None:
        (tmp_path / "subs/screen_layout.json").write_text(json.dumps({"available": True, "zones": zones}))
    (tmp_path / "danmaku/lines.json").write_text(json.dumps(list(rows)))
    return tmp_path


def test_a_quote_read_after_a_filler_word_pairs_without_crashing_and_ends_with_its_own_line(tmp_path):
    last = [{"start_s": 5.0, "end_s": 7.0, "text": "啊安晚被冷暴力了"}]
    cards, _ = reply_cards.pair(_clip(tmp_path), last)  # the last line: no line follows (old code: TypeError)
    assert [c["text"] for c in cards] == ["安晚被冷暴力了"]
    cues = [*last, {"start_s": 7.2, "end_s": 12.0, "text": "哪有，我没有"}]
    card, = reply_cards.plan(tmp_path, cues)
    assert card["start_ms"] == 5000 and card["end_ms"] == 8000 < 12000  # not stretched over the line that follows


def test_a_quote_split_over_two_lines_still_ends_with_the_second(tmp_path):
    cues = [{"start_s": 5.0, "end_s": 6.0, "text": "安晚被冷"}, {"start_s": 6.1, "end_s": 7.5, "text": "暴力了"}]
    card, = reply_cards.plan(_clip(tmp_path), cues)
    assert card["end_ms"] >= 7500


# ----- step 5: what was paired is either drawn or said not to be -----


def _step5(tmp_path, *, zones, probe=106.8, last_end="00:01:46,700", survey=None, render_out=""):
    from fakes import FakeCpa, FakeRemote, make_ctx
    from src.autoslice.manual_lane.adapters import RemoteResult
    from src.autoslice.manual_lane.step5_burn import step5_burn

    def run(name, body, remote):
        if name == "s5-burn":
            remote.files["/r/clip/burn/intro_result.json"] = json.dumps(
                {"status": "PREPENDED", "intro_id": "A", "intro_offset_ms": 1000}
            ).encode()
            return RemoteResult(0, render_out, "")
        if name == "s3-screen-layout" and survey is not None:
            return survey(remote)
        return RemoteResult(0, "", "")

    remote = FakeRemote(on_script=run)
    ctx = make_ctx(tmp_path, remote=remote, cpa=FakeCpa([]))
    _clip(ctx.clip_dir, zones=zones)
    (ctx.clip_dir / "cut").mkdir()
    (ctx.clip_dir / "cut/cut.mp4").write_bytes(b"")
    (ctx.clip_dir / "cut/probe.json").write_text(json.dumps({"format": {"duration": str(probe)}}))
    srt = ctx.clip_dir / "speaker/speaker.srt"
    srt.parent.mkdir(exist_ok=True)
    srt.write_text(f"1\n00:00:05,000 --> 00:00:07,000\n安晚被冷暴力了\n\n2\n00:01:40,000 --> {last_end}\n好的\n")
    return step5_burn(ctx), remote


def _layout_reply(zones):
    def reply(remote):
        remote.files["/r/clip/screen_ocr/layout.json"] = json.dumps({"available": True, "zones": zones}).encode()
        return __import__("src.autoslice.manual_lane.adapters", fromlist=["RemoteResult"]).RemoteResult(0, "", "")

    return reply


def test_the_survey_is_asked_for_the_cuts_real_length_not_the_last_subtitle_plus_a_second(tmp_path):
    out, remote = _step5(tmp_path, zones=None, survey=_layout_reply(CLOSE_UP_1271350))
    assert out.ok
    body = next(b for n, b in remote.scripts if n == "s3-screen-layout")
    assert " 106.800" in body and "107.700" not in body
    metadata = json.loads(remote.files["/r/clip/burn/speaker.persons.json"])
    assert metadata["reply_cards"][0]["text"] == "安晚被冷暴力了"


def test_a_survey_that_failed_stops_step_five_when_a_reply_was_paired(tmp_path):
    from src.autoslice.manual_lane.adapters import RemoteResult

    out, remote = _step5(tmp_path, zones=None, survey=lambda r: RemoteResult(1, "", "FileNotFoundError: frame at 107.7s"))
    assert not out.ok and out.reason == "REPLY_LAYOUT_FAILED"
    assert "配上了 1 张" in out.note and "FileNotFoundError" in out.note
    assert not any(n == "s5-burn" for n, _ in remote.scripts)


def test_a_host_that_cannot_see_is_not_an_error_but_the_record_says_so(tmp_path):
    from src.autoslice.manual_lane.adapters import RemoteResult

    def blind(remote):
        remote.files["/r/clip/screen_ocr/layout.json"] = json.dumps({"available": False, "zones": {}}).encode()
        return RemoteResult(0, "", "")

    out, _ = _step5(tmp_path, zones=None, survey=blind)
    assert out.ok
    assert "回应弹幕：配上 1 张，画出 0 张" in out.process
    assert any(line.startswith("没画「安晚被冷暴力了」：没有画面分区结果") for line in out.process)


def test_no_place_at_all_says_which_card_and_why(tmp_path):
    # Only the three things a card may never cover can leave no place: here the played video fills the picture.
    covered = dict(CLOSE_UP_1271350, chat_roi=None, video_player={"video_box": [0.0, 0.0, 1.0, 1.0]})
    out, remote = _step5(tmp_path, zones=covered)
    assert out.ok and "/r/clip/burn/speaker.persons.json" not in remote.files
    assert "回应弹幕：配上 1 张，画出 0 张" in out.process
    assert any("没画「安晚被冷暴力了」：" in line and "播放器" in line for line in out.process)


def test_cards_the_render_did_not_draw_are_listed_one_by_one(tmp_path):
    report = {"drawn": 0, "skipped": {"0": "260 字的原文在最小字号下仍放不进 400×300 像素的位置"}}
    out, _ = _step5(tmp_path, zones=CLOSE_UP_1271350, render_out="ass written\nREPLY_CARDS " + json.dumps(report, ensure_ascii=False) + "\n")
    assert out.ok
    assert "回应弹幕：配上 1 张，画出 0 张" in out.process
    assert "没画「安晚被冷暴力了」：260 字的原文在最小字号下仍放不进 400×300 像素的位置" in out.process
    drawn, _ = _step5(tmp_path / "ok", zones=CLOSE_UP_1271350, render_out='REPLY_CARDS {"drawn": 1, "skipped": {}}\n')
    assert "回应弹幕：配上 1 张，画出 1 张" in drawn.process and len(drawn.process) == 3
    unknown, _ = _step5(tmp_path / "silent", zones=CLOSE_UP_1271350)
    assert "回应弹幕：配上 1 张，画出 （渲染没有回报） 张" in unknown.process


def test_a_card_given_up_for_the_next_ones_time_is_counted_and_named(tmp_path):
    rows = [QUOTE, {"type": "danmaku", "text": "哪有这回事啊", "t_s": 1.0}]
    cues = [{"start_s": 5.0, "end_s": 5.8, "text": "安晚被冷暴力了"}, {"start_s": 6.0, "end_s": 8.0, "text": "哪有这回事啊"}]
    cards, given_up = reply_cards.pair(_clip(tmp_path, rows=rows), cues)
    assert [c["text"] for c in cards] == ["哪有这回事啊"] and given_up[0]["text"] == "安晚被冷暴力了"
    lines = reply_cards.report_lines(cards, given_up, cards, "", 'REPLY_CARDS {"drawn": 1, "skipped": {}}')
    assert lines[0] == "回应弹幕：配上 2 张，画出 1 张" and lines[1].startswith("没画「安晚被冷暴力了」：和下一张卡")


def test_the_render_says_why_a_card_cannot_be_drawn():
    wide = {"start_ms": 0, "end_ms": 3000, "type": "danmaku", "side": "left", "box": [0.02, 0.2, 0.3, 0.6]}
    long_text = "这是一条非常非常长的弹幕" * 14
    append_popups_report = reply_popup_ass.append_popups_report
    out, why = append_popups_report(BASE_ASS, [dict(wide, text="好"), dict(wide, text=long_text), dict(wide, text="{x}")], FONT)
    assert why[0] == "" and "最小字号下仍放不进" in why[1] and "不能放进字幕的符号" in why[2]
    narrow = dict(wide, text="好", box=[0.02, 0.2, 0.15, 0.6])
    assert "放不下最窄的卡" in append_popups_report(BASE_ASS, [narrow], FONT)[1][0]


# ----- a paired reply always has a place; only what must stay readable is off-limits (owner) -----

_PERSON_FILLS_THE_PICTURE = {"person_rois": [[0.0, 0.0, 1.0, 1.0]], "popup_rois": [], "chat_roi": None, "sc_roi": None}


def test_the_least_harm_place_when_the_person_fills_the_picture_and_there_is_no_chat_or_room():
    box = reply_layout.position(_PERSON_FILLS_THE_PICTURE)["box"]
    face = _face([0.0, 0.0, 1.0, 1.0])
    assert not _overlaps(box, face)  # it is on the hair at one side, not on the eyes and mouth
    assert box[3] <= 0.61  # above the spoken-subtitle band
    assert reply_layout.position(dict(_PERSON_FILLS_THE_PICTURE, popup_rois=None, person_rois=None))["box"][3] <= 0.61


def test_the_last_resort_keeps_the_paid_text_and_the_played_video_clear_and_stays_by_the_chat():
    zones = dict(_PERSON_FILLS_THE_PICTURE, sc_roi=[0.0, 0.0, 0.3, 0.6], video_player={"video_box": [0.75, 0.0, 1.0, 0.6], "subtitle_roi": [0.75, 0.5, 1.0, 0.6]})
    box = reply_layout.position(zones)["box"]
    assert not _overlaps(box, zones["sc_roi"]) and not _overlaps(box, zones["video_player"]["video_box"])
    zones = dict(_PERSON_FILLS_THE_PICTURE, chat_roi=[0.03, 0.27, 0.13, 0.66])
    assert reply_layout.position(zones)["box"][0] < 0.1  # on the chat side


def test_a_card_over_a_worked_layout_is_unchanged_by_the_last_resort():
    for zones in SURVEYS.values():
        first = reply_layout.position(zones)
        assert first and first == reply_layout.position(dict(zones))


# ----- the trim keeps the quote that a kept line answers -----

SRC_809300 = {
    "quote": "李豆沙去搭话路人妹妹，结果“对不起李姐，我是女的”",
    "srt": "1\n00:00:01,000 --> 00:00:03,000\n[李豆沙] 开场\n\n"
           "2\n00:01:58,100 --> 00:02:03,360\n[李豆沙] 李豆沙去搭话路人妹妹，\n结果“对不起李姐，我是女的”\n\n"
           "3\n00:02:03,360 --> 00:02:05,060\n[李豆沙] 女的不是更好吗\n",
    "links": [
        {"t_s": 95.35, "text": "李豆沙去搭话路人妹妹，结果“对不起李姐，我是女的”", "spoken": "李豆沙去搭话路人妹妹，结果“对不起李姐，我是女的”", "start_s": 118.1, "end_s": 121.16},
        {"t_s": 95.35, "text": "李豆沙去搭话路人妹妹，结果“对不起李姐，我是女的”", "spoken": "女的不是更好吗", "start_s": 123.36, "end_s": 125.06},
    ],
    "row": {"t_s": 95.35, "text": "李豆沙去搭话路人妹妹，结果“对不起李姐，我是女的”"},
    "windows": [(0.0, 39.9), (40.4, 58.0), (117.6, 174.0)],  # the part with the message (58-117.6) was cut out
}
SRC_848140 = {
    "quote": "虽然不错 但是感觉会超时长",
    "srt": "1\n00:00:01,000 --> 00:00:03,000\n[李豆沙] 开场\n\n"
           "2\n00:02:29,780 --> 00:02:31,740\n[李豆沙] 虽然不错 但是感觉会超时长\n\n"
           "3\n00:02:31,740 --> 00:02:32,980\n[李豆沙] 它时长限制多少？\n",
    "links": [
        {"t_s": 140.2, "text": "虽然不错 但是感觉会超时长", "spoken": "虽然不错 但是感觉会超时长", "start_s": 149.78, "end_s": 151.74},
        {"t_s": 140.2, "text": "虽然不错 但是感觉会超时长", "spoken": "它时长限制多少？", "start_s": 151.74, "end_s": 152.98},
    ],
    "row": {"t_s": 140.2, "text": "虽然不错 但是感觉会超时长"},
    "windows": [(0.0, 137.0), (149.3, 156.0)],
}


def _write_source(root, case):
    for sub, name, body in (("danmaku", "lines.json", json.dumps([case["row"]], ensure_ascii=False)),
                            ("subs", "reply_links.json", json.dumps(case["links"], ensure_ascii=False)),
                            ("speaker", "speaker.srt", case["srt"])):
        (root / sub).mkdir(parents=True, exist_ok=True)
        (root / sub / name).write_text(body, encoding="utf-8")
    return root


def _kept_cues(case, windows):
    """The cues the trim keeps, on its clock (what trim.moved does to them)."""
    from src.autoslice.manual_lane.subtitle_track import parse_blocks
    from src.autoslice.manual_lane.trim import moved_bcut

    return moved_bcut(parse_blocks(case["srt"]), windows)


@pytest.mark.parametrize("case", [SRC_809300, SRC_848140], ids=["809300", "848140"])
def test_trim_keeps_the_quote_and_its_link_when_a_kept_line_answers_it_though_its_own_moment_was_cut(tmp_path, case):
    from src.autoslice.manual_lane import channel

    source = _write_source(tmp_path / "x", case)
    dest = tmp_path / "y"
    reply_cards.carry_trim(source, dest, case["windows"], 0.0)
    reply_cards.carry_trim_context(source, dest, case["windows"], 0.0)
    rows = json.loads((dest / "danmaku/lines.json").read_text())
    links = json.loads((dest / "subs/reply_links.json").read_text())
    assert [r["text"] for r in rows] == [case["quote"]] and len(links) == 2
    first = min(link["start_s"] for link in links)
    assert rows[0]["t_s"] == links[0]["t_s"] == links[1]["t_s"] <= first - channel.read_aloud_min_delay_s()
    cards, _ = reply_cards.pair(dest, _kept_cues(case, case["windows"]))
    assert [c["text"] for c in cards] == [case["quote"]] and cards[0]["start_ms"] == round(first * 1000)


def test_trim_still_drops_the_quote_when_no_kept_line_answers_it(tmp_path):
    case = SRC_809300
    windows = [(0.0, 39.9), (40.4, 58.0), (130.0, 174.0)]  # the two lines that read it are cut too
    source = _write_source(tmp_path / "x", case)
    dest = tmp_path / "y"
    reply_cards.carry_trim(source, dest, windows, 0.0)
    reply_cards.carry_trim_context(source, dest, windows, 0.0)
    assert json.loads((dest / "danmaku/lines.json").read_text()) == []
    assert not (dest / "subs/reply_links.json").exists()


# ----- a line break or a zero-width joiner does not make a quote unfit for the picture -----

SC_WITH_BREAK = {"t_s": 128.62, "type": "sc", "sender": "幸存机", "text": "点歌 永夜のパレード\n不会的话随便来一首车车吧"}
DAHUANG = {"t_s": 73.75, "text": "走吧，大黄，这种漂亮的姐姐是不会理我们的          👩🏻‍🦯      🦮ht"}


@pytest.mark.parametrize("row", [SC_WITH_BREAK, DAHUANG], ids=["line-break", "zero-width-joiner"])
def test_quotes_with_line_breaks_or_joiners_can_be_paired(row):
    assert reply_cards._source(row) == (row["t_s"], row["text"])
    assert reply_cards._source(dict(row, text=row["text"] + "\x07")) is None  # other control marks still refuse
    assert reply_cards._source(dict(row, text="@某人 " + row["text"])) is None
    assert reply_cards._source(dict(row, text="{\\an8}" + row["text"])) is None


def test_the_agents_reply_to_a_broken_line_quote_is_kept_and_the_card_draws_it_as_one_wrapped_text(tmp_path):
    cue = {"id": 1, "start_s": 136.85, "end_s": 139.67, "text": "好的，我唱不了这首"}
    ref = {"t_s": SC_WITH_BREAK["t_s"], "text": SC_WITH_BREAK["text"]}
    answer = dict(id="d001", final_text=cue["text"], confidence="高", reply_to=ref, state="KEEP")
    event = dict(event="tool_result", request={"tool": "danmaku"}, result={"rows": [SC_WITH_BREAK]})
    links = reply_cards.agent_links([answer], [cue], [event])
    assert links and links[0]["text"] == SC_WITH_BREAK["text"]
    clip = _clip(tmp_path, zones=CLOSE_UP_1271350, rows=[SC_WITH_BREAK])
    reply_cards.write_links(clip, links)
    card, = reply_cards.plan(clip, [{"start_s": 136.85, "end_s": 139.67, "text": cue["text"]}])
    out = append_popups(BASE_ASS, [dict(card, start_ms=0, end_ms=3000)], FONT)
    drawn = [line.rsplit(",,", 1)[-1] for line in out.splitlines() if ",ReplyPopup," in line and "\\fs" in line and "\\p1" not in line]
    assert "点歌" in "".join(drawn) and "车车吧" in "".join(drawn) and not any("\n" in d for d in drawn)


def test_the_render_leaves_out_the_character_no_font_draws_and_keeps_the_words(tmp_path):
    import os
    import subprocess
    import sys

    repo = Path(__file__).resolve().parents[2]
    srt = tmp_path / "s.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:03,000\n[李豆沙] 好的\n")
    card = {"start_ms": 0, "end_ms": 3000, "type": "danmaku", "text": "走吧，大黄\n不会理我们的\u0e01\u200d", "side": "left", "box": [0.02, 0.2, 0.3, 0.6]}
    persons = tmp_path / "p.json"
    persons.write_text(json.dumps({"reply_cards": [card]}, ensure_ascii=False))
    # Only the lane's own fonts, as step 5 sets fontconfig up: no Thai font among them, whatever this machine has.
    conf = tmp_path / "fonts.conf"
    conf.write_text(f'<?xml version="1.0"?><fontconfig><dir>{repo}/assets/manual_lane/fonts</dir><cachedir>{tmp_path}/cache</cachedir></fontconfig>')
    done = subprocess.run([sys.executable, str(repo / "assets/manual_lane/remote/render_ass.py"), str(srt), str(tmp_path / "o.ass"),
                           str(repo / "assets/manual_lane/fonts"), str(persons)],
                          env=dict(os.environ, MANUAL_LANE_REMOTE_REPO=str(repo), FONTCONFIG_FILE=str(conf)), capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-400:]
    assert 'REPLY_CARDS {"drawn": 1, "skipped": {}}' in done.stdout
    burn = (tmp_path / "o.burn.ass").read_text(encoding="utf-8")
    assert "走吧，大黄" in burn and "不会理我们的" in burn and "\u0e01" not in burn
