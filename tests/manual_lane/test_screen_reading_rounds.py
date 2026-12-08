"""A frame-reading pass of any size finishes at whatever pace the vision route allows (frame_batch.py on the host,
step4_other_voices.read_frames in rounds).  Witness: 926880_m (2010-06-04), 286 cue frames through Antigravity at two
at a time, stopped by the fixed 1800 s limit of one run with every frame read so far lost."""
from __future__ import annotations

import importlib
import json
import re
import subprocess
import sys
import time
import types

import pytest
from fakes import FakeRemote, make_ctx

from src.autoslice.manual_lane import agent_frame
from src.autoslice.manual_lane import step4_other_voices as ov
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.step_io import REMOTE_TOOLS, vision_models


# ----- the host side: frame_batch.py itself ------------------------------------------------------------------------
@pytest.fixture
def frame_batch(monkeypatch):
    fake_pick = types.ModuleType("pick_frame")
    fake_pick.CALLS = []
    fake_pick.answered_model = lambda: "m"
    monkeypatch.setitem(sys.modules, "pick_frame", fake_pick)
    monkeypatch.syspath_prepend(str(REMOTE_TOOLS))
    sys.modules.pop("frame_batch", None)
    module = importlib.import_module("frame_batch")
    yield module
    sys.modules.pop("frame_batch", None)


def test_a_run_past_its_budget_defers_the_rest_and_the_next_run_asks_only_those(tmp_path, frame_batch):
    asked = []

    def read_one(item):
        asked.append(item["id"])
        time.sleep(0.05)
        return {"id": item["id"], "t": item["t"], "ok": True}

    out = str(tmp_path / "out.json")
    doc = {"stamp": "s1", "budget_s": 0.01, "frames": [{"id": f"f{i}", "t": i} for i in range(12)]}
    rounds = 0
    while True:
        rounds += 1
        rows = frame_batch.run(doc, out, read_one, 2, {"question": "q"})
        if not any(r.get("error") == frame_batch.DEFERRED for r in rows):
            break
        assert rounds < 20
    assert rounds > 1
    assert sorted(asked) == sorted(f"f{i}" for i in range(12))      # every frame asked exactly once over the rounds
    assert [r["id"] for r in rows] == [f"f{i}" for i in range(12)] and all(r["ok"] for r in rows)
    assert json.loads((tmp_path / "out.json").read_text())["frames"] == rows


def test_rows_of_another_pass_or_cut_short_are_not_reused(tmp_path, frame_batch):
    out = tmp_path / "out.json"
    (tmp_path / "out.json.rows.jsonl").write_text(
        json.dumps({"stamp": "old", "row": {"id": "f0", "t": 0, "ok": True, "x": "old"}}) + "\n"
        + json.dumps({"stamp": "s2", "row": {"id": "f1", "t": 1, "ok": True, "x": "kept"}}) + "\n"
        + '{"stamp": "s2", "row": {"id": "f2"', encoding="utf-8")
    asked = []
    rows = frame_batch.run({"stamp": "s2", "frames": [{"id": f"f{i}", "t": i} for i in range(3)]}, str(out),
                           lambda item: asked.append(item["id"]) or {"id": item["id"], "t": item["t"], "ok": True,
                                                                    "x": "new"}, 2, {})
    assert sorted(asked) == ["f0", "f2"]
    assert [r["x"] for r in rows] == ["new", "kept", "new"]


# ----- the lane side: read_frames in rounds against a slow host ----------------------------------------------------
def slow_host(per_run: int, *, killed=(), keeps_nothing=False, crashed=(), failing=(), fallback=()):
    """A media host whose vision route reads `per_run` frames in one run of the reader (the rest deferred, as
    frame_batch.py does when the run's budget is spent), keeping them by frame_batch.py's own reuse rule.  A run in
    `killed` (1-based) is stopped by its time limit after keeping its frames and before writing OUT.json, as the script
    watchdog does; a run in `crashed` stops the controller itself (the step is interrupted).  Frames in `failing` fail
    to read and frames in `fallback` are answered by the fallback model, the first time they are asked."""
    runs, asked = [], []
    host = _host_batch()

    def script(name, body, remote):
        if not name.startswith("s4-screen-"):
            return RemoteResult(0, "", "")
        runs.append(name)
        for path in re.match(r"rm -f ([^\n]+)\n", body).group(1).split():
            remote.files.pop(path, None)
        assert ".rows.jsonl" not in body.split("\n")[0]   # kept frames outlive the run that read them
        frames_json, out = re.search(r"\.py \S+ \S+ (\S+) (\S+)'", body).groups()
        request = json.loads(remote.files[frames_json])
        rows_path = out + ".rows.jsonl"
        kept = {}
        for line in remote.files.get(rows_path, b"").decode().splitlines():
            rec = json.loads(line)
            if host.reusable(rec, request["stamp"], request["run"]):
                kept[rec["row"]["id"]] = rec["row"]
        model, _, _ = vision_models()
        fresh, rows, calls = 0, [], []
        for f in request["frames"]:
            if f["id"] in kept:
                rows.append(kept[f["id"]])
            elif fresh < per_run and not keeps_nothing:
                fresh += 1
                first = f["id"] not in asked
                asked.append(f["id"])
                row = {"id": f["id"], "t": f["t"], "ok": True, "video_playing": True, "video_subtitle": "",
                       "subtitle_language": "无", "seen": True, "answer": "看得见"}
                if first and f["id"] in failing:
                    row = {"id": f["id"], "t": f["t"], "ok": False, "error": "unparseable"}
                rows.append(row)
                calls.append({"kind": "subtitle", "t": f["t"], "model": model, "effort": "low", "rc": 0,
                              "transport": "agy_cli"})
                rec = {"stamp": request["stamp"], "run": request["run"],
                       "fallback": first and f["id"] in fallback, "row": row}
                remote.files[rows_path] = remote.files.get(rows_path, b"") + (json.dumps(rec) + "\n").encode()
            else:
                rows.append({"id": f["id"], "t": f["t"], "ok": False, "error": "deferred"})
        if len(runs) in killed:
            raise subprocess.TimeoutExpired(name, 2700)
        if len(runs) in crashed:
            raise KeyboardInterrupt("the controller was stopped")
        if keeps_nothing:
            return RemoteResult(1, "", "the route answered nothing")
        remote.files[out] = json.dumps({"question": "q", "model": model, "frames": rows, "calls": calls}).encode()
        return RemoteResult(0, "", "")

    remote = FakeRemote(on_script=script)
    remote.runs, remote.asked = runs, asked
    return remote


