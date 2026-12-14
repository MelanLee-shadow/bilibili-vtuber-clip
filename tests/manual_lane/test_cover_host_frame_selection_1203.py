"""The normal remote picker keeps source-host identity distinct from pictures within the source."""
import importlib.util
import json
from pathlib import Path

import pytest

# `calls` also holds the frames asked ahead of the decision (prefetch.py), marked "unused": the tests read the others
PICK = Path(__file__).resolve().parents[2] / "assets/manual_lane/remote/pick_frame.py"
SMALL = [1558, 742, 1752, 895]  # 926880's source measurement
LARGE = [1250, 300, 1560, 650]
SCREEN = [300, 100, 800, 660]
DIRTY = {"clean": False}


def _frame(face, screen=None, guest=None):
    return {"face": face, "screen": screen, "guest": guest}


def _pick(tmp_path, monkeypatch, frames, *, near, far=None, repeat=(), action=None,
          frame_size=(1920, 1080), unavailable=(), workers=None):
    monkeypatch.syspath_prepend(str(PICK.parent))
    loader = importlib.util.spec_from_file_location("host_frame_picker", PICK)
    module = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(module)
    monkeypatch.setenv("CPA_BASE_URL", "https://cpa.invalid")
    monkeypatch.setenv("CPA_API_KEY", "test-only")
    monkeypatch.setattr(module, "video_size", lambda _: frame_size)
    if workers:
        monkeypatch.setattr(module, "frame_read_workers", lambda: workers)
    monkeypatch.setattr(module, "find_action", lambda *_: {"t": action, "what": "蹲下抱头"} if action else {"t": None})
    paths = {}

    def extract(_cut, t, path):
        paths[path] = t
        return f"image:{t}"

    def ask(_base, _key, image, question, *, kind, t, **_kwargs):
        assert image == f"image:{t}"
        module.CALLS.append({"kind": kind, "t": t, "model": module.MODEL})
        if (kind, t) in unavailable:
            raise RuntimeError("CPA_FALLBACK_FAILED: mock provider unavailable")
        scene = frames[t]
        if kind == "clean":
            return "CLEAN" if scene.get("clean", True) else "DIRTY"
        focused = all(word in question for word in ("正在直播", "屏幕", "截图", "贴纸"))
        face, screen, guest = scene.get("face"), scene.get("screen"), scene.get("guest")
        confused = not focused and scene.get("screen_confuses_legacy") in (True, kind)
        if kind == "face":
            # The older question can still recognize the small live host in the witness, but mistakes a large
            # on-screen drawing for her in the alternatives. Model replies here are stubs, not live observations.
            measured = screen if confused else face
            return json.dumps({"face": measured, "host_state": "HOST_VISIBLE" if face else "HOST_ABSENT"})
        assert kind == "boxes"
        measured = screen if confused else face
        return json.dumps({"face": [measured] if measured else [], "danmaku": [screen] if screen else [],
                           "person": [[measured[0], 0, measured[2], 1080]] if measured else [],
                           "guest": [guest] if guest else [], "guest_faces": [],
                           "host_state": "HOST_VISIBLE" if face else "HOST_ABSENT"})

    monkeypatch.setattr(module, "extract", extract)
    monkeypatch.setattr(module, "ask", ask)
    monkeypatch.setattr(module, "face_hash", lambda path, _: "f" * 64 if paths[path] in repeat else "0" * 64)
    avoid = tmp_path / "avoid.json"
    avoid.write_text(json.dumps({"covers": [{"cid": "sibling", "dhash": "f" * 64}] if repeat else []}))
    output = tmp_path / "frames.json"
    argv = ["pick_frame.py", "cut.mp4", str(tmp_path / "frames"), str(output), ",".join(map(str, near)), str(avoid)]
    if far is not None:
        argv.append(",".join(map(str, far)))
    assert module.main(argv) == 0
    return json.loads(output.read_text())


@pytest.mark.parametrize("host_on_left", [False, True])
def test_small_host_switches_to_largest_live_host_and_ignores_screen(tmp_path, monkeypatch, host_on_left):
    def place(box):
        x0, y0, x1, y1 = box
        return [1920 - x1, y0, 1920 - x0, y1] if host_on_left else box

    small, large, screen = map(place, (SMALL, LARGE, SCREEN))
    scene = {
        12: _frame(small, screen),
        16: {**_frame(None, screen), "screen_confuses_legacy": True},
        20: _frame(large, screen),
        24: {**_frame(place([1300, 380, 1560, 670]), screen), "screen_confuses_legacy": True},
        28: DIRTY,
    }
    result = _pick(tmp_path, monkeypatch, scene, near=list(scene))
    assert result["chosen"] == 20 and result["boxes"]["face"] == [large]
    rec = result["host_face_search"]
    assert (rec["status"], rec["searched"], rec["start_t"], rec["found"]) == ("SWITCHED", True, 12, 20)
    assert rec["face_box"] == large and rec["face_height_frac"] == 350 / 1080 and rec["start_face_box"] == small
    assert [(r["t"], r["face_box"]) for r in rec["candidates"]] == [
        (12, small), (16, None), (20, large), (24, place([1300, 380, 1560, 670])), (28, None)
    ]
    assert rec["candidates"][1]["host_state"] == "HOST_ABSENT"
    assert [(c["kind"], c["t"]) for c in result["calls"] if c["kind"] == "boxes"] == [("boxes", 12), ("boxes", 20)]


