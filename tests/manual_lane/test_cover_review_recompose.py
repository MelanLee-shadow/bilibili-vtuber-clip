"""Review composition uses the picked source and only stages audited outputs."""

import io
import importlib
import json
import os
import re
import runpy
import shutil
import sys
import urllib.request
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from fakes import FakeCpa, FakeRemote, cover_verdict, make_ctx
from src.autoslice import cover_layout_rotation
from src.autoslice.manual_lane import review_cover_recompose as recompose
from src.autoslice.manual_lane.adapters import RemoteResult

HOST = "李豆沙"
GUESTS = ["安晚awa", "礼墨Sumi"]
PEOPLE = [HOST, *GUESTS]
FACES = [[560, 540, 880, 920], [1475, 450, 1690, 605], [1480, 730, 1700, 890]]


def _bytes(im, fmt="PNG"):
    output = io.BytesIO()
    im.save(output, format=fmt)
    return output.getvalue()


def _case(tmp_path, monkeypatch, *, fault=None):
    table_path = recompose.step6_cover.cover_layout_table()
    table = cover_layout_rotation.load_table(table_path)
    template = next(row for row in table["templates"] if row["template_id"] == "collab-stacked")
    monkeypatch.setattr(recompose, "_tools", lambda: {"layouts.json": table_path})
    assets = [{
        "name": name, "asset_id": str(i), "kind": "body", "src": f"/r/people/{i}.png",
        "sha256": recompose._sha(name.encode()), "source_url": f"https://example.invalid/{i}",
        "fig": [0, 0, 200, 200], "face": [50, 0, 100, 100],
    } for i, name in enumerate(GUESTS)]
    official = {"people": [{"name": name, "assets": [{"id": str(i), "kind": "body",
                 "sha256": assets[i]["sha256"], "source_url": assets[i]["source_url"], "file": f"{i}.png"}]}
                 for i, name in enumerate(GUESTS)]}
    monkeypatch.setattr(recompose.cover_guests, "load_manifest", lambda: official)
    monkeypatch.setattr(recompose.cover_guests, "media_root", lambda _: "/r/people")
    monkeypatch.setattr(recompose.cover_guests, "roster", lambda *a, **kw: {
        "present": GUESTS, "mentioned": [], "needed_on_cover": GUESTS, "required": GUESTS,
        "missing": [], "source": "pack", "line_speakers": [HOST],
    })
    cpa = [{"kind": "vision", "candidate": "screenshot.judge", "model": "fake", "rc": 0}]
    launches = []

    def remote_script(name, body, remote):
        assert name.startswith("s9-cover-recompose-")
        root = re.search(r"(/r/clip/cover/review-recompose/[0-9a-f]+)/launcher.py", body).group(1)
        if root in launches:
            return RemoteResult(24, "", "")
        launches.append(root)
        request_bytes = remote.files[f"{root}/request.json"]
        request = json.loads(request_bytes)
        job = request["job"]
        assert job["routes"] == ["screenshot"] and job["layout_reuse_only"]
        assert job["host_asset"] is None and job["emote"] is None
        assert job["out"].startswith(root + "/") and job["work"].startswith(root + "/")
        assert [asset["sha256"] for asset in job["guest_assets"]] == [asset["sha256"] for asset in assets]
        assert request["source_frame"] == "/r/clip/cover/frame.png"
        assert "unexpected image generation" in remote.files[f"{root}/launcher.py"].decode()
        if fault == "interrupt":
            return RemoteResult(24, "", "")
        px = 132 if fault == "small" else 145
        layout = {"template_id": template["template_id"], "tried": [template["template_id"]], "rows": "lines",
                  "text": "top", "punch_px": px, "punch_floor_px": 140, "fallback": None,
                  "table_sha256": table["table_sha256"]}
        background = Image.new("RGB", (1920, 1080), "white")
        mask = Image.new("L", background.size)
        limits = FACES[1] if fault == "blocked" else [560, 160, 880, 260]
        ImageDraw.Draw(mask).rectangle(limits, fill=255)
        image = background.copy()
        image.paste("black", mask=mask)
        output_name = "screenshot"
        artifacts = {output_name + "." + suffix: _bytes(im, fmt) for suffix, im, fmt in (
            ("png", image, "PNG"), ("jpg", image, "JPEG"), ("pre-overlay.png", background, "PNG"),
            ("title-mask.png", mask, "PNG"))}
        audit = {"status": "PASS", "font_sha256": request["font_sha256"],
                 "background_rgb_sha256": recompose._sha(background.tobytes()),
                 "mask_pixel_sha256": recompose._sha(mask.tobytes()),
                 "final_rgb_sha256": recompose._sha(image.tobytes())}
        composition = "collab_portraits" if fault == "unchanged" else "collab_stacked"
        verdict = cover_verdict(people=tuple(PEOPLE), face=FACES[0], clean=False)
        verdict["people"]["expected"] = PEOPLE
        verdict["face_judge"] = FACES[0]
        if fault == "identity":
            verdict["identity"] = {**verdict["identity"], "pass": False}
        row = {"id": output_name, "route": output_name, "status": "RENDERED",
               "face_measured": FACES[0], "guest_face_measured": FACES[1], "guest_faces_measured": FACES[1:],
               "cover_layout": layout, "punch_floor_px": 140, "punch_font_size": px, "pixel_audit": audit,
               "verdict": verdict, "image_sha256": recompose._sha(artifacts[output_name + ".png"]),
               "crop_plan": {"layout": "stacked"}, "note": "直播截图；嘉宾为官方图",
               "guests_on_cover": [{**asset, "face": face} for asset, face in zip(assets, FACES[1:], strict=True)],
               "spec": {"composition": composition, "frame": f"{job['work']}/screenshot.stacked.png",
                        "lines": [{"text": text} for text in job["lines"]]},
               "render": {"template_id": template["template_id"], "composition": composition, "layout": "top",
                          "sizes": [px], "measured_lines": [{"x": 560, "y": 160, "w": 320, "h": 100}],
                          "style_selection": {"style_id": "test"}}}
        rc = 0
        if fault == "small":
            rc = 23
            row = {"id": output_name, "route": output_name, "status": "RENDER_FAILED",
                   "failure": f"LAYOUT_TEXT_REFUSED: {template['template_id']}: punch_below_floor: 132px < 140px"}
        if fault == "audit":
            row = {"id": output_name, "route": output_name,
                   "failure": f"LAYOUT_INAPPLICABLE: {template['template_id']}: PIXEL_AUDIT_FAILED: changed"}
        result = recompose._json({"rows": [row], "calls": cpa, "frame_sha256": request["frame_sha256"],
                                  "routes": [output_name], "layouts": {output_name: layout}})
        for key, data in artifacts.items():
            remote.files[f"{root}/output/{key}"] = data
        remote.files[f"{root}/output/result.json"] = result
        remote.files[f"{root}/execution.json"] = recompose._json(
            {"request_sha256": recompose._sha(request_bytes), "result_sha256": recompose._sha(result),
             "artifacts": {key: recompose._sha(data) for key, data in artifacts.items()}, "rc": rc, "calls": cpa})
        return RemoteResult(rc, "", "")

    remote = FakeRemote(on_script=remote_script)
    ctx = make_ctx(tmp_path, remote=remote, cpa=FakeCpa([]), session={"participants": [[n] for n in PEOPLE]})
    cover = ctx.clip_dir / "cover"
    (cover / "cand").mkdir(parents=True)
    (ctx.clip_dir / "subs").mkdir()
    (ctx.clip_dir / "subs/final.srt").write_text("已审核", encoding="utf-8")
    original = b"picked-cover"
    image_sha = recompose._sha(original)
    row = {"route": "screenshot", "status": "RENDERED", "image_sha256": image_sha,
           "spec": {"composition": "collab_bodies"},
           "pixel_audit": {"status": "PASS", "font_sha256": "b"*64, "background_rgb_sha256": "c"*64},
           "guests_on_cover": assets, "cover_layout": {"facts": {"people": "panels", "route": "screenshot",
                                                                 "small_game_host": True, "guest_line": False}}}
    choose = {"chosen": "screenshot", "participants": PEOPLE, "recent": {}}
    frame = "/r/clip/cover/frame.png"
    spec = "/r/clip/cover/spec.json"
    job = {"frame": frame, "screenshot_spec": spec, "guest_assets": assets, "needed_on_cover": GUESTS,
           "routes": ["screenshot"], "guest_boxes": [], "source_guest_boxes": [], "source_guest_boxes_unknown": False,
           "font": f"/r/clip/cover/fonts/{Path(recompose.step6_cover.COVER_FONT_REMOTE).name}", "host_name": HOST,
           "content_sha256": "a"*64, "judge_model": "fake", "fallback_model": "", "fallback_effort": "low",
           "rules": {"punch_floor_px": 140}, "identity": "真实身份", "peers": False, "peer_names": []}
    originals = {cover / "cover.png": original, cover / "cand/screenshot.png": original,
                 cover / "cand/choose.json": recompose._json(choose)}
    for path, data in originals.items():
        path.write_bytes(data)
    for name in ("job.json", "job-screenshot.json"):
        (cover / name).write_bytes(recompose._json(job))
    (cover / "cand/result-screenshot.json").write_bytes(recompose._json(
        {"rows": [row], "routes": ["screenshot"], "frame_sha256": "d"*64}))
    remote.files[spec] = recompose._json({"frame": frame})
    kwargs = dict(choice=choose, row=row, template=template, table=table, lines=["这也可以吗"],
                  title="【李豆沙】测试联动", column_rows=None, history=[], session_history=[], cpa_calls=[])
    return ctx, kwargs, originals, launches


