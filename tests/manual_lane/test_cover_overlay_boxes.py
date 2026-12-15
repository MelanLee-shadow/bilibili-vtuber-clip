"""Public live-stream screenshot covers do not apply automatic local blurring (维护者):
- `pick_frame` still boxes text UI and stream picture overlays for `avoid_ui` camera-window framing while keeping `READING_KEY`
  cache-compatible and enforcing `HOST_IDENTITY_RULE` in both `BOX_QUESTION` and `HEAD_LOCATE`;
- `step6_cover`, `cover_side`, `cover_candidates`, `cover_pack_guests`, `cover_blocks` (including step-9 `rechoose_layout`),
  `cover_glyph_redraw`, and `step6_cover_round` (`new_frame` redo) emit zero automatic `blur` / `blur_src` masks and strip stale
  ones on reuse/redraw/review;
- portrait stage side-fill (`cover_stage`) and collaboration split-panel backdrop (`cover_split`) keep pure composition blur;
- `cover_judge.md` excludes on-screen picture/video figures from `people.present` and exempts discussed screen content in `clean_layers`."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

from PIL import Image, ImageChops, ImageDraw

from fakes import FakeCpa, FakeRemote, make_ctx
from src.autoslice.manual_lane import cover_blocks, cover_glyph_redraw, step6_cover, step6_cover_round, step6_title
from src.autoslice.manual_lane.adapters import RemoteResult

ROOT = Path(__file__).resolve().parents[2]


def _remote_mod(name: str):
    sys.path.insert(0, str(ROOT / "assets/manual_lane/remote"))
    spec = importlib.util.spec_from_file_location(f"noblur_{name}", ROOT / f"assets/manual_lane/remote/{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_frame_ui_reading_keeps_overlay_boxes_for_avoidance_and_protects_live_host_identity():
    pick = _remote_mod("pick_frame")
    crop_mod = _remote_mod("cover_face_crop")
    ui = pick.BOX_QUESTION.split("person：")[0]
    for kind in ("表情包", "漫画格", "贴纸", "装饰图", "图片小窗"):
        assert kind in ui, kind
    assert "有没有字都算" in ui and "整张图" in ui
    assert pick.LEGACY_BOX_QUESTION in pick.READING_KEY
    assert pick.BOX_QUESTION.startswith(pick.LEGACY_BOX_QUESTION) and "guest_faces" in pick.BOX_QUESTION
    assert pick.HOST_IDENTITY_RULE in pick.BOX_QUESTION
    assert pick.HOST_IDENTITY_RULE in crop_mod.HEAD_LOCATE


def test_cover_judge_excludes_screen_figures_from_people_and_exempts_discussed_content_without_blur_enforcement():
    judge = (ROOT / "assets/manual_lane/prompts/cover_judge.md").read_text(encoding="utf-8")
    people_line = next(x for x in judge.splitlines() if x.startswith("- people"))
    clean_line = next(x for x in judge.splitlines() if x.startswith("- clean_layers"))
    assert "画中图" in people_line and "不算在场参与者" in people_line
    assert "叠加的图片小窗或贴图" in clean_line and "漫画格" in clean_line and "判 false" in clean_line
    assert "与本片故事无关" in clean_line and "正在展示、观看或谈论的画面内容" in clean_line
    assert "模糊" not in clean_line


def test_no_local_blur_is_emitted_or_carried_across_production_redo_blocks_review_and_glyph_redraw(tmp_path, monkeypatch):
    side = _remote_mod("cover_side")
    cc = _remote_mod("cover_candidates")
    pack = _remote_mod("cover_pack_guests")

    chat = [45, 290, 290, 760]
    fishing_pic = [292, 244, 792, 1080]
    host_face = [1060, 450, 1320, 760]
    boxes = {
        "danmaku": [chat, fishing_pic],
        "person": [[950, 207, 1480, 1080]],
        "face": [host_face],
        "guest": [],
        "guest_faces": [],
    }
    blur, keep = step6_title._cover_regions(boxes)
    assert blur == [] and keep == []
    ui_spec = step6_cover.frame_ui_spec(boxes, [[0, 0, 100, 100]])
    assert ui_spec["blur_src"] == []
    assert chat in ui_spec["avoid_src"] and fishing_pic in ui_spec["avoid_src"]
    # Unmatched room bars also join avoid_src / room_bars_src for framing avoidance, never blur_src
    assert [44, 15, 607, 79] in ui_spec["avoid_src"] and ui_spec["room_bars_src"] == [[44, 15, 607, 79], fishing_pic]

    # Stale blur/blur_src in an on-disk screenshot_spec (reuse / _recrop) are stripped by read_frame_spec & prepare_background
    frame = tmp_path / "frame.png"
    im = Image.new("RGB", (1920, 1080), (180, 205, 220))
    draw = ImageDraw.Draw(im)
    for x in range(0, 1920, 10):
        draw.line([(x, 0), (x, 1079)], fill=(40, 60, 80), width=2)
    im.save(frame)
    stale_spec_path = tmp_path / "spec.json"
    stale_spec_path.write_text(json.dumps({
        **ui_spec,
        "blur": [[292, 244, 792, 1080]],
        "blur_src": [[45, 290, 290, 760]],
    }), encoding="utf-8")
    loaded = side.read_frame_spec({"screenshot_spec": str(stale_spec_path), "frame": str(frame)})
    assert "blur" not in loaded and loaded["blur_src"] == []

    # Cutout / ai_sticker background preparation does not copy stale blur/blur_src onto candidate spec
    cand_spec = {"id": "ai_sticker", "frame": str(frame), "stickers": []}
    run_stub = SimpleNamespace(
        job={"screenshot_spec": str(stale_spec_path), "frame": str(frame), "source_person_boxes": boxes["person"], "source_guest_boxes": []},
        frame=str(frame),
        column=SimpleNamespace(template={"template_id": "side-left", "text": "left", "rows": "lines", "framing": {"face_frac": 0.36, "face_x_frac": 0.72, "face_top_frac": None}}),
        rules={k: v for k, v in step6_cover.rules("cover").items() if not (k.startswith("_") or k.endswith("_source") or k == "source")},
        plans={},
        renderer=SimpleNamespace(BLUR_FEATHER=7),
        _frame_head=(host_face, 207),
    )
    if cand_spec["frame"] == run_stub.frame:
        cand_spec["blur_src"] = []
    side.prepare_background(run_stub, "ai_sticker", cand_spec, None)
    assert cand_spec.get("blur", []) == [] and cand_spec.get("blur_src", []) == []

    # Pack body_cover / screenshot / game_host notes and specs carry no local blur
    seen_pack = []
    monkeypatch.setattr(pack, "cover", lambda _r, route, host, note, main_emote=None, blur=None: seen_pack.append((route, note, blur)))
    pack_run = SimpleNamespace(
        frame=str(frame),
        job={"source_person_boxes": boxes["person"], "source_guest_boxes": [], "source_guest_boxes_unknown": False},
        fail=lambda *_a: (_ for _ in ()).throw(AssertionError("unexpected fail")),
    )
    pack.screenshot(pack_run, host_face, [[1, 2, 3, 4]], head_top=207, spec={"blur": [[1, 2, 3, 4]], "blur_src": [[5, 6, 7, 8]]})
    assert seen_pack == [("screenshot", "直播截图", [])]

    # cover_blocks.block_spec (used by step-6 blocks AND step-9 review `rechoose_layout`) strips legacy blur & blur_src
    winner = {
        "id": "screenshot",
        "face_measured": host_face,
        "spec": {
            "id": "screenshot", "frame": str(frame), "crop": [8, 207, 1552],
            "lines": [{"text": "旧字"}], "layout": "left",
            "blur": [[292, 244, 792, 1080]], "blur_src": [[45, 290, 290, 760]],
            "keep": [],
        },
    }
    bspec = cover_blocks.block_spec(winner)
    assert isinstance(bspec, dict) and "blur" not in bspec and "blur_src" not in bspec

    # cover_glyph_redraw.redraw & legibility_redraw strip legacy blur & blur_src before remote redraw
    captured_jobs = []
    monkeypatch.setattr(cover_glyph_redraw, "_remote_run", lambda _ctx, _tag, payload: (captured_jobs.append(payload), {"status": "REFUSED", "code": "SKIP"})[1])
    monkeypatch.setattr(cover_glyph_redraw, "switched_of", lambda _v: ["钓"])
    row_with_stale_blur = {
        "id": "screenshot",
        "render": {"style_id": "s2-pink-blue-tm4-r55-dark"},
        "spec": {"frame": str(frame), "lines": [{"text": "钓鱼"}], "blur": [[1, 1, 9, 9]], "blur_src": [[2, 2, 8, 8]]},
    }
    fake_job = {"renderer": "r.py", "styles": "s.json", "font": "f.ttf"}
    ctx_stub = SimpleNamespace(remote_dir="/r/c", clip_dir=tmp_path)
    cover_glyph_redraw.redraw(ctx_stub, fake_job, dict(row_with_stale_blur), {"status": "FAIL"}, lambda _s: {"status": "FAIL"}, [])
    cover_glyph_redraw.legibility_redraw(ctx_stub, fake_job, dict(row_with_stale_blur), {"status": "FAIL", "punch_legible": False}, lambda _s: {"status": "FAIL"}, [])
    assert len(captured_jobs) == 2
    for sent in captured_jobs:
        assert "blur" not in sent["spec"] and "blur_src" not in sent["spec"]

    # step6_cover_round.Cover.new_frame (redo branch) writes spec-r2.json with blur_src == [] and no blur key
    def on_script(name, _body, remote):
        if name.startswith("s6-cover-redo-boxes"):
            remote.files["/r/clip/cover/boxes-r2.json"] = json.dumps({"boxes": boxes, "frame_size": [1920, 1080], "calls": []}).encode()
        return RemoteResult(0, "", "")

    remote = FakeRemote(on_script=on_script)
    ctx = make_ctx(tmp_path / "redo", remote=remote, cpa=FakeCpa([]))
    (ctx.clip_dir / "cover").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "cover/frames.json").write_text(json.dumps({"checked": [{"t": 10.0, "verdict": "CLEAN"}, {"t": 14.0, "verdict": "CLEAN"}]}), encoding="utf-8")
    cv = step6_cover_round.Cover(
        ctx=ctx,
        job={"brief": {}, "guest_assets": []},
        spec={"frame": "/r/clip/cover/frame.png", "avoid_src": [chat], "blur": [[1, 2, 3, 4]], "blur_src": [[5, 6, 7, 8]]},
        plan={"participants": ["李豆沙"]},
        routes=["screenshot"],
        times=[10.0, 14.0],
        budget=step6_cover.RetryBudget(2),
        frame_remote="/r/clip/cover/frame.png",
    )
    cv.log.frames.append(10.0)
    moved_t, moved = cv.new_frame(2, {"screenshot": {"score": {"vetoes": ["HOST_FACE_NOT_FOUND"]}}})
    assert moved_t == 14.0 and moved
    redo_spec = json.loads((ctx.clip_dir / "cover/spec-r2.json").read_text(encoding="utf-8"))
    assert "blur" not in redo_spec and redo_spec["blur_src"] == []
    assert chat in redo_spec["avoid_src"]

    # Real renderer background verification: zero pixels blurred anywhere in the cropped window
    if step6_cover.COVER_RENDERER.is_file():
        r_mod = cc.load(str(step6_cover.COVER_RENDERER), "noblur_real_renderer")
        bg_out = r_mod.background({"frame": str(frame), "crop": [8, 207, 1552], **ui_spec}).convert("RGB")
        bg_ref = r_mod.background({"frame": str(frame), "crop": [8, 207, 1552]}).convert("RGB")
        assert ImageChops.difference(bg_out, bg_ref).getbbox() is None
