"""The 12-06 witness (semantictalk_426670, 流浪小狗, published) through step 4 as repaired, offline.

The files are the speaker step's own, as it ran on OCI3 (fixtures/presence_426670: final.srt, the v8 chunk run, MOSS's
clusters and the decision it wrote with CPA's review answers); the media host and CPA are fakes that give back exactly
what was recorded.  The run found 23.6 % of the clip's voice not host-like and labelled the lone 0.68 s 「嗯」 (cue 13)
the guest's.  Point PRESENCE_WITNESS_DIR at a directory of the same layout (the admin's copy of the clip) to replay that."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from fakes import rules_with
from test_other_voices_speaker import _ctx

from src.autoslice.manual_lane import collab_guests, session_voices
from src.autoslice.manual_lane import speaker_v8 as sv
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane import subtitle_track as st

H, G = sv.HOST, sv.GUEST_LABEL
WITNESS = Path(os.environ.get("PRESENCE_WITNESS_DIR") or Path(__file__).parent / "fixtures/presence_426670")


def witness_clip(tmp_path, monkeypatch):
    rules_with(tmp_path, monkeypatch, speaker_inclip={"enabled": False})        # the run's own layer found too few anchors: no change
    ctx, _, cpa = _ctx(tmp_path, playing=False)
    decision = json.loads((WITNESS / "speaker/decision.json").read_text(encoding="utf-8"))
    cpa.answers = [{"n": i, "speaker": c["speaker_cpa"], "evidence": c.get("speaker_cpa_evidence", ""), "quote": "",
                    "reason": c.get("speaker_cpa_reason", "")} for i, c in enumerate(decision["cues"], 1) if c.get("speaker_cpa")]
    for rel in ("speaker/chunks-units.json", "speaker/chunks-pred.json", "speaker/moss-centroids.json", "speaker/moss-index.json"):
        (ctx.clip_dir / rel).parent.mkdir(parents=True, exist_ok=True)
        (ctx.clip_dir / rel).write_bytes((WITNESS / rel).read_bytes())
    units = json.loads((WITNESS / "speaker/moss-units.json").read_text(encoding="utf-8"))
    for u in units["units"]:
        u["seg"] = "clip"
    (ctx.clip_dir / "speaker/moss-units.json").write_text(json.dumps(units), encoding="utf-8")
    cluster = {r["id"]: r["cluster"] for r in json.loads((WITNESS / "speaker/moss-index.json").read_text(encoding="utf-8"))}
    (ctx.clip_dir / "witness").mkdir()
    (ctx.clip_dir / "witness/moss.json").write_text(json.dumps({"status": "OK", "segments": [
        {"start_ms": u["s"], "end_ms": u["e"], "speaker": cluster[u["id"]]} for u in units["units"]]}), encoding="utf-8")
    final = (WITNESS / "final.srt").read_text(encoding="utf-8")
    (ctx.clip_dir / "subs/final.srt").write_text(final, encoding="utf-8")
    (ctx.clip_dir / "asr/bcut.srt").write_text(final, encoding="utf-8")
    (ctx.clip_dir / "subs/voices.json").write_text(json.dumps({**decision["heard"], "others": True}, ensure_ascii=False), encoding="utf-8")
    (ctx.clip_dir / "speaker/chunks-env.txt").write_text(session_voices.v8_env(ctx), encoding="utf-8")
    ctx.session.update(recording_date="2010-06-10", participants=[["李豆沙", "小李", "豆沙"]])
    cache = tmp_path / collab_guests.CACHE.format(date="2010-06-10")             # the day's record: no guest
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({"date": "2010-06-10", "chat_guests": [], "guests": [], "dynamics": {"linked": {}}}), encoding="utf-8")
    return ctx, cpa


def test_the_witness_comes_out_with_no_non_host_line_and_presence_json_says_why(tmp_path, monkeypatch):
    ctx, cpa = witness_clip(tmp_path, monkeypatch)
    out = si.step4_speaker(ctx)
    assert out.ok, out.reason
    track = st.read_track(ctx.clip_dir)
    assert {c["speaker"] for c in track} == {H}                                  # the run labelled cue 13 the guest's
    assert "嗯" not in [c["text"] for c in track] and len(track) == 24            # and, a line with no content, it is not subtitled
    doc = json.loads((ctx.clip_dir / "speaker/presence.json").read_text(encoding="utf-8"))
    assert (doc["verdict"], doc["evidence"], doc["suspicious"]) == ("HOST_ONLY", [], True)
    assert (doc["nonhost_total_s"], doc["nonhost_longest_run_s"]) == (0.68, 0.68)
    [r] = doc["reverted"]
    assert (r["index"], r["start_s"], r["end_s"], r["text"], r["original_label"]) == (13, 32.54, 33.22, "嗯", G)
    assert json.loads((ctx.clip_dir / "subs/lone_dropped.json").read_text(encoding="utf-8")) == [
        {"start_s": 32.54, "end_s": 33.22, "text": "嗯"}]
    cues = json.loads((ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8"))["cues"]
    assert cues[12]["speaker"] == H and cues[12]["presence_previous"]["speaker"] == G and not cues[0].get("presence_previous")
    assert re.search(r"HOST_ONLY.*0\.7 秒", " ".join(out.process)) or "HOST_ONLY" in " ".join(out.process)
    assert [p for p in out.process if "无内容的句" in p]
