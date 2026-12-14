"""Text blocks on the chosen cover and the one face rule (70-cover; skill face_zones.py / cover_blocks.py, step 6 cover_blocks.py).

维护者 chose blocks of text on one picture (seven of ten samples), with no strip and no mask, and the host's eyes and
nose never covered.  The renderer tests run the pinned skill's script as the lane runs it (render_cover.py on the command
line, the media host's pixel audit) with the committed Smiley Sans font, so they need no private font."""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import title_skill_pin
from PIL import Image

from src.autoslice.cover_style_rotation import REPO_TABLE as STYLES
from src.autoslice.manual_lane import cover_blocks as lane

REPO = Path(__file__).resolve().parents[1]
FONT = REPO / "assets/lidousha/fonts/SmileySans-Oblique.ttf"
SCRIPTS = title_skill_pin.scripts_dir()
RENDERER = SCRIPTS / "render_cover.py"
needs_skill = pytest.mark.skipif(not RENDERER.is_file(), reason="the pinned title-cover skill (config/title_skill_source.json) is not available")
FACE = [760, 330, 1160, 800]
BLOCKS = [{"rows": ["两边都有仇"], "zone": "head", "punch": True, "who": "李豆沙"},
          {"rows": ["李豆沙", "再温和"], "zone": "right", "who": "李豆沙"}]


def frame(tmp_path):
    path = tmp_path / "frame.png"
    image = Image.new("RGB", (1920, 1080), (60, 70, 110))
    image.paste((235, 205, 185), tuple(FACE))                      # where her face is said to be
    image.save(path)
    return str(path)


def spec_of(tmp_path, **more):
    return {"id": "b", "frame": frame(tmp_path), "crop": [0, 0, 1920], "face": FACE, "saturation": 1.0, "blocks": BLOCKS, **more}


def cli(tmp_path, spec, out="out"):
    path = tmp_path / f"{out}.spec.json"
    path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    done = subprocess.run([sys.executable, str(RENDERER), str(path), "--font", str(FONT), "--styles", str(STYLES),
                           "--out-dir", str(tmp_path / out)], capture_output=True, text=True)
    record = tmp_path / out / "b.render.json"
    return done, (json.loads(record.read_text(encoding="utf-8")) if record.is_file() else None)


