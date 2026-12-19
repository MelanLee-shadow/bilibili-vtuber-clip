"""A frame a cover pass stopped on is not chosen again, by any way of choosing a frame (70-cover-layout 重做封面不换画面).

Production 252580_444690 (12-09): two passes, 15:10 and 15:40 EST, both stopped with COVER_LAYOUTS_EXHAUSTED on 165.0 s, where the host
leans into the camera and her head is out of the picture.  The stop released the kept frame (`cover_retry.released`), but the run after it
reused the clip's own cover/frames.json (`_pick_cover_frame`'s `reuse`: same candidate times, questions, avoid table, model), and had it
picked afresh, pick_frame.py would have taken the signature-move frame first, asking nothing about her face.

These tests run the real `_pick_cover_frame` and the real pick_frame.py (main, with its host-face search, far search and fallback); only the
vision calls (`ask`), the frame cut and the signature-move sheets are fakes.  Why test_cover_kept_after_send_back_1212 did not catch it: its
frame step writes a frames.json without `question` and `times` (so `reuse` could never hold) and always answers the same frame, whatever
the avoid table says; it asked that a pick happens, not which frame it lands on."""

from __future__ import annotations

import importlib.util
import inspect
import json
import shlex
from pathlib import Path

import pytest
from fakes import SESSION, FakeCpa, FakeRemote, make_ctx, root_commands

from src.autoslice.manual_lane import cover_kept, cover_redo, cover_rewind, step6_cover
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.compilation import MANIFEST_SCHEMA

ROOT = Path(__file__).resolve().parents[2]
PICK = ROOT / "assets/manual_lane/remote/pick_frame.py"
FACE = [782, 415, 1140, 702]                      # 27 % of the frame height: above the 25 % floor
SMALL_FACE, BIGGER_FACE = [782, 415, 1140, 600], [782, 415, 1140, 650]
PERSON = [[600, 0, 1300, 1080]]
FREE = {"face": [FACE], "person": PERSON, "guest": [[0, 700, 500, 1080]], "danmaku": []}
COVERED = {**FREE, "guest": [[414, 505, 1019, 1080], [991, 594, 1517, 1080]]}
SOLO = {**SESSION, "participants": [["李豆沙"]]}
CUES = [{"text": "hook", "start_s": 35.0, "end_s": 37.0}]          # the cover moment: 36 s of a 72 s cut
ACTION_T = 37.0                                                   # her signature move, the frame the first pass takes
NEAR = step6_cover._frame_times(36.0, 72.0)                       # 36, 32, 40, 28, 44, 24, 48
WITHIN_S = 3.0      # the frames of a refused frame's neighbourhood: 4 s between candidates, 2 s on the signature move's grid


def _fake_world(module, monkeypatch, *, action_t=None, face=None, boxes=None):
    """Replace the vision and the frame cut of a loaded pick_frame.py: every frame is clean and shows her face unless `face`
    (time -> box) says otherwise; the box reading is `boxes` (time -> reading, else FREE)."""
    paths = {}
    model = step6_cover.vision_models()[0]

    def extract(_cut, t, path):
        paths[path] = t
        return str(t)

    def ask(_base, _key, _image, _question, *, kind, t=None, **_kw):
        module.CALLS.append({"kind": kind, "t": t, "model": model, "rc": 0, "usage": {}})
        if kind == "clean":
            return "CLEAN"
        if kind == "face":
            return json.dumps({"face": (face or {}).get(t, FACE)})
        if kind == "boxes":
            return json.dumps((boxes or {}).get(t, FREE))
        raise AssertionError(kind)

    monkeypatch.setenv("CPA_BASE_URL", "https://fake.invalid")
    monkeypatch.setenv("CPA_API_KEY", "fake-only")
    for name, value in {"video_size": lambda _cut: (1920, 1080), "duration": lambda _cut: 72.0, "extract": extract, "ask": ask,
                        "frame_read_workers": lambda: 1, "face_hash": lambda path, _box: f"{int(paths[path]):064x}",
                        "find_action": lambda *_a: {"t": action_t, "what": "蹲下抱头"} if action_t is not None else {"t": None}}.items():
        monkeypatch.setattr(module, name, value)
    module.CALLS.clear()


