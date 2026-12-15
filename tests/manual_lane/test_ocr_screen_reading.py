"""Offline screen reading at the batch, routing, cache, and controller boundaries."""

from __future__ import annotations

import importlib
import io
import json
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from fakes import FakeRemote, make_ctx
from src.autoslice.manual_lane import agent_frame, step4_other_voices as ov, work_context
from src.autoslice.manual_lane.adapters import RemoteResult


@pytest.fixture
def remote(monkeypatch):
    monkeypatch.syspath_prepend(str(ov.SCREEN_TOOL.parent))
    names = (
        "ocr_frames",
        "screen_ocr",
        "spatial_reading",
        "pick_frame",
        "frame_batch",
        "read_screen_subtitles",
        "look_at_frames",
        "read_banner",
    )
    for name in names:
        # setitem also records absent keys, so teardown removes modules first imported here.
        monkeypatch.setitem(sys.modules, name, None)
        del sys.modules[name]
    modules = [importlib.import_module(name) for name in names]
    tools = SimpleNamespace(**dict(zip(names, modules, strict=True)))
    monkeypatch.setenv("AUTOSLICE_OCR_PYTHON", "/nonexistent/ocr-python")
    return tools


def box(text, score=0.98, rect=(0.35, 0.70, 0.65, 0.78)):
    return {"text": text, "score": score, "box": list(rect)}


def row(i, boxes):
    return {"id": f"c{i}-0", "t": float(i), "boxes": boxes}


def ref(**kw):
    return {
        "id": "s0",
        "t": 0.0,
        "ok": True,
        "video_playing": True,
        "subtitle_language": "中文",
        **kw,
    }


def scene(reference):
    return {
        "ref": reference,
        "roi": [0.10, 0.10, 0.9, 0.9],
        "doubtful": False,
        "black": False,
        "signature": "00",
        "idle": not reference["video_playing"],
        "caption_profile": "zh" if reference["video_playing"] else None,
    }


def test_bare_legacy_answer_and_window_validation(remote):
    reader = remote.read_screen_subtitles
    old = {
        "video_playing": True,
        "video_subtitle": " ABC ",
        "subtitle_language": "其他",
        "other_text": "legacy",
    }
    assert reader.read_answer(json.dumps(old)) == {
        "video_playing": True,
        "video_subtitle": "ABC",
        "subtitle_language": "其他",
        "video_box": None,
    }
    assert "other_text" not in reader.QUESTION
    assert reader.read_answer("no JSON") is None
    for invalid in ([0, 0, 0, 1], [-0.1, 0, 1, 1], [True, 0, 1, 1], [0.1, 0.2]):
        assert reader.read_answer(json.dumps(dict(old, video_box=invalid)))["video_box"] is None
    parsed = reader.read_answer(
        json.dumps(dict(old, video_box=[0, 0, 1, 1], has_burned_subtitles=False))
    )
    assert parsed["has_burned_subtitles"] is False and parsed["video_box"] == [0, 0, 1, 1]
    centered = dict(old, video_box=[0, 0, 1, 1], subtitle_layout="single_centered")
    assert reader.read_answer(json.dumps(centered))["subtitle_layout"] == "single_centered"
    for update in ({"video_box": None}, {"video_subtitle": ""}, {"subtitle_layout": "side_by_side"}):
        assert "subtitle_layout" not in reader.read_answer(json.dumps(centered | update))


@pytest.mark.parametrize(
    ("langs", "tier"),
    [
        (["中文", "无"], "tiny"),
        (["英文"], "tiny"),
        (["中文", "日文"], "small"),
        (["无"], "small"),
        (["其他"], "small"),
        (["日文"], "small"),
    ],
)
def test_language_routing(remote, langs, tier):
    assert remote.screen_ocr.tier([ref(subtitle_language=s) for s in langs]) == tier
    assert remote.screen_ocr.tier([ref(subtitle_language="其他", ocr_language="en")]) == "tiny"


def test_worker_receives_only_four_environment_variables_and_failure_is_unknown(
    remote, tmp_path, monkeypatch
):
    ocr = remote.ocr_frames
    assert not ocr.ocr_available()
    frames = [{"id": "a", "t": 3.0, "path": str(tmp_path / "a.jpg")}]
    assert ocr.read_batch("tiny", frames) is None
    monkeypatch.setenv("AUTOSLICE_OCR_PYTHON", sys.executable)
    monkeypatch.setenv("CPA_TEST_MARKER", "dummy")

    def invoke(command, *, input, env, **kw):
        assert command[0] == sys.executable and "-I" in command
        assert env == {
            "PATH": os.defpath,
            "HOME": "/nonexistent",
            "OMP_NUM_THREADS": "2",
            "ORT_INTRA_OP_NUM_THREADS": "2",
        }
        assert json.loads(input)["frames"] == frames and kw["check"]
        return SimpleNamespace(
            stdout=json.dumps(
                {"engine": {"model": "tiny"}, "frames": [{"id": "a", "t": 3.0, "boxes": []}]}
            )
        )

    monkeypatch.setattr(ocr.subprocess, "run", invoke)
    assert ocr.read_batch("tiny", frames)["frames"][0]["boxes"] == []
    for failure in (
        subprocess.TimeoutExpired("worker", 1),
        FileNotFoundError(),
        subprocess.CalledProcessError(1, "worker"),
    ):

        def fails(*_a, exception=failure, **_kw):
            raise exception

        monkeypatch.setattr(ocr.subprocess, "run", fails)
        assert ocr.read_batch("tiny", frames) is None
    monkeypatch.setattr(
        ocr.subprocess, "run", lambda *_a, **_kw: SimpleNamespace(stdout='{"frames":[{}]}')
    )
    assert ocr.read_batch("tiny", frames) is None


def test_ocr_offline_guard_stops_socket_creation_before_library_loopback_probe(remote):
    worker = remote.ocr_frames
    for family in (worker.socket.AF_INET, worker.socket.AF_INET6):
        with pytest.raises(OSError, match="network disabled"):
            worker._offline("socket.__new__", (None, family, worker.socket.SOCK_STREAM, 0))
    with pytest.raises(OSError, match="network disabled"):
        worker._offline("socket.getaddrinfo", ("unused.invalid", 80))