def test_new_pack_layout_stays_isolated_and_resumes_without_extra_calls(tmp_path, monkeypatch):
    ctx, kwargs, originals, launches = _case(tmp_path, monkeypatch)
    result = recompose.render(ctx, **kwargs)
    assert result.row["score"]["status"] == "ELIGIBLE"
    assert "CPA_VETO:clean_layers" in result.row["score"]["advice"]
    assert result.evidence["pack_layout"] == "stacked"
    assert result.evidence["frame_sha256"] == "d" * 64
    assert result.guest_receipt["actually_visible"] == GUESTS
    assert len(kwargs["cpa_calls"]) == 1
    assert recompose.render(ctx, **kwargs) == result
    assert len(launches) == len(kwargs["cpa_calls"]) == 1
    assert {path: path.read_bytes() for path in originals} == originals


def test_history_drift_cannot_create_a_second_attempt_for_the_same_request(tmp_path, monkeypatch):
    ctx, kwargs, originals, launches = _case(tmp_path, monkeypatch)
    recompose.render(ctx, **kwargs)
    kwargs["history"] = ["side-left"]
    with pytest.raises(recompose.RecompositionError, match="STAGED_REQUEST_CHANGED"):
        recompose.render(ctx, **kwargs)
    assert len(launches) == len(kwargs["cpa_calls"]) == 1
    assert {path: path.read_bytes() for path in originals} == originals