def test_host_absent_is_an_explicit_exception_without_treating_screen_as_host(tmp_path, monkeypatch):
    # The existing face check recognized this screen graphic as fake. The full geometry read must agree.
    scene = {12: {**_frame(None, SCREEN), "screen_confuses_legacy": "boxes"}, 16: DIRTY}
    result = _pick(tmp_path, monkeypatch, scene, near=[12, 16])
    assert result["chosen"] == 12 and result["boxes"]["face"] == [] and result["boxes"]["person"] == []
    rec = result["host_face_search"]
    assert (rec["status"], rec["reason"], rec["searched"], rec["found"]) == (
        "HOST_ABSENT", "NO_LIVE_HOST_IN_SELECTED_FRAME", True, None
    )
    assert rec["face_box"] is None and rec["face_height_frac"] is None


def test_ordinary_single_host_preserves_calls_and_first_acceptable_frame(tmp_path, monkeypatch):
    exactly_at_floor = [1250, 380, 1560, 650]
    result = _pick(tmp_path, monkeypatch, {12: _frame(exactly_at_floor)}, near=[12, 16])
    assert result["chosen"] == 12 and result["boxes"]["face"] == [exactly_at_floor]
    assert "host_face_search" not in result
    assert [(c["kind"], c["t"]) for c in result["calls"] if not c.get("unused")] == [("clean", 12), ("face", 12), ("boxes", 12)]


def test_ordinary_picker_passes_over_screen_only_frame_even_when_screen_face_is_large(tmp_path, monkeypatch):
    scene = {12: {**_frame(None, SCREEN), "screen_confuses_legacy": True}, 16: _frame(LARGE)}
    result = _pick(tmp_path, monkeypatch, scene, near=[12, 16])
    assert result["chosen"] == 16 and result["boxes"]["face"] == [LARGE]
    assert result["checked"][0]["host_state"] == "HOST_ABSENT" and "host_face_search" not in result


def test_ordinary_collaboration_keeps_existing_far_frame_search(tmp_path, monkeypatch):
    scene = {12: _frame(LARGE, guest=[1340, 0, 1650, 1080]), 50: _frame(LARGE, guest=[0, 0, 600, 1080])}
    result = _pick(tmp_path, monkeypatch, scene, near=[12, 16], far=[50])
    assert result["chosen"] == 50 and result["far_search"] == {"looked": 1, "found": 50}
    assert "host_face_search" not in result
    assert [(c["kind"], c["t"]) for c in result["calls"] if not c.get("unused")] == [
        ("clean", 12), ("face", 12), ("boxes", 12), ("clean", 50), ("face", 50), ("boxes", 50)
    ]


def test_small_collaboration_skips_repeat_and_keeps_existing_far_recovery(tmp_path, monkeypatch):
    scene = {
        12: _frame(SMALL, guest=[1500, 0, 1800, 1080]),
        16: _frame(LARGE),
        20: _frame(LARGE, guest=[1340, 0, 1650, 1080]),
        50: _frame(LARGE),
    }
    result = _pick(tmp_path, monkeypatch, scene, near=[12, 16, 20], far=[50], repeat=[16])
    assert result["chosen"] == 50 and result["far_search"] == {"looked": 1, "found": 50}
    rec = result["host_face_search"]
    assert rec["start_t"] == 12 and rec["found"] is None and rec["selected_t"] == 50
    assert rec["candidates"][1]["repeat"] and rec["candidates"][2]["skipped"] == "FACE_COVERED"


def test_small_host_is_kept_when_every_other_frame_is_worse(tmp_path, monkeypatch):
    result = _pick(tmp_path, monkeypatch, {12: _frame(SMALL), 16: DIRTY}, near=[12, 16], frame_size=(1280, 720))
    assert result["chosen"] == 12 and result["boxes"]["face"] == [[1039, 495, 1168, 597]]
    rec = result["host_face_search"]
    assert rec["status"] == "KEEP_SMALL" and rec["found"] is None
    assert rec["face_box"] == [1039, 495, 1168, 597] and rec["face_height_frac"] == 102 / 720


def test_optional_host_search_quota_failure_keeps_the_small_frame(tmp_path, monkeypatch):
    result = _pick(tmp_path, monkeypatch, {12: _frame(SMALL), 16: _frame(LARGE)}, near=[12, 16],
                   unavailable=[("face", 16)])
    assert result["chosen"] == 12
    assert result["host_face_search"]["status"] == "SEARCH_INCOMPLETE"
    assert result["host_face_search"]["searched"] is False


def test_small_face_in_a_signature_action_still_searches_for_a_larger_host(tmp_path, monkeypatch):
    result = _pick(tmp_path, monkeypatch, {12: _frame(SMALL), 16: _frame(LARGE), 20: DIRTY},
                   near=[16, 20], action=12)
    assert result["chosen"] == 16 and result["boxes"]["face"] == [LARGE]
    assert result["host_face_search"]["start_t"] == 12 and result["host_face_search"]["found"] == 16


def test_signature_action_at_face_floor_keeps_its_existing_priority(tmp_path, monkeypatch):
    result = _pick(tmp_path, monkeypatch, {12: _frame([1250, 380, 1560, 650])}, near=[16, 20], action=12)
    assert result["chosen"] == 12 and "host_face_search" not in result
    assert [(c["kind"], c["t"]) for c in result["calls"] if not c.get("unused")] == [("clean", 12), ("boxes", 12)]