def test_native_network_optout_precedes_first_engine_load_in_jsonl_worker(
    remote, monkeypatch, capsys
):
    worker = remote.ocr_frames
    monkeypatch.delenv("ORT_DISABLE_TELEMETRY", raising=False)
    monkeypatch.setattr(worker.sys, "addaudithook", lambda _: None)
    monkeypatch.setattr(worker.os, "nice", lambda _: None)
    monkeypatch.setattr(worker.sys, "stdin", io.StringIO('{"model":"tiny"}\n{"model":"small"}\n'))

    def batch(req):
        assert os.environ["ORT_DISABLE_TELEMETRY"] == "1"
        return {"model": req["model"]}

    monkeypatch.setattr(worker, "_batch", batch)
    worker.main()
    assert [json.loads(line)["model"] for line in capsys.readouterr().out.splitlines()] == [
        "tiny",
        "small",
    ]


def test_filtering_inside_window_across_active_frames_and_chat_time_boundaries(remote):
    rows = []
    ui = [
        "720P 准高清",
        "1080P",
        "标清",
        "倍速",
        "COMMENT",
        "COMMENTS",
        "SONG LIST",
        "12:34",
        "准高清",
        "COMMENIS",
    ]
    for i in range(10):
        boxes = [box(f"line {i}"), box(ui[i]), box("outside", rect=(0.02, 0.72, 0.15, 0.76))]
        if i in (1, 4, 9):  # exactly 30% of active frames, different positions stay independent
            boxes.append(box("nameplate", rect=(0.41, 0.71, 0.43, 0.75)))
        if i == 6:
            boxes.append(box("nameplate", rect=(0.58, 0.82, 0.62, 0.85)))
        rows.append(row(i, boxes))
    rows[7]["boxes"].extend([box("early chat"), box("late chat"), box("outside time")])
    lines = [
        {"t_s": -3, "text": "early chat"},
        {"t_s": 9, "text": "Late Chat!"},
        {"t_s": 9.01, "text": "outside time"},
    ]
    layout = {r["id"]: scene(ref()) for r in rows}
    for i in range(10, 20):  # inactive rows must not dilute the 30% threshold
        rows.append(row(i, []))
        layout[rows[-1]["id"]] = scene(ref(video_playing=False))
    answers, _ = remote.screen_ocr.decisions(rows, layout, lines)
    assert {r["id"]: answers[r["id"]]["video_subtitle"] for r in rows[:10] if r["id"] in answers} == {
        f"c{i}-0": f"line {i}" for i in range(10) if i not in (6, 7)
    }
    # The second nameplate position survived the static filter and the chat
    # just outside the window survived the chat filter. Neither is silently accepted.
    assert "c6-0" not in answers and "c7-0" not in answers


def picture_reader(remote, monkeypatch, tmp_path, *, colors=None, answer=None):
    extracted, asked = [], []

    def extract(_cut, t, path):
        im = Image.new("RGB", (100, 80), (colors or {}).get(t, "silver"))
        im.save(path)
        extracted.append(t)
        return "image"

    def ask(_base, _key, _image, _question, *, t, **_kw):
        asked.append(t)
        remote.pick_frame.CALLS.append({"model": "mock", "t": t})
        return json.dumps(
            answer
            or {"video_playing": True, "video_subtitle": "checked", "subtitle_language": "中文"}
        )

    monkeypatch.setattr(remote.pick_frame, "extract", extract)
    monkeypatch.setattr(remote.pick_frame, "ask", ask)

    def run(doc, module=None):
        infile, out = tmp_path / "frames.json", tmp_path / "out.json"
        infile.write_text(json.dumps(doc))
        (module or remote.read_screen_subtitles).main(
            ["reader", "cut", str(tmp_path / "jpg"), str(infile), str(out)]
        )
        return json.loads(out.read_bytes())

    return extracted, asked, run


def test_one_cue_batch_then_only_weak_or_shifted_frames_go_to_vision(remote, tmp_path, monkeypatch):
    extracted, asked, run = picture_reader(remote, monkeypatch, tmp_path, colors={2.0: "purple"})
    fixtures = [row(0, [box("one")]), row(1, [box("two", 0.79)]), row(2, [box("three")])]
    doc = {
        "frames": [{"id": r["id"], "t": r["t"]} for r in fixtures],
        "stamp": "v1",
        "run": "r1",
        "screen_frames": [
            ref(
                video_box=[0.1, 0.1, 0.9, 0.9],
                subtitle_layout="single_centered",
                **remote.screen_ocr.descriptors(Image.new("RGB", (60, 80), "silver")),
            )
        ],
    }
    calls = []

    def batch(model, frames):
        calls.append(model)
        assert extracted == [0.0, 1.0, 2.0] and all(Path(f["path"]).is_file() for f in frames)
        assert frames[0]["roi"] == pytest.approx([0.085, 0.085, 0.915, 0.915])
        assert [f["id"] for f in frames] == ["c0-0", "c1-0", "c2-0"]
        return {"frames": fixtures}

    monkeypatch.setattr(remote.ocr_frames, "ocr_available", lambda: True)
    monkeypatch.setattr(remote.ocr_frames, "read_batch", batch)
    out = run(doc)
    assert calls == ["tiny"] and sorted(asked) == [1.0, 2.0]
    assert [r["source"] for r in out["frames"]] == ["local_ocr", "vision", "vision"]
    assert out["frames"][0]["subtitle_regions"] == [{"text": "one", "box": fixtures[0]["boxes"][0]["box"]}]
    assert (out["ocr_frames"], out["vision_frames"], out["ocr_model"]) == (1, 2, "tiny")
    run(doc)  # resuming a budget round reuses the extracted pictures and OCR plan
    assert calls == ["tiny"] and len(extracted) == 3 and len(asked) == 2


