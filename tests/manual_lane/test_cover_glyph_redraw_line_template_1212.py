"""A line-template candidate whose reader copied a Chinese character as another is drawn again with it in the second font and read
again; the fallback chooser's pick is read like any candidate (h1212-cover-glyph-sticker item 1: src/autoslice/manual_lane/
cover_glyph_redraw.py, cover_blocks_run.py redraw, step6_cover_round.Cover.thumb and pick_cover).

213850 went out through the fallback branch ("全部候选被代码否决 → CPA 看图选择"), whose thumbnail verdict nobody read, on a line-template
candidate, where a glyph switch only failed the candidate."""
from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests"))
import test_cover_blocks_prod as blocks_prod

from src.autoslice.manual_lane import cover_blocks, step6_cover_round
from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult

SWITCH = {"status": "FAIL", "punch_legible": False, "reason": "“纱”抄成了“约”", "image_sha256": "a" * 64,
          "glyph_doubts": [{"status": "COLLISION_SWITCH", "shown": "纱", "read_as": "约", "font": "/f2.ttf"}]}


@blocks_prod.needs_skill
def test_a_line_template_candidate_is_drawn_again_with_the_character_in_the_second_font_and_read_again(tmp_path, monkeypatch):
    """The real media-host tool behind the lane's own _remote_run, on a stand-in media host (a directory)."""
    from src.autoslice.manual_lane import cover_glyph_redraw
    remote_dir = tmp_path / "remote"
    (remote_dir / "cover/cand").mkdir(parents=True)
    clip = tmp_path / "clip"
    (clip / "cover/cand").mkdir(parents=True)

    class Remote:
        def put(self, src, dst):
            shutil.copy(src, dst)

        def get(self, src, dst):
            if not Path(src).is_file():
                raise RuntimeError(f"no such file {src}")
            Path(dst).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(src, dst)

    def run_remote(ctx, name, script, **kw):
        job = re.search(r"cover_blocks_run\.py (\S+\.json)", script).group(1)
        done = subprocess.run([sys.executable, str(REPO / "assets/manual_lane/remote/cover_blocks_run.py"), job], capture_output=True, text=True)
        return SimpleNamespace(rc=done.returncode, stdout=done.stdout, stderr=done.stderr)

    monkeypatch.setattr(cover_blocks, "_run_remote", run_remote)
    monkeypatch.setattr(cover_blocks, "BLOCKS_TOOL", REPO / "assets/manual_lane/remote/cover_blocks_run.py")
    ctx = SimpleNamespace(remote_dir=str(remote_dir), clip_dir=clip, adapters=SimpleNamespace(remote=Remote()))
    (remote_dir / "cover/cand/screenshot.png").write_bytes(b"the first drawing")
    spec = {k: v for k, v in blocks_prod.spec_of(tmp_path).items() if k != "blocks"} | {
        "id": "screenshot", "layout": "top", "lines": [{"text": "婚纱款"}]}
    row = {"id": "screenshot", "spec": spec, "render": {"style_id": None}, "image_sha256": "a" * 64}
    job = {"renderer": str(blocks_prod.RENDERER), "styles": str(blocks_prod.STYLES), "font": str(blocks_prod.FONT)}
    read, process = [], []

    def check(expect):
        read.append(expect)
        return {"status": "PASS", "image_sha256": expect}
    verdict = cover_glyph_redraw.redraw(ctx, job, row, SWITCH, check, process)
    local = clip / "cover/cand/screenshot.png"
    assert verdict["status"] == "PASS" and read == [hashlib.sha256(local.read_bytes()).hexdigest()] == [row["image_sha256"]]
    assert row["spec"]["glyph_fonts"] == ["纱"]                                          # a later redraw keeps the switch
    assert (remote_dir / "cover/cand/screenshot.pre-glyph.png").read_bytes() == b"the first drawing"
    assert any("改用第二字体重画再读：PASS" in line for line in process)


def test_nothing_is_redrawn_without_a_switch_or_on_a_blocks_picture(tmp_path):
    from src.autoslice.manual_lane import cover_glyph_redraw
    ran = []
    ctx = SimpleNamespace(remote_dir="/r", clip_dir=tmp_path)
    plain = {"status": "FAIL", "punch_legible": False, "reason": "「纱」没读出"}
    row = {"id": "screenshot", "spec": {"lines": []}}
    assert cover_glyph_redraw.redraw(ctx, {}, row, plain, ran.append, []) is plain
    blocks = {"id": "screenshot-blocks", "spec": {"blocks": [{"rows": ["字"]}]}}
    assert cover_glyph_redraw.redraw(ctx, {}, blocks, SWITCH, ran.append, []) is SWITCH       # the blocks path redraws its own
    again = {"id": "screenshot", "spec": {"lines": [], "glyph_fonts": ["纱"]}}
    assert cover_glyph_redraw.redraw(ctx, {}, again, SWITCH, ran.append, []) is SWITCH        # drawn so already: the FAIL stands
    assert ran == []


