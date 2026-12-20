"""Unit and integration checks for pure-ASS 1v2 pill badges + push-up track."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import re

from src.autoslice.manual_lane.subtitle_visual_ass import (
    BOTTOM_ANCHOR_Y,
    PLAY_RES_X,
    build_visual_ass,
    parse_ass_styles_and_dialogues,
    pill_palette_from_outline,
    short_pill_name,
    write_visual_ass_beside,
)


_HEADER = (
    "[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\nWrapStyle: 2\n\n"
    "[V4+ Styles]\n"
    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
    "Style: Default,Resource Han Rounded CN Heavy,84,&H00FFFFFF,&H000000FF,&H00BA520F,&H70000000,0,0,0,0,100,100,0,0,1,6,2,2,60,60,40,1\n"
    "Style: LDS,Resource Han Rounded CN Heavy,84,&H00FFFFFF,&H000000FF,&H00BA520F,&H70000000,0,0,0,0,100,100,0,0,1,6,2,2,60,60,40,1\n"
    "Style: GUEST,Resource Han Rounded CN Heavy,84,&H00FFFFFF,&H000000FF,&H00203050,&H70000000,0,0,0,0,100,100,0,0,1,6,2,2,60,60,40,1\n"
    "Style: GUEST-sumi,Resource Han Rounded CN Heavy,84,&H00FFFFFF,&H000000FF,&H001A90C8,&H00000000,0,0,0,0,100,100,0,0,1,7,2,2,60,60,40,1\n"
    "Style: GUEST-awa,Resource Han Rounded CN Heavy,84,&H00FFFFFF,&H000000FF,&H00644E9C,&H70000000,0,0,0,0,100,100,0,0,1,6,2,2,60,60,40,1\n\n"
    "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
)


def _pos_of(line: str) -> tuple[float, float]:
    m = re.search(r"\\pos\(([\d.]+),([\d.]+)\)", line)
    assert m is not None, line
    return float(m.group(1)), float(m.group(2))


def test_short_pill_name_and_palette():
    assert short_pill_name("李豆沙") == "李豆沙"
    assert short_pill_name("礼墨Sumi") == "礼墨"
    assert short_pill_name("安晚awa") == "安晚"
    assert short_pill_name("南町Nightin") == "南町"

    gold = pill_palette_from_outline("&H001A90C8")
    assert gold.text_bgr == "&H0005131C"  # dark text on bright gold pill
    for outline in ("&H00BA520F", "&H00644E9C", "&H00566E49", "&H00203050"):
        assert pill_palette_from_outline(outline).text_bgr == "&H00FFFFFF"


def test_solo_clip_returns_none_and_removes_stale_burn_ass(tmp_path: Path):
    solo_ass = _HEADER + (
        "Dialogue: 0,0:00:00.00,0:00:02.00,LDS,,0,0,0,,第一句话\n"
        "Dialogue: 0,0:00:02.00,0:00:04.00,LDS,,0,0,0,,第二句话\n"
    )
    ass_path = tmp_path / "final.ass"
    stale = tmp_path / "final.burn.ass"
    ass_path.write_text(solo_ass, encoding="utf-8")
    stale.write_text("stale", encoding="utf-8")

    assert build_visual_ass(solo_ass, host_name="李豆沙") is None
    assert write_visual_ass_beside(ass_path, host_name="李豆沙") is None
    assert not stale.exists()


def test_multi_speaker_push_up_uniform_font_fixed_anchor_and_no_double_overlap():
    multi_ass = _HEADER + (
        "Dialogue: 0,0:00:01.00,0:00:02.50,GUEST-sumi,,0,0,0,,礼墨先说\n"
        "Dialogue: 0,0:00:02.20,0:00:04.50,GUEST-awa,,0,0,0,,安晚抢话\\N还是两行字\n"
        "Dialogue: 0,0:00:04.60,0:00:06.00,LDS,,0,0,0,,豆沙接话\n"
    )
    out = build_visual_ass(
        multi_ass,
        speaker_names={"LDS": "李豆沙", "GUEST-sumi": "礼墨", "GUEST-awa": "安晚"},
        host_name="李豆沙",
    )
    assert out is not None
    lines = out.splitlines()
    sub_bodies = [ln for ln in lines if ln.startswith("Dialogue: 4,")]
    assert len(sub_bodies) == 5  # 3 primary + 2 secondary push-up

    # First cue overlaps cur (2.20 < 2.50), so its primary track must stop at 0:00:02.20
    assert sub_bodies[0].startswith("Dialogue: 4,0:00:01.00,0:00:02.20,SubBody,")
    # Primary tracks all keep exact host fontsize 84 and stay centered near bottom
    for prim in sub_bodies[:3]:
        assert "\\fs84" in prim
        x, y = _pos_of(prim)
        assert 36 <= x < PLAY_RES_X and y < BOTTOM_ANCHOR_Y
    # Secondary push-up cues also keep exact uniform font size 84 and sit strictly higher than primary
    for sec in sub_bodies[3:]:
        assert "\\fs84" in sec
        assert "\\fad(0," in sec
        assert "\\1a&H59&" in sec

    # Single-line secondary vs 2-line primary must sit well above the 2-line primary
    _, awa_prim_y = _pos_of(sub_bodies[1])
    _, sumi_sec_y = _pos_of(sub_bodies[3])
    assert sumi_sec_y < awa_prim_y - 60

    # Long line must apply bounded horizontal fscx squeeze instead of overflowing 1920px
    long_ass = _HEADER + (
        "Dialogue: 0,0:00:00.00,0:00:03.00,LDS,,0,0,0,,这是一句特别特别特别长长到快要超出全屏宽度的测试台词应该被适当压窄\n"
        "Dialogue: 0,0:00:03.00,0:00:05.00,GUEST,,0,0,0,,好\n"
    )
    long_out = build_visual_ass(long_ass, host_name="李豆沙")
    assert long_out is not None
    long_body = [ln for ln in long_out.splitlines() if ln.startswith("Dialogue: 4,")][0]
    assert "\\fscx" in long_body


def test_burn_subtitles_and_render_ass_handle_burn_ass_seam(tmp_path: Path, monkeypatch):
    repo_root = Path(__file__).resolve().parents[2]
    burn_helper = repo_root / "assets/manual_lane/remote/burn_subtitles.py"
    render_helper = repo_root / "assets/manual_lane/remote/render_ass.py"

    monkeypatch.setenv("MANUAL_LANE_REMOTE_REPO", str(repo_root))
    b_spec = importlib.util.spec_from_file_location("burn_subtitles_test", burn_helper)
    b_mod = importlib.util.module_from_spec(b_spec)
    b_spec.loader.exec_module(b_mod)

    r_spec = importlib.util.spec_from_file_location("render_ass_test", render_helper)
    r_mod = importlib.util.module_from_spec(r_spec)
    r_spec.loader.exec_module(r_mod)

    ass = tmp_path / "final.ass"
    ass.write_text("base", encoding="utf-8")
    assert b_mod.effective_ass(ass) == ass
    burn_ass = tmp_path / "final.burn.ass"
    burn_ass.write_text("visual", encoding="utf-8")
    assert b_mod.effective_ass(ass) == burn_ass

    # missing() must skip \p4 vector drawing commands while still catching missing glyphs in PillText/SubBody
    multi_ass = _HEADER + (
        "Dialogue: 0,0:00:00.00,0:00:01.00,LDS,,0,0,0,,你好\n"
        "Dialogue: 0,0:00:01.00,0:00:02.00,GUEST-sumi,,0,0,0,,世界\n"
    )
    visual = build_visual_ass(multi_ass, speaker_names={"LDS": "李豆沙", "GUEST-sumi": "礼墨"})
    assert visual is not None
    # Only Basic Latin + 部分 CJK without "墨": PillText must catch "墨", while \p4 m/l/b stays ignored
    partial_cjk = [(0x20, 0x7E), (0x4F60, 0x4F60), (0x597D, 0x597D), (0x4E16, 0x4E16), (0x754C, 0x754C), (0x674E, 0x674E), (0x8C46, 0x8C46), (0x6C99, 0x6C99), (0x793C, 0x793C)]
    assert r_mod.missing(visual, partial_cjk) == ["墨"]

    # Mode flip between solo (.ass) and multi (.burn.ass) falls back safely instead of partial diff
    prev = tmp_path / ".prev.ass"
    prev.write_text("old", encoding="utf-8")
    cut = tmp_path / "cut.mp4"
    cut.write_bytes(b"cut")
    mb = tmp_path / "main_burned.mp4"
    mb.write_bytes(b"mp4")
    assert b_mod.partial_reburn(cut, ass, None, mb, prev) == b_mod.EXIT_FALLBACK
    _, parsed = parse_ass_styles_and_dialogues(visual)
    assert len(parsed) >= 8


def test_step5_guest_pill_name_stays_generic_when_any_guest_line_is_unidentified(tmp_path: Path):
    import json
    from fakes import FakeCpa, FakeRemote, make_ctx
    from src.autoslice.manual_lane.adapters import RemoteResult
    from src.autoslice.manual_lane.step4_speaker import PERSONS
    from src.autoslice.manual_lane.step5_burn import step5_burn

    def run(name, body, remote):
        if name == "s5-burn":
            remote.files["/r/clip/burn/intro_result.json"] = json.dumps(
                {"status": "PREPENDED", "intro_id": "A", "intro_offset_ms": 1000}
            ).encode()
        return RemoteResult(0, "", "")

    srt = (
        "1\n00:00:00,000 --> 00:00:01,800\n[李豆沙] 大家好。\n\n"
        "2\n00:00:02,000 --> 00:00:03,800\n[连线] 哈喽。\n\n"
        "3\n00:00:04,000 --> 00:00:05,800\n[连线] 哈哈。\n"
    )
    # 1) One uncoloured named guest ("无前") with zero person=None lines -> GUEST pill uses "无前"
    c1 = make_ctx(tmp_path / "c1", remote=FakeRemote(on_script=run), cpa=FakeCpa([]))
    (c1.clip_dir / "speaker").mkdir(parents=True)
    (c1.clip_dir / "speaker/speaker.srt").write_text(srt, encoding="utf-8")
    (c1.clip_dir / PERSONS).write_text(json.dumps([
        {"start_s": 0.0, "end_s": 1.8, "speaker": "李豆沙", "person": "李豆沙"},
        {"start_s": 2.0, "end_s": 3.8, "speaker": "连线", "person": "无前"},
        {"start_s": 4.0, "end_s": 5.8, "speaker": "连线", "person": "无前"},
    ], ensure_ascii=False), encoding="utf-8")
    assert step5_burn(c1).ok
    sent1 = json.loads(c1.adapters.remote.files["/r/clip/burn/speaker.persons.json"])
    assert sent1["names"]["GUEST"] == "无前"

    # 2) Same uncoloured guest ("无前") plus an unidentified person=None line -> must fall back to "嘉宾"
    c2 = make_ctx(tmp_path / "c2", remote=FakeRemote(on_script=run), cpa=FakeCpa([]))
    (c2.clip_dir / "speaker").mkdir(parents=True)
    (c2.clip_dir / "speaker/speaker.srt").write_text(srt, encoding="utf-8")
    (c2.clip_dir / PERSONS).write_text(json.dumps([
        {"start_s": 0.0, "end_s": 1.8, "speaker": "李豆沙", "person": "李豆沙"},
        {"start_s": 2.0, "end_s": 3.8, "speaker": "连线", "person": "无前"},
        {"start_s": 4.0, "end_s": 5.8, "speaker": "连线", "person": None},
    ], ensure_ascii=False), encoding="utf-8")
    assert step5_burn(c2).ok
    assert "/r/clip/burn/speaker.persons.json" not in c2.adapters.remote.files



def test_unattributed_default_lines_never_trigger_solo_pills_or_receive_host_badge():
    # Unattributed background audio does not turn a solo clip into a conversation.
    solo_with_bgm = _HEADER + (
        "Dialogue: 0,0:00:00.00,0:00:02.00,LDS,,0,0,0,,主播正常说话\n"
        "Dialogue: 0,0:00:02.50,0:00:05.00,Default,,0,0,0,,窗台上的小纸船正等着雨点排队\n"
    )
    assert build_visual_ass(solo_with_bgm, host_name="甲号Sample") is None

    # In a conversation, Default keeps its text without a host badge.
    multi_with_bgm = _HEADER.replace("Style: GUEST,", "Style: GUEST-demo,") + (
        "Dialogue: 0,0:00:00.00,0:00:02.00,LDS,,0,0,0,,主播说话\n"
        "Dialogue: 0,0:00:02.20,0:00:04.00,GUEST-demo,,0,0,0,,嘉宾接话\n"
        "Dialogue: 0,0:00:05.00,0:00:07.00,Default,,0,0,0,,背景播放声无归属\n"
    )
    out = build_visual_ass(multi_with_bgm, speaker_names={"LDS": "甲号Sample", "GUEST-demo": "乙号"}, host_name="甲号Sample")
    assert out is not None
    pill_texts = [ln for ln in out.splitlines() if ",PillText," in ln]
    assert not any("0:00:05.00,0:00:07.00" in ln for ln in pill_texts)
    assert any("背景播放声无归属" in ln for ln in out.splitlines() if ",SubBody," in ln)


def test_solo_played_media_disables_pill_badges_while_keeping_live_collab_pills(tmp_path):
    played_song_ass = _HEADER + (
        "Dialogue: 0,0:00:00.00,0:00:02.00,LDS,,0,0,0,,好，放给你们听\n"
        "Dialogue: 0,0:00:02.50,0:00:06.00,GUEST,,0,0,0,,Let it go, let it go\n"
        "Dialogue: 0,0:00:06.50,0:00:08.50,LDS,,0,0,0,,好听吧\n"
    )
    ass_path = tmp_path / "final.ass"
    stale = tmp_path / "final.burn.ass"
    ass_path.write_text(played_song_ass, encoding="utf-8")
    stale.write_text("stale", encoding="utf-8")
    assert build_visual_ass(played_song_ass, host_name="李豆沙", pill_badges=False) is None
    assert write_visual_ass_beside(ass_path, host_name="李豆沙", pill_badges=False) is None
    assert not stale.exists()
    # Live conversation with pill_badges=True still renders pills
    assert build_visual_ass(played_song_ass, host_name="李豆沙", pill_badges=True) is not None