@pytest.mark.parametrize(
    "screen_fields",
    (
        {"subtitle_layout": "single_centered"},
        {"video_box": [0.1, 0.1, 0.9, 0.9]},
        {"video_box": [0.1, 0.1, 0.9, 0.9], "subtitle_layout": "single_centered", "ocr_language": "mixed"},
    ),
)
def test_missing_window_unknown_profile_or_mixed_language_uses_vision(remote, tmp_path, monkeypatch, screen_fields):
    _, asked, run = picture_reader(remote, monkeypatch, tmp_path)
    monkeypatch.setattr(remote.ocr_frames, "ocr_available", lambda: True)

    def watch_batch(_model, frames):
        assert len(frames) == 1
        return {"frames": [dict(frames[0], boxes=[box("unverified text")])]}

    monkeypatch.setattr(remote.ocr_frames, "read_batch", watch_batch)
    descriptor = remote.screen_ocr.descriptors(Image.new("RGB", (60, 80), "silver"))
    out = run({"frames": [{"id": "cue", "t": 1}], "screen_frames": [ref(**screen_fields, **descriptor)]})
    assert asked == [1] and out["vision_frames"] == 1


@pytest.mark.parametrize(
    ("detected", "uses_ocr"),
    (
        ([box("正中对白")], True),
        ([box("上一行", rect=(0.35, 0.67, 0.65, 0.71)), box("下一行", rect=(0.36, 0.74, 0.64, 0.79))], True),
        ([box("左侧部分", rect=(0.29, 0.70, 0.49, 0.76))], False),
        ([box("左边说的", rect=(0.34, 0.70, 0.48, 0.76)), box("右边说的", rect=(0.52, 0.70, 0.66, 0.76))], False),
        ([box("左边说的", rect=(0.39, 0.70, 0.49, 0.76)), box("右边说的", rect=(0.51, 0.70, 0.61, 0.76))], False),
    ),
)
def test_screen_profile_does_not_certify_partial_or_side_by_side_text(remote, tmp_path, monkeypatch, detected, uses_ocr):
    _, asked, run = picture_reader(
        remote, monkeypatch, tmp_path, answer={
            "video_playing": True, "video_box": [0.1, 0.1, 0.9, 0.9],
            "subtitle_language": "中文", "subtitle_layout": "single_centered", "video_subtitle": "checked",
        },
    )
    monkeypatch.setattr(remote.ocr_frames, "ocr_available", lambda: True)
    monkeypatch.setattr(remote.ocr_frames, "read_batch", lambda _, fs: {"frames": [dict(f, boxes=detected) for f in fs]})
    refs = run({"mode": "screen", "frames": [{"id": "s0", "t": 0}]})["frames"]
    assert refs[0]["subtitle_layout"] == "single_centered"
    out = run({"mode": "cue", "screen_frames": refs, "frames": [{"id": "c0-0", "t": 1}]})
    assert asked == ([0] if uses_ocr else [0, 1])
    assert out["frames"][0]["video_subtitle"] == (" ".join(b["text"] for b in detected) if uses_ocr else "checked")


@pytest.mark.parametrize(("chat", "eligible"), [([], True), ([{"t_s": 2, "text": "他昨天已经回家了"}], False)])
def test_survey_reads_current_spoken_words_only_in_a_confirmed_position(remote, tmp_path, monkeypatch, chat, eligible):
    area = [0.35, 0.7, 0.65, 0.78]
    _, asked, run = picture_reader(remote, monkeypatch, tmp_path, answer={
        "video_playing": True, "video_box": [0.1, 0.1, 0.9, 0.9], "subtitle_language": "中文",
        "video_subtitle": "我们正在看电影", "subtitle_layout": "single_centered",
        "subtitle_regions": [{"text": "我们正在看电影", "box": area}],
    })
    monkeypatch.setattr(remote.ocr_frames, "read_batch", lambda _, fs: {
        "frames": [dict(f, boxes=[box("他昨天已经回家了", rect=area)]) for f in fs]})
    request = {"mode": "screen", "screen_cues": {"s0": ["我们正在看电影"], "s1": ["他昨天已经回家了"]},
               "danmaku": chat, "frames": [{"id": "s0", "t": 0}, {"id": "s1", "t": 2}]}
    result = run(request)
    assert sorted(asked) == ([0] if eligible else [0, 2])
    assert result["frames"][1]["source"] == ("local_ocr" if eligible else "vision")
    if eligible:
        assert result["frames"][1]["video_subtitle"] == "他昨天已经回家了"


def test_negative_frame_only_describes_the_representative_picture(remote, tmp_path, monkeypatch):
    _, asked, run = picture_reader(
        remote, monkeypatch, tmp_path,
        colors={0: "silver", 1: "gray", 2: "gray", 3: "black", 4: "black"},
    )
    monkeypatch.setattr(remote.ocr_frames, "ocr_available", lambda: True)
    ocr = remote.screen_ocr
    refs = [
        ref(video_box=[0.25, 0.25, 0.75, 0.75], **ocr.descriptors(Image.new("RGB", (100, 80), "silver"))),
        ref(video_playing=False, **ocr.descriptors(Image.new("RGB", (100, 80), "gray"))),
        ref(video_playing=False, **ocr.descriptors(Image.new("RGB", (100, 80), "black"))),
    ]
    out = run({"screen_frames": refs, "frames": [{"id": "gray", "t": 2}, {"id": "black", "t": 4}]})
    assert sorted(asked) == [2, 4]
    assert [r["source"] for r in out["frames"]] == ["vision", "vision"]


def test_window_reads_its_own_two_columns_and_keeps_unseen_frame_pending(remote):
    reader = remote.spatial_reading
    left, right = (0.18, 0.71, 0.31, 0.76), (0.64, 0.71, 0.77, 0.76)
    first = dict(row(0, [box("左甲", rect=left), box("右甲", rect=right)]), nearby=["左甲右甲"])
    fresh = dict(row(1, [box("左乙", rect=left), box("右乙", rect=right)]), nearby=["左乙右乙"])
    empty = dict(row(2, []), nearby=["可能有新字幕"])
    overlay = dict(row(3, [box("挂牌文字", rect=left)]), nearby=["另一个口播"])
    vision = dict(first, ok=True, source="vision", video_playing=True, video_subtitle="左甲 右甲",
                  subtitle_regions=[{"text": "左甲", "box": list(left)}, {"text": "右甲", "box": list(right)}])
    got = reader.resolve({"rows": [first, fresh, empty, overlay], "seed": []}, {}, {first["id"]: vision}, [])
    assert got[fresh["id"]]["video_subtitle"] == "左乙 右乙"
    assert got[fresh["id"]]["subtitle_regions"] == [{"text": "左乙", "box": list(left)},
                                                     {"text": "右乙", "box": list(right)}]
    assert all(got[x["id"]]["source"] == "unresolved" and not got[x["id"]]["ok"] for x in (empty, overlay))


