"""Offline step 4 through its normal entry point with the voiceprint workspace disabled."""

import json
from dataclasses import replace

import pytest

from fakes import FakeRemote, make_ctx, screen_remote
from test_other_voices_speaker import Cpa, SINGLE, _heard

from src.autoslice.manual_lane import arrival, speaker_v8 as sv, step4_speaker as s4, subtitle_track as st
from src.autoslice.manual_lane.adapters import RemoteResult


DIALOGUE = ("我是李豆沙，今天由我开场。", "那我就从昨天的事讲起。",
            "你先聊，我帮你看弹幕。", "这一段由我来接回刚才的话题。")


def _disable_voiceprint(monkeypatch, *, key="model"):
    # An incomplete workspace can still have a Python path.
    config = s4.layout()
    config = replace(config, speaker_v8={**config.speaker_v8, key: ""})
    monkeypatch.setattr(s4, "layout", lambda: config)


def _clip(tmp_path, remote, cpa, session, *, reviewer_labels=None, duration=3):
    ctx = make_ctx(tmp_path, remote=remote, cpa=cpa, session=session, reviewer_labels=reviewer_labels)
    cues = [{"start_s": i * duration, "end_s": (i + 1) * duration, "text": text}
            for i, text in enumerate(DIALOGUE)]
    st.write_track(ctx.clip_dir, cues, speakers=False)
    return ctx


def _rows(ctx):
    return json.loads((ctx.clip_dir / "speaker/decision.json").read_bytes())["cues"]


