"""The early screen witness uses independent clocks and original-picture evidence."""

import json
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from src.autoslice.manual_lane import prelisten_screen as source


@pytest.fixture
def worker(monkeypatch):
    monkeypatch.syspath_prepend(str(source.REMOTE_TOOLS))
    import prelisten_screen_frames

    return prelisten_screen_frames


def cue(cid, start, end, text):
    return {"id": cid, "start_s": start, "end_s": end, "text": text}


def word(start, end, text):
    return {"start": start, "end": end, "text": text}


def test_aligned_rough_recognitions_do_not_stop_after_first_28():
    first = [cue(i, 2*i, 2*i+1, "你明天一定要来") for i in range(45)]
    second = [cue(i+1, 2*i+.05, 2*i+.95, "你明天一定要来。") for i in range(45)]
    assert len(source._windows(first, second, 100)) == 45
    second.append(cue(99, 0.2, 0.7, "另外的声音"))
    assert source._windows(first, second, 100)[0]["cue_ids"] == [1]


def test_mixed_rough_cue_uses_only_separate_exact_word_clocks():
    bcut = [cue(57, 145.82, 147.70, "公台，怎么没有喊？")]
    bwords = [[word(146.0, 146.4, "公台"), word(146.86, 147.66, "怎么没有喊")]]
    jwords = [[word(146.04, 146.42, "公台")], [word(146.84, 147.7, "怎么没有喊")]]
    got = source._partial_windows(bcut, bwords, jwords, 210)
    assert {r["text"] for r in got} == {"公台", "怎么没有喊"}
    first = next(r for r in got if r["text"] == "公台")
    assert (first["start"], first["end"], first["cue_ids"]) == (146.04, 146.4, [57])
    assert all(146.04 < t < 146.4 for t in first["times"])
    wrong = [[word(146.04, 146.42, "宫台")], jwords[1]]
    assert {r["text"] for r in source._partial_windows(bcut, bwords, wrong, 210)} == {"怎么没有喊"}
    cutword = [[word(146.04, 147.71, "公台怎么没有喊")]]
    assert source._partial_windows(bcut, bwords, cutword, 210) == []
    overlapping = [*jwords, [word(146.09, 146.41, "主播插话")]]
    assert {r["text"] for r in source._partial_windows(bcut, bwords, overlapping, 210)} == {"怎么没有喊"}


def test_raw_clocks_require_same_text_and_times():
    cues = [cue(8, .1, 1.2, "真实台词")]
    doc = {"utterances": [{"start_time": 100, "end_time": 1200, "transcript": "真实台词。", "words": [
        {"label": "真实", "start_time": 140, "end_time": 500},
        {"label": "台词", "start_time": 600, "end_time": 1050},
    ]}]}
    assert source._word_groups(doc, cues) == [[word(.14, .5, "真实"), word(.6, 1.05, "台词")]]
    with pytest.raises(ValueError, match="word clocks"):
        source._word_groups(doc, [cue(8, .1, 1.2, "另一次识别")])


def _positive(worker, path: Path):
    with Image.open(path) as picture:
        profile = worker.screen_ocr.descriptors(picture)
    return {"id": "scout", "t": 1.0, "ok": True, "video_playing": True, "has_burned_subtitles": True,
            "subtitle_layout": "single_centered", "subtitle_language": "中文", "ocr_language": "zh",
            "video_box": [.2, .2, .8, .88], "subtitle_regions": [{"text": "另一条已经确认", "box": [.33,.72,.67,.76]}],
            "video_subtitle": "另一条已经确认", **profile}