def test_frames_ocr_cannot_read_go_to_vision_once_and_are_kept_on_resume(remote, monkeypatch, tmp_path):
    # 926880_r2 : 218 of 452 frames left the reader unresolved and step 4 guessed their direction.
    _, asked, run = picture_reader(remote, monkeypatch, tmp_path)
    monkeypatch.setattr(remote.ocr_frames, "read_batch", lambda _, fs: {"frames": [dict(f, boxes=[]) for f in fs]})
    inputs = [{"id": f"c{i}-0", "t": i} for i in range(12)]
    doc = {"mode": "cue", "stamp": "bound-input", "run": "one-run", "frames": inputs}
    output = run(doc)
    assert output["windows"] == 1 and sorted(asked) == list(range(12))
    assert all(f["ok"] and f["source"] == "vision" for f in output["frames"])
    assert run(doc)["frames"] == output["frames"] and len(asked) == 12
    assert not remote.frame_batch.reusable({"stamp": "bound-input", "run": "one-run", "row": {
        "ok": False, "source": "unresolved", "error": "spatial_unresolved",
    }}, "bound-input", "another-run")


def test_representative_journal_retries_known_failure_and_unconfirmed_dispatch(remote, tmp_path):
    read = remote.read_screen_subtitles._remembered_frame
    doc = {"stamp": "input-bind", "run": "first"}
    newer = dict(doc, run="second")
    row = {"id": "c0-0", "t": 1.0}
    attempts = []

    def failure(item):
        attempts.append(item["id"])
        return dict(item, ok=False, source="vision", error="HTTPError")

    def success(item):
        attempts.append(item["id"])
        return dict(item, ok=True, source="vision", video_playing=True, video_subtitle="真字幕")

    assert not read(tmp_path, doc, row, failure)["ok"]
    assert not read(tmp_path, doc, row, success)["ok"]
    assert read(tmp_path, newer, row, success)["ok"]
    assert read(tmp_path, dict(doc, run="third"), row, success)["ok"]
    assert attempts == [row["id"], row["id"]]

    def interrupted(_item):
        raise TimeoutError("uncertain request")

    other = dict(row, id="c1-0")
    with pytest.raises(TimeoutError):
        read(tmp_path, doc, other, interrupted)
    resumed = read(tmp_path, newer, other, success)
    assert resumed["ok"] and resumed["asked_again_after_unconfirmed_dispatch"]
    assert attempts == [row["id"], row["id"], other["id"]]
    assert read(tmp_path, dict(doc, run="fourth"), other, success) == resumed and len(attempts) == 3


def test_unconfirmed_dispatch_is_asked_again_a_bounded_number_of_times_across_runs(remote, tmp_path):
    # Rule: an outcome-unknown request is resent a bounded number of times; the count survives runs and processes.
    reader = remote.read_screen_subtitles
    item = {"id": "c0-0", "t": 1.0}
    attempts = []

    def interrupted(_item):
        attempts.append(1)
        raise TimeoutError("uncertain request")

    for run in range(reader.UNCONFIRMED_RESENDS + 1):
        with pytest.raises(TimeoutError):
            reader._remembered_frame(tmp_path, {"stamp": "s", "run": f"r{run}"}, item, interrupted)
    stopped = reader._remembered_frame(tmp_path, {"stamp": "s", "run": "last"}, item, interrupted)
    assert len(attempts) == reader.UNCONFIRMED_RESENDS + 1
    assert stopped["error"] == "unconfirmed_dispatch_limit" and not stopped["ok"]
    assert stopped["unconfirmed_dispatches"] == reader.UNCONFIRMED_RESENDS + 1
    assert reader._remembered_frame(tmp_path, {"stamp": "s", "run": "later"}, item, interrupted) == stopped
    assert len(attempts) == reader.UNCONFIRMED_RESENDS + 1


@pytest.mark.parametrize("available", [False, True])
def test_unavailable_or_failed_ocr_falls_back_on_all_frames(
    remote, tmp_path, monkeypatch, available
):
    extracted, asked, run = picture_reader(remote, monkeypatch, tmp_path)
    monkeypatch.setattr(remote.ocr_frames, "ocr_available", lambda: available)
    monkeypatch.setattr(remote.ocr_frames, "read_batch", lambda *_a: None)
    reference = ref(video_box=[0.1, 0.1, 0.9, 0.9], subtitle_layout="single_centered",
                    **remote.screen_ocr.descriptors(Image.new("RGB", (60, 80), "silver")))
    doc = {"frames": [{"id": "c0-0", "t": 0.0}], "screen_frames": [reference]}
    out = run(doc)
    assert extracted == asked == [0.0] and out["vision_frames"] == 1 and out["ocr_model"] is None
    assert out["frames"][0]["video_subtitle"] == "checked"


def test_screen_is_vision_and_black_reference_is_never_copied_to_other_frames(
    remote, tmp_path, monkeypatch
):
    _, asked, run = picture_reader(
        remote,
        monkeypatch,
        tmp_path,
        colors={i: "black" for i in range(1, 12)},
        answer={
            "video_playing": True,
            "video_box": [0, 0, 1, 1],
            "has_burned_subtitles": False,
            "video_subtitle": "",
        },
    )
    monkeypatch.setattr(remote.ocr_frames, "ocr_available", lambda: True)
    monkeypatch.setattr(
        remote.ocr_frames, "read_batch", lambda _, fs: {"frames": [dict(f, boxes=[]) for f in fs]}
    )
    screen = run({"mode": "screen", "frames": [{"id": "s0", "t": 0}]})
    assert len(asked) == 1 and screen["frames"][0]["signature"]
    out = run(
        {
            "mode": "cue",
            "screen_frames": screen["frames"],
            "frames": [{"id": f"f{i}", "t": i} for i in range(12)],
        }
    )
    # each black frame is read from its own picture: no reference answer is copied onto it
    assert sorted(asked) == [0, *range(12)] and out["ocr_frames"] == 0 and out["vision_frames"] == 12
    assert all(r["ok"] and r["source"] == "vision" for r in out["frames"])