@pytest.mark.parametrize("people", [2, 3])
@pytest.mark.parametrize("arrival_evidence", ["absent", "anonymous", "named"])
def test_linked_step4_reviews_cues_without_voiceprint(tmp_path, monkeypatch, people, arrival_evidence):
    _disable_voiceprint(monkeypatch)
    participants = [[sv.HOST], ["礼墨Sumi"], ["安晚awa"]][:people]
    centres = [-40, 0] if arrival_evidence == "anonymous" else [-400, 0]
    event = {"status": "OK", "centres_ms": centres,
             "runs": [{"start_ms": 0, "end_ms": 3000, "cluster": 1},
                      {"start_ms": 3000, "end_ms": 6000, "cluster": 0}]}

    def run(name, _body, remote):
        if name == "s4-guest-audio":
            files = [] if arrival_evidence == "absent" else [{"bvid": "BVguest", "path": "/day/guest.m4s"}]
            return RemoteResult(0, "GUEST_AUDIO " + json.dumps({"guests": {"礼墨Sumi": {"files": files}}}), "")
        if name == "source-exists":      # the arrival tool is given the clip's recording only where it is
            return RemoteResult(0, "", "")
        if name == "s4-arrival":
            remote.files["/r/clip/speaker/arrival-BVguest.json"] = json.dumps(event).encode()
            return RemoteResult(0, "ARRIVAL OK", "")
        pytest.fail(f"unexpected remote script {name}")

    if arrival_evidence == "named" and people > 2:
        # 2-person collabs name [-400, 0] directly by physical lag order without v8; 3-person needs group naming.
        monkeypatch.setattr(arrival, "host_groups", lambda _: [False, True])
    labels = tmp_path / "owner.json"
    labels.write_text(json.dumps({"labels": {"clip:3": {"abs_start_ms": 16000, "abs_end_ms": 19000,
                                                       "speaker": sv.GUEST_LABEL}}}), encoding="utf-8")
    reply = [{"n": 1, "speaker": sv.HOST, "evidence": "自称", "quote": "我是李豆沙"},
             {"n": 2, "speaker": sv.GUEST_LABEL, "evidence": "语境", "reason": "嘉宾接主播开场"},
             {"n": 4, "speaker": sv.HOST, "evidence": "语境", "reason": "主播接回自己的话题"}]
    cpa, remote = Cpa(reply), FakeRemote(on_script=run)
    ctx = _clip(tmp_path, remote, cpa, {**SINGLE, "participants": participants},
                reviewer_labels={"export_file": str(labels)})
    # Anonymous clusters remain evidence of turn boundaries, but cannot vote as named speakers.
    witness = ctx.clip_dir / "witness"
    witness.mkdir()
    segments = [{"start_ms": r["start_ms"], "end_ms": r["end_ms"], "speaker": str(r["cluster"])} for r in event["runs"]]
    for engine in ("moss", "mai"):
        (witness / f"{engine}.json").write_text(json.dumps({"status": "OK", "segments": segments}), encoding="utf-8")

    outcome = s4.step4_speaker(ctx)
    assert outcome.ok, (outcome.reason, outcome.note)
    expected_scripts = ["s4-guest-audio"] + (["source-exists", "s4-arrival"] if arrival_evidence != "absent" else [])
    assert [name for name, _ in remote.scripts] == expected_scripts
    review, = [call for call in cpa.asked if call["call_id"] == "speaker-review"]
    rows = _rows(ctx)
    assert all(row["units"] == 0 and row["host_prob"] is None for row in rows)
    assert rows[2]["speaker_confidence"] == "高" and rows[2]["source"] == "维护者"
    assert f"3「{DIALOGUE[2]}」" not in review["prompt"]
    assert f"{DIALOGUE[0]}（MOSS 匿名簇 1 3000 毫秒）（MAI 匿名簇 1 3000 毫秒）" in review["prompt"]
    for i in ((3,) if arrival_evidence == "named" else (0, 1, 3)):
        assert f"{i + 1} [?] {DIALOGUE[i]}" in review["prompt"]
        assert f"{i + 1}「{DIALOGUE[i]}」：未配置声纹工作区" in review["prompt"]
        assert rows[i]["speaker_confidence"] == "低" and rows[i]["speaker_how"] == "无声纹，按语境"
        assert sv.acoustic_ballots(rows[i]) == []
    if arrival_evidence == "named":
        assert all(row["label_from"] == "arrival" and row["speaker_confidence"] == "高" for row in rows[:2])
        assert all(f"{i + 1}「{text}」" not in review["prompt"] for i, text in enumerate(DIALOGUE[:2]))
        assert arrival.load(ctx.clip_dir) is not None
    expected = (sv.HOST, sv.GUEST_LABEL, sv.GUEST_LABEL, sv.HOST)
    assert [c["speaker"] for c in st.read_track(ctx.clip_dir)] == list(expected)
    assert (ctx.clip_dir / "speaker/speaker.srt").is_file()


def test_previous_guests_heard_result_still_reaches_review_without_v8(tmp_path, monkeypatch):
    _disable_voiceprint(monkeypatch, key="python")
    reply = [{"n": i, "speaker": who, "evidence": "语境"}
             for i, who in enumerate((sv.HOST, sv.GUEST_LABEL, sv.GUEST_LABEL, sv.HOST), 1)]

    cpa, remote = Cpa(reply), screen_remote(playing=False)
    ctx = _clip(tmp_path, remote, cpa, SINGLE, duration=12)
    _heard(ctx, 0.5, 16)
    monkeypatch.setattr(s4, "_name_guests", lambda _ctx: ([], []))

    outcome = s4.step4_speaker(ctx)
    assert outcome.ok, (outcome.reason, outcome.note)
    assert [name for name, _ in remote.scripts] == ["s4-screen-screen"]
    assert [call["call_id"] for call in cpa.asked] == ["speaker-review"]
    assert [row["speaker"] for row in _rows(ctx)] == [r["speaker"] for r in reply]


def test_optional_chunks_skip_the_remote_when_the_workspace_is_missing(tmp_path, monkeypatch):
    _disable_voiceprint(monkeypatch)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=None)

    assert s4._speaker_chunks(ctx, []) == ({}, "未配置声纹工作区")
    assert ctx.adapters.remote.scripts == []