@pytest.mark.parametrize(("fault", "pattern"), [
    ("identity", "PICTURE_VETO"),
    ("unchanged", "LAYOUT_RECEIPT_MISMATCH"), ("audit", "PIXEL_AUDIT_FAILED"),
])
def test_safety_and_evidence_refusals_are_hard_failures(tmp_path, monkeypatch, fault, pattern):
    ctx, kwargs, originals, _ = _case(tmp_path, monkeypatch, fault=fault)
    with pytest.raises(recompose.RecompositionError, match=pattern):
        recompose.render(ctx, **kwargs)
    assert {path: path.read_bytes() for path in originals} == originals
    assert len(kwargs["cpa_calls"]) == 1


def test_text_covering_a_face_refuses_the_layout_without_adopting_it(tmp_path, monkeypatch):
    ctx, kwargs, originals, _ = _case(tmp_path, monkeypatch, fault="blocked")
    with pytest.raises(recompose.LayoutRefused, match="文字压到脸"):
        recompose.render(ctx, **kwargs)
    assert {path: path.read_bytes() for path in originals} == originals


def test_preferred_floor_refusal_exposes_size_for_soft_order(tmp_path, monkeypatch):
    ctx, kwargs, _, _ = _case(tmp_path, monkeypatch, fault="small")
    with pytest.raises(recompose.LayoutRefused) as failure:
        recompose.render(ctx, **kwargs)
    assert (failure.value.font_px, failure.value.floor_px) == (132, 140)