def test_same_border_can_contain_a_playing_video_or_a_stopped_black_window(remote, tmp_path):
    ocr = remote.screen_ocr
    roi = [0.2, 0.25, 0.8, 0.9]
    refs, frames = [], []
    for i, color in enumerate(("pink", "black")):
        img = Image.new("RGB", (320, 240), "navy")
        ImageDraw.Draw(img).rectangle((64, 60, 256, 216), fill=color)
        refs.append(
            ref(video_playing=not i, video_box=roi if not i else None, **ocr.descriptors(img))
        )
        name = tmp_path / f"{i}.png"
        img.save(name)
        frames.append({"path": str(name), "t": float(i)})
    assert refs[0]["signature"] == refs[1]["signature"]
    for i, frame in enumerate(frames):
        got = ocr.layout(frame, refs)
        assert not got["doubtful"] and got["ref"]["video_playing"] == (not i)


@pytest.mark.parametrize(
    ("question", "pure"),
    [
        ("抄写屏幕上的文字", True),
        ("屏幕上写了什么字？", True),
        ("字幕是什么？", True),
        ("逐字抄录屏幕右上角的文字，看不清就留空。", True),
        ("Transcribe the title", True),
        ("Read the title and describe the person", False),
        ("片名是什么，画面是否切换了？", False),
        ("她的名字和衣服颜色是什么？", False),
        ("比较两帧文字", False),
        ("游戏里的角色在做什么？", False),
    ],
)
def test_only_transcription_questions_are_ocr_candidates(remote, question, pure):
    assert remote.look_at_frames.text_question(question) == pure


def test_agent_text_excludes_chat_and_falls_back_on_empty_weak_or_ambiguous_text(
    remote, tmp_path, monkeypatch
):
    _, asked, run = picture_reader(
        remote, monkeypatch, tmp_path, answer={"seen": True, "answer": "vision read"}
    )
    monkeypatch.setattr(remote.ocr_frames, "ocr_available", lambda: True)
    boxes = [
        [box("caption"), box("recorded chat")],
        [],
        [box("blur", 0.70)],
        [box("first"), box("second")],
    ]
    monkeypatch.setattr(
        remote.ocr_frames,
        "read_batch",
        lambda _, fs: {"frames": [dict(f, boxes=b) for f, b in zip(fs, boxes, strict=True)]},
    )
    doc = {
        "question": "抄写字幕",
        "danmaku": [{"t_s": 1, "text": "recorded chat"}],
        "frames": [{"id": f"f{i}", "t": i} for i in range(4)],
    }
    out = run(doc, remote.look_at_frames)
    assert out["frames"][0]["answer"] == "caption" and sorted(asked) == [1, 2, 3]
    doc["question"] = "字幕消失时谁在讲话？"
    assert run(doc, remote.look_at_frames)["vision_frames"] == 4


def test_read_text_from_requested_corner_only(remote, monkeypatch):
    boxes = [box("left", rect=(0.1, 0.1, 0.2, 0.2)), box("right", rect=(0.7, 0.1, 0.9, 0.2))]
    monkeypatch.setattr(remote.ocr_frames, "read_batch", lambda *_: {"frames": [row(0, boxes)]})
    question = "抄写屏幕右上角的文字"
    assert remote.look_at_frames.text_question(question)
    got = remote.look_at_frames.text_readings([{"id": "c0-0", "t": 0}], question, [])
    assert got["local"]["c0-0"]["answer"] == "right"


@pytest.mark.parametrize(
    ("boxes", "uniform", "local"),
    [
        ([box("正在：远山", rect=(0.1, 0.01, 0.4, 0.09))], False, True),
        ([], True, True),
        ([], False, False),
        ([box("正在：远山", 0.89, rect=(0.1, 0.01, 0.4, 0.09))], False, False),
        ([box("杂项文字")], False, False),
    ],
)
def test_banner_source_and_receipt(remote, tmp_path, monkeypatch, boxes, uniform, local):
    tool = remote.read_banner
    monkeypatch.setattr(tool, "frame", lambda *_: "pixels")
    monkeypatch.setattr(
        tool, "QUESTION_FILE", str(ov.SCREEN_TOOL.parents[1] / "prompts/screen_banner.md")
    )
    monkeypatch.setattr(
        remote.ocr_frames,
        "read_batch",
        lambda *_: {"frames": [{"boxes": boxes, "uniform": uniform}]},
    )

    def ask(*_args, **_kwargs):
        assert not local
        remote.pick_frame.CALLS.append({"model": "mock", "rc": 0, "usage": None})
        return '{"banner":"","work":"","from":""}'

    monkeypatch.setattr(remote.pick_frame, "ask", ask)
    tool.main(["reader", "cut", str(tmp_path), "5"])
    doc = json.loads((tmp_path / "banner.json").read_bytes())
    assert doc["source"] == ("local_ocr" if local else "vision") and len(
        remote.pick_frame.CALLS
    ) == int(not local)
    assert json.loads(doc["answer"])["work"] == ("远山" if local and boxes else "")


def test_local_banner_adds_no_vision_charge_to_work_context(tmp_path):
    def handle(name, _body, remote):
        if name == "work-banner":
            remote.files["/r/clip/work/banner/banner.json"] = json.dumps(
                {"source": "local_ocr", "answer": '{"banner":"","work":"","from":""}'}
            ).encode()
        return RemoteResult(0, "", "")

    ctx = make_ctx(tmp_path, remote=FakeRemote(on_script=handle), cpa=None)
    got = work_context.build(ctx, cut_len=8)
    assert (got["status"], got["source"], got["cpa"]) == ("NONE", "local_ocr", [])


