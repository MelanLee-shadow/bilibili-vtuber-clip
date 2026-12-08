"""The in-clip layer is applied at the real step-4 output boundary."""

from __future__ import annotations

import hashlib
import json

import pytest

from fakes import FakeRemote, make_ctx, rules_with

from src.autoslice.manual_lane import arrival, guest_identity, speaker_v8, step4_speaker
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.lane_rules import RULES_FILE


# step 4's output for this fixture with the layer off, as the code before the layer wrote it.  decision.json's hash moved
# once, 2010-06-10 (speaker votes): its `rule` text now says v8 and MAI together can outvote the MOSS label ("MAI only
# flags" was no longer true); the bytes are otherwise the old ones (the old text put back gives a790dd15...)
_BASE_BYTES = {
    "speaker/decision.json": "c9af8c5eb97c8c9cd9c1dfcd308ca856b035274253f480e0cb0feac3170e9d5e",
    "speaker/speaker.srt": "44850a1728ddc92fd8247b2b5120955907495a337a37b61f48a8ba3dab76b41f",
    "subs/final.srt": "978ff9e030e183e5326862f3214a4c421398b60bb258ad5db50f24baca276675",
}


def _case(tmp_path, monkeypatch, *, enabled=True, edit=None):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=None)
    for name in ("subs", "speaker", "witness"):
        (ctx.clip_dir / name).mkdir(parents=True, exist_ok=True)
    texts = ["这是很长很长的一句话"] * 4 + ["好呀", "再见", "可以", "是啊真的"]
    blocks = [f"{i + 1}\n00:00:{2 * i:02d},000 --> 00:00:{2 * i + 2:02d},000\n{text}"
              for i, text in enumerate(texts)]
    (ctx.clip_dir / "subs/final.srt").write_text("\n\n".join(blocks) + "\n", encoding="utf-8")
    spans = [{"start_ms": i * 2000, "end_ms": (i + 1) * 2000,
              "speaker": "A" if i in (0, 1, 4) else "B"} for i in range(8)]
    (ctx.clip_dir / "witness/moss.json").write_text(json.dumps(
        {"status": "OK", "input_sha256": "a" * 64, "segments": spans}), encoding="utf-8")
    old_labels = [speaker_v8.HOST, speaker_v8.HOST, speaker_v8.GUEST_LABEL, speaker_v8.GUEST_LABEL,
                  speaker_v8.GUEST_LABEL, speaker_v8.HOST, speaker_v8.HOST, speaker_v8.HOST]
    old_probs = [.98, .97, .02, .03, .5, .5, .5, .5]
    fused = [{"start_ms": i * 2000, "end_ms": (i + 1) * 2000, "speaker": label,
              "host_prob": old_probs[i], "units": 1, "conf": .8, "source": "v8"}
             for i, label in enumerate(old_labels)]
    fused[6]["label_from"] = "arrival"
    fused[7]["split"] = [{"start_ms": 14000, "end_ms": 15000, "text": "是啊", "speaker": speaker_v8.GUEST_LABEL},
                         {"start_ms": 15000, "end_ms": 16000, "text": "真的", "speaker": speaker_v8.HOST}]
    monkeypatch.setattr(step4_speaker, "_speaker_clusters", lambda *_: (fused, [], []))
    monkeypatch.setattr(step4_speaker, "_inclip_audio_sha", lambda _ctx: "a" * 64, raising=False)
    monkeypatch.setattr(arrival, "clip_letters", lambda _ctx: ({}, []))
    monkeypatch.setattr(guest_identity, "state_owner_rows", lambda _state: [
        {"start_s": 10, "end_s": 12, "text": texts[5], "speaker": speaker_v8.HOST}])
    if edit is not None:
        edit(fused)
    if not enabled:
        rules_with(tmp_path, monkeypatch, speaker_inclip={"enabled": False})
    return ctx