def _host_batch():
    """The real frame_batch.py (its reuse rule), imported as the media host does, with a stand-in vision client."""
    saved = sys.modules.get("pick_frame")
    sys.modules["pick_frame"] = types.SimpleNamespace(CALLS=[], answered_model=lambda: "m")
    sys.path.insert(0, str(REMOTE_TOOLS))
    try:
        sys.modules.pop("frame_batch", None)
        return importlib.import_module("frame_batch")
    finally:
        sys.path.remove(str(REMOTE_TOOLS))
        sys.modules.pop("frame_batch", None)
        if saved is None:
            sys.modules.pop("pick_frame", None)
        else:
            sys.modules["pick_frame"] = saved


def test_the_witness_pass_of_286_frames_finishes_in_rounds_even_when_one_run_is_stopped(tmp_path):
    remote = slow_host(per_run=100, killed=(1,))
    ctx = make_ctx(tmp_path, remote=remote, cpa=None)
    got = ov.read_frames(ctx, "cue", [{"id": f"c{i}-0", "t": i * 0.5} for i in range(286)])
    assert not got.error
    assert len(got.frames) == 286 and all(f["ok"] for f in got.frames)
    assert len(remote.runs) == 3                       # 100 kept by the stopped run, then 100, then the last 86
    assert len(got.calls) == 186                       # the stopped run's calls are not in a result file; said so
    assert "分 3 轮读完" in got.line and "第 1 轮超过" in got.line
    # the readings are kept: the same pass is not asked again
    again = ov.read_frames(ctx, "cue", [{"id": f"c{i}-0", "t": i * 0.5} for i in range(286)])
    assert len(remote.runs) == 3 and again.calls == [] and "沿用" in again.line


def test_a_round_that_keeps_nothing_new_stops_the_pass_with_an_error(tmp_path):
    remote = slow_host(per_run=0, keeps_nothing=True)
    got = ov.read_frames(make_ctx(tmp_path, remote=remote, cpa=None), "cue", [{"id": "c0-0", "t": 0.0}])
    assert got.error and "没有结果" in got.error and len(remote.runs) == 1


def test_an_interrupted_step_resumes_from_the_frames_kept_and_asks_again_only_unclean_ones(tmp_path):
    frames = [{"id": f"c{i}-0", "t": float(i)} for i in range(10)]
    remote = slow_host(per_run=4, crashed=(2,), failing=("c1-0",), fallback=("c2-0",))
    ctx = make_ctx(tmp_path, remote=remote, cpa=None)
    with pytest.raises(KeyboardInterrupt):
        ov.read_frames(ctx, "cue", frames)                 # 8 frames kept over two runs, then the step stops
    assert len(remote.asked) == 8
    got = ov.read_frames(ctx, "cue", frames)              # the step run again (e.g. on the deployed version)
    assert not got.error and all(f["ok"] for f in got.frames)
    # the 6 clean frames are not asked again; the failed one, the fallback one and the 2 never read are
    assert sorted(remote.asked[8:]) == ["c1-0", "c2-0", "c8-0", "c9-0"]
    assert "frame_batch.py" in "".join(remote.files)      # the batch runner goes up beside the reader


def test_kept_frames_answer_only_the_same_request_to_the_same_model(tmp_path, monkeypatch):
    frames = [{"id": f"c{i}-0", "t": float(i)} for i in range(3)]
    remote = slow_host(per_run=5, crashed=(1,))
    ctx = make_ctx(tmp_path, remote=remote, cpa=None)
    with pytest.raises(KeyboardInterrupt):
        ov.read_frames(ctx, "cue", frames)
    model, fb, effort = vision_models()
    monkeypatch.setattr(ov, "vision_models", lambda: ("another-vision-model", fb, effort))
    ov.read_frames(ctx, "cue", frames)
    assert len(remote.asked) == 6                          # a new model reads every frame again
    ov.read_frames(ctx, "cue", frames[:2])                 # another request (fewer frames) is another pass
    assert len(remote.asked) == 8


def test_the_agents_frame_tool_reads_through_the_same_rounds(tmp_path):
    remote = slow_host(per_run=1)
    ctx = make_ctx(tmp_path, remote=remote, cpa=None)
    paid = []
    got = agent_frame.look(ctx, {"tool": "frame", "times": [0.5, 1.0, 1.5], "question": "她手里拿着什么"}, 10.0, "",
                           paid.append)
    assert [f.get("seen") for f in got["frames"]] == [True, True, True]
    assert len(remote.runs) == 3 and len(paid) == 3