def test_source_screen_keeps_only_independent_own_frames_and_declines_mixed_column(worker, tmp_path, monkeypatch):
    win = source._window(.65, 1.55, "请大家现在安静", 57)
    assert win
    image = Image.new("RGB", (180, 100), "gray")
    for t in win["times"]:
        image.save(tmp_path / f"{worker._frame(t)}.jpg")
    ref = _positive(worker, tmp_path / f"{worker._frame(win['times'][0])}.jpg")

    def recognize(_, requests):
        body = {"text": "请大家现在安静。", "score": .99, "box": [.35,.72,.65,.76]}
        boxes = [[body] for _ in requests]
        if extra:
            boxes[-1].append({"text": "同时新的另一个人", "score": .96, "box": [.25,.63,.45,.67]})
        return {"frames": [{"id": r["id"], "t": r["t"], "boxes": read}
                           for r, read in zip(requests, boxes, strict=True)]}

    extra = False
    monkeypatch.setattr(worker.ocr_frames, "read_batch", recognize)
    got, status = worker.read_intervals(tmp_path/"cut.mp4", tmp_path, [win], [ref], [])
    assert status == "complete"
    assert got == [{"start": .8, "end": 1.4, "text": "请大家现在安静。", "cue_ids": [57]}]
    extra = True
    assert worker.read_intervals(tmp_path/"cut.mp4", tmp_path, [win], [ref], [])[0] == []
    extra = False
    assert worker.read_intervals(tmp_path/"cut.mp4", tmp_path, [win], [ref],
                                 [{"text": "请大家现在安静", "t_s": .9}])[0] == []
    assert worker.read_intervals(tmp_path/"cut.mp4", tmp_path, [win],
                                 [dict(ref, subtitle_layout=None)], [])[0] == []


def test_worker_reuses_exact_cut_and_only_one_successful_scout(worker, tmp_path, monkeypatch):
    cut = tmp_path/"cut.mp4"
    cut.write_bytes(b"first cut")
    picture = tmp_path/"witness.jpg"
    Image.new("RGB", (180, 100), "gray").save(picture)
    frame = {"id": "f1000", "t": 1., "path": str(picture)}
    monkeypatch.setattr(worker,"_scouts",lambda *args: ([frame, dict(frame,id="f2000",t=2.)], "scouts_found"))
    monkeypatch.setattr(worker,"read_intervals",lambda *args: ([{"start": .4}], "complete"))
    seen = []

    def confirm(item):
        seen.append(item["id"])
        return _positive(worker, picture)

    request = {"stamp": "inputs", "model": "gemini", "windows": [], "danmaku": []}
    first = worker.run(cut, tmp_path, request, confirm=confirm)
    assert not first["cached"] and seen == ["f1000"]
    assert worker.run(cut, tmp_path, request, confirm=confirm)["cached"] and seen == ["f1000"]
    cut.write_bytes(b"replacement cut")
    after = worker.run(cut, tmp_path, request, confirm=confirm)
    assert not after["cached"] and after["cut_sha256"] != first["cut_sha256"] and seen == ["f1000", "f1000"]


def test_parallel_dialogue_requires_two_independent_shots_and_only_confirms_matching_column(worker, tmp_path, monkeypatch):
    win = source._window(.3, 1.25, "没有", 6)
    image = Image.new("RGB", (180, 100), "gray")
    for t in win["times"]:
        image.save(tmp_path / f"{worker._frame(t)}.jpg")
    ref = dict(_positive(worker, tmp_path/f"{worker._frame(win['times'][0])}.jpg"), subtitle_layout=None,
               image_sha256="left-right-photo-one", subtitle_regions=[{"text":"没有", "box":[.29,.71,.39,.76]},
                                                                      {"text":"有", "box":[.58,.71,.67,.76]}])
    other = dict(ref, id="scout2", t=4, image_sha256="left-right-photo-two")
    switch = False

    def recognize(_, requests):
        return {"frames": [{"id": r["id"], "t": r["t"], "boxes": [
            {"text":"没有", "score":.998, "box":[.29,.71,.39,.76]},
            {"text":"有啊" if switch and i else "有", "score":.99, "box":[.58,.71,.67,.76]},
        ]} for i,r in enumerate(requests)]}

    monkeypatch.setattr(worker.ocr_frames, "read_batch", recognize)
    args = (tmp_path/"cut.mp4", tmp_path, [win])
    assert worker.read_intervals(*args, [ref], [])[0] == []
    same_photo = dict(other, image_sha256=ref["image_sha256"])
    assert worker.read_intervals(*args, [ref, same_photo], [])[0] == []
    result, _ = worker.read_intervals(*args, [ref, other], [])
    assert [(r["text"], r["scope"]) for r in result] == [("没有", "column")]
    switch = True
    assert worker.read_intervals(*args, [ref, other], [])[0] == []