def _load_pick():
    spec = importlib.util.spec_from_file_location("test_refused_frame_pick_frame", PICK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _controller(tmp_path, monkeypatch, *, session=SOLO, retry=None, **world):
    """The clip's controller with OCI3 as a function: the s6-frame script runs the real pick_frame.py main on local files."""
    def script(name, body, remote):
        assert name == "s6-frame"
        args = shlex.split(root_commands(body)[0])
        frame_args = args[next(i for i, part in enumerate(args) if part.endswith("/pick_frame.py")) + 1:]
        work = tmp_path / f"pick-{len(remote.scripts)}"
        work.mkdir()
        (work / "avoid.json").write_bytes(remote.files[frame_args[4]])
        module = _load_pick()
        _fake_world(module, monkeypatch, **world)
        out = work / "frames.json"
        assert module.main(["pick_frame.py", "cut.mp4", str(work / "frames"), str(out), frame_args[3], str(work / "avoid.json"),
                            *frame_args[5:]]) == 0
        remote.files[frame_args[2]] = out.read_bytes()
        return RemoteResult(0, "", "")

    remote = FakeRemote(on_script=script)
    ctx = make_ctx(tmp_path / "clip", remote=remote, cpa=FakeCpa([]), session=session)
    ctx.state.data["cover_retry"] = dict(retry or {})
    return ctx, remote


def _pick(ctx):
    return step6_cover._pick_cover_frame(ctx, CUES, ["hook"], 72.0)


def _frames(ctx):
    return json.loads((ctx.clip_dir / "cover/frames.json").read_text(encoding="utf-8"))


def _work_on_and_stop(ctx, chosen, reason="COVER_LAYOUTS_EXHAUSTED"):
    """What the cover pass does with the frame it was given: works on it (Cover), and stops on a verdict (step6_title)."""
    cover_kept.working_frame(ctx, chosen)
    cover_kept.release(ctx, reason)


def _far_from(t, refused):
    return all(abs(t - r) >= WITHIN_S for r in refused)


@pytest.mark.parametrize("chain", [False, True], ids=["plain_run", "rewind_chain_as_in_production"])
@pytest.mark.parametrize("spliced", [False, True], ids=["one_recording", "spliced_no_offset"])
def test_the_run_after_a_stop_on_the_signature_move_frame_lands_on_another_frame(tmp_path, monkeypatch, chain, spliced):
    ctx, remote = _controller(tmp_path, monkeypatch, retry={"active": True} if chain else None, action_t=ACTION_T)
    if spliced:       # a cut pieced together has no clock of a recording: repeat_of cannot match anything
        ctx.clip_dir.mkdir(parents=True, exist_ok=True)
        (ctx.clip_dir / "compilation.json").write_text(json.dumps({"schema": MANIFEST_SCHEMA}), encoding="utf-8")
        assert step6_cover.base_avoid(ctx)["offset_s"] is None
    first, _, _ = _pick(ctx)
    assert first == ACTION_T and len(remote.scripts) == 1
    _work_on_and_stop(ctx, first)
    assert ctx.state.data["cover_retry"]["released"] is True

    second, note, _ = _pick(ctx)
    assert len(remote.scripts) == 2 and "reused" not in _frames(ctx)          # not the same record again
    assert _far_from(second, [ACTION_T]), second
    assert second == 32.0 and "上一遍因这一带的帧停下" in note and "37.0s" in note
    assert any(row["verdict"] == "REFUSED" for row in _frames(ctx)["checked"])
    assert [c["t"] for c in _frames(ctx)["calls"] if c["kind"] == "clean"][0] == 32.0   # nothing was asked of the refused frames


def test_two_stops_in_a_row_refuse_both_frames(tmp_path, monkeypatch):
    ctx, _ = _controller(tmp_path, monkeypatch, retry={"active": True}, action_t=ACTION_T)
    refused = []
    for _ in range(3):
        t, _, _ = _pick(ctx)
        assert _far_from(t, refused), (t, refused)
        refused.append(t)
        _work_on_and_stop(ctx, t, "COVER_NO_ELIGIBLE_CANDIDATE")
    assert refused == [37.0, 32.0, 40.0]
    assert cover_kept.refused(ctx) == refused


def test_no_frame_left_stops_as_before_and_says_why(tmp_path, monkeypatch):
    ctx, remote = _controller(tmp_path, monkeypatch, action_t=ACTION_T,
                              retry={"refused_frames": [24.0, 28.0, 32.0, 36.0, 40.0, 44.0, 48.0]})
    t, note, boxes = _pick(ctx)                 # no frame is read at all: the pass goes on at the cover moment, and the note says why
    assert t == 36.0 and boxes is None and _frames(ctx)["chosen"] is None
    assert "上一遍因这一带的帧停下" in note and "都有无关页面或未判出" in note
    assert _frames(ctx)["calls"] == [] and all(row["verdict"] == "REFUSED" for row in _frames(ctx)["checked"])
    assert len(remote.scripts) == 1
    _work_on_and_stop(ctx, t)                   # and the stop goes on being the same stop, it does not pick again by itself
    assert len(cover_kept.refused(ctx)) == 7 and len(remote.scripts) == 1


def test_a_service_failure_refuses_nothing_and_the_frame_stays_kept(tmp_path, monkeypatch):
    ctx, remote = _controller(tmp_path, monkeypatch, retry={"active": True}, action_t=ACTION_T)
    first, _, _ = _pick(ctx)
    _work_on_and_stop(ctx, first, "CPA_CALL_FAILED")
    assert "refused_frames" not in ctx.state.data["cover_retry"] and not ctx.state.data["cover_retry"].get("released")
    assert _pick(ctx)[0] == first and len(remote.scripts) == 1          # the same frame, nothing asked again


def test_a_send_back_after_the_stop_does_not_keep_the_refused_frame(tmp_path, monkeypatch):
    """The stop releases the frame; the next send-back clears `released` and used to keep the frame it worked on."""
    ctx, remote = _controller(tmp_path, monkeypatch, retry={"active": True}, action_t=ACTION_T)
    first, _, _ = _pick(ctx)
    _work_on_and_stop(ctx, first)
    sent = cover_rewind.request(ctx, "复审：归属", by="review", words=["归属：测试"])
    assert sent.ok and "released" not in ctx.state.data["cover_retry"] and ctx.state.data["cover_retry"]["active"]
    assert cover_kept.frame_kept(ctx, _frames(ctx)) is None
    second, _, _ = _pick(ctx)
    assert len(remote.scripts) == 2 and _far_from(second, [first])
    _work_on_and_stop(ctx, second, "CPA_CALL_FAILED")
    ctx.state.data["cover_retry"].pop("pending_by", None)
    assert cover_rewind.request(ctx, "复审：事实", by="review", words=["事实：测试"]).ok
    assert cover_kept.frame_kept(ctx, _frames(ctx))["doc"]["chosen"] == second       # a frame no stop refused is kept again


def test_far_frames_skip_a_refused_one(tmp_path, monkeypatch):
    """Guests in the session: her face is covered in the near frames, the far frames are read in the order the controller gives."""
    world = {"action_t": ACTION_T, "boxes": {**dict.fromkeys([ACTION_T, *NEAR], COVERED), 18.0: COVERED}}
    ctx, remote = _controller(tmp_path, monkeypatch, session=SESSION, **world)
    first, _, _ = _pick(ctx)
    assert first == 54.0 and _frames(ctx)["far_times"] == [18.0, 54.0, 6.0, 66.0]
    _work_on_and_stop(ctx, first)
    second, _, _ = _pick(ctx)
    assert len(remote.scripts) == 2 and second == 6.0 and _far_from(second, [first])
    far_rows = {row["t"]: row for row in _frames(ctx)["checked"] if row.get("far")}
    assert far_rows[54.0]["verdict"] == "REFUSED" and far_rows[54.0]["face_covered"] is None
    assert _frames(ctx)["far_search"] == {"looked": 3, "found": 6.0}


def _run(tmp_path, monkeypatch, *, refused=(), covers=(), times="36.0,32.0,40.0,28.0", far=None, **world):
    """pick_frame.py's main alone, with an avoid table of repeated covers and refused frames."""
    module = _load_pick()
    _fake_world(module, monkeypatch, **world)
    tmp_path.mkdir(parents=True, exist_ok=True)
    avoid = {"source": "s", "offset_s": 0, "covers": [{"cid": str(t), "source": "s", "t_source": t, "dhash": None} for t in covers],
             **({"refused": {"times": list(refused), "within_s": WITHIN_S}} if refused else {})}
    (tmp_path / "avoid.json").write_text(json.dumps(avoid), encoding="utf-8")
    argv = ["pick_frame.py", "cut.mp4", str(tmp_path / "frames"), str(tmp_path / "out.json"), times, str(tmp_path / "avoid.json")]
    assert module.main([*argv, *([] if far is None else [",".join(map(str, far))])]) == 0
    return json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))


