"""Exercise beat detection and semantic recall using only scripted answers."""

import json
import re

import pytest

from src.autoslice.danmaku_evidence import SessionDensity
from src.autoslice.manual_lane import core_draws as cd, discover as dv, discover_media as dm, discover_select as ds
from src.autoslice.manual_lane.adapters import CPA_TEXT_TRIES, Adapters, RemoteResult
from src.autoslice.semantic_candidate_selector import select_semantic_session_candidates_covered

from fakes import FakeRemote
from test_core_draws import _Host, row
from test_discover_stories import SEGMENT, _timed_srt, _xml

DATE = "2026-11-24"


def _prepared(directory):
    directory.mkdir(parents=True, exist_ok=True)
    cues = [(10 * n, f"第 {n + 1} 句") for n in range(54)]
    (directory / "bcut.srt").write_text(_timed_srt(cues), encoding="utf-8")
    (directory / "bcut.json").write_text(json.dumps({"utterances": [
        {"start_time": sec * 1000, "end_time": (sec + 1) * 1000, "transcript": text} for sec, text in cues
    ]}, ensure_ascii=False), encoding="utf-8")
    (directory / "source.xml").write_bytes(_xml([(1 + n * .5, "聊天") for n in range(7)]))
    return {
        "date": DATE, "segment": SEGMENT, "path": f"/archive/{SEGMENT}.flv", "size": 1000000, "mtime": "1",
        "directory": str(directory), "source_fp": "source", "xml": {"sha256": "xml", "exists": True},
        "srt_sha256": "srt", "bcut_sha256": "bcut", "beat_duration_ms": 540_000,
    }


def _spot(cue, **overrides):
    return {"first": cue, "last": cue, "category": "同事关系", "quotes": [f"第 {cue} 句"], "retell": f"同事的第 {cue} 次回应",
            "strength": 2, "topic": "", "anchors": [], "chat": [], "reply_cues": [], **overrides}


def _answer(selected, clue, reason):
    return {"id": clue, "selected": selected, "reason": reason}


def _candidate(prompt, start, end):
    def number(cue):
        return int(re.search(rf"^#(\d+) \[[^\n]+\] 第 {cue} 句$", prompt, re.MULTILINE)[1])

    return {"start_cue": number(start), "end_cue": number(end), "kind": "talk", "hook": f"看点 {end}", "confidence": 0.95}


def _scripted(selection_prompts, reasks=None):
    """The model of one recording: the original recall explains B1 and picks cues 1-9 (which hold the beats at cues 5 and 7);
    a question about one beat gets the answer its own prompt calls for."""

    def ask(prompt, accepts=None):
        if "【窗内字幕】" in prompt:
            spots = [_spot(cue) for cue in (5, 7, 29, 33)] if "__0000000，窗长" in prompt else []
            value = {"spots": spots}
            assert accepts(value) == ""
        elif "下面是一场直播里召回的切片候选" in prompt:
            ids = re.findall(r"semantic\w+?_\d+_\d+", prompt)
            value = {"labels": [row(cid, ["relation"], story="person", pin=None, peaks=[]) for cid in ids]}
            assert accepts(value) == ""
        else:
            selection_prompts.append(prompt)
            if "看点线索" not in prompt:                    # the original recall
                assert not re.search(r"^[KH]\d+ \[", prompt, re.MULTILINE) and '"beats"' not in prompt
                value = {"candidates": [_candidate(prompt, 1, 9)], "bursts": [_answer(False, "B1", "此处是路过打招呼")]}
            elif "K1 [04:40-04:41]" in prompt:
                assert "看点线索" in prompt and "超过一分钟" in prompt and '"beats": [{"id"' in prompt
                assert "K2 [" not in prompt and "B1 [" not in prompt and "H1 [" not in prompt and "超过一分钟" in prompt
                assert "第 11 句" in prompt and "第 35 句" in prompt
                assert not re.search(r"^#\d+ .*第 (10|36) 句$", prompt, re.MULTILINE)
                if reasks is not None:
                    reasks.append("K1")
                value = {"candidates": [_candidate(prompt, 22, 29)], "beats": [_answer(True, "K1", "由第 22 句接到回应")]}
            else:
                assert "K2 [05:20-05:21]" in prompt and "K1 [" not in prompt and "B1 [" not in prompt
                if reasks is not None:
                    reasks.append("K2")
                value = {"candidates": [_candidate(prompt, 32, 33)]}
        return json.dumps(value, ensure_ascii=False)

    return ask


