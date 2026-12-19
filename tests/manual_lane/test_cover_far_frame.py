"""Offline regression checks for searching past a guest covering the host's face."""

from __future__ import annotations

import importlib.util
import json
import shlex
import subprocess
from pathlib import Path
from types import ModuleType

import pytest

from fakes import FakeCpa, FakeRemote, SESSION, make_ctx, root_commands
from src.autoslice.manual_lane import cover_redo, step6_cover, step6_cover_round
from src.autoslice.manual_lane.adapters import RemoteResult


ROOT = Path(__file__).resolve().parents[2]
PICK = ROOT / "assets/manual_lane/remote/pick_frame.py"
FACE = [782, 415, 1140, 702]
COVERED = {"face": [FACE], "person": [[600, 0, 1300, 1080]],
           "guest": [[414, 505, 1019, 1080], [991, 594, 1517, 1080]], "danmaku": []}
FREE = {"face": [FACE], "person": [[600, 0, 1300, 1080]],
        "guest": [[0, 700, 500, 1080]], "danmaku": []}


def _baseline_source(path):
    """The file as it was before this change, from the repository's history; a tree without that history (the CI copy,
    the public snapshot) cannot make the comparison and skips it."""
    done = subprocess.run(["git", "show", f"6ef600963:{path}"], cwd=ROOT, capture_output=True)
    if done.returncode:
        pytest.skip("the commit before the far-frame search is not in this tree's history")
    return done.stdout