def test_the_fallback_never_takes_a_refused_frame_when_every_frame_repeats_a_cover(tmp_path, monkeypatch):
    covers = [36.0, 32.0, 40.0, 28.0]
    assert _run(tmp_path / "plain", monkeypatch, covers=covers)["chosen"] == 36.0          # the first of the repeats, as before
    doc = _run(tmp_path / "refused", monkeypatch, covers=covers, refused=[36.0])
    assert doc["chosen"] == 32.0 and doc["base"]["repeat_forced"] is True
    assert _run(tmp_path / "all", monkeypatch, covers=covers, refused=[28.0, 32.0, 36.0, 40.0])["chosen"] is None


def test_the_host_face_search_does_not_switch_to_a_refused_larger_face(tmp_path, monkeypatch):
    """Her face is small in the first frame; the largest face among the others is on a refused frame."""
    world = {"face": {36.0: SMALL_FACE, 32.0: BIGGER_FACE, 40.0: [782, 415, 1140, 630], 28.0: SMALL_FACE},
             "boxes": {36.0: {**FREE, "face": [SMALL_FACE]}, 32.0: {**FREE, "face": [BIGGER_FACE]}, 40.0: {**FREE, "face": [[782, 415, 1140, 630]]}}}
    assert _run(tmp_path / "free", monkeypatch, **world)["chosen"] == 32.0
    doc = _run(tmp_path / "refused", monkeypatch, refused=[32.0], **world)
    assert doc["chosen"] == 40.0 and doc["host_face_search"]["found"] == 40.0
    assert {c["t"]: c["verdict"] for c in doc["host_face_search"]["candidates"]}[32.0] == "REFUSED"