def test_beats_the_recall_did_not_cover_are_asked_alone_and_only_add_candidates(tmp_path):
    prepared = _prepared(tmp_path)
    selection_prompts = []
    ask = _scripted(selection_prompts)
    density = SessionDensity(1, 6)
    doc = ds.recall_segment(prepared, tmp_path, ask=ask, density=density)
    assert len(selection_prompts) == 3
    # the beats at cues 5 and 7 are inside the original candidate: held, never asked; the two beyond it are asked in order
    assert (doc["beats_found"], doc["beats_held"], doc["beats_beyond_limit"]) == (4, 2, 0)
    assert [(clue["id"], clue["disposition"], clue["reask"]) for clue in doc["beats"]] == [
        ("K1", ds.BURST_IN_CANDIDATE, "ASKED"), ("K2", ds.BURST_UNANSWERED, "ASKED")]
    assert [clue["id"] for clue in doc["beats_covered"]] == ["H1", "H2"]
    assert doc["beat_reask"]["asked"] == ["K1", "K2"]
    assert doc["beats"][0]["candidate_id"] == "semantictalk_210000_281000"
    pool = doc["input_pool"]
    assert doc["base_candidate_ids"] == [pool[0]["candidate_id"]] and len(pool) == 2
    assert [[clue["id"] for clue in e["beats"]] for e in pool] == [["H1", "H2"], ["K1"]]
    assert [(e["beats"][0]["quotes"], cd.burst_points(e)) for e in pool] == [(["第 5 句"], 0), (["第 29 句"], 0)]
    assert all("bursts" not in e for e in pool)
    assert json.loads((tmp_path / "recall.json").read_text()) == doc

    def unexpected(*args, **kwargs):
        pytest.fail("same inputs caused another model call")

    assert ds.recall_segment(prepared, tmp_path, ask=unexpected, density=density) == doc
    segments = [{"name": SEGMENT, "beats": doc["beats"]}]
    rows = ds.clue_funnel(segments, pool, None, set(), "beats")
    assert [item["stage"] for item in rows] == [ds.BURST_IN_CANDIDATE, ds.BURST_UNANSWERED]
    selection = {"beats_found": 4, "beats_held": 2, "beats_beyond_limit": 0, "beats": rows}
    assert dv._clue_lines({"selection": selection}, "beats") == [
        "    看点线索 找到 4、原候选已盖住 2、另问 2、进候选 1、模型不选 0、没交代 1、超出上限没问 0",
    ]


def _recall_prompts(directory, prepared, density, monkeypatch=None, without_beats=False):
    """The prompt of the original recall question (the first one of a recording), and the recall made."""
    prompts = []
    if without_beats:
        asset = {key: value for key, value in cd.load().items() if key != "beats"}
        monkeypatch.setattr(cd, "load", lambda: asset)
    ask = _scripted(prompts)
    doc = ds.recall_segment(prepared, directory, ask=ask, density=density)
    return prompts[0], doc


