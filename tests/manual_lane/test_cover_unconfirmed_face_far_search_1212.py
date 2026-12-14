"""The first pass does not settle on a frame where the host's face is unconfirmed while the clip shows it elsewhere (h1212-cover-glyph-sticker
item 3; assets/manual_lane/remote/cover_host_frame_search.search_confirmed_face, called from pick_frame.main).

The finish-4 replays: 1587650 picked 110.85 s and 1501240 picked 11.90 s, both HOST_UNVERIFIED (no near frame confirmed her face); the screenshot
found no face, the emote no host, the sticker no face in its reference, and the first pass stopped COVER_NO_ELIGIBLE_CANDIDATE with no send-back
involved.  Now far frames are looked at as for a guest, and a frame where her face is confirmed is taken.  The gate is the same."""
import importlib.util
import json
from pathlib import Path

PICK = Path(__file__).resolve().parents[2] / "assets/manual_lane/remote/pick_frame.py"
FACE = [1250, 300, 1560, 650]


def _pick(tmp_path, monkeypatch, scenes, *, near, length=120.0, repeat=()):
    """pick_frame.main over stubbed frames: scenes[t] is "face" (her face confirmed), "unverified" (no face read, state unverified),
    "read_unboxed" (the face question reads her face, the box reading none: 1587650), "absent" (she is not there) or "dirty";
    `repeat`: times whose face repeats a cover of this stream."""
    monkeypatch.syspath_prepend(str(PICK.parent))
    loader = importlib.util.spec_from_file_location("unconfirmed_face_picker", PICK)
    module = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(module)
    monkeypatch.setenv("CPA_BASE_URL", "https://cpa.invalid")
    monkeypatch.setenv("CPA_API_KEY", "test-only")
    monkeypatch.setattr(module, "video_size", lambda _: (1920, 1080))
    monkeypatch.setattr(module, "duration", lambda _: length)
    monkeypatch.setattr(module, "find_action", lambda *_: {"t": None})
    paths = {}

    def extract(_cut, t, path):
        paths[path] = t
        return f"image:{t}"

    def ask(_base, _key, image, question, *, kind, t, **_kwargs):
        module.CALLS.append({"kind": kind, "t": t, "model": module.MODEL})
        scene = scenes.get(t, "unverified")
        if kind == "clean":
            return "DIRTY" if scene == "dirty" else "CLEAN"
        state = {"face": "HOST_VISIBLE", "absent": "HOST_ABSENT", "read_absent": "HOST_ABSENT"}.get(scene, "HOST_UNVERIFIED")
        face = FACE if scene == "face" else None
        if kind == "face":
            if scene in ("read_unboxed", "read_absent"):          # the face question reads her face; the box reading does not
                return json.dumps({"face": FACE, "host_state": "HOST_VISIBLE"})
            return json.dumps({"face": face, "host_state": state})
        return json.dumps({"face": [face] if face else [], "danmaku": [], "person": [[FACE[0], 0, FACE[2], 1080]] if face else [],
                           "guest": [], "guest_faces": [], "host_state": state})

    monkeypatch.setattr(module, "extract", extract)
    monkeypatch.setattr(module, "ask", ask)
    monkeypatch.setattr(module, "face_hash", lambda path, _: "f" * 64 if paths[path] in repeat else "0" * 64)
    avoid = tmp_path / "avoid.json"
    avoid.write_text(json.dumps({"covers": [{"cid": "sibling", "dhash": "f" * 64}] if repeat else []}))
    output = tmp_path / "frames.json"
    assert module.main(["pick_frame.py", "cut.mp4", str(tmp_path / "frames"), str(output), ",".join(map(str, near)), str(avoid)]) == 0
    return json.loads(output.read_text())


NEAR = [110.85, 106.85, 114.85, 102.85, 118.85]       # around the cover line, as 1587650's second replay; no face confirmed in any


def test_an_unconfirmed_face_in_every_near_frame_sends_the_pick_to_a_far_frame_where_it_is_confirmed(tmp_path, monkeypatch):
    """The lock: on the base the pick stayed on 110.85 s (HOST_UNVERIFIED, nothing searched) and every route failed for want of her face."""
    result = _pick(tmp_path, monkeypatch, {50.0: "face"}, near=NEAR)
    assert result["chosen"] == 50.0 and result["boxes"]["face"] == [FACE]
    receipt = result["host_face_search"]
    assert (receipt["start_t"], receipt["found"], receipt["status"], receipt["reason"]) == (110.85, 50.0, "SWITCHED", "CONFIRMED_LIVE_HOST_FACE")
    looked = [c["t"] for c in result["calls"] if c["kind"] == "clean" and c["t"] not in NEAR]
    assert looked == [90.0, 70.0, 50.0]                 # the far frames nearest the cover moment first, up to the first confirmed face


def test_a_far_face_that_repeats_a_cover_is_taken_only_when_no_other_is_found(tmp_path, monkeypatch):
    result = _pick(tmp_path, monkeypatch, {90.0: "face", 30.0: "face"}, near=NEAR, repeat=(90.0,))
    assert result["chosen"] == 30.0 and not result["base"].get("repeat_forced")
    result = _pick(tmp_path, monkeypatch, {90.0: "face"}, near=NEAR, repeat=(90.0,))
    assert result["chosen"] == 90.0 and result["base"]["repeat_forced"] and result["host_face_search"]["repeat_forced"]


def test_no_confirmed_face_anywhere_keeps_the_gate_closed(tmp_path, monkeypatch):
    result = _pick(tmp_path, monkeypatch, {}, near=NEAR)
    receipt = result["host_face_search"]
    assert result["chosen"] == 110.85 and receipt["found"] is None and receipt["status"] == "HOST_UNVERIFIED"
    assert receipt["far_looked"] == 5 and result["boxes"]["face"] == []        # 10 s is the sixth middle; 110 s is near the cover line


def test_a_frame_that_confirms_she_is_absent_keeps_its_own_exception_unsearched(tmp_path, monkeypatch):
    result = _pick(tmp_path, monkeypatch, {t: "absent" for t in NEAR} | {50.0: "face"}, near=NEAR)
    assert result["chosen"] == 110.85 and result["host_face_search"]["reason"] == "NO_LIVE_HOST_IN_SELECTED_FRAME"
    assert not [c for c in result["calls"] if c["t"] not in NEAR]


def test_a_face_the_face_question_reads_but_the_box_reading_does_not_confirm_also_sends_the_pick_far(tmp_path, monkeypatch):
    """1587650's second replay: the face question read her face at 110.85 s, the box reading found none, nothing was searched and every
    route failed for want of her face."""
    result = _pick(tmp_path, monkeypatch, {110.85: "read_unboxed", 70.0: "face"}, near=NEAR)
    assert result["chosen"] == 70.0 and result["host_face_search"]["start_t"] == 110.85 and result["host_face_search"]["found"] == 70.0


def test_a_face_read_where_the_box_reading_says_she_is_absent_is_unconfirmed_and_searched(tmp_path, monkeypatch):
    """The two readings disagree (1587650's record cannot tell which state its box reading gave): not the emote exception."""
    result = _pick(tmp_path, monkeypatch, {110.85: "read_absent", 90.0: "face"}, near=NEAR)
    assert result["chosen"] == 90.0 and result["host_face_search"]["found"] == 90.0
