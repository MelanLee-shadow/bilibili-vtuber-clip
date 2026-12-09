import io
import json
from pathlib import Path

from PIL import Image
import pytest

from scripts import compare_cover_u608 as compare


def _json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _image(color):
    image = Image.new("RGB", (1920, 1080), color)
    data = io.BytesIO()
    image.save(data, format="PNG")
    return data.getvalue(), compare.sha(image.tobytes())


def _clip(root, relative, cover, rgb_sha, *, subtitles="same subtitles", title="<script>x</script>"):
    path = root / relative
    _json(path / "cover/cand/choose.json", {
        "chosen": "screenshot", "cover_lines": ["wow"], "rows": [{
            "id": "screenshot", "status": "RENDERED", "punch_px": 180,
            "cover_layout": {"template_id": "side-left", "fallback": None},
            "pixel_audit": {"status": "PASS", "final_rgb_sha256": rgb_sha},
        }],
    })
    _json(path / "cover/job.json", {"out": str(path / "cover/cand"),
                                     "content_sha256": compare.sha(subtitles.encode())})
    _json(path / "title/candidates.json", {"cover_lines": ["wow"], "cover_route": {
        "method": "skill.candidates", "chosen": {"id": "screenshot", "template_id": "side-left"}}})
    _json(path.parent.parent / "state" / f"{path.name}.json", {
        "clip": {"cid": path.name}, "steps": {"title_cover": {"status": "DONE", "products": {
            "cover": str(path / "cover/cover.png"), "choose": str(path / "cover/cand/choose.json"),
            "candidates": str(path / "title/candidates.json")}}}})
    for relative, data in (("cover/cand/screenshot.png", cover), ("cover/cover.png", cover),
                           ("subs/final.srt", subtitles.encode()), ("title/title.txt", title.encode())):
        target = path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return path


@pytest.fixture
def inputs(tmp_path):
    production, scratch = tmp_path / "production", tmp_path / "scratch"
    production.mkdir()
    scratch.mkdir()
    manifest = scratch / "clips.json"
    clips = [{"id": f"clip {index}", "old": f"task/clips/c{index}"} for index in range(10)]
    command = ["--production-root", str(production), "--scratch-root", str(scratch),
               "--manifest", str(manifest), "--run-name", "comparison"]
    return production, scratch, manifest, clips, command


def test_paired_covers_are_snapshotted_and_mismatches_are_visible(inputs):
    production, scratch, manifest, clips, command = inputs
    old_cover, old_rgb = _image("blue")
    new_cover, new_rgb = _image("pink")
    for item in clips[:5]:
        item["new"] = "experiment/clips/" + Path(item["old"]).name
        _clip(production, item["old"], old_cover, old_rgb)
    clips[0]["id"] = '<img src="x">'
    external = _clip(scratch, clips[0]["new"], new_cover, new_rgb)
    _clip(scratch, clips[1]["new"], new_cover, new_rgb, subtitles="different")
    _clip(scratch, clips[2]["new"], new_cover, old_rgb)
    (scratch / clips[3]["new"]).symlink_to(production / clips[3]["old"], target_is_directory=True)
    copied = _clip(scratch, clips[4]["new"], new_cover, new_rgb)
    (copied / "cover/job.json").write_bytes((production / clips[4]["old"] / "cover/job.json").read_bytes())
    _json(manifest, clips)

    assert compare.main(command) == 1
    out = scratch / "comparison"
    report = json.loads((out / "comparison.json").read_text())
    assert report["counts"] == {"WORKFLOW_PAIR": 1, "REPLAY_PAIR": 0, "FAILED": 9}
    assert report["new_workflow_started"] is False
    assert report["clips"][0]["same_rgb"] is False
    assert "final.srt SHA-256 differ" in report["clips"][1]["failure"]["detail"]
    assert "pixel audit" in report["clips"][2]["failure"]["detail"]
    assert "escapes" in report["clips"][3]["failure"]["detail"]
    assert "outside scratch" in report["clips"][4]["failure"]["detail"]
    html = (out / "index.html").read_text()
    assert "&lt;img src=&quot;x&quot;&gt;" in html and "<script>" not in html
    assert 'src="01/new-180.png"' in html and 'src="01/old.png"' in html
    assert not (out / "02/new.png").exists()
    assert (production / clips[0]["old"] / "cover/cover.png").read_bytes() == old_cover
    (external / "cover/cover.png").write_bytes(old_cover)
    assert (out / "01/new.png").read_bytes() == new_cover

    with pytest.raises(SystemExit) as refusal:
        compare.main(command)
    assert refusal.value.code == 2
    assert (out / "01/new.png").read_bytes() == new_cover