def test_unknown_remote_completion_never_starts_the_same_model_work_twice(tmp_path, monkeypatch):
    ctx, kwargs, _, launches = _case(tmp_path, monkeypatch, fault="interrupt")
    for _ in range(2):
        with pytest.raises(recompose.RecompositionError, match="RECEIPT_MISSING"):
            recompose.render(ctx, **kwargs)
    assert len(launches) == 1 and not kwargs["cpa_calls"]


@pytest.mark.parametrize("relative", ["frame.png", "guests/0.png"])
def test_staged_launcher_rejects_frame_or_official_asset_digest_drift(tmp_path, monkeypatch, relative):
    source = tmp_path / "original.png"
    source.write_bytes(b"changed source")
    attempt = tmp_path / "attempt"
    attempt.mkdir()
    # The input gate must stop before import or provider use even if this simulated tool is available.
    (attempt / "cover_candidates.py").write_text('raise AssertionError("candidate tool started")')
    request = {"tools": {}, "copies": [[relative, str(source), recompose._sha(b"verified original")]]}
    (attempt / "request.json").write_bytes(recompose._json(request))
    monkeypatch.setattr(sys, "argv", ["launcher.py", str(attempt)])
    monkeypatch.syspath_prepend(str(attempt))
    with pytest.raises(SystemExit, match="1"):
        exec(compile(recompose._LAUNCHER, "launcher.py", "exec"), {})
    receipt = json.loads((attempt / "execution.json").read_bytes())
    assert receipt["rc"] == 1 and receipt["calls"] == []
    assert receipt["detail"] == "ValueError: input digest changed: " + relative
    assert source.read_bytes() == b"changed source"