def test_step4_applies_inclip_and_records_protected_rows(tmp_path, monkeypatch):
    ctx = _case(tmp_path, monkeypatch)
    outcome = step4_speaker._speaker_from_preds(ctx, [], {}, unit_kind="synthetic")
    assert outcome.ok
    record = json.loads((ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8"))
    layer = record["inclip"]
    assert layer["enabled"] and layer["fallback"] is None
    assert len(layer["anchors"]) == 4
    assert layer["votes"]["A"]["host"] == 2 and layer["votes"]["B"]["other"] == 2
    # cue 5: guest -> host; cue 6 owner-locked and cue 8 already split stay; cue 7 was decided by the arrival
    # engine (short line): arrival-decided lines are not protected, so it follows its named cluster (host -> guest)
    assert [row["speaker"] for row in record["cues"][4:8]] == [
        speaker_v8.HOST, speaker_v8.HOST, speaker_v8.GUEST_LABEL, speaker_v8.HOST]
    assert record["cues"][7]["split"][0]["speaker"] == speaker_v8.GUEST_LABEL
    changed = record["cues"][4]
    assert changed["label_from"] == "inclip"
    assert changed["inclip_previous"] == {"speaker": speaker_v8.GUEST_LABEL, "label_from": None,
                                          "speaker_confidence": None}
    assert "inclip_previous" not in record["cues"][5]      # the owner-locked line was not touched
    assert [(c["line"], c["old"], c["new"]) for c in layer["changes"]] == [
        (5, speaker_v8.GUEST_LABEL, speaker_v8.HOST), (7, speaker_v8.HOST, speaker_v8.GUEST_LABEL)]
    assert any("片内" in line for line in outcome.process)


def test_disabled_layer_is_identical_to_the_original_step4_bytes(tmp_path, monkeypatch):
    ctx = _case(tmp_path, monkeypatch, enabled=False)
    outcome = step4_speaker._speaker_from_preds(ctx, [], {}, unit_kind="synthetic")
    assert outcome.ok
    actual = {name: hashlib.sha256((ctx.clip_dir / name).read_bytes()).hexdigest()
              for name in ("speaker/decision.json", "speaker/speaker.srt", "subs/final.srt")}
    assert actual == _BASE_BYTES


@pytest.mark.parametrize("problem,reason", [("missing", "no_cached_tracks"), ("mismatch", "wrong_clock")])
def test_missing_or_wrong_clock_witness_keeps_the_complete_old_decision(tmp_path, monkeypatch, problem, reason):
    ctx = _case(tmp_path, monkeypatch)
    if problem == "missing":
        (ctx.clip_dir / "witness/moss.json").unlink()
    else:
        monkeypatch.setattr(step4_speaker, "_inclip_audio_sha", lambda _ctx: "b" * 64)
    outcome = step4_speaker._speaker_from_preds(ctx, [], {}, unit_kind="synthetic")
    assert outcome.ok
    record = json.loads((ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8"))
    assert record["inclip"]["fallback"] == reason and record["inclip"]["changes"] == []
    assert record["cues"][4]["speaker"] == speaker_v8.GUEST_LABEL
    assert record["cues"][7]["split"][0]["speaker"] == speaker_v8.GUEST_LABEL


def test_layer_error_keeps_the_old_decisions_even_after_a_partial_edit(tmp_path, monkeypatch):
    ctx = _case(tmp_path, monkeypatch)

    def fail_after_edit(_ctx, _final, _cues, rows, _threshold, _config):
        rows[4]["speaker"] = speaker_v8.HOST
        raise ValueError("broken witness")

    monkeypatch.setattr(step4_speaker, "_inclip_after_fused", fail_after_edit)
    outcome = step4_speaker._speaker_from_preds(ctx, [], {}, unit_kind="synthetic")
    assert outcome.ok
    record = json.loads((ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8"))
    assert record["inclip"]["fallback"] == "layer_error"
    assert "broken witness" in record["inclip"]["error"]
    assert any("layer_error（ValueError: broken witness）" in line for line in outcome.process)
    assert record["cues"][4]["speaker"] == speaker_v8.GUEST_LABEL


def test_new_guest_uses_the_existing_no_voiceprint_name_path(tmp_path, monkeypatch):
    ctx = _case(tmp_path, monkeypatch)
    guest = ctx.session["participants"][1][0]
    doc = {"classes": [speaker_v8.HOST, guest], "predictions": [
        {"id": "one", "ok": True, "probs": {speaker_v8.HOST: .01, guest: .99}}]}
    monkeypatch.setattr(guest_identity, "_voice_files", lambda _ctx: ([{"id": "one", "s": 0, "e": 2000}], doc))
    track = [{"start_s": 0, "end_s": 2, "text": "测试", "speaker": speaker_v8.GUEST_LABEL}]
    assert guest_identity.voiceprint_lines(ctx, track, [guest]) == {1: guest}
    (ctx.clip_dir / "speaker/decision.json").write_text(json.dumps({"inclip": {"changes": [
        {"line": 1, "start_ms": 0, "end_ms": 2000, "old": speaker_v8.HOST,
         "new": speaker_v8.GUEST_LABEL}]}}), encoding="utf-8")
    assert guest_identity.voiceprint_lines(ctx, track, [guest]) == {}
    rules_with(tmp_path, monkeypatch, speaker_inclip={"enabled": False})
    assert guest_identity.voiceprint_lines(ctx, track, [guest]) == {1: guest}


def _unequal_split(fused):
    # 500 ms host + 1500 ms guest: the old side of the line is unambiguous (guest), yet its cluster is the host's
    fused[4]["split"] = [{"start_ms": 8000, "end_ms": 8500, "text": "好", "speaker": speaker_v8.HOST},
                         {"start_ms": 8500, "end_ms": 10000, "text": "呀", "speaker": speaker_v8.GUEST_LABEL}]


def _unchanged(record, line):
    assert record["cues"][line]["speaker"] == speaker_v8.GUEST_LABEL
    assert "inclip_previous" not in record["cues"][line]
    assert all(c["line"] != line + 1 for c in record["inclip"]["changes"])


def test_a_short_line_the_old_path_already_split_stays_with_unequal_parts(tmp_path, monkeypatch):
    ctx = _case(tmp_path, monkeypatch, edit=_unequal_split)
    assert step4_speaker._speaker_from_preds(ctx, [], {}, unit_kind="synthetic").ok
    record = json.loads((ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8"))
    assert record["inclip"]["fallback"] is None
    _unchanged(record, 4)
    assert [p["speaker"] for p in record["cues"][4]["split"]] == [speaker_v8.HOST, speaker_v8.GUEST_LABEL]


@pytest.mark.parametrize("key", ["source", "reviewer_truth_key"])
def test_a_line_the_owner_locked_stays_in_the_opposite_cluster(tmp_path, monkeypatch, key):
    ctx = _case(tmp_path, monkeypatch, edit=lambda fused: fused[4].update({key: "维护者" if key == "source" else "k1"}))
    assert step4_speaker._speaker_from_preds(ctx, [], {}, unit_kind="synthetic").ok
    record = json.loads((ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8"))
    assert record["inclip"]["fallback"] is None
    _unchanged(record, 4)


def test_the_video_path_never_runs_the_layer(tmp_path, monkeypatch):
    def video_rows(_ctx, _final, _decided, _video):
        rows = [dict(r) for r in _case_rows]
        rows[4].update(speaker_how="画面字幕", screen_subtitles=["好呀"])      # decided from the on-screen subtitle
        return rows, [], ["视频复核"]

    ctx = _case(tmp_path, monkeypatch)
    _case_rows = step4_speaker._speaker_clusters(ctx, [], [], [])[0]
    called = []
    monkeypatch.setattr(step4_speaker, "_speaker_video_review", video_rows)
    monkeypatch.setattr(step4_speaker, "_inclip_audio_sha", lambda _ctx: called.append(1) or "a" * 64)
    outcome = step4_speaker._speaker_from_preds(ctx, [], {}, unit_kind="synthetic", video=object())
    assert outcome.ok
    record = json.loads((ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8"))
    assert record["inclip"] == {"enabled": True, "fallback": "not_applicable_video"}
    assert record["cues"][4]["speaker"] == speaker_v8.GUEST_LABEL and "inclip_previous" not in record["cues"][4]
    assert not called and not any(name == "s4-inclip-audio-check" for name, _ in ctx.adapters.remote.scripts)
    assert any("片内 MOSS：不适用" in line for line in outcome.process)


def test_a_rules_file_without_the_layer_means_off(tmp_path, monkeypatch):
    doc = json.loads(RULES_FILE.read_text(encoding="utf-8"))
    del doc["speaker_inclip"]
    path = tmp_path / "old_rules.json"
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    ctx = _case(tmp_path, monkeypatch)
    monkeypatch.setenv("MANUAL_LANE_RULES", str(path))
    assert step4_speaker._speaker_from_preds(ctx, [], {}, unit_kind="synthetic").ok
    actual = {name: hashlib.sha256((ctx.clip_dir / name).read_bytes()).hexdigest()
              for name in ("speaker/decision.json", "speaker/speaker.srt", "subs/final.srt")}
    assert actual == _BASE_BYTES
    assert guest_identity.voiceprint_lines(ctx, [], []) == {}


def test_word_timing_failure_degrades_to_duration_not_to_layer_error(tmp_path, monkeypatch):
    import subprocess

    def timeout(_ctx):
        raise subprocess.TimeoutExpired("fetch", 5)

    ctx = _case(tmp_path, monkeypatch)
    monkeypatch.setattr(arrival, "clip_letters", timeout)
    assert step4_speaker._speaker_from_preds(ctx, [], {}, unit_kind="synthetic").ok
    record = json.loads((ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8"))
    assert record["inclip"]["fallback"] is None
    assert "TimeoutExpired" in record["inclip"]["word_timing_note"]
    assert record["cues"][4]["speaker"] == speaker_v8.HOST


def test_changed_line_drops_its_interjection_records_and_keeps_its_words(tmp_path, monkeypatch):
    note = {"phrase": "好", "span": [0, 1], "whole": False, "main": "甲", "by": "乙", "at_ms": [8000, 8500],
            "kind": "附和", "reason": "r", "action": "dropped"}
    ctx = _case(tmp_path, monkeypatch, edit=lambda fused: fused[4].update(interjections=[note]))
    assert step4_speaker._speaker_from_preds(ctx, [], {}, unit_kind="synthetic").ok
    record = json.loads((ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8"))
    assert record["cues"][4]["speaker"] == speaker_v8.HOST and "interjections" not in record["cues"][4]
    assert record["inclip"]["changes"][0]["interjections_dropped"] is True
    assert not (ctx.clip_dir / step4_speaker.INTERJECTIONS).exists()
    assert "好呀" in (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")


@pytest.mark.parametrize("cue,skipped", [
    ((0, 2000), True),          # the line itself
    ((0, 1000), True),          # a piece of it after shaping
    ((0, 2300), True),          # joined with a lone character beside it
    ((1960, 4000), False),      # a neighbour overlapping it by 40 ms keeps its voiceprint name
    ((-1900, 40), False),
])
def test_only_the_changed_line_loses_its_voiceprint_name(tmp_path, monkeypatch, cue, skipped):
    ctx = _case(tmp_path, monkeypatch)
    guest = ctx.session["participants"][1][0]
    doc = {"classes": [speaker_v8.HOST, guest], "predictions": [
        {"id": "one", "ok": True, "probs": {speaker_v8.HOST: .01, guest: .99}}]}
    monkeypatch.setattr(guest_identity, "_voice_files", lambda _ctx: ([{"id": "one", "s": -3000, "e": 6000}], doc))
    (ctx.clip_dir / "speaker/decision.json").write_text(json.dumps({"inclip": {"changes": [
        {"line": 1, "start_ms": 0, "end_ms": 2000, "old": speaker_v8.HOST, "new": speaker_v8.GUEST_LABEL}]}}),
        encoding="utf-8")
    track = [{"start_s": cue[0] / 1000, "end_s": cue[1] / 1000, "text": "测试", "speaker": speaker_v8.GUEST_LABEL}]
    assert guest_identity.voiceprint_lines(ctx, track, [guest]) == ({} if skipped else {1: guest})


def test_the_audio_hash_check_is_one_short_extraction(tmp_path, monkeypatch):
    seen = {}

    def spy(_ctx, name, _body, *, timeout):
        seen[name] = timeout
        return RemoteResult(0, "a" * 64 + "  x\n", "")

    ctx = _case(tmp_path, monkeypatch)
    monkeypatch.undo()          # the real check, not the fixture's stand-in
    monkeypatch.setattr(step4_speaker, "_run_remote", spy)
    assert step4_speaker._inclip_audio_sha(ctx) == "a" * 64
    assert seen == {"s4-inclip-audio-check": 180}


def test_speaker_evidence_that_is_there_but_cannot_be_read_stops_instead_of_meaning_none(tmp_path, monkeypatch):
    """2010-06-09: a witness, arrival or voice-chunk file that could not be parsed was read as "this engine / layer has
    nothing", and the speakers were labelled without it.  Absent files still mean "not run"."""
    from types import SimpleNamespace

    from src.autoslice.manual_lane.input_guard import InputUnreadable

    clip = tmp_path / "clips" / "c1"
    ctx = SimpleNamespace(clip_dir=clip, remote_dir="/r/c1", session={"participants": ["a", "b"]},
                          state=SimpleNamespace(data={}))
    assert step4_speaker._inclip_witness(ctx)[0] is None and guest_identity._voice_files(ctx) is None
    assert arrival.load(clip) is None and guest_identity._groups(ctx, []) == {}
    monkeypatch.setattr(arrival, "for_clip", lambda *_: (None, ""))
    (clip / "witness").mkdir(parents=True)
    (clip / "witness/moss.json").write_text('{"status": "O', encoding="utf-8")
    for read in (lambda: step4_speaker._inclip_witness(ctx), lambda: guest_identity._groups(ctx, []),
                 lambda: step4_speaker._witness_clusters(ctx, [], [], [])):
        with pytest.raises(InputUnreadable, match="witness/moss.json"):
            read()
    (clip / arrival.PATH).parent.mkdir(parents=True, exist_ok=True)
    (clip / arrival.PATH).write_text("{", encoding="utf-8")
    with pytest.raises(InputUnreadable, match="到达时间证据"):
        arrival.load(clip)
    (clip / guest_identity.VOICE_PREDS).parent.mkdir(parents=True, exist_ok=True)
    (clip / guest_identity.VOICE_PREDS).write_text("{", encoding="utf-8")
    (clip / guest_identity.VOICE_UNITS).write_text('{"units": []}', encoding="utf-8")
    with pytest.raises(InputUnreadable, match="声纹分块预测"):
        guest_identity._voice_files(ctx)
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "c0.json").write_text("{", encoding="utf-8")
    ctx.state.data["revised_from"] = {"cid": "c0"}
    with pytest.raises(InputUnreadable, match="前身片 c0 的状态"):
        arrival._recognition_dirs(ctx)
