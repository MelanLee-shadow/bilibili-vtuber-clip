"""The thumbnail reader copies the cover words without being told them, and a Chinese character it copies as another is not accepted in
the font it was drawn in (h1212-cover-glyph-sticker item 1).

, 213850 (锐字真言体): 「改发婚纱款算啥」 went out with 「纱」 read as 「约」 by the redo worker and the admin.  Every reader of the
cover text had been handed the words first (the thumbnail judge's prompt carried them: it answered 「改发婚纱款算啥」笔画清晰), so the 12-07
look-alike route (it runs on a reader's "X 被写成了 Y") never ran; and had it run, the measure would have dismissed it (纱/约 differ by a
square of 17 px against 11: DISTINCT, and post_render turned an all-DISTINCT FAIL into a PASS).  Now the reader copies blind, the copy is
compared in code (assets/manual_lane/remote/cover_readback.py), and the pinned skill's glyph_twins.doubt switches a Chinese character a
reader copied as another to the second font whatever the measure says.  (The pipeline's own reader, asked blind, copies that 213850 picture
as 纱 12 times out of 12: the witness itself is not caught; RESULT.md of the task records it.)"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest
import title_skill_pin

from src.autoslice.manual_lane import cover_thumb

REPO = Path(__file__).resolve().parents[2]
REMOTE = REPO / "assets/manual_lane/remote"
MAIN = REPO / "assets/lidousha/fonts/SmileySans-Oblique.ttf"
SECOND = REPO / "assets/lidousha/fonts/ZCOOLKuaiLe-Regular.ttf"
LINES = ["常规三人立牌没了", "改发婚纱款算啥"]


def _load(name):
    spec = importlib.util.spec_from_file_location(name, REMOTE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_thumbnail_reader_is_not_handed_the_cover_words(tmp_path, monkeypatch):
    """The question the media host asks carries no word of the cover; the words travel in the job, for the comparison only."""
    puts, ran = {}, []
    remote = SimpleNamespace(put=lambda src, dst: puts.setdefault(dst, Path(src).read_bytes()),
                             get=lambda src, dst: (_ for _ in ()).throw(OSError("no result")))
    ctx = SimpleNamespace(remote_dir="/r", clip_dir=tmp_path, adapters=SimpleNamespace(remote=remote))
    (tmp_path / "cover").mkdir()
    monkeypatch.setattr(cover_thumb, "_run_remote",
                        lambda ctx, name, body, timeout: ran.append(body) or SimpleNamespace(rc=0, stdout="", stderr=""))
    cover_thumb.check_thumb(ctx, "ai_sticker", width=180, lines=LINES, identity="李豆沙", punch_line=LINES[1])
    job = json.loads(puts["/r/cover/thumb-ai_sticker.job.json"])
    assert not any(word in job["question"] for word in ("常规", "婚纱", "算啥")), job["question"]
    assert job["lines"] == LINES and job["punch_line"] == LINES[1]
    assert "/r/cover/cover_readback.py" in puts                       # the comparison goes to the media host beside the tool


def test_a_character_copied_as_another_is_a_doubt_and_one_left_out_of_the_punchline_is_unread():
    readback = _load("cover_readback")
    assert readback.compare(LINES, LINES[1], LINES)["pass"] is True
    misread = readback.compare(LINES, LINES[1], ["常规三人立牌没了", "改发婚约款算啥"])
    assert misread["pass"] is False and misread["doubts"] == [["纱", "约"]] and "“纱”抄成了“约”" in misread["reason"]
    unread = readback.compare(LINES, LINES[1], ["常规三人立牌没了", "改发婚□款算啥"])
    assert unread["doubts"] == [] and unread["unread"] == ["纱"]
    assert readback.compare(LINES, LINES[1], ["别的字"])["doubts"] == []           # a copy of something else makes no doubts
    assert readback.compare(["把I键看成l键"], "把I键看成l键", ["把l键看成l键"])["doubts"] == [["I", "l"]]   # as written, not folded
    assert readback.compare(["SC求饶"], "SC求饶", ["sc求饶"])["pass"] is True                            # case is not a misreading
    # only the punchline makes doubts: a first line is about 7 px tall at 180 px (12-12 replays: 胡 copied as 甜 there, right at full size)
    first = readback.compare(["美胡站旁边", "纯花童好吧！"], "纯花童好吧！", ["美甜站旁边", "纯花童好吧！"])
    assert first["pass"] is True and first["doubts"] == [] and first["small"] == [["胡", "甜"]] and "小字行抄错不算" in first["reason"]
    # trailing character misread on the punchline (213850: 照? read as 吗?) is a doubt -> second-font redraw, not unread
    tail_misread = readback.compare(["立牌换成婚纱款", "算三人结婚照？"], "算三人结婚照？", ["豆版狼人写诗机", "算三人结婚吗？"])
    assert tail_misread["doubts"] == [["照", "吗"]] and tail_misread["unread"] == []
    # genuinely omitted trailing character before another copied line stays unread and never bleeds across lines
    tail_omitted = readback.compare(["算三人结婚照？", "下一行文字"], "算三人结婚照？", ["算三人结婚？", "下一行文字"])
    assert tail_omitted["doubts"] == [] and tail_omitted["unread"] == ["照"]
    # a single block wrapped across two copied entries still matches cleanly
    split_rows = readback.compare(["kmx线下见我就喊 妈妈姐姐老公主人", "这能怪我吗？"], "这能怪我吗？",
                                  ["kmx线下见我就喊", "妈妈姐姐老公主人", "这能怪我吗？"])
    assert split_rows["pass"] is True


def test_the_media_host_tool_makes_the_punchline_axis_of_the_copy(monkeypatch, tmp_path):
    pytest.importorskip("PIL")
    from PIL import Image
    copies = [["常规三人立牌没了", "改发婚约款算啥"]] * 3

    def vision(job, name, question, images, out_dir):
        n = int(name.rsplit(".", 1)[-1]) if name[-1].isdigit() else 1
        return json.dumps({"face_recognizable": {"pass": True, "reason": "认得出"}, "text": copies[n - 1]}, ensure_ascii=False), False

    stub = types.ModuleType("cover_candidates")
    stub.CALLS, stub.vision = [], vision
    monkeypatch.setitem(sys.modules, "cover_candidates", stub)
    monkeypatch.setitem(sys.modules, "veto", _load("veto"))
    monkeypatch.setitem(sys.modules, "cover_readback", _load("cover_readback"))
    Image.new("RGB", (640, 360), "white").save(tmp_path / "ai_sticker.png")
    job = tmp_path / "job.json"
    job.write_text(json.dumps({"out": str(tmp_path), "id": "ai_sticker", "width": 180, "question": "q", "judge_model": "m",
                               "lines": LINES, "punch_line": LINES[1]}, ensure_ascii=False), encoding="utf-8")
    _load("cover_thumb").main(str(job))
    result = json.loads((tmp_path / "ai_sticker.thumb.result.json").read_text(encoding="utf-8"))
    verdict = cover_thumb.read_thumb(result, 0, 180)
    assert verdict["status"] == "FAIL" and cover_thumb.reading_doubts(result["readings"], LINES) == [["纱", "约"]]


@pytest.fixture
def glyphs():
    path = title_skill_pin.scripts_dir() / "glyph_twins.py"
    if not path.is_file():
        pytest.skip("pinned skill not available")
    spec = importlib.util.spec_from_file_location("readback_glyphs", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_chinese_character_read_as_another_is_not_accepted_in_that_font(glyphs, monkeypatch, tmp_path):
    """The lock: the reader copied 纱 as 约; the measure finds the two apart in the cover font (SmileySans: 16 px against 11).  The cover is
    not accepted in that font: the pinned skill switches 纱 to the second font and the post-render check stays a FAIL for the drawing path
    to redraw it (cover_blocks: glyph_fonts) and read it again.  On the 12-12 pin the measure's DISTINCT turned the FAIL into a PASS."""
    image = tmp_path / "c.png"
    image.write_bytes(b"cover")
    failed = {"status": "FAIL", "punch_legible": False, "reason": "“纱”抄成了“约”", "doubts": [["纱", "约"]]}
    monkeypatch.setattr(cover_thumb, "check_thumb", lambda *_a, **_k: (dict(failed), []))
    verdict, _ = cover_thumb.post_render(None, "c", image=image, lines=LINES, identity="", width=180,
                                         measure=lambda pairs: [glyphs.doubt([str(MAIN), str(SECOND)], a, b) for a, b in pairs])
    found = verdict["glyph_doubts"][0]
    assert found["gap"] > found["side"]                                       # the measure alone would have let it pass
    assert verdict["status"] == "FAIL" and found["status"] == "COLLISION_SWITCH" and found["font"] == str(SECOND)