def test_the_original_recall_question_is_the_same_with_or_without_beats(tmp_path, monkeypatch):
    density = SessionDensity(1, 6)
    with_beats, doc = _recall_prompts(tmp_path / "a", _prepared(tmp_path / "a"), density)
    assert doc["beats_found"] == 4
    items = ds._danmaku(tmp_path / "a")
    hints = "\n".join(line for _, _, line in ds.burst_hint_lines(
        items, ds.find_session_bursts(items, threshold=density.threshold, counted=ds.counted), baseline=density.baseline))
    assert hints.startswith("B1 [")
    cues = ds._cues(tmp_path / "a")
    direct = []

    def record(prompt, accepts=None):
        direct.append(prompt)
        return '{"candidates":[]}'

    # the baseline's own call: the real selector entry, given the burst hints and the channel's focus only
    select_semantic_session_candidates_covered(
        cues, llm_call=record, max_candidates=12, danmaku_xml=tmp_path / "a" / "source.xml", danmaku_hints=hints,
        **ds._focus(cues, items))
    assert with_beats == direct[0]
    without, plain = _recall_prompts(tmp_path / "b", _prepared(tmp_path / "b"), density, monkeypatch, without_beats=True)
    assert "beats" not in plain and with_beats == without
    assert "看点线索" not in with_beats and "K1 [" not in with_beats and '"beats"' not in with_beats
    # whatever the beats asked for later, the original candidates are the ones the plain recall makes
    assert [{k: v for k, v in e.items() if k not in ("beats", "source")} for e in doc["input_pool"][:1]] == [
        {k: v for k, v in e.items() if k != "source"} for e in plain["input_pool"]]


def test_asked_beats_are_the_highest_ranked_uncovered_ones_and_the_rest_are_counted():
    def beat(rank, start_s):
        return {"rank": rank, "start_ms": start_s * 1000, "end_ms": start_s * 1000 + 500, "categories": ["同事关系"],
                "quotes": ["第一句。第二句。第三句。第四句。"], "retell": "转述"}

    detected = [beat(1, 400), beat(2, 30), beat(3, 200), beat(4, 100), beat(5, 300), beat(6, 50)]
    pool = [{"candidate_id": "held", "cid": "held", "start_ms": 0, "end_ms": 60_000}]       # holds the beats at 30 s and 50 s
    doc = ds.Recall(schema="s", inputs={}, source={}, input_pool=pool, base_candidate_ids=["held"], diagnostics={})
    ds._offer_beats(doc, detected, 3)
    assert (doc["beats_found"], doc["beats_held"], doc["beats_beyond_limit"]) == (6, 2, 1)
    # uncovered by rank: 400, 200, 100 are asked (300 is past the limit), numbered in recording order
    assert [(clue["id"], clue["rank"], clue["start_ms"]) for clue in doc["beats"]] == [
        ("K1", 4, 100_000), ("K2", 3, 200_000), ("K3", 1, 400_000)]
    assert [(clue["id"], clue["rank"]) for clue in doc["beats_covered"]] == [("H1", 2), ("H2", 6)]
    assert all("第一句。 ／ 第二句。 ／ 第三句。" in clue["hint"] and "第四句" not in clue["hint"] for clue in doc["beats"])


def test_a_failed_second_question_is_retried_and_merging_keeps_the_original_candidates_first(tmp_path):
    prepared = _prepared(tmp_path)
    prompts, reasks = [], []
    good = _scripted(prompts, reasks)
    down = []

    def flaky(prompt, accepts=None):
        if "K1 [04:40" in prompt:
            down.append(prompt)
            raise ds.RecallCallError("gateway down")
        return good(prompt, accepts)

    density = SessionDensity(1, 6)
    first = ds.recall_segment(prepared, tmp_path, ask=flaky, density=density)
    assert len(down) == 1 and first["beat_reask"]["failed"].keys() == {"K1"}
    assert [c["reask"] for c in first["beats"]] == ["FAILED", "ASKED"]
    base = [e["candidate_id"] for e in first["input_pool"]]
    assert base == first["base_candidate_ids"] and len(base) == 1
    before = [{k: v for k, v in e.items() if k not in ("beats", "bursts")} for e in first["input_pool"]]

    # the real merge: the failed beat is asked again by the next round, its candidate is appended behind the original ones
    merged = ds._reask_clues(first, None, tmp_path, ask=good, selector=None, kinds=("beats",))
    ids = [e["candidate_id"] for e in merged["input_pool"]]
    assert ids[:len(base)] == base and ids == base + ["semantictalk_210000_281000"]
    assert [{k: v for k, v in e.items() if k not in ("beats", "bursts")} for e in merged["input_pool"][:1]] == before
    assert merged["base_candidate_ids"] == base and merged["beat_reask"]["failed"] == {}
    assert reasks == ["K2", "K1"]        # K2 was answered in the first round and is not asked again
    again = ds._settle_clues(merged, tmp_path)
    assert [e["candidate_id"] for e in again["input_pool"]] == ids