def test_concurrent_pass_tags_share_one_read_and_pay_once(monkeypatch, tmp_path):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=None)
    requests, paid = [], []
    started, release, joined = threading.Event(), threading.Event(), threading.Event()

    class ObservedFuture(agent_frame.Future):
        def result(self, *args, **kwargs):
            joined.set()
            return super().result(*args, **kwargs)

    monkeypatch.setattr(agent_frame, "Future", ObservedFuture)

    def read(_ctx, mode, *_args, **_kwargs):
        requests.append(mode)
        started.set()
        assert release.wait(3)
        return ov.Readings(
            [{"id": "f0", "t": 1.0, "ok": True, "seen": True, "answer": "read"}], [{"usage": {}}]
        )

    monkeypatch.setattr(ov, "read_frames", read)
    req = {"t": 1.0, "question": "抄写标题"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(agent_frame.look, ctx, req, 2, "a", paid.append)
        assert started.wait(3)
        b = pool.submit(agent_frame.look, ctx, req, 2, "b", paid.append)
        assert joined.wait(3)
        release.set()
        assert a.result()["frames"] == b.result()["frames"]
    assert len(paid) == len(requests) == 1 and requests[0].startswith("look-")


def test_screen_request_carries_only_layout_and_clip_chat_and_stamp_invalidates_cache(tmp_path):
    def handle(_name, body, remote):
        path = "/r/clip/speaker/cue-frames.json"
        request = json.loads(remote.files[path])
        remote.files["/r/clip/speaker/cue-out.json"] = json.dumps(
            {
                "frames": [dict(request["frames"][0], ok=True, source="local_ocr")],
                "ocr_frames": 1,
                "vision_frames": 0,
                "calls": [],
            }
        ).encode()
        assert "read_screen_subtitles.py" in body
        return RemoteResult(0, "", "")

    host = FakeRemote(on_script=handle)
    ctx = make_ctx(tmp_path, remote=host, cpa=None)
    frames = [{"id": "c0-0", "t": 1.0}]
    screen = [ref(video_box=[0, 0, 1, 1], signature="ab", other_text="old", subtitle_layout="single_centered")]

    def read():
        return ov.read_frames(ctx, "cue", frames, screen_frames=screen)

    result = read()
    assert "本地 OCR 1 帧，视觉升级 0 帧" in result.line
    sent = json.loads(host.files["/r/clip/speaker/cue-frames.json"])
    assert (
        sent["screen_frames"][0]["video_box"] == [0, 0, 1, 1]
        and sent["screen_frames"][0]["subtitle_layout"] == "single_centered"
        and "other_text" not in sent["screen_frames"][0]
    )
    assert sent["danmaku"] == [] and "沿用" in read().line
    path = ctx.clip_dir / "danmaku/lines.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text('[{"t_s":1,"text":"new"}]')
    assert "沿用" not in read().line
    assert json.loads(host.files["/r/clip/speaker/cue-frames.json"])["danmaku"] == [
        {"t_s": 1, "text": "new"}
    ]
    screen[0]["video_box"] = [0.2, 0.2, 0.8, 0.8]
    assert "沿用" not in read().line and len(host.scripts) == 3
    ctx.state.data["clip"]["start_ms"] += 300
    assert "沿用" not in read().line and len(host.scripts) == 4



def test_controller_refuses_a_cue_frame_without_a_reading(tmp_path):
    def handle(_name, _body, remote):
        path = "/r/clip/speaker/cue-frames.json"
        item = json.loads(remote.files[path])["frames"][0]
        row = dict(item, ok=False, error="spatial_unresolved", source="unresolved")
        remote.files["/r/clip/speaker/cue-out.json"] = json.dumps({"frames": [row], "calls": []}).encode()
        return RemoteResult(0, "", "")

    remote = FakeRemote(on_script=handle)
    ctx = make_ctx(tmp_path, remote=remote, cpa=None)
    request = [{"id": "c0-0", "t": 1.0}]
    first = ov.read_frames(ctx, "cue", request)
    assert first.error and "1 帧没有结论" in first.error
    second = ov.read_frames(ctx, "cue", request)
    assert second.error and "沿用" not in second.line and len(remote.scripts) == 2


def test_span_matching_accepts_clause_in_stuttered_cue_and_rejects_fused_badge(remote):
    match = remote.spatial_reading._matching_text
    assert match("进行一番争吵", "她们两个之前还因为大熊猫可爱，还有小熊猫可爱，进行一、一番争吵。")
    assert match("那一双忧郁的眼睛", "可能还有一个原因，就是他忘不掉荀彧那双忧郁的眼睛。")
    assert match("走过了坎珂曲折的道路", "20多年跟着曹操出生入死，走过了坎坷曲折的道路。")
    assert match("本初", "本初")
    assert not match("本初", "本初你好")
    assert not match(
        "她们两个之前还因为大熊猫可爱还是小熊猫可爱力色纸+银杏邮票",
        "她们两个之前还因为大熊猫可爱，还有小熊猫可爱，进行一、一番争吵。",
    )


def test_stable_caption_lane_survives_time_and_camera_cut(remote, tmp_path, monkeypatch):
    paths = {}
    for name in ("c0-0", "c0-1", "c1-0"):
        p = tmp_path / f"{name}.jpg"
        color = "orange" if name == "c1-0" else "navy"
        Image.new("RGB", (60, 80), color).save(p)
        paths[name] = str(p)
    frames = [{"id": "c0-0", "t": 0.0, "path": paths["c0-0"]},
              {"id": "c0-1", "t": 1.0, "path": paths["c0-1"]},
              {"id": "c1-0", "t": 20.0, "path": paths["c1-0"]}]
    ocr = {
        "c0-0": [box("他们关系很好", rect=(0.31, 0.72, 0.49, 0.76))],
        "c0-1": [box("关系很好呀", rect=(0.33, 0.72, 0.47, 0.76))],
        "c1-0": [box("本初", rect=(0.38, 0.72, 0.42, 0.76))],
    }
    monkeypatch.setattr(
        remote.ocr_frames, "read_batch",
        lambda _m, req: {"frames": [dict(r, boxes=ocr.get(r["id"], [])) for r in req]},
    )
    planned = remote.spatial_reading.plan(
        frames, [], [], {"c0": "他们关系很好", "c1": "本初"}, {},
    )
    window, = planned["windows"]
    assert len(window["ask"]) <= 2
    first, second = window["ask"]
    seen = {first: {"ok": True, "video_playing": True, "video_subtitle": "他们关系很好",
                    "subtitle_regions": [{"box": [.31, .72, .49, .76]}]}}
    assert not remote.spatial_reading.needs_second(window, seen, [])
    got = remote.spatial_reading.resolve(window, {}, seen, [])
    assert got[second]["source"] == "local_ocr"
    assert got["c1-0"]["video_subtitle"] == "本初"


def test_a_new_lane_needs_a_second_position_observation(remote, tmp_path):
    frames = [{"id": f"c{i}-0", "t": float(i), "path": str(tmp_path / f"{i}.jpg")} for i in range(6)]
    for frame in frames:
        Image.new("RGB", (60, 80), "navy").save(frame["path"])
    left, right = [.19, .74, .30, .79], [.53, .74, .63, .79]
    tracks = {f["id"]: [left if i in (0, 2, 3) else right] for i, f in enumerate(frames)}
    windows = remote.spatial_reading.split_windows(frames, tracks=tracks)
    assert [[f["id"] for f in w] for w in windows] == [[f"c{i}-0" for i in range(4)], ["c4-0", "c5-0"]]


def test_legacy_playback_without_a_player_box_does_not_split_camera_cuts(remote, tmp_path):
    frames = [{"id": f"c{i}-0", "t": 20.0*i, "path": str(tmp_path / f"{i}.jpg")} for i in range(4)]
    for i, frame in enumerate(frames):
        Image.new("RGB", (60, 80), "navy" if i < 2 else "orange").save(frame["path"])
    layouts = {f["id"]: scene(ref(video_playing=i >= 2)) for i, f in enumerate(frames)}
    assert len(remote.spatial_reading.split_windows(frames, layouts)) == 1


def test_negative_reference_only_saves_unsubstantiated_second_probe(remote):
    reader = remote.spatial_reading
    first = {"ok": True, "video_playing": False, "video_subtitle": ""}
    confirmed = {"c0-0": first}
    ambiguous = dict(row(1, []), nearby=["也许是画中画"], signature="00")
    window = {"ask": ["c0-0", "c1-0"], "rows": [ambiguous], "seed": []}
    assert not reader.needs_second(dict(window, plausible_probes=[]), confirmed, [])
    assert reader.needs_second(dict(window, plausible_probes=["c1-0"]), confirmed, [])
    got = reader.resolve(window, {}, confirmed, [])
    assert not got["c1-0"]["ok"] and got["c1-0"]["source"] == "unresolved"


def test_read_scene_uses_confirmed_position_and_own_ocr_before_a_probe(remote):
    reader = remote.spatial_reading
    region = [.28, .72, .49, .77]
    matched = dict(row(0, [box("当时情况很好", rect=region)]), nearby=["当时情况很好"])
    unknown = dict(row(1, []), nearby=["也许出现新东西"])
    window = {"ask": [matched["id"]], "rows": [matched, unknown], "seed": [region]}
    asked = []

    def confirm(fid):
        asked.append(fid)    # only the frame its own OCR cannot read, not the probe already read from the band
        return {"id": fid, "t": 1.0, "ok": True, "source": "vision", "video_playing": True, "video_subtitle": ""}

    got = reader.read_scene(window, {}, [], confirm)
    assert got[matched["id"]]["video_subtitle"] == "当时情况很好" and got[matched["id"]]["source"] == "local_ocr"
    assert asked == [unknown["id"]] and got[unknown["id"]]["ok"] and got[unknown["id"]]["video_subtitle"] == ""


def test_a_long_window_keeps_each_frame_as_it_is_read_within_the_pass_cap(remote, monkeypatch, tmp_path):
    # 926880_r2 : one window held most of the clip; its frames were kept only once all were read, so a
    # step-4 round (RUN_BUDGET_S + IN_FLIGHT_S) would end with nothing kept and fail the pass.
    rows_file = tmp_path / "out.json.rows.jsonl"
    live, peak, kept_before_last, lock = [0], [0], [0], threading.Lock()

    def ask(_base, _key, _image, _question, *, t, **_kw):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        if t == 23:          # the window's last frame: earlier frames of the same window are already kept
            for _ in range(250):
                if rows_file.is_file() and rows_file.read_text().count("\n") >= 8:
                    kept_before_last[0] = rows_file.read_text().count("\n")
                    break
                threading.Event().wait(.02)
        else:
            threading.Event().wait(.02)
        with lock:
            live[0] -= 1
        return json.dumps({"video_playing": True, "video_subtitle": "", "subtitle_language": "无"})

    _, _, run = picture_reader(remote, monkeypatch, tmp_path)
    monkeypatch.setattr(remote.pick_frame, "ask", ask)
    monkeypatch.setattr(remote.ocr_frames, "read_batch", lambda _, fs: {"frames": [dict(f, boxes=[]) for f in fs]})
    out = run({"mode": "cue", "stamp": "s", "run": "r", "frames": [{"id": f"c{i}-0", "t": i} for i in range(24)]})
    assert out["windows"] == 1 and all(f["ok"] and f["source"] == "vision" for f in out["frames"])
    assert kept_before_last[0] >= 8 and 2 <= peak[0] <= remote.read_screen_subtitles.WORKERS


def test_reading_does_not_append_unconfirmed_nameplate_to_dialogue(remote):
    reader = remote.spatial_reading
    band = [.28, .72, .49, .77]
    plate = box("观察名单", rect=[.35, .697, .43, .743])
    speech = box("情况很好", rect=band)
    pic = dict(row(0, [plate, speech]), nearby=["情况很好"])
    assert reader._reading(pic, [band], set(), []) is None
    assert reader._reading(dict(pic, boxes=[speech]), [band], set(), []) == [speech]


def test_short_probe_requires_reading_the_actual_short_word(remote):
    reader = remote.spatial_reading
    assert not reader._answers_probe({"wanted": "有"}, "没有")
    assert reader._answers_probe({"wanted": "有"}, "没有 有")


def test_cue_position_corroboration_uses_cue_bounds_and_own_pixels(remote):
    reader = remote.spatial_reading
    samples = [{"id": "c0-0", "t": 0.5}, {"id": "c0-1", "t": 1.5}, {"id": "c0-2", "t": 2.5}]
    assert reader._cue_intervals(samples, {f["id"]: "c0" for f in samples}) == {"c0": (0, 3)}
    missing = samples[::2]
    assert reader._cue_intervals(missing, {f["id"]: "c0" for f in missing}) == {"c0": (.5, 2.5)}


def test_repeated_nameplate_is_separate_from_changing_dialogue(remote):
    reader = remote.spatial_reading
    nameplate = box("观察名单", rect=[.35, .67, .43, .71])
    band = [.28, .73, .49, .77]
    dialogue = ["当时情况很好", "这次大家都到了", "之后我们很快就走了"]
    rows = [dict(row(i, [nameplate, box(text, rect=band)]), nearby=[text], wanted=text)
            for i, text in enumerate(dialogue)]
    common = reader._common_boxes(rows + [row(i+3, []) for i in range(6)])
    assert remote.screen_ocr._key(nameplate) in common
    assert reader._box_text(reader._reading(rows[-1], [band], common, [])) == dialogue[-1]
    assert not reader._common_boxes(rows[:2])


def test_star_annotation_does_not_enter_two_observed_dialogue_lanes(remote):
    reader = remote.spatial_reading
    pic = row(0, [box("左边台词"), box("右边台词"), box("＊节目题注")])
    assert [b["text"] for b in reader._box_strings(pic, [])] == ["左边台词", "右边台词"]


def test_independent_reading_needs_complete_agreement_in_a_verified_lane(remote):
    reader = remote.spatial_reading
    anchor = [.3, .72, .5, .77]
    seen = box("请错了请错了", rect=anchor)
    pic = dict(row(0, [seen]), nearby=["请坐请坐"])
    focused = {"boxes": [seen], "crop": [.2, .66, .6, .83]}
    assert reader._independent_reading(pic, focused, [anchor], [anchor], set(), []) == [seen]
    assert reader._independent_reading(pic, focused, [anchor], [], set(), []) is None
    clipped = dict(focused, crop=[.30, .66, .6, .83])
    assert reader._independent_reading(pic, clipped, [anchor], [anchor], set(), []) is None
    mismatched = dict(focused, boxes=[box("请坐请坐", rect=anchor)])
    assert reader._independent_reading(pic, mismatched, [anchor], [anchor], set(), []) is None


@pytest.mark.parametrize(
    "cropped",
    [
        (0.33, 0.71, 0.55, 0.76),  # Left end reaches the crop.
        (0.45, 0.71, 0.67, 0.76),  # Right end reaches the crop.
        (0.40, 0.665, 0.60, 0.75),  # First glyph row is clipped.
        (0.40, 0.715, 0.60, 0.815),  # Last glyph row is clipped.
    ],
)
def test_clipped_focus_is_unknown_even_when_text_matches_cue(remote, monkeypatch, tmp_path, cropped):
    reader = remote.spatial_reading
    anchor = [0.45, 0.71, 0.55, 0.76]
    item = dict(row(0, []), nearby=["开头中间结尾"])
    monkeypatch.setattr(
        remote.ocr_frames, "read_batch",
        lambda _model, frames: {"frames": [dict(f, boxes=[box("中间结尾", rect=cropped)]) for f in frames]},
    )
    got = reader.resolve({"rows": [item], "seed": [anchor]}, {}, {}, [], jpeg_dir=tmp_path, model="tiny")
    assert not got[item["id"]]["ok"]
    assert got[item["id"]]["source"] == "unresolved"


def test_clipped_focus_uses_same_frame_uncropped_evidence(remote, monkeypatch, tmp_path):
    reader = remote.spatial_reading
    anchor = [0.45, 0.71, 0.55, 0.76]
    item = dict(row(0, [box("开头中间结尾", rect=(0.30, 0.71, 0.70, 0.76))]), nearby=["开头中间结尾"])
    monkeypatch.setattr(
        remote.ocr_frames, "read_batch",
        lambda _model, frames: {"frames": [dict(f, boxes=[box("中间结尾", rect=(0.33, 0.71, 0.67, 0.76))]) for f in frames]},
    )
    got = reader.resolve({"rows": [item], "seed": [anchor]}, {}, {}, [], jpeg_dir=tmp_path, model="tiny")
    assert got[item["id"]]["video_subtitle"] == "开头中间结尾"
    assert got[item["id"]]["source"] == "local_ocr"


def test_one_clipped_column_cannot_make_other_column_a_complete_read(remote, monkeypatch, tmp_path):
    reader = remote.spatial_reading
    left, right = [0.18, 0.71, 0.31, 0.76], [0.64, 0.71, 0.77, 0.76]
    item = dict(row(0, []), nearby=["左边一句右边半句"])
    monkeypatch.setattr(
        remote.ocr_frames, "read_batch",
        lambda _model, frames: {"frames": [dict(f, boxes=[
            box("左边一句", rect=left), box("右边半句", rect=(0.64, 0.71, 0.814, 0.76)),
        ]) for f in frames]},
    )
    got = reader.resolve({"rows": [item], "seed": [left, right]}, {}, {}, [], jpeg_dir=tmp_path, model="tiny")
    assert not got[item["id"]]["ok"] and got[item["id"]]["source"] == "unresolved"


def test_complete_focus_inside_crop_still_supplies_its_own_text(remote, monkeypatch, tmp_path):
    reader = remote.spatial_reading
    anchor = [0.45, 0.71, 0.55, 0.76]
    item = dict(row(0, []), nearby=["这是一句完整对白"])
    monkeypatch.setattr(
        remote.ocr_frames, "read_batch",
        lambda _model, frames: {"frames": [dict(f, boxes=[box("完整对白", rect=(0.38, 0.71, 0.62, 0.76))]) for f in frames]},
    )
    got = reader.resolve({"rows": [item], "seed": [anchor]}, {}, {}, [], jpeg_dir=tmp_path, model="tiny")
    assert got[item["id"]]["video_subtitle"] == "完整对白"