def test_the_confirmed_face_search_does_not_take_a_refused_far_frame(tmp_path, monkeypatch):
    """The box reading of the first frame confirms no face: far frames (middles of six parts) are read for one that does."""
    world = {"boxes": {36.0: {**FREE, "face": []}}}
    assert _run(tmp_path / "free", monkeypatch, **world)["chosen"] == 18.0
    doc = _run(tmp_path / "refused", monkeypatch, refused=[18.0], **world)
    assert doc["chosen"] == 54.0 and doc["host_face_search"]["found"] == 54.0


def test_the_signature_move_frame_and_its_neighbours_are_passed_over_the_others_are_not(tmp_path, monkeypatch):
    doc = _run(tmp_path, monkeypatch, refused=[ACTION_T], action_t=ACTION_T, times="36.0,32.0,40.0")
    verdicts = {row["t"]: row["verdict"] for row in doc["checked"]}
    assert verdicts[37.0] == verdicts[36.0] == "REFUSED"                  # the frame and the one 1 s from it
    assert doc["chosen"] == 32.0 and 40.0 not in verdicts                  # 40 s is 3 s away: not within the window, but never needed
    assert "标志性动作 37.0s" in step6_cover._frame_choice(doc, 36.0, [36.0, 32.0, 40.0])[1]


def test_the_redo_takes_its_other_frames_from_the_unrefused_ones(tmp_path):
    ctx, _ = _controller(tmp_path, None)
    ctx.state.data["cover_retry"]["refused_frames"] = [37.0]
    assert cover_kept.alternates(ctx, [36.0, 32.0, 40.0, 28.0]) == [32.0, 40.0, 28.0]          # 36 is 1 s from 37; 40 is 3 s away
    rows = [{"t": 32.0, "verdict": "REFUSED"}, {"t": 40.0, "verdict": "CLEAN"}]
    assert cover_redo.alternate_frame([32.0, 40.0, 28.0], [36.0], rows) == 40.0
    assert cover_redo.alternate_frame([32.0], [36.0], rows) is None
    # the redo's frames are those `_render_cover` gives the Cover: wired through the refused list
    assert "cover_kept.alternates(ctx, cover_kept.working_frame(ctx, t)" in inspect.getsource(step6_cover._render_cover)


def test_a_clip_with_no_refused_frame_keeps_the_avoid_table_it_had(tmp_path):
    """An old frames.json (made before this) stays usable: the table has no `refused` key until a pass stops on a frame."""
    ctx, _ = _controller(tmp_path, None)
    assert "refused" not in step6_cover.base_avoid(ctx)


def test_the_refused_frames_enter_the_avoid_table_with_their_window(tmp_path):
    ctx, _ = _controller(tmp_path, None)
    ctx.state.data["cover_retry"]["refused_frames"] = [37.0]
    assert step6_cover.base_avoid(ctx)["refused"] == {"times": [37.0], "within_s": WITHIN_S} and cover_kept.REFUSED_NEAR_S == WITHIN_S