def test_a_beat_an_earlier_question_of_the_round_already_brought_a_candidate_for_is_not_asked(tmp_path):
    prepared = _prepared(tmp_path)
    asked = []

    def ask(prompt, accepts=None):
        if "【窗内字幕】" in prompt:
            spots = [_spot(cue) for cue in (29, 33)] if "__0000000，窗长" in prompt else []
            assert accepts({"spots": spots}) == ""
            return json.dumps({"spots": spots}, ensure_ascii=False)
        if "下面是一场直播里召回的切片候选" in prompt:
            ids = re.findall(r"semantic\w+?_\d+_\d+", prompt)
            return json.dumps({"labels": [row(cid, ["relation"], story="person", pin=None, peaks=[]) for cid in ids]})
        if "看点线索" not in prompt:
            return json.dumps({"candidates": [_candidate(prompt, 1, 9)]}, ensure_ascii=False)
        asked.append(re.search(r"^(K\d+) \[", prompt, re.MULTILINE)[1])
        assert len(asked) == 1, "the second beat was asked although the first answer's candidate holds it"
        # one candidate over both beats (04:40 and 05:20)
        return json.dumps({"candidates": [_candidate(prompt, 22, 35)], "beats": [_answer(True, "K1", "连着两处一起收")]},
                          ensure_ascii=False)

    doc = ds.recall_segment(prepared, tmp_path, ask=ask, density=None)
    assert asked == ["K1"]
    assert [(c["id"], c["disposition"], c["reask"], c["candidate_id"]) for c in doc["beats"]] == [
        ("K1", ds.BURST_IN_CANDIDATE, "ASKED", "semantictalk_210000_341000"),
        ("K2", ds.BURST_IN_CANDIDATE, "COVERED_BY_EARLIER_ASK", "semantictalk_210000_341000")]
    assert doc["beat_reask"]["asked"] == ["K1"] and doc["beat_reask"]["covered"] == ["K2"]
    assert [[c["id"] for c in e.get("beats", [])] for e in doc["input_pool"]] == [[], ["K1", "K2"]]
    assert len(doc["input_pool"]) == 2 and doc["base_candidate_ids"] == [doc["input_pool"][0]["candidate_id"]]
    assert ds.recall_segment(prepared, tmp_path, ask=lambda *a, **k: pytest.fail("asked again"), density=None) == doc