def test_the_fallback_choosers_pick_is_read_like_any_candidate(monkeypatch):
    """pick_cover's last branch: every candidate vetoed in code, the CPA look picks one; its thumbnail verdict now decides (before, the
    verdict was computed and the cover went out whatever it said)."""
    import src.autoslice.manual_lane.step6_cover_fallback as fallback_mod
    rows = [{"id": "ai_sticker", "route": "ai_sticker", "status": "RENDERED", "score": {"status": "VETO", "vetoes": ["CPA_IMAGE_VERDICT_MISSING"]},
             "punch_font_size": 178, "render": {"measured_lines": []}}]
    monkeypatch.setattr(step6_cover_round.cover_redo, "fallback_pool", lambda rows: (rows, rows))
    monkeypatch.setattr(step6_cover_round.cover_redo, "hard_visual_vetoes", lambda row: [])
    monkeypatch.setattr(fallback_mod, "choose_vetoed", lambda *a, **k: {"choice": {"chosen": "ai_sticker", "reason": "作为唯一候选"}, "calls": []})
    monkeypatch.setattr(step6_cover_round, "vision_models", lambda: ("m", "f", "low"), raising=False)
    cv = SimpleNamespace(ctx=SimpleNamespace(), log=SimpleNamespace(rows=rows), calls=[], process=[], thumbs={}, frame_remote="/r/f.png")
    cv.thumb = lambda cid, lines, identity: dict(SWITCH)
    out = step6_cover_round.pick_cover(cv, ["常规三人立牌没了", "改发婚纱款算啥"], "标题", "李豆沙")
    assert isinstance(out, CoverRenderResult), f"the chooser's pick went out with a failing thumbnail: {out}"
    assert not out.ok and out.reason == "COVER_TEXT_UNREADABLE" and "ai_sticker" in out.note
    cv.thumb = lambda cid, lines, identity: {"status": "PASS", "punch_legible": True}
    assert step6_cover_round.pick_cover(cv, ["常规三人立牌没了", "改发婚纱款算啥"], "标题", "李豆沙").chosen == "ai_sticker"


@pytest.mark.parametrize(("doc", "stale"), [
    ({"boxes": {"face": [[1, 2, 3, 4]]}, "chosen": 1.0}, False),                                     # a confirmed face
    ({"boxes": {"person": []}, "chosen": 1.0}, False),                                               # a legacy record: as before
    ({"boxes": {"face": []}, "chosen": 1.0}, True),                                                  # 1587650: unconfirmed, unsearched
    ({"boxes": None, "chosen": 1.0}, True),                                                          # the box reading failed
    ({"boxes": {"face": []}, "chosen": 1.0, "host_face_search": {"far_looked": 6, "status": "HOST_UNVERIFIED"}}, False),   # searched
    ({"boxes": {"face": []}, "chosen": 1.0, "host_face_search": {"far_looked": 2, "status": "SEARCH_INCOMPLETE"}}, True),  # not finished
    ({"boxes": {"face": []}, "chosen": 1.0, "action": {"t": 1.0}}, False),                           # the move's frame
    ({"boxes": {"face": []}, "chosen": 1.0, "host_face_search": {"status": "HOST_ABSENT"}}, False),  # the emote exception
    ({"boxes": {"face": []}, "chosen": 1.0, "base": {"face": [1, 2, 3, 4]},
      "host_face_search": {"status": "HOST_ABSENT"}}, True),                                          # the readings disagree
])
def test_a_frame_record_left_on_an_unconfirmed_host_face_unsearched_is_not_reused(doc, stale):
    from src.autoslice.manual_lane.cover_frame_reuse import unsearched
    assert unsearched(doc) is stale


def test_an_unreadable_candidate_judgement_is_asked_of_the_fallback_model(monkeypatch, tmp_path):
    """213850's sticker: the candidate judge answered `"face":, "keep": []` three times; the verdict was missing and the picture went to the
    fallback chooser as clean.  An answer that is not the JSON object asked for is now asked of the fallback model (cover_confirm.or_fallback)."""
    import importlib.util
    import json
    from fakes import cover_verdict
    remote = Path(__file__).resolve().parents[2] / "assets/manual_lane/remote"
    monkeypatch.syspath_prepend(str(remote))
    spec = importlib.util.spec_from_file_location("judge_fallback_candidates", remote / "cover_candidates.py")
    cc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cc)
    asked = []
    broken = '{"people": {"expected": ["李豆沙"], "present": ["李豆沙"], "reason": "是她"}, "face":, "keep": []}'

    def vision(job, name, question, images, out_dir):
        asked.append((job["judge_model"], name))
        return (broken if job["judge_model"] == "neon" else json.dumps(cover_verdict(("李豆沙",)))), False
    monkeypatch.setattr(cc, "vision", vision)
    answer, _cached, _votes = cc.judge({"judge_model": "neon", "fallback_model": "hydrogen"}, "ai_sticker", "q", "i.png", "f.png", str(tmp_path))
    assert cc.parse_verdict(answer) is not None and asked[:2] == [("neon", "ai_sticker.judge"), ("hydrogen", "ai_sticker.judge.unreadable")]
    asked.clear()
    answer, _cached, _votes = cc.judge({"judge_model": "neon"}, "ai_sticker", "q", "i.png", "f.png", str(tmp_path))     # no fallback model named
    assert cc.parse_verdict(answer) is None and all(model == "neon" for model, _ in asked)