@pytest.mark.parametrize(("target", "composition"), [("collab-stacked", "collab_stacked"), ("panels-top", "split_panels")])
def test_launcher_recomposes_real_collaboration_pixels_without_network(tmp_path, monkeypatch, target, composition):
    from src.autoslice.manual_lane.lane_rules import rules

    font = Path(os.environ.get("LIDOUSHA_COVER_FONT") or Path.home() / ".local/share/fonts/lidousha/RuiZiZhenYan.ttf")
    if not font.is_file() or not recompose.step6_cover.COVER_RENDERER.is_file():
        pytest.skip("local cover font or renderer unavailable")
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **kw: pytest.fail("online request in offline cover test"))
    media = tmp_path / "media" / "clip"
    original = media / "cover"
    original.mkdir(parents=True)
    stage = recompose._tools()
    for relative, source in stage.items():
        destination = original / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
    original_font = original / "fonts" / Path(recompose.step6_cover.COVER_FONT_REMOTE).name
    shutil.copyfile(font, original_font)
    host_face = [810, 750, 990, 918] if target == "panels-top" else [670, 550, 805, 740]
    host_head_top = 600 if target == "panels-top" else 520
    frame = original / "frame.png"
    scene = Image.new("RGB", (1920, 1080), "#404047")
    draw = ImageDraw.Draw(scene)
    draw.rectangle((990, 380, 1919, 1079), fill="#655d83")
    draw.ellipse((host_face[0] - 20, host_head_top, host_face[2] + 20, host_face[3] + 40), fill="#e6b783")
    scene.save(frame)
    frame_sha = recompose._sha(frame.read_bytes())
    spec = original / "spec.json"
    spec.write_bytes(recompose._json({"id": "screenshot", "frame": str(frame), "crop": [0, 0, 1920]}))
    people_root = media.parent / "people"
    people_root.mkdir()
    assets, official = [], []
    figure, guest_face = [20, 30, 280, 400], [90, 95, 210, 260]
    for idx, (name, color) in enumerate(zip(GUESTS, ("#008fab", "#a63696"), strict=True)):
        image = Image.new("RGBA", (300, 400))
        draw = ImageDraw.Draw(image)
        draw.ellipse((20, 30, 279, 325), fill=color)
        draw.rectangle((40, 260, 259, 399), fill=color)
        draw.rectangle(guest_face, fill="#ead1b5")
        file = people_root / f"{idx}.png"
        image.save(file)
        digest, source_url = recompose._sha(file.read_bytes()), f"https://example.invalid/{idx}"
        assets.append({"name": name, "asset_id": str(idx), "kind": "body", "src": str(file), "sha256": digest,
                       "source_url": source_url, "fig": figure, "face": guest_face})
        official.append({"name": name, "assets": [{"id": str(idx), "kind": "body", "file": file.name,
                         "sha256": digest, "source_url": source_url, "fig": figure, "face": guest_face}]})
    monkeypatch.setattr(recompose.cover_guests, "load_manifest", lambda: {"people": official})
    monkeypatch.setattr(recompose.cover_guests, "media_root", lambda _: str(people_root))
    monkeypatch.setattr(recompose.cover_guests, "roster", lambda *a, **kw: {
        "present": GUESTS, "mentioned": [], "needed_on_cover": GUESTS, "required": GUESTS, "missing": [],
        "source": "pack", "line_speakers": [HOST],
    })

    def fake_vision(_job, name, _question, images, _out_dir, *, calls):
        assert recompose._sha(Path(images[-1][0]).read_bytes()) == frame_sha
        calls.append({"kind": "vision", "candidate": name, "model": "offline-vision", "rc": 0})
        if name == "locate-screenshot-head":
            answer = {"host_face": host_face, "host_head_top": host_head_top, "game_screen": True}
        elif name == "screenshot.judge":
            assert Path(images[0][0]).is_file()
            answer = cover_verdict(people=tuple(PEOPLE), face=(625, 580, 810, 860))
            answer["people"]["expected"] = PEOPLE
        else:
            pytest.fail(f"unexpected model call: {name}")
        return json.dumps(answer, ensure_ascii=False), False

    def offline(entry, *args):
        # Load the staged modules just as the media subprocess does, then remove those imports from the test process.
        names = {path.stem for path in map(Path, stage) if path.suffix == ".py"}
        saved = {name: sys.modules.pop(name, None) for name in names}
        try:
            with monkeypatch.context() as isolated:
                isolated.setattr(sys, "path", [str(entry.parent), *sys.path])
                isolated.setattr(sys, "argv", [str(entry), *map(str, args)])
                isolated.setattr(sys, "dont_write_bytecode", True)
                isolated.setenv("LIDOUSHA_COVER_LATIN_FONT", str(original / "fonts" / recompose.step6_cover.COVER_LATIN_FONT.name))
                isolated.setattr(importlib.import_module("cover_vision"), "vision", fake_vision)
                with pytest.raises(SystemExit) as exit_status:
                    runpy.run_path(str(entry), run_name="__main__")
                return RemoteResult(exit_status.value.code, "", "")
        finally:
            for name, module in saved.items():
                if module is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = module

    class OfflineMedia(FakeRemote):
        def put(self, local, remote_path):
            target = Path(remote_path)
            assert target.is_relative_to(media / "cover/review-recompose")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(local, target)

        def get(self, remote_path, local):
            assert Path(remote_path).is_relative_to(media)
            shutil.copyfile(remote_path, local)

        def run_script(self, *, name, body, timeout):
            assert name.startswith("s9-cover-recompose-")
            launch = Path(re.search(r"(/[A-Za-z0-9_./-]+/launcher\.py) ", body).group(1))
            assert launch.is_relative_to(media / "cover/review-recompose")
            return offline(launch, launch.parent)

    ctx = make_ctx(tmp_path / "task", remote=OfflineMedia(), cpa=FakeCpa([]),
                   session={"participants": [[name] for name in PEOPLE]}, remote_dir=str(media))
    local = ctx.clip_dir / "cover"
    (local / "cand").mkdir(parents=True)
    (ctx.clip_dir / "subs").mkdir()
    (ctx.clip_dir / "subs/final.srt").write_text("不行", encoding="utf-8")
    job_path = original / "job.json"
    picked = original / "cand"
    job = {"frame": str(frame), "screenshot_spec": str(spec), "guest_assets": assets, "needed_on_cover": GUESTS,
           "routes": ["screenshot"], "guest_boxes": [], "source_guest_boxes": [], "source_guest_boxes_unknown": False,
           "source_person_boxes": [[host_face[0] - 20, host_head_top, host_face[2] + 20, min(1080, host_face[3] + 40)]],
           "font": str(original_font), "host_name": HOST,
           "content_sha256": "a"*64, "judge_model": "offline-vision", "fallback_model": "", "fallback_effort": "low",
           "rules": rules("cover"), "identity": "合成主播图", "peers": False, "peer_names": [], "lines": ["太难"],
           "line_speakers": [HOST], "host_box": host_face, "brief": {}, "game_screen": True,
           "judge_question": "offline test of initial composition", "layout_target": "collab-portraits",
           "out": str(picked), "work": str(original / "work"), "result": "result-screenshot.json",
           **{key: str(original / relative) for key, relative in (
               ("renderer", "render_cover.py"), ("styles", "styles.json"), ("layouts", "layouts.json"),
               ("redraw", "redraw_background.py"))}}
    job_path.write_bytes(recompose._json(job))
    first = offline(original / "cover_candidates.py", job_path)
    result_path = picked / "result-screenshot.json"
    source_result = json.loads(result_path.read_bytes())
    assert first.rc == 0, source_result["rows"]
    row, = source_result["rows"]
    assert row["spec"]["composition"] == "collab_portraits"
    for name in ("job.json", "job-screenshot.json"):
        shutil.copyfile(job_path, local / name)
    shutil.copyfile(result_path, local / "cand/result-screenshot.json")
    choose = {"chosen": "screenshot", "participants": PEOPLE, "recent": {}}
    originals = {local / "cover.png": (picked / "screenshot.png").read_bytes(),
                 local / "cand/screenshot.png": (picked / "screenshot.png").read_bytes(),
                 local / "cand/choose.json": recompose._json(choose)}
    for path, data in originals.items():
        path.write_bytes(data)
    table = cover_layout_rotation.load_table(stage["layouts.json"])
    template = next(row for row in table["templates"] if row["template_id"] == target)
    calls = []
    result = recompose.render(ctx, choice=choose, row=row, template=template, table=table, lines=["不行"],
                              title="【李豆沙】测试真实合成", column_rows=None, history=[], session_history=[], cpa_calls=calls)
    assert result.rendered["spec"]["composition"] == composition
    assert result.evidence["frame_sha256"] == source_result["frame_sha256"] == frame_sha
    audit = result.rendered["pixel_audit"]
    assert audit["status"] == "PASS"
    assert audit["background_rgb_sha256"] != row["pixel_audit"]["background_rgb_sha256"]
    assert audit["font_sha256"] == row["pixel_audit"]["font_sha256"] == recompose._sha(font.read_bytes())
    assert result.evidence["image_sha256"] == recompose._sha(result.artifacts["cover.png"].read_bytes())
    assert [guest["sha256"] for guest in result.guest_receipt["on_cover"]] == [asset["sha256"] for asset in assets]
    assert [call["kind"] for call in calls] == ["vision", "vision"]
    assert all(path.read_bytes() == data for path, data in originals.items())