def remote(name):
    spec = importlib.util.spec_from_file_location(f"blocks_tested_{name[:-3]}", REPO / "assets/manual_lane/remote" / name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def renderer():
    if not RENDERER.is_file():
        pytest.skip("pinned skill not available")
    spec = importlib.util.spec_from_file_location("blocks_tested_renderer", RENDERER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.install_table(module.load_styles(STYLES))
    return module


# ----- guard 1 and 4: the ordinary entry draws blocks, straight on the picture ----------------------------------------------
@needs_skill
def test_a_spec_with_blocks_is_drawn_as_blocks_by_the_ordinary_entry(tmp_path):
    done, record = cli(tmp_path, spec_of(tmp_path))
    assert done.returncode == 0, done.stderr
    assert [r["zone"] for r in record["lines"]] == ["head", "right"] and all(r["layout"] == "blocks" for r in record["lines"])
    assert record["cover_style"]["face_audit"]["ok"] and record["cover_layout"]["family"] == "blocks"


@needs_skill
def test_blocks_leave_no_strip_no_plate_and_no_recoloured_background(tmp_path):
    done, record = cli(tmp_path, spec_of(tmp_path))
    assert done.returncode == 0, done.stderr
    cover = Image.open(tmp_path / "out/b.png").convert("RGB")
    base = Image.open(frame(tmp_path)).convert("RGB")
    boxes = [(r["x"] - 90, r["y"] - 90, r["x"] + r["w"] + 90, r["y"] + r["h"] + 90) for r in record["lines"]]   # ink and shadow
    changed = [(x, y) for x in range(0, 1920, 6) for y in range(0, 1080, 6)
               if cover.getpixel((x, y)) != base.getpixel((x, y)) and not any(b[0] <= x <= b[2] and b[1] <= y <= b[3] for b in boxes)]
    assert not changed, f"{len(changed)} pixels outside the blocks differ from the picture"


# ----- guard 2: the face rule ---------------------------------------------------------------------------------------------
@needs_skill
def test_the_hosts_eyes_and_nose_are_never_covered_whatever_room_there_is(tmp_path):
    tall = [700, 100, 1220, 1060]                                   # the face takes the height: head and chest have no room
    blocks = [{"rows": ["很长的笑点话"], "zone": "head", "punch": True, "fallbacks": ["chest", "left", "right"]}]
    done, record = cli(tmp_path, spec_of(tmp_path, face=tall, blocks=blocks))
    if done.returncode == 0:
        audit = record["cover_style"]["face_audit"]
        assert audit["ink_px_host_eyes_nose"] == 0 and audit["ok"]
    else:
        assert "BLOCKS_NO_ROOM" in done.stderr or "BLOCKS_NO_ROOM" in done.stdout


@needs_skill
def test_the_mouth_and_chin_are_given_only_when_that_makes_the_words_bigger(renderer, tmp_path):
    spec = spec_of(tmp_path, face=[760, 120, 1160, 1000],
                   blocks=[{"rows": ["很大的笑点字"], "zone": "chest", "punch": True, "fallbacks": ["head", "left", "right"]}])
    _, _, selection = renderer.render(spec, str(FONT))
    arrangements = selection["arrangements"]
    taken_lower = selection["face_audit"]["lower_ok"]
    clear, lower = arrangements["clear"], arrangements["lower_ok"]
    assert taken_lower == bool(lower and (clear is None or (lower["punch"], lower["total"]) > (clear["punch"], clear["total"])))
    assert selection["face_audit"]["ink_px_host_eyes_nose"] == 0


@needs_skill
def test_the_pixel_audit_passes_mouth_and_chin_taken_for_big_words_which_the_old_whole_face_rule_refused(renderer, tmp_path):
    audit = remote("cover_pixel_audit.py")
    spec = spec_of(tmp_path, face=[760, 120, 1160, 1000],
                   blocks=[{"rows": ["很大的笑点字"], "zone": "chest", "punch": True, "fallbacks": ["head", "left", "right"]}])
    image, rows, selection = renderer.render(spec, str(FONT))
    base, mask, receipt = audit.audit(renderer, spec, rows, str(FONT), image)
    assert receipt["status"] == "PASS" and receipt["faces"]["ink_px_host_eyes_nose"] == 0
    if selection["face_audit"]["lower_ok"]:          # the arrangement that covers her mouth and chin
        assert receipt["faces"]["ink_px_host_mouth_chin"] > 0.05 * (spec["face"][2] - spec["face"][0]) * (spec["face"][3] - spec["face"][1]) * 0.38


@needs_skill
def test_the_pixel_audit_refuses_text_on_a_guests_eyes_and_any_layouts_text_on_the_hosts_face(renderer, tmp_path):
    audit = remote("cover_pixel_audit.py")
    spec = spec_of(tmp_path, block_guests=[{"name": "礼墨", "face": [1250, 400, 1520, 700]}], blocks=BLOCKS)
    image, rows, _ = renderer.render(spec, str(FONT))
    forged = [dict(rows[0], x=(FACE[0] + FACE[2]) // 2 - rows[0]["w"] // 2, y=FACE[1] + 40)]   # the punchline moved onto her eyes
    forged_spec = dict(spec, blocks=BLOCKS[:1])
    with pytest.raises(ValueError, match="PIXEL_AUDIT_(TEXT_ON_FACE|RECOMPOSITION_MISMATCH|OUTSIDE_SAFE_ZONE)"):
        audit.audit(renderer, forged_spec, forged, str(FONT), image)
    ink = rows[0]                                                         # a real render, then a guest whose eyes are under its ink
    under = dict(spec, block_guests=[{"name": "x", "face": [ink["x"], ink["y"], ink["x"] + ink["w"], ink["y"] + ink["h"]]}])
    with pytest.raises(ValueError, match="PIXEL_AUDIT_TEXT_ON_FACE"):
        audit.audit(renderer, under, rows, str(FONT), image)
    mask = Image.new("L", (1920, 1080), 0)
    mask.paste(255, (1300, 450, 1400, 500))                              # ink on the guest's eyes, whatever layout made it
    assert not renderer.FACE.audit(mask, spec["face"], [[1250, 400, 1520, 700]])["ok"]
    assert renderer.FACE.line_layout_covers(mask, [1250, 400, 1520, 700])


# ----- control: a spec without blocks still takes the line layouts --------------------------------------------------------
@needs_skill
def test_a_spec_without_blocks_still_renders_lines(tmp_path):
    spec = {"id": "b", "frame": frame(tmp_path), "crop": [0, 0, 1920], "face": [700, 450, 1220, 1050], "saturation": 1.0,
            "layout": "top", "lines": [{"text": "上面一行"}, {"text": "笑点行"}]}
    done, record = cli(tmp_path, spec)
    assert done.returncode == 0 and all(r["layout"] == "top" for r in record["lines"])


# ----- the future member: no second face rule ------------------------------------------------------------------------------
@needs_skill
def test_the_scoring_and_review_tolerance_mirrors_the_skills_one(renderer):
    """The scoring, review and recompose code of this repository cannot import the skill; they mirror its slack share and
    this test keeps the two numbers one."""
    from src.autoslice.title_cover_scoring import TEXT_ON_FACE_MAX_SHARE

    assert TEXT_ON_FACE_MAX_SHARE == renderer.FACE.SLACK_SHARE


def test_no_other_module_keeps_its_own_face_rule():
    """A layout or a check that measures a face with its own fraction or tolerance is a second definition: the numbers live
    in the skill's face_zones.py; the audit (every layout's last word) reads renderer.FACE."""
    pattern = re.compile(r"PROTECT_FRACTION|FACE_COVER_MAX_SHARE|EYES_NOSE_FRACTION|FACE_MARGIN\s*=\s*10")
    for path in [*sorted((REPO / "assets/manual_lane/remote").glob("*.py")), *sorted((REPO / "src/autoslice/manual_lane").glob("*.py"))]:
        text = path.read_text(encoding="utf-8")
        assert not pattern.search(text), f"{path.name} keeps its own face rule"
        # The bare fraction is also a lyric-band coordinate in screen OCR.
        if "cover" in path.stem or "face" in path.stem:
            assert not re.search(r"\b0\.62\b", text), f"{path.name} keeps its own face fraction"
    source = (REPO / "assets/manual_lane/remote/cover_pixel_audit.py").read_text(encoding="utf-8")
    assert "renderer.FACE" in source


# ----- step 6: the writer, the checks, the retreat --------------------------------------------------------------------------
class Ctx:
    remote_dir = "/r"
    clip_dir = Path("/c")


class Cv:
    ctx = Ctx()
    job = {"renderer": "/r/cover/render_cover.py", "styles": "/r/cover/styles.json", "font": "/f.ttf", "line_speakers": ["李豆沙", None]}
    calls: list = []


# WINNER is hand-built for the pure functions only; "the lane reaches blocks" is shown by PRODUCTION_ROW below, never by it.
WINNER = {"id": "screenshot", "punch_font_size": 160, "face_measured": [760, 330, 1160, 800], "guest_faces_measured": None,
          "spec": {"frame": "/r/f.png", "crop": [0, 0, 1920], "face": [100, 300, 1800, 900], "keep": [[760, 330, 1160, 800]],
                   "lines": [{"text": "x"}], "layout": "top"}}
GOOD = {"blocks": [{"rows": ["两边都有仇"], "zone": "head", "punch": True, "who": "李豆沙"},
                   {"rows": ["李豆沙", "再温和"], "zone": "right", "who": "李豆沙"}]}
CAPACITY = {"status": "CAPACITY", "zones": ["head", "left", "right", "chest"], "guests": [], "style_id": "s",
            "capacity": {"head": {"punch_160px_clear": {"rows": 1, "chars": 7}}}}
KW = dict(title="李豆沙再温和，两边都有仇", identity="id", names=["李豆沙", "礼墨"], subtitles="1 00:01 [李豆沙] 两边都有仇",
          plain="李豆沙再温和 两边都有仇", text_problems=lambda rows: [])


def fake_ask(answers, seen):
    """ask_json's contract: the answer, or why there is none (what `problem` finds against it)."""
    queue = list(answers)

    def ask(ctx, call_id, prompt, *, problem, **kw):
        seen.append((call_id, prompt, kw["purpose"]))
        value = queue.pop(0)
        found = problem(value)
        return (None, found) if found else (value, "")
    return ask


def fake_run(results, seen):
    queue = list(results)

    def run(kind, payload):
        seen.append((kind, payload))
        return CAPACITY if kind == "capacity" else queue.pop(0)
    return run


def rendered():
    return {"status": "RENDERED", "blocks": [{"rows": ["两边都有仇"], "zone": "head"}], "punch_font_size": 202,
            "face_audit": {"lower_ok": False}}


def lane_rules(monkeypatch, **more):
    monkeypatch.setattr(lane, "rules", lambda name: {"blocks_enabled": True, "blocks_writes": 2, **more})
    monkeypatch.setattr("src.autoslice.manual_lane.step6_cover.COVER_RENDERER", REPO / "assets/manual_lane/remote/cover_blocks_run.py")


def test_the_faces_of_a_group_cover_are_the_measured_ones_not_the_union_box():
    host, guests, keep = lane.faces_of({**WINNER, "guest_faces_measured": [[1300, 400, 1500, 650], [200, 420, 400, 650]],
                                        "spec": {**WINNER["spec"], "keep": [[760, 330, 1160, 800], [1300, 400, 1500, 650], [20, 20, 90, 90]]}})
    assert host == [760, 330, 1160, 800] and guests == [[200, 420, 400, 650], [1300, 400, 1500, 650]] and keep == [[20, 20, 90, 90]]
    spec = lane.block_spec(WINNER)
    assert spec["face"] == [760, 330, 1160, 800] and "lines" not in spec and "layout" not in spec
    assert isinstance(lane.block_spec({**WINNER, "face_measured": None, "spec": {"face": [1, 2, 3, 4]}}), str)


def production_row():
    """The candidate row the lane really holds: a row of the media host's result-screenshot.json (clip 426670, 12-06, copied
    whole, its judge answer left out) put through step 6's own scoring, as step6_cover_round does."""
    from src.autoslice.manual_lane import step6_cover
    raw = json.loads((REPO / "tests/fixtures/cover_row_screenshot_426670_20261206.json").read_text(encoding="utf-8"))
    plan = {"participants": ["李豆沙"], "recent": {}, "peers": {"peers": False, "names": ["李豆沙"]}, "roster": {"required": []}}
    rows, _ = step6_cover._scored_rows([raw], plan)
    return raw, rows[0]


def test_the_chosen_row_step_6_holds_carries_the_spec_the_blocks_go_on():
    """12-06 23:36Z: blocks never ran in production ("候选没有记 spec"): _scored_rows rebuilt the row without its spec, while the
    unit tests fed a hand-built row that had one."""
    raw, row = production_row()
    found = lane.faces_of(row)
    assert not isinstance(found, str), found
    assert found[0] == raw["face_measured"]
    assert isinstance(lane.block_spec(row), dict) and lane.block_spec(row)["frame"] == raw["spec"]["frame"]


def test_the_media_host_run_builds_its_root_script_as_the_adapters_require(tmp_path):
    """Second reason blocks never ran in production: the call lacked the `env` that root_script now requires (no provider
    credentials: the tool only measures and renders).  Every other test fed run= a fake and never built the command."""
    from types import SimpleNamespace
    seen = []

    class Remote:
        def put(self, *a): pass
        def get(self, src, dst): raise RuntimeError("no result file")

    ctx = SimpleNamespace(remote_dir="/r", clip_dir=tmp_path, adapters=SimpleNamespace(remote=Remote()))
    (tmp_path / "cover/cand").mkdir(parents=True)
    import pytest as _pytest
    with _pytest.MonkeyPatch.context() as mp:
        mp.setattr(lane, "_run_remote", lambda c, name, script, **kw: seen.append(script) or SimpleNamespace(rc=1, stdout="", stderr=""))
        result = lane._remote_run(ctx, "screenshot-blocks-render1", {"op": "render", "id": "screenshot-blocks"})
    assert result["status"] == "TOOL_FAILED" and "cover_blocks_run.py" in seen[0] and "cpa.env" not in seen[0]


@needs_skill
def test_the_lanes_run_of_the_tool_reads_the_files_the_tool_writes_and_the_blocks_picture_lands_where_try_blocks_looks(tmp_path):
    """Third reason blocks never ran in production: the lane fetched `<call>.result.json` while the tool writes `<job id>.result.json`
    (every capacity run answered "no result").  Here the real tool runs behind the lane's own _remote_run, on a stand-in media host
    (a directory), for both ops."""
    import re
    import shutil
    from types import SimpleNamespace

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

    ctx = SimpleNamespace(remote_dir=str(remote_dir), clip_dir=clip, adapters=SimpleNamespace(remote=Remote()))
    spec = {k: v for k, v in spec_of(tmp_path).items() if k != "blocks"}
    job = {"renderer": str(RENDERER), "styles": str(STYLES), "font": str(FONT), "out": f"{remote_dir}/cover/cand", "id": "screenshot-blocks",
           "spec": spec, "recent_style_ids": [], "content_sha256": None}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(lane, "_run_remote", run_remote)
        mp.setattr(lane, "BLOCKS_TOOL", REPO / "assets/manual_lane/remote/cover_blocks_run.py")
        capacity = lane._remote_run(ctx, "screenshot-blocks-capacity", {**job, "op": "capacity"})
        rendered_ = lane._remote_run(ctx, "screenshot-blocks-render1", {**job, "op": "render", "blocks": BLOCKS})
    assert capacity["status"] == "CAPACITY" and "head" in capacity["zones"]
    assert rendered_["status"] == "RENDERED" and (clip / "cover/cand/screenshot-blocks.png").is_file()


def test_every_row_must_be_found_in_the_subtitles_the_cover_lines_or_the_title():
    pool = lane.norm("两边都有仇 李豆沙再温和 标题字")
    assert lane.ungrounded(GOOD["blocks"], pool, ["李豆沙"]) == []
    made_up = [{"rows": ["编出来的话"]}, {"rows": ["礼墨：", "两边都有仇"]}]
    assert lane.ungrounded(made_up, pool, ["李豆沙", "礼墨"]) == ["编出来的话"]
    assert lane.shape_problem({"blocks": [GOOD["blocks"][0]]}) and not lane.shape_problem(GOOD)
    assert lane.shape_problem({"blocks": [dict(GOOD["blocks"][0], rows=["一二三四五六七八九十一二三"]), GOOD["blocks"][1]]})


def test_blocks_are_taken_when_they_render(monkeypatch):
    lane_rules(monkeypatch)
    asked, ran = [], []
    out = lane.try_blocks(Cv(), WINNER, ["李豆沙再温和", "两边都有仇"], run=fake_run([rendered()], ran), ask=fake_ask([GOOD], asked),
                          thumb=lambda cid, _lines, punch_line=None: {"status": "PASS"}, **KW)
    assert out.applied and out.writes == 1 and out.image.endswith("screenshot-blocks.png")
    assert asked[0][2] == "cover-blocks" and "像素" not in asked[0][1]
    render = ran[1][1]
    assert render["op"] == "render" and render["spec"]["face"] == [760, 330, 1160, 800]


CUES = ["先是这句铺垫的话", "礼墨说 石头收藏", "然后两边都有仇"]


def test_the_blocks_go_to_the_renderer_in_the_order_they_were_said_whatever_order_the_writer_gave(monkeypatch):
    """The renderer reads its list first-said-on-top; the writer gives the punchline first as often as not."""
    lane_rules(monkeypatch)
    reversed_blocks = {"blocks": [{"rows": ["两边都有仇"], "zone": "head", "punch": True, "who": "李豆沙"},
                                  {"rows": ["先是这句", "铺垫的话"], "zone": "right", "who": "李豆沙"}]}
    asked, ran = [], []
    out = lane.try_blocks(Cv(), WINNER, ["先是这句铺垫的话", "两边都有仇"], run=fake_run([rendered()], ran), ask=fake_ask([reversed_blocks], asked),
                          thumb=lambda cid, _lines, punch_line=None: {"status": "PASS"}, cues=CUES, **{**KW, "title": "先是这句铺垫的话，两边都有仇", "plain": " ".join(CUES)})
    assert out.applied and "先说的在前" in asked[0][1]
    assert [b["rows"] for b in ran[1][1]["blocks"]] == [["先是这句", "铺垫的话"], ["两边都有仇"]]


def test_said_order_reads_across_cue_edges_and_sees_through_a_speakers_name():
    blocks = [{"rows": ["两边都有", "仇"]}, {"rows": ["礼墨：", "石头收藏"]}, {"rows": ["铺垫的话"]}]
    assert [b["rows"][0] for b in lane.said_order(blocks, CUES, ["李豆沙", "礼墨"])] == ["铺垫的话", "礼墨：", "两边都有"]
    assert lane.said_order(blocks, CUES, ["李豆沙", "礼墨"]) != blocks


def test_a_phrase_said_twice_does_not_overrule_the_writers_order_but_a_fixed_order_does():
    cues = ["两边都有仇", "李豆沙再温和", "两边都有仇"]                     # the punchline words come before and after
    blocks = [{"rows": ["李豆沙再温和"]}, {"rows": ["两边都有仇"]}]
    assert lane.said_order(blocks, cues, []) == blocks                    # the writer's order can have been said: kept
    assert lane.said_order(blocks[::-1], cues, []) == blocks[::-1]
    once = ["先是铺垫", "后来笑点"]
    assert lane.said_order([{"rows": ["后来笑点"]}, {"rows": ["先是铺垫"]}], once, []) == [{"rows": ["先是铺垫"]}, {"rows": ["后来笑点"]}]


def test_said_order_leaves_the_writers_order_when_any_block_is_in_no_cue():
    blocks = [{"rows": ["两边都有仇"]}, {"rows": ["标题里才有的字"]}]
    assert lane.said_order(blocks, CUES, []) == blocks


def test_a_refusal_the_words_can_fix_is_written_again_once_and_then_the_current_layout_stays(monkeypatch):
    lane_rules(monkeypatch)
    refused = {"status": "REFUSED", "code": "BLOCKS_NO_ROOM", "message": "BLOCKS_NO_ROOM: 「两边都有仇」 at its floor size; head: no room"}
    asked, ran = [], []
    out = lane.try_blocks(Cv(), WINNER, ["李豆沙再温和", "两边都有仇"], run=fake_run([refused, refused], ran),
                          ask=fake_ask([GOOD, GOOD], asked), **KW)
    assert not out.applied and out.writes == 2 and len(asked) == 2 and "BLOCKS_NO_ROOM" in out.reason
    assert "head: no room" in asked[1][1]                       # the reason went back to the writer
    assert "留现行版式" in out.process[0]


NONE_QUALIFIED = {"status": "REFUSED", "code": "BLOCKS_NONE_QUALIFIED",
                  "message": "BLOCKS_NONE_QUALIFIED: no layout has every block at 120px or more (the punchline 120px) with the punchline the biggest block; the nearest: 「李豆沙/再温和」150px, 「两边都有仇」130px(punchline); shorten the words"}


def test_no_layout_that_qualifies_goes_back_to_the_writer_once_for_shorter_words_and_the_second_write_is_recorded(monkeypatch):
    lane_rules(monkeypatch)
    asked, ran = [], []
    out = lane.try_blocks(Cv(), WINNER, ["李豆沙再温和", "两边都有仇"], run=fake_run([NONE_QUALIFIED, rendered()], ran),
                          ask=fake_ask([GOOD, GOOD], asked), thumb=lambda cid, _lines, punch_line=None: {"status": "PASS"}, **KW)
    assert out.applied and out.writes == 2 and out.rewrote_for == "BLOCKS_NONE_QUALIFIED" and len(asked) == 2
    assert "写短" in asked[1][1] and "笑点块是最大的一块" in asked[1][1] and "no layout has every block" in asked[1][1]   # the measured sizes went back
    assert "第 2 次回写：BLOCKS_NONE_QUALIFIED" in out.process[0] and "（采用）" in out.process[0]


def test_when_the_shorter_words_do_not_qualify_either_the_current_layout_stays_and_nothing_stops(monkeypatch):
    lane_rules(monkeypatch)
    asked, ran = [], []
    out = lane.try_blocks(Cv(), WINNER, ["李豆沙再温和", "两边都有仇"], run=fake_run([NONE_QUALIFIED, NONE_QUALIFIED], ran),
                          ask=fake_ask([GOOD, GOOD], asked), **KW)
    assert not out.applied and out.writes == 2 and len(asked) == 2 and "留现行版式" in out.process[0]      # never a third write


def test_words_that_are_not_in_the_subtitles_are_not_rendered_and_a_failed_thumbnail_keeps_the_current_layout(monkeypatch):
    lane_rules(monkeypatch)
    made_up = {"blocks": [dict(GOOD["blocks"][0], rows=["编出来的话"]), GOOD["blocks"][1]]}
    asked, ran = [], []
    out = lane.try_blocks(Cv(), WINNER, ["李豆沙再温和", "两边都有仇"], run=fake_run([], ran), ask=fake_ask([made_up, made_up], asked), **KW)
    assert not out.applied and [k for k, _ in ran] == ["capacity"] and "编出来的话" in out.reason
    asked, ran = [], []
    paraphrased = {"blocks": [dict(GOOD["blocks"][0], rows=["两边都有仇", "（已拔耳机线）"]), GOOD["blocks"][1]]}
    out_ok = lane.try_blocks(Cv(), WINNER, ["李豆沙再温和", "两边都有仇"], run=fake_run([rendered()], []), ask=fake_ask([paraphrased], []),
                             fact_check=lambda lines: (True, ""), thumb=lambda cid, _lines, punch_line=None: {"status": "PASS"}, **KW)
    assert out_ok.applied
    out_single = lane.try_blocks(Cv(), WINNER, ["两边都有仇"], run=fake_run([], []), ask=fake_ask([{"blocks": []}], []), **KW)
    assert not out_single.applied and "单句" in out_single.reason
    out = lane.try_blocks(Cv(), WINNER, ["李豆沙再温和", "两边都有仇"], run=fake_run([rendered()], ran), ask=fake_ask([GOOD], asked),
                          thumb=lambda cid, _lines, punch_line=None: {"status": "FAIL", "reason": "笑点字读不清"}, **KW)
    assert not out.applied and "缩略图" in out.reason


def test_the_switch_in_lane_rules_turns_blocks_off(monkeypatch):
    lane_rules(monkeypatch, blocks_enabled=False)
    out = lane.try_blocks(Cv(), WINNER, ["甲", "乙"], run=fake_run([], []), ask=fake_ask([], []), **KW)
    assert not out.applied and "blocks_enabled" in out.reason and out.writes == 0


def test_block_spec_carries_host_person_and_head_from_measured_frame_data():
    row = {
        **WINNER,
        "face_measured": [932, 636, 1420, 1043],
        "crop_plan": {"crop": [340, 350, 1298], "head_top": 350},
        "spec": {**WINNER["spec"], "crop": [340, 350, 1298], "live_host_blur": {"region": [695, -8, 1650, 1080]}},
    }
    spec = lane.block_spec(row)
    assert isinstance(spec, dict)
    assert spec["host_person"] == [695, 0, 1650, 1080]
    assert spec["host_head"] == [695, 0, 1650, 636]


@needs_skill
def test_blocks_use_open_side_space_instead_of_covering_hosts_head(renderer, tmp_path):
    """Witness: 1060170_1193660 — head reaches the top edge while the left half is open background.
    With host_person/host_head supplied, both blocks stay on the left (only lightly grazing hair if needed)
    instead of placing a block directly over her head."""
    face = [932, 636, 1420, 1043]
    person = [695, 0, 1650, 1080]
    head = [695, 0, 1650, 636]
    blocks = [
        {"rows": ["忘拿", "电脑了"], "zone": "left", "punch": False, "who": "李豆沙"},
        {"rows": ["决定无视"], "zone": "head", "punch": True, "who": "李豆沙"},
    ]
    spec = spec_of(tmp_path, face=face, host_person=person, host_head=head, blocks=blocks)
    image, rows, selection = renderer.render(spec, str(FONT))
    audit = remote("cover_pixel_audit.py")
    _, _, receipt = audit.audit(renderer, spec, rows, str(FONT), image)
    assert receipt["status"] == "PASS" and selection["face_audit"]["ink_px_host_face"] == 0
    assert [r["zone"] for r in rows] == ["left", "left"]
    scene = renderer.BLOCKS.Scene(renderer, spec, selection["face_audit"]["lower_ok"])
    for r in rows:
        ink = (r["x"], r["y"], r["x"] + r["w"], r["y"] + r["h"])
        assert scene.head_overlap_share(ink) <= renderer.BLOCKS.HEAVY_HEAD_SHARE