def test_changing_the_beat_limit_does_not_redo_the_detection(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import discover_beats as beats
    from src.autoslice.manual_lane.lane_rules import rules

    prepared = _prepared(tmp_path)
    prompts, windows = [], []
    scripted = _scripted(prompts)

    def ask(prompt, accepts=None):
        if "【窗内字幕】" in prompt:
            windows.append(prompt)
        return scripted(prompt, accepts)

    doc = ds.recall_segment(prepared, tmp_path, ask=ask, density=None)
    detected, stamp = (tmp_path / "beats.json").read_text(), (tmp_path / "beats.json").stat().st_mtime_ns
    assert doc["beats_beyond_limit"] == 0 and len(doc["beats"]) == 2 and len(windows) == 2
    monkeypatch.setattr(beats, "rules", lambda name: {**rules(name), "beat_recall_limit": 1})
    (tmp_path / "recall.json").unlink()
    again = ds.recall_segment(prepared, tmp_path, ask=ask, density=None)
    assert len(windows) == 2 and (tmp_path / "beats.json").read_text() == detected
    assert (tmp_path / "beats.json").stat().st_mtime_ns == stamp
    assert again["beats_fp"] == doc["beats_fp"] and "beats_fp" not in doc["inputs"]
    assert (len(again["beats"]), again["beats_beyond_limit"]) == (1, 1)


def test_channel_without_beats_keeps_the_existing_recall_prompt(tmp_path, monkeypatch):
    prepared = _prepared(tmp_path)
    # Keep the same channels' focus, labels and burst rules while omitting only the optional detection asset.
    asset = {key: value for key, value in cd.load().items() if key != "beats"}
    monkeypatch.setattr(cd, "load", lambda: asset)
    prompts = []

    def ask(prompt, accepts=None):
        prompts.append(prompt)
        return '{"candidates":[]}'

    cues = ds._cues(tmp_path)
    select_semantic_session_candidates_covered(cues, llm_call=ask, max_candidates=12, danmaku_xml=tmp_path / "source.xml",
                                               **ds._focus(cues, ds._danmaku(tmp_path)))
    expected = prompts.pop()
    doc = ds.recall_segment(prepared, tmp_path, ask=ask, density=None)
    assert prompts == [expected]
    assert "看点线索：" not in expected and '"beats":' not in expected
    assert "beats" not in doc and "beats_fp" not in doc and "beats_fp" not in doc["inputs"]
    assert not (tmp_path / "beats.json").exists()


def test_a_bad_window_leaves_the_day_open_and_is_not_asked_again_once_its_requests_are_spent(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import discover_beats as beats

    segment = dm.Segment(DATE, f"/archive/{SEGMENT}.flv", 1000000, "1", None, None, False)
    task = tmp_path / "task"
    directory = dv.root_of(task) / DATE / segment.name
    prepared = _prepared(directory)
    prepared["xml"] = {"sha256": None, "exists": False}
    (directory / "source.xml").unlink()
    record = {"name": segment.name, "stub": False}
    monkeypatch.setattr(dv, "_prepare_segment", lambda *_: (dict(record), prepared))
    invalid = json.dumps({"spots": [_spot(33, quotes=["转写里没有这一句"])]})
    host = _Host(['{"spots":[]}', "坏 JSON"] + [invalid] * (CPA_TEXT_TRIES - 1) + ['{"spots":[]}'])
    adapters = Adapters(cpa=host)
    inv = dm.DayInventory(DATE, 2, True, (segment,))
    day = {"date": DATE}
    calls = []

    def selector(*_cues, **_kwargs):
        calls.append("recall")
        return [], {"hooks": {}, "scorecards": {}}

    failures = dv._process_day(task, adapters, inv, day, selector)
    assert day["status"] == dv.PARTIAL and day["segments"][0]["status"] == beats.FAILED
    assert failures[0]["code"] == beats.FAILED and "0300000" in failures[0]["detail"]
    assert calls == [] and not (directory / "beats.json").exists() and not (directory / "recall.json").exists()
    assert len(host.calls) == 1 + CPA_TEXT_TRIES
    rejected = list((directory / "cpa").glob("*.rejected-*.completion.txt"))
    assert len(rejected) == CPA_TEXT_TRIES
    assert {path.read_text() for path in rejected} == {"坏 JSON", invalid}

    # H104 (REQUIREMENTS §8): the window's ten requests are spent and a next run does not give them back: nothing is asked
    # and the day stays open (it resumes on a grant or a new request identity)
    again = dv._process_day(task, adapters, inv, day, selector)
    assert again and again[0]["code"] == beats.FAILED and day["status"] == dv.PARTIAL
    assert len(host.calls) == 1 + CPA_TEXT_TRIES and calls == [] and not (directory / "beats.json").exists()


def test_asset_and_prompt_edits_leave_a_recall_with_beats_alone_and_only_a_new_recall_detects_again(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import discover_beats as beats

    prepared = _prepared(tmp_path)
    asset = dict(cd.beat_asset())
    monkeypatch.setattr(cd, "beat_asset", lambda: asset)
    template = tmp_path / "prompt.md"
    template.write_text(beats.PROMPT.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(beats, "PROMPT", template)
    calls = []

    def ask(prompt, accepts=None):
        calls.append(prompt)
        return '{"spots":[]}' if accepts else '{"candidates":[]}'

    first = ds.recall_segment(prepared, tmp_path, ask=ask, density=None)
    before = first["beats_fp"]
    assert len(calls) == 3 and before in calls[0] and "beats_fp" not in first["inputs"]
    assert ds.recall_segment(prepared, tmp_path, ask=ask, density=None) == first
    assert len(calls) == 3
    # a recall that has its beats is neither asked again nor given new beats: the edits only count for a recall made later
    asset["version"] = "v3-test"
    template.write_text(template.read_text(encoding="utf-8") + "再核对一遍。", encoding="utf-8")
    assert ds.recall_segment(prepared, tmp_path, ask=ask, density=None) == first
    assert len(calls) == 3 and first["beats_fp"] == before
    (tmp_path / "recall.json").unlink()
    later = ds.recall_segment(prepared, tmp_path, ask=ask, density=None)
    assert later["beats_fp"] != before and len(calls) == 6 and later["beats_fp"] in calls[3]


def test_a_recall_made_before_beats_existed_is_read_back_and_beats_are_added_to_it(tmp_path, monkeypatch):
    import copy

    prepared = _prepared(tmp_path)
    density = SessionDensity(1, 6)
    plain_prompts = []
    real = cd.load
    with monkeypatch.context() as patch:           # the deployed state: a recall of the code before beat leads
        patch.setattr(cd, "load", lambda: {key: value for key, value in real().items() if key != "beats"})
        old = ds.recall_segment(prepared, tmp_path, ask=_scripted(plain_prompts), density=density)
    assert len(plain_prompts) == 1 and "beats" not in old and not (tmp_path / "beats.json").exists()
    on_disk = json.loads((tmp_path / "recall.json").read_text())
    on_disk.pop("base_candidate_ids")              # that code did not write it
    (tmp_path / "recall.json").write_text(json.dumps(on_disk, ensure_ascii=False), encoding="utf-8")
    original = copy.deepcopy(on_disk["input_pool"])

    prompts, windows = [], []
    scripted = _scripted(prompts)

    def ask(prompt, accepts=None):
        if "【窗内字幕】" in prompt:
            windows.append(prompt)
        return scripted(prompt, accepts)

    doc = ds.recall_segment(prepared, tmp_path, ask=ask, density=density)
    # no original recall question was sent: every selection question this run is one beat asked alone
    assert prompts and all("看点线索" in prompt for prompt in prompts) and len(windows) == 2
    assert doc["base_candidate_ids"] == [entry["candidate_id"] for entry in original]
    pool = doc["input_pool"]
    assert [{k: v for k, v in e.items() if k != "beats"} for e in pool[:len(original)]] == original
    assert len(pool) > len(original) and doc["beats_found"] == 4 and doc["beat_reask"]["asked"]
    assert doc["beats_fp"] == json.loads((tmp_path / "beats.json").read_text())["fingerprint"]


def test_preparation_supplies_the_bcut_hash_and_audio_bound_for_detection(tmp_path, monkeypatch):
    fetched = []

    def fetch(remote, segment, directory, fp):
        fetched.append(segment.name)
        _prepared(directory)

    monkeypatch.setattr(dm, "_fetch_subtitles", fetch)
    probes = []

    def probe(name, body, remote):
        probes.append(name)
        assert name.startswith("disc-beat-duration-") and "ffprobe" in body and "audio.mp3" in body
        return RemoteResult(0, "540.009500\n", "")

    remote = FakeRemote(on_script=probe)
    segment = dm.Segment(DATE, f"/archive/{SEGMENT}.flv", 1000000, "1", None, None, False)
    first = dm.prepare(remote, segment, tmp_path, None)
    assert first["bcut_sha256"] == dm.sha256_file(tmp_path / "bcut.json") and first["beat_duration_ms"] == 540_010
    assert dm.prepare(remote, segment, tmp_path, first) == first
    assert len(fetched) == len(probes) == 1