def _load_pick(*, baseline=False):
    if baseline:
        source = _baseline_source("assets/manual_lane/remote/pick_frame.py")
        module = ModuleType("baseline_cover_pick_frame")
        module.__file__ = str(PICK)
        exec(compile(source, str(PICK), "exec"), module.__dict__)
        return module
    spec = importlib.util.spec_from_file_location("test_cover_far_pick_frame", PICK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _pick(module, monkeypatch, folder, *, far=None, boxes=None, dirty=(), no_face=(), repeat=(), errors=(), action_t=None, workers=1):
    """`workers=1`: the frames asked one by one, so that `calls` is the exact list these tests read (test_batch_locks asks at once)."""
    folder.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("CPA_BASE_URL", "https://fake.invalid")
    monkeypatch.setenv("CPA_API_KEY", "fake-only")
    monkeypatch.setattr(module, "video_size", lambda _cut: (1920, 1080))
    paths = {}

    def extract(_cut, t, path):
        paths[path] = t
        if (t, "extract") in errors:
            raise OSError("fake extract failure")
        return str(t)

    def ask(_base, _key, _image, _question, *, kind, t=None, **_kw):
        call = {"kind": kind, "t": t, "model": "fake-model", "rc": 0,
                "usage": {"input_tokens": 11, "output_tokens": 2}}
        module.CALLS.append(call)
        if (t, kind) in errors:
            call["rc"] = 1
            raise OSError("fake reading failure")
        if kind == "action":
            return '{"cell": null}'
        if kind == "clean":
            return (dirty[t] if isinstance(dirty, dict) else "DIRTY") if t in dirty else "CLEAN"
        if kind == "face":
            return json.dumps({"face": None if t in no_face else FACE})
        if kind == "boxes":
            return json.dumps((boxes or {}).get(t, COVERED))
        raise AssertionError(kind)

    monkeypatch.setattr(module, "extract", extract)
    monkeypatch.setattr(module, "ask", ask)
    monkeypatch.setattr(module, "frame_read_workers", lambda: workers, raising=False)     # the baseline module has none
    monkeypatch.setattr(module, "face_hash", lambda path, _box: f"{int(paths[path]):064x}")
    monkeypatch.setattr(module, "find_action", lambda _cut, _dir, base, key: (
        module.ask(base, key, "sheet", module.ACTION_QUESTION, kind="action", t=0),
        {"t": action_t, "what": "动作"} if action_t is not None else {"t": None})[1])
    module.CALLS.clear()
    avoid = {"source": "source", "offset_s": 0,
             "covers": [{"cid": str(t), "source": "source", "t_source": t, "dhash": None} for t in repeat]}
    avoid_path = folder / "avoid.json"
    avoid_path.write_text(json.dumps(avoid), encoding="utf-8")
    out = folder / "frames.json"
    argv = ["pick_frame.py", "cut.mp4", str(folder / "frames"), str(out), "90.25,94.25,98.25", str(avoid_path)]
    if far is not None:
        argv.append(",".join(str(t) for t in far))
    assert module.main(argv) == 0
    return json.loads(out.read_text(encoding="utf-8")), out.read_bytes()


@pytest.mark.parametrize(("boxes", "expected"), [
    (COVERED, True),
    ({**FREE, "guest": [[1130, 692, 1200, 800]]}, False),
    ({"face": [[0, 0, 100, 100]], "person": [], "guest": [[0, 0, 10, 100]]}, True),
    ({**FREE, "face": []}, None),
    ({**FREE, "face": [None]}, None),
    ({**FREE, "face": [[1, 1, 1, 2]]}, None),
    ({**FREE, "face": [None, FACE]}, False),
    ({**FREE, "face": [FACE, [1, 1, 2, 2]]}, None),
    ({**FREE, "guest": None}, None),
    ({**FREE, "person": [[600, 0, 1300, 1080], [780, 415, 900, 702]]}, True),
    (FREE, False),
])
def test_face_coverage_measures_other_people(boxes, expected):
    assert _load_pick().face_covered(boxes) is expected


def test_covered_near_frame_finds_second_far_frame_and_accounts_for_calls(tmp_path, monkeypatch):
    module = _load_pick()
    doc, _ = _pick(module, monkeypatch, tmp_path / "pick", far=[110, 140, 170], boxes={140: FREE})
    assert doc["chosen"] == 140 and doc["boxes"] == FREE and doc["base"]["t"] == 140
    assert doc["far_times"] == [110, 140, 170]
    assert doc["far_search"] == {"looked": 2, "found": 140}
    assert [(r["t"], r.get("far"), r["face_covered"]) for r in doc["checked"]] == [
        (90.25, None, True), (110, True, True), (140, True, False)]
    assert [c["kind"] for c in doc["calls"]] == ["action", "clean", "face", "boxes", "clean", "face", "boxes",
                                                    "clean", "face", "boxes"]
    ctx = make_ctx(tmp_path / "cost", remote=FakeRemote(), cpa=FakeCpa([]))
    frame_path = ctx.clip_dir / "cover/frames.json"
    frame_path.parent.mkdir(parents=True)
    frame_path.write_text(json.dumps(doc), encoding="utf-8")
    events, note = step6_cover.cover_vision_calls(ctx, 1)
    assert len(events) == len(doc["calls"]) == 10
    assert sum("boxes" in event["call_id"] for event in events) == 3
    assert all(event["usage"] == {"input_tokens": 11, "output_tokens": 2} for event in events)
    assert "10 次" in note
    _, process, _ = step6_cover._frame_choice(doc, 90.25, [90.25])
    assert "2" in process and "140" in process


def test_far_frames_skip_dirty_repeat_no_face_unknown_and_errors_with_limit(tmp_path, monkeypatch):
    module = _load_pick()
    doc, _ = _pick(module, monkeypatch, tmp_path, far=[110, 120, 130, 140, 150, 160, 170],
                   boxes={150: {**FREE, "guest": None}}, dirty=[110], repeat=[120], no_face=[130], errors=[(160, "boxes")])
    assert doc["chosen"] == 90.25 and doc["boxes"] == COVERED
    assert doc["far_search"] == {"looked": 6, "found": None}
    rows = doc["checked"][1:]
    assert [r["t"] for r in rows] == [110, 120, 130, 140, 150, 160]
    assert all(r["far"] is True for r in rows)
    assert [r["face_covered"] for r in rows] == [None, True, None, True, None, None]     # the repeating frame is measured too
    assert rows[0]["verdict"] == "NOT_CLEAN" and rows[1]["repeat"] and rows[2]["face"] == "NOFACE"
    assert [(c["kind"], c["t"]) for c in doc["calls"] if c["kind"] == "boxes"] == [
        ("boxes", 90.25), ("boxes", 120), ("boxes", 140), ("boxes", 150), ("boxes", 160)]
    _, process, _ = step6_cover._frame_choice(doc, 90.25, [90.25])
    assert "6" in process and "保留" in process


@pytest.mark.parametrize("dirty_answer", ["DIRTY", "dirty: a web page"])     # the page question answers CLEAN or DIRTY, as for near frames
def test_dirty_and_repeated_far_frames_do_not_hide_a_later_free_frame(tmp_path, monkeypatch, dirty_answer):
    doc, _ = _pick(_load_pick(), monkeypatch, tmp_path, far=[110, 120, 140], boxes={140: FREE},
                   dirty={110: dirty_answer}, repeat=[120])
    assert doc["chosen"] == 140 and doc["far_search"] == {"looked": 3, "found": 140}
    assert [row["face_covered"] for row in doc["checked"]] == [True, None, True, False]
    assert doc["checked"][1]["verdict"] == "NOT_CLEAN" and doc["checked"][2]["repeat"]


@pytest.mark.parametrize("kind", ["extract", "clean", "face", "boxes"])
def test_far_frame_errors_are_skipped_before_a_later_free_frame(tmp_path, monkeypatch, kind):
    doc, _ = _pick(_load_pick(), monkeypatch, tmp_path, far=[110, 140], boxes={140: FREE}, errors=[(110, kind)])
    assert doc["chosen"] == 140 and doc["far_search"] == {"looked": 2, "found": 140}
    assert doc["checked"][1]["far"] is True and doc["checked"][1]["face_covered"] is None


def test_covered_signature_action_reports_why_the_free_frame_replaced_it(tmp_path, monkeypatch):
    doc, _ = _pick(_load_pick(), monkeypatch, tmp_path, far=[140], boxes={140: FREE}, action_t=90.25)
    assert doc["chosen"] == 140 and doc["checked"][0]["face_covered"] is True
    _, process, _ = step6_cover._frame_choice(doc, 90.25, [90.25])
    assert "遮挡" in process and "不干净" not in process


def test_solo_matches_unchanged_function_bytes_and_calls(tmp_path, monkeypatch):
    baseline, current = _load_pick(baseline=True), _load_pick()
    # the box question's wording changed later (U608, 12-02); the frame search is what is compared
    baseline.BOX_QUESTION, baseline.READING_KEY = current.BOX_QUESTION, current.READING_KEY
    old, old_bytes = _pick(baseline, monkeypatch, tmp_path / "old", boxes={90.25: FREE})
    new, new_bytes = _pick(current, monkeypatch, tmp_path / "new", boxes={90.25: FREE})
    assert new_bytes == old_bytes and new == old
    assert not any(key.startswith("far_") for key in new)
    assert [(c["kind"], c["t"]) for c in new["calls"]] == [
        ("action", 0), ("clean", 90.25), ("face", 90.25), ("boxes", 90.25)]
    # The guest run is part of this control: the baseline must fail this regression test.
    guest, _ = _pick(current, monkeypatch, tmp_path / "guest", far=[140], boxes={140: FREE})
    assert guest["far_search"] == {"looked": 1, "found": 140}


def test_a_first_choice_whose_box_reading_confirms_no_face_reads_far_frames_for_one_that_does(tmp_path, monkeypatch):
    """h1212-cover-glyph-sticker item 3 (1587650: her face read, the box reading none): the far frames are read for a confirmed face, the
    guests' coverage rule then judges the frame taken."""
    doc, _ = _pick(_load_pick(), monkeypatch, tmp_path, far=[110, 140], boxes={90.25: {**FREE, "face": []}, 110: FREE})
    assert doc["chosen"] == 110 and doc["host_face_search"]["found"] == 110 and doc["checked"][-1]["face_covered"] is False


@pytest.mark.parametrize(("near_boxes", "covered"), [(FREE, False), ({**FREE, "guest": None}, None)])
def test_uncovered_or_unknown_first_choice_does_not_read_far_frames(tmp_path, monkeypatch, near_boxes, covered):
    doc, _ = _pick(_load_pick(), monkeypatch, tmp_path, far=[110, 140], boxes={90.25: near_boxes})
    assert doc["chosen"] == 90.25 and doc["far_times"] == [110, 140]
    assert doc["checked"][0]["face_covered"] is covered
    assert "far_search" not in doc or doc["far_search"] == {"looked": 0, "found": None}
    assert [c["kind"] for c in doc["calls"]] == ["action", "clean", "face", "boxes"]


def _controller(tmp_path, session):
    def script(name, body, remote):
        assert name == "s6-frame"
        args = shlex.split(root_commands(body)[0])
        i = next(i for i, part in enumerate(args) if part.endswith("/pick_frame.py"))
        frame_args = args[i + 1:]
        times = [float(x) for x in frame_args[3].split(",")]
        doc = {"chosen": times[0], "times": times, "question": step6_cover._reading_key(),
               "avoid": json.loads(remote.files["/r/clip/cover/avoid.json"]), "checked": [], "boxes": FREE,
               "calls": [{"kind": "clean", "t": times[0], "model": "fake-model", "rc": 0}]}
        if len(frame_args) > 5:
            doc["far_times"] = [float(x) for x in frame_args[5].split(",") if x]
        remote.files["/r/clip/cover/frames.json"] = json.dumps(doc).encode()
        return RemoteResult(0, "", "")

    remote = FakeRemote(on_script=script)
    ctx = make_ctx(tmp_path, remote=remote, cpa=FakeCpa([]), session=session)
    return ctx, remote


def test_guest_controller_passes_ordered_far_times_and_reuses_only_the_same_list(tmp_path):
    ctx, remote = _controller(tmp_path, SESSION)
    cues = [{"text": "hook", "start_s": 35.0, "end_s": 37.0}]
    step6_cover._pick_cover_frame(ctx, cues, ["hook"], 72.0)
    frame_path = ctx.clip_dir / "cover/frames.json"
    doc = json.loads(frame_path.read_text(encoding="utf-8"))
    assert doc["far_times"] == [18.0, 54.0, 6.0, 66.0]
    assert len(remote.scripts) == 1
    step6_cover._pick_cover_frame(ctx, cues, ["hook"], 72.0)
    assert len(remote.scripts) == 1
    assert json.loads(frame_path.read_text(encoding="utf-8"))["reused"] is True
    doc["far_times"] = [18.0]
    frame_path.write_text(json.dumps(doc), encoding="utf-8")
    step6_cover._pick_cover_frame(ctx, cues, ["hook"], 72.0)
    assert len(remote.scripts) == 2
    # a record written before the far search (no far_times at all) stays usable: old clips are not read again
    doc = json.loads(frame_path.read_text(encoding="utf-8"))
    del doc["far_times"]
    frame_path.write_text(json.dumps(doc), encoding="utf-8")
    step6_cover._pick_cover_frame(ctx, cues, ["hook"], 72.0)
    assert len(remote.scripts) == 2


def test_guest_controller_passes_an_empty_far_list_for_a_short_cut(tmp_path):
    ctx, remote = _controller(tmp_path, SESSION)
    step6_cover._pick_cover_frame(ctx, [], [], 3.0)
    doc = json.loads((ctx.clip_dir / "cover/frames.json").read_text(encoding="utf-8"))
    assert doc["far_times"] == []
    step6_cover._pick_cover_frame(ctx, [], [], 3.0)
    assert len(remote.scripts) == 1


def test_solo_controller_reuses_legacy_record_without_calls(tmp_path, monkeypatch):
    solo = {**SESSION, "participants": [["李豆沙"]]}
    ctx, remote = _controller(tmp_path, solo)
    cues = [{"text": "hook", "start_s": 35.0, "end_s": 37.0}]
    near = step6_cover._frame_times(36.0, 72.0)
    legacy = {"chosen": 36.0, "times": near, "question": step6_cover._reading_key(),
              "avoid": step6_cover.base_avoid(ctx), "checked": [], "boxes": FREE,
              "calls": [{"kind": "clean", "t": 36.0, "rc": 0}]}
    frame_path = ctx.clip_dir / "cover/frames.json"
    frame_path.parent.mkdir(parents=True)
    frame_path.write_text(json.dumps(legacy), encoding="utf-8")
    _, note, _ = step6_cover._pick_cover_frame(ctx, cues, ["hook"], 72.0)
    assert remote.scripts == [] and json.loads(frame_path.read_text()) == {**legacy, "reused": True}
    assert "沿用上次" in note and step6_cover.cover_vision_calls(ctx, 1)[0] == []

    source = _baseline_source("src/autoslice/manual_lane/step6_cover.py")
    baseline = ModuleType("src.autoslice.manual_lane._baseline_step6_cover")
    baseline.__file__ = step6_cover.__file__
    baseline.__package__ = "src.autoslice.manual_lane"
    # Compare the historical controller under its own revision's rules.
    from src.autoslice.manual_lane import lane_rules
    old_rules = json.loads(_baseline_source("assets/manual_lane/lane_rules.json"))
    with monkeypatch.context() as patch:
        patch.setattr(lane_rules, "rules", old_rules.__getitem__)
        exec(compile(source, baseline.__file__, "exec"), baseline.__dict__)
    old_ctx, old_remote = _controller(tmp_path / "fresh-old", solo)
    new_ctx, new_remote = _controller(tmp_path / "fresh-new", solo)
    old_result = baseline._pick_cover_frame(old_ctx, cues, ["hook"], 72.0)
    new_result = step6_cover._pick_cover_frame(new_ctx, cues, ["hook"], 72.0)
    assert new_result == old_result and new_remote.scripts == old_remote.scripts
    assert (new_ctx.clip_dir / "cover/frames.json").read_bytes() == (old_ctx.clip_dir / "cover/frames.json").read_bytes()

    # A guest session reuses a record written before the far search too: old clips are not read again.
    ctx.session["participants"] = SESSION["participants"]
    step6_cover._pick_cover_frame(ctx, cues, ["hook"], 72.0)
    assert len(remote.scripts) == 0


def test_alternate_frame_skips_covered_and_unmeasured_only_after_search():
    times = [36.0, 40.0, 32.0, 44.0]
    rows = [{"t": 36.0, "verdict": "CLEAN", "face_covered": True},
            {"t": 40.0, "verdict": "CLEAN", "face_covered": True},
            {"t": 44.0, "verdict": "CLEAN", "face_covered": False}]
    assert cover_redo.alternate_frame(times, [36.0], rows) == 32.0
    assert cover_redo.alternate_frame(times, [36.0], rows, {"looked": 3, "found": None}) == 44.0
    assert cover_redo.alternate_frame(times[:3], [36.0], rows, {"looked": 3, "found": None}) is None
    assert cover_redo.alternate_frame(times, [36.0, 40.0], []) == 32.0


def test_redo_consumes_far_search_from_the_frame_record(tmp_path):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    frame_path = ctx.clip_dir / "cover/frames.json"
    frame_path.parent.mkdir(parents=True)
    frame_path.write_text(json.dumps({"checked": [{"t": 36.0, "verdict": "CLEAN", "face_covered": True}],
                                      "far_search": {"looked": 3, "found": None}}), encoding="utf-8")
    cover = step6_cover_round.Cover(ctx=ctx, job={}, spec={}, plan={}, routes=[], times=[36.0, 40.0],
                                    budget=cover_redo.RetryBudget(2), frame_remote="/r/clip/cover/frame.png")
    cover.log.frames.append(36.0)
    todo = {"cutout": {"score": {"vetoes": ["HOST_FACE_NOT_FOUND"]}}}
    assert cover.new_frame(2, todo) == (None, {})
    assert ctx.adapters.remote.scripts == []


def _faceless_scene_cover(tmp_path, far_search):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    frame_path = ctx.clip_dir / "cover/frames.json"
    frame_path.parent.mkdir(parents=True)
    doc = {"checked": [{"t": 36.0, "verdict": "CLEAN", "face_covered": True}]}
    if far_search is not None:
        doc["far_search"] = far_search
    frame_path.write_text(json.dumps(doc), encoding="utf-8")
    cover = step6_cover_round.Cover(ctx=ctx, job={"brief": {}}, spec={}, plan={}, routes=["ai_scene"], times=[36.0],
                                    budget=cover_redo.RetryBudget(2), frame_remote="/r/clip/cover/frame.png")
    row = {"id": "ai_scene", "route": "ai_scene", "status": "RENDERED", "score": {"status": "VETO", "vetoes": ["HOST_FACE_NOT_FOUND"]}}
    cover.log.add_round(1, 36.0, ["ai_scene"], [row], {})
    return cover


def test_a_drawn_route_is_not_generated_again_on_a_frame_known_covered_when_no_free_frame_was_found(tmp_path, monkeypatch):
    made = []
    cover = _faceless_scene_cover(tmp_path, {"looked": 3, "found": None})
    monkeypatch.setattr(cover, "make", lambda *a, **k: made.append(a) or ([], {}, []))
    cover.redo()
    assert made == [] and cover.budget.left() == 2
    # without a far search (a session without guests, an old record) a drawn route is made again as before
    class Reached(Exception):
        pass

    def reached(*_a, **_k):
        raise Reached

    plain = _faceless_scene_cover(tmp_path / "plain", None)
    monkeypatch.setattr(plain, "make", reached)
    with pytest.raises(Reached):
        plain.redo()


def test_every_near_frame_failing_to_extract_ends_without_a_choice_not_with_an_exception(tmp_path, monkeypatch):
    errors = {(t, "extract") for t in (90.25, 94.25, 98.25)}
    doc, _ = _pick(_load_pick(), monkeypatch, tmp_path, errors=errors)
    assert doc["chosen"] is None and [row["verdict"] for row in doc["checked"]] == ["ERROR"] * 3


def test_the_controller_and_the_script_agree_on_the_far_frame_limit():
    assert step6_cover.FAR_FRAMES_MAX == _load_pick().FAR_FRAMES_MAX


def test_a_free_far_frame_that_repeats_a_recent_cover_is_taken_when_no_other_far_frame_is_free(tmp_path, monkeypatch):
    """298620 on the only far frames with her face free showed the same face as another cover of the
    stream and were passed over, so the covered first choice stayed.  Like the near frames' repeat_forced."""
    doc, _ = _pick(_load_pick(), monkeypatch, tmp_path, far=[110, 120, 140], boxes={120: FREE, 140: FREE}, repeat=[120, 140])
    assert doc["chosen"] == 120 and doc["base"]["repeat_forced"] is True
    assert doc["far_search"] == {"looked": 3, "found": 120, "repeat_forced": True}
    assert [row.get("face_covered") for row in doc["checked"] if row.get("far")] == [True, False, None]
    # a free far frame that does not repeat still wins over an earlier repeating one
    doc, _ = _pick(_load_pick(), monkeypatch, tmp_path / "b", far=[110, 120, 140], boxes={120: FREE, 140: FREE}, repeat=[120])
    assert doc["chosen"] == 140 and "repeat_forced" not in doc["base"] and doc["far_search"] == {"looked": 3, "found": 140}