@pytest.mark.parametrize("bad_value", ["../elsewhere", "/tmp/clips/c0"])
def test_manifest_rejects_escaping_paths_before_making_output(inputs, bad_value):
    _, scratch, manifest, clips, command = inputs
    clips[0]["old"] = bad_value
    _json(manifest, clips)
    with pytest.raises(SystemExit) as refusal:
        compare.main(command)
    assert refusal.value.code == 2
    assert not (scratch / "comparison").exists()


def test_replay_uses_saved_spec_and_real_pixel_audit(inputs):
    production, scratch, manifest, clips, command = inputs
    old_cover, old_rgb = _image("blue")
    clip = _clip(production, clips[0]["old"], old_cover, old_rgb)
    frame = clip / "cover/frame.png"
    frame.write_bytes(old_cover)
    font = production / "font.ttf"
    font.write_bytes(b"fixture font")
    render_receipt = {
        "image_sha256": compare.sha(old_cover),
        "spec": {"frame": str(frame), "layout": "auto", "lines": [{"text": "wow"}]},
        "render": {"style_id": "saved", "layout": "top"},
        "pixel_audit": {"background_rgb_sha256": old_rgb,
                        "font_sha256": compare.sha(font.read_bytes())},
    }
    _json(clip / "cover/cand/result-screenshot.json", {"rows": [render_receipt]})
    _json(clip / "cover/job.json", {"content_sha256": compare.sha(b"same subtitles")})
    _json(manifest, clips)
    renderer = scratch / "fake_renderer.py"
    renderer.write_text('''
from PIL import Image, ImageFilter

W, H, SAFE_X0, SAFE_X1 = 1920, 1080, 260, 1660

def load_styles(path):
    return path

def install_table(table):
    pass

class GLYPHS:
    @staticmethod
    def confusable(font, text):
        return []

def background(spec):
    with Image.open(spec["frame"]) as image:
        return image.convert("RGBA")

def line_layer(*args):
    return Image.new("RGBA", (30, 20), "red")

def render(spec, font, *, content_sha256):
    assert spec["layout"] == "top"
    assert spec["style_id"] == "saved"
    assert "/comparison/01/sources/" in spec["frame"]
    assert len(content_sha256) == 64
    image = background(spec)
    shadow = Image.new("RGBA", (30, 20), (0, 0, 0, 102)).filter(ImageFilter.GaussianBlur(10))
    image.alpha_composite(shadow, (309, 113))
    image.alpha_composite(line_layer(), (300, 100))
    rows = [{"text": "wow", "size": 180, "color": "red", "stroke": "white", "tilt": 0,
             "x": 300, "y": 100, "w": 30, "h": 20}]
    return image.convert("RGB"), rows, {"style_id": spec["style_id"]}
''', encoding="utf-8")

    assert compare.main([*command, "--renderer", str(renderer), "--font", str(font)]) == 1
    out = scratch / "comparison"
    row = json.loads((out / "comparison.json").read_text())["clips"][0]
    assert row["status"] == "REPLAY_PAIR" and row["same_rgb"] is False
    assert row["new"]["pixel_audit"]["status"] == "PASS"
    assert row["new"]["render_source"]["path"].endswith("result-screenshot.json")
    assert row["new"]["sources"][0]["sha256"] == compare.sha(old_cover)
    assert (out / "01/replay.png").is_file()
    assert "确定性重放旧版画面" in (out / "index.html").read_text()
    assert frame.read_bytes() == old_cover


def test_a_blocks_cover_is_the_picture_the_cover_step_recorded_it_wrote(tmp_path):
    """The comparison reads the picture of record (cover_blocks.is_written_cover), not 'cover.png == cand/<chosen>.png'."""
    cover, rgb = _image("blue")
    clip = _clip(tmp_path, "task/clips/c0", cover, rgb)
    blocks, _ = _image("pink")
    (clip / "cover/cover.png").write_bytes(blocks)
    choose = json.loads((clip / "cover/cand/choose.json").read_text())
    with pytest.raises(ValueError, match="not the picture the cover step recorded"):
        compare.cover_snapshot(clip)                                    # nothing records that this picture was written
    choose["cover"] = {"image_sha256": compare.sha(blocks), "source": "blocks", "file": "screenshot-blocks.png"}
    (clip / "cover/cand/choose.json").write_text(json.dumps(choose), encoding="utf-8")
    assert compare.cover_snapshot(clip)[2] == blocks