def test_unbound_worker_evidence_cannot_be_used():
    window = source._window(.65, 1.55, "请大家现在安静", 57)
    result = {"stamp": "old", "cut_sha256": "digest", "evidence": []}
    with pytest.raises(ValueError, match="bound"):
        source._validated(result, [window], "new")
    evidence = {"start": .8, "end": 1.4, "text": "别的台词", "cue_ids": [57]}
    with pytest.raises(ValueError, match="unsupported"):
        source._validated(dict(result, evidence=[evidence]), [window], "old")


def test_scout_cost_and_success_survive_later_ocr_failure(worker, tmp_path, monkeypatch):
    cut = tmp_path/"cut.mp4"
    cut.write_bytes(b"current cut")
    picture = tmp_path/"witness.jpg"
    Image.new("RGB", (180, 100), "gray").save(picture)
    frame = {"id": "f1000", "t": 1., "path": str(picture)}
    monkeypatch.setattr(worker, "_scouts", lambda *args: ([frame], "scouts_found"))
    monkeypatch.setattr(worker.pick_frame, "MODEL", "gemini-test")
    monkeypatch.setattr(worker.pick_frame, "CALLS", [])
    billed = {"model": "gemini-test", "rc": 0, "usage": {"input_tokens": 1200, "output_tokens": 300}}

    def provider(*args, **kwargs):
        worker.pick_frame.CALLS.append(billed)
        return dict(_positive(worker, picture), id=frame["id"])

    monkeypatch.setattr(worker.read_screen_subtitles, "read_frame", provider)

    def timed_out(*args):
        raise subprocess.TimeoutExpired("offline-ocr", 5)

    monkeypatch.setattr(worker, "read_intervals", timed_out)
    original = {"stamp": "first-reader", "run": "cold", "model": "gemini-test", "windows": [], "danmaku": []}
    with pytest.raises(subprocess.TimeoutExpired):
        worker.run(cut, tmp_path, original)
    journal = json.loads((tmp_path/"effects-cold.json").read_bytes())
    assert journal["calls"] == [billed] and not journal["cost_unknown"]
    assert journal["visual_attempts"][0]["state"] == "complete"
    monkeypatch.setattr(worker, "read_intervals", lambda *args: ([{"start": .4}], "complete"))
    hot = worker.run(cut, tmp_path, dict(original, stamp="new-reader", run="hot"))
    assert hot["calls"] == [] and hot["references"][0]["scout_reused"]
    assert worker.pick_frame.CALLS == [billed]


def test_unknown_scout_dispatch_is_not_blindly_repeated(worker, tmp_path, monkeypatch):
    cut = tmp_path/"cut.mp4"
    cut.write_bytes(b"current cut")
    picture = tmp_path/"witness.jpg"
    Image.new("RGB", (180, 100), "gray").save(picture)
    frame = {"id": "f1000", "t": 1., "path": str(picture)}
    monkeypatch.setattr(worker, "_scouts", lambda *args: ([frame], "scouts_found"))
    monkeypatch.setattr(worker.pick_frame, "MODEL", "gemini-test")
    tries = []

    def interrupted(*args, **kwargs):
        tries.append(1)
        raise KeyboardInterrupt

    monkeypatch.setattr(worker.read_screen_subtitles,"read_frame",interrupted)
    original = {"stamp": "same", "run": "cold", "model": "gemini-test", "windows": [], "danmaku": []}
    with pytest.raises(KeyboardInterrupt):
        worker.run(cut, tmp_path, original)
    assert json.loads((tmp_path/"effects-cold.json").read_bytes())["cost_unknown"]
    result = worker.run(cut, tmp_path, dict(original, run="retry"))
    assert result["status"] == "prior_scout_pending" and not result["calls"] and tries == [1]
