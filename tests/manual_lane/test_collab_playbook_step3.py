"""Unified multi-speaker Step 3 playbook tests and Step 3 -> Step 4 TDOA handoff verification."""
from __future__ import annotations

import hashlib
import json

import pytest

from agent_fakes import AgentCpa, answer_rows
from fakes import FakeRemote, make_ctx, with_cut_probe
from src.autoslice.manual_lane import (
    arrival,
    listen_obs,
    playbook_step3 as pb,
    speaker_v8 as sv,
    step3_materials,
    step3_subtitles as step3,
    subtitle_track,
)


def _collab_session():
    return {
        "recording_date": "2020-01-01",
        "speaker_mode": "linked_collab",
        "enablement_evidence": "test",
        "participants": [["主播甲"], ["嘉宾乙"], ["嘉宾丙"]],
        "own_uploader_mids": [1],
    }


def test_shipped_lane_rules_keep_linked_sessions_on_the_legacy_step3_path(tmp_path, monkeypatch):
    """h1211: the playbook on linked clips was 9.67 vs the legacy path's 8.67 lines holding two speakers (of 172), so the
    shipped rules keep it off; a linked clip under the shipped rules goes to the legacy route (variant C / batch listening),
    not to the playbook."""
    from src.autoslice.manual_lane.runner import StepOutcome

    assert step3_materials.linked_playbook_enabled() is False
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=AgentCpa([]), session=_collab_session())
    for provider in ("bcut", "jianying"):
        (ctx.clip_dir / f"asr/{provider}.srt").parent.mkdir(parents=True, exist_ok=True)
        (ctx.clip_dir / f"asr/{provider}.srt").write_text("1\n00:00:00,000 --> 00:00:02,000\n先确认一下路线\n", encoding="utf-8")
    chosen = []
    monkeypatch.setattr(pb, "run", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("playbook chosen for a linked clip")))
    monkeypatch.setattr(step3.variant_c, "run_step3", lambda *_a, **_k: chosen.append("C") or StepOutcome(True))
    monkeypatch.setattr(step3, "_full_listening", lambda *_a, **_k: chosen.append("full") or StepOutcome(True))
    assert step3._step3_body(ctx).ok and len(chosen) == 1  # the legacy route: variant C or the batch (full) listening


@pytest.mark.usefixtures("linked_playbook_step3")
def test_linked_session_routes_to_playbook_with_collab_rules_and_isolated_listen_key(tmp_path, monkeypatch):
    rows = answer_rows([
        {"id": "d001", "state": "ADOPT", "final_text": "先确认一下路线", "confidence": "高", "affects_meaning": False},
        {"id": "d002", "state": "KEEP", "final_text": "没问题我跟上", "confidence": "高", "affects_meaning": False},
    ])
    req = {"tool": "listen", "cue_ids": [1, 2], "model": "38m", "reason": "核对连线接话"}
    cpa = AgentCpa([], answers=[
        {"action": "plan", "doubts": [{"cue_ids": [1, 2], "question": "连线接话"}], "tools": [req]},
        {"action": "draft", "rows": rows},
        {"action": "final", "self_check": "两人接话各自成句，未跨人并句", "rows": rows},
    ])
    ctx = with_cut_probe(make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa, session=_collab_session()))
    srt_txt = (
        "1\n00:00:00,000 --> 00:00:02,000\n先确认一下露线\n\n"
        "2\n00:00:02,200 --> 00:00:04,200\n没问题我跟上\n"
    )
    for provider in ("bcut", "jianying"):
        p = ctx.clip_dir / f"asr/{provider}.srt"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(srt_txt, encoding="utf-8")

    uploaded_prompts = []
    monkeypatch.setattr(pb, "upload_listen_tools", lambda _ctx, pname="listen_single.md": uploaded_prompts.append(pname))

    used_prompts = []

    def fake_listen_pass(lctx, label, windows, models, *, prompt="listen_single.md", **_kw):
        used_prompts.append(prompt)
        win = windows[0]["win"]
        suffix = hashlib.sha256(models[0]["name"].encode()).hexdigest()[:12]
        lctx.adapters.remote.files[f"{lctx.remote_dir}/listen/out/audio/{win}.{suffix}.receipt.json"] = (
            json.dumps({"usage": {"totalTokenCount": 15}}).encode()
        )
        return [{"win": win, "slug": models[0]["slug"], "status": "OK",
                 "lines": [{"start_s": 0.0, "text": "先确认一下路线"}, {"start_s": 2.2, "text": "没问题我跟上"}]}]

    monkeypatch.setattr(pb, "_listen_pass", fake_listen_pass)
    monkeypatch.setattr(step3, "_full_listening", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("legacy full_listening called")))
    monkeypatch.setattr(step3.variant_c, "run_step3", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("legacy variant_c called")))

    outcome = step3._step3_body(ctx)
    assert outcome.ok, outcome.note
    assert "多人连线补充规则" in cpa.prompts[0]
    assert "禁止跨说话人并句" in cpa.prompts[0]
    assert "嘉宾乙" in cpa.prompts[0] and "嘉宾丙" in cpa.prompts[0]
    assert uploaded_prompts == ["listen_collab.md"]
    assert used_prompts == ["listen_collab.md"]
    assert listen_obs.prompt_sha256(linked=True) != listen_obs.prompt_sha256(linked=False)
    assert any("多人联动 CPA 代理自主取证与自查" in line for line in outcome.process)


@pytest.mark.usefixtures("linked_playbook_step3")
def test_linked_playbook_defers_lone_char_in_step3_and_handoffs_to_step4_tdoa_split(tmp_path, monkeypatch):
    """Replay 3-speaker collab geometry (guest B -350ms, guest C -220ms, host 0ms):
    1) Step 3 playbook (3-run majority vote) keeps a lone content char ('对') deferred instead of merging across unknown speakers,
       and preserves punctuation inside a mixed-speaker cue ('未达标啊，我来看看').
    2) Step 4 TDOA arrival engine splits the mixed cue at punctuation using 0.3s word-onset lag groups, and joins the deferred
       lone char only into its touching same-speaker neighbour.
    """
    monkeypatch.setattr(pb, "samples", lambda: 3)
    bcut_srt = (
        "1\n00:00:00,000 --> 00:00:04,200\n未达标啊我来看看\n\n"
        "2\n00:00:05,000 --> 00:00:05,450\n对\n\n"
        "3\n00:00:05,550 --> 00:00:08,800\n这边矿石已经够了\n\n"
        "4\n00:00:09,000 --> 00:00:12,500\n那我们准备撤退吧\n"
    )
    good_rows = answer_rows([
        {"id": "d001", "state": "ADOPT", "final_text": "未达标啊，我来看看", "confidence": "高", "affects_meaning": False},
        {"id": "d002", "state": "KEEP", "final_text": "对", "confidence": "高", "affects_meaning": False},
        {"id": "d003", "state": "KEEP", "final_text": "这边矿石已经够了", "confidence": "高", "affects_meaning": False},
        {"id": "d004", "state": "KEEP", "final_text": "那我们准备撤退吧", "confidence": "高", "affects_meaning": False},
    ])
    minority_rows = answer_rows([
        {"id": "d001", "state": "ADOPT", "final_text": "未达标呀，我来看看", "confidence": "高", "affects_meaning": False},
        {"id": "d002", "state": "KEEP", "final_text": "对", "confidence": "高", "affects_meaning": False},
        {"id": "d003", "state": "KEEP", "final_text": "这边矿石已经够了", "confidence": "高", "affects_meaning": False},
        {"id": "d004", "state": "KEEP", "final_text": "那我们准备撤退吧", "confidence": "高", "affects_meaning": False},
    ])
    by_tag = {"": good_rows, "b": minority_rows, "c": good_rows}

    class ThreeRunCpa:
        def __init__(self):
            self.calls = []

        def ask(self, *, call_id, prompt_text, model, effort, remote_dir, **_kw):
            self.calls.append(call_id)
            if call_id.startswith("name-consistency"):
                resp = "[]"
            else:
                prefix = call_id.split("-", 1)[0]
                tag = prefix.removeprefix("agent")
                turn = int(call_id.split("-", 1)[1][:3])
                rows = by_tag[tag]
                if turn == 1:
                    obj = {"action": "plan", "doubts": [], "tools": []}
                elif turn == 2:
                    obj = {"action": "draft", "rows": rows}
                else:
                    obj = {"action": "final", "self_check": "核对完毕", "rows": rows}
                resp = json.dumps(obj, ensure_ascii=False)
            return {"call_id": call_id, "model": model, "effort": effort, "rc": 0, "elapsed_s": 0.05,
                    "response_text": resp, "stderr_tail": "", "usage": {"total_tokens": 20}}

    ctx = with_cut_probe(make_ctx(tmp_path, remote=FakeRemote(), cpa=ThreeRunCpa(), session=_collab_session()))
    for provider in ("bcut", "jianying"):
        p = ctx.clip_dir / f"asr/{provider}.srt"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(bcut_srt, encoding="utf-8")
    monkeypatch.setattr(pb, "upload_listen_tools", lambda *_a, **_k: None)

    out3 = step3._step3_body(ctx)
    assert out3.ok, out3.note

    # Verify Step 3 deferred the lone '对' rather than prematurely joining it before speakers are known
    s3_blocks = subtitle_track.parse_blocks((ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8"))
    assert [b["text"] for b in s3_blocks] == ["未达标啊，我来看看", "对", "这边矿石已经够了", "那我们准备撤退吧"]
    assert any("待第 4 步标出说话人 1 处" in line for line in out3.process)
    assert json.loads((ctx.clip_dir / "subs/lone_dropped.json").read_text(encoding="utf-8")) == []

    # Step 4 TDOA handoff on Step 3's exact subs/final.srt:
    # cluster 0 (-350ms, 嘉宾乙): 0..2000ms ("未达标啊")
    # cluster 2 (0ms, 主播甲):    2100..4200ms ("我来看看") & 9000..12500ms ("那我们准备撤退吧")
    # cluster 1 (-220ms, 嘉宾丙): 5000..8800ms ("对" + "这边矿石已经够了")
    runs = [
        {"start_ms": 0, "end_ms": 2000, "cluster": 0},
        {"start_ms": 2100, "end_ms": 4200, "cluster": 2},
        {"start_ms": 5000, "end_ms": 8800, "cluster": 1},
        {"start_ms": 9000, "end_ms": 12500, "cluster": 2},
    ]
    doc = {"status": "OK", "centres_ms": [-350.0, -220.0, 0.0], "runs": runs}
    decided = [
        {"start_ms": 0, "end_ms": 2000, "host_prob": 0.10},
        {"start_ms": 5000, "end_ms": 8800, "host_prob": 0.12},
        {"start_ms": 9000, "end_ms": 12500, "host_prob": 0.92},
    ]
    kinds = arrival.host_groups(arrival.host_time(runs, 3, decided))
    assert kinds == [False, False, True]
    group_names, among = arrival.group_persons(kinds, "主播甲", "嘉宾乙", ["嘉宾乙", "嘉宾丙"])
    assert group_names == ["嘉宾乙", "嘉宾丙", "主播甲"] and among == {}
    segments, named, persons = arrival.engine(doc, group_names, "主播甲")

    lines_ms = [{"start_ms": round(b["start_s"] * 1000), "end_ms": round(b["end_s"] * 1000), "text": b["text"]} for b in s3_blocks]
    letters = {
        "bcut": [
            ["未", 100, 400], ["达", 400, 800], ["标", 800, 1200], ["啊", 1200, 1600],
            ["我", 2200, 2600], ["来", 2600, 3000], ["看", 3000, 3400], ["看", 3400, 3800],
            ["对", 5050, 5400],
            ["这", 5600, 5950], ["边", 5950, 6300], ["矿", 6300, 6650], ["石", 6650, 7000],
            ["已", 7000, 7350], ["经", 7350, 7700], ["够", 7700, 8050], ["了", 8050, 8400],
            ["那", 9100, 9450], ["我", 9450, 9800], ["们", 9800, 10150], ["准", 10150, 10500],
            ["备", 10500, 10850], ["撤", 10850, 11200], ["退", 11200, 11550], ["吧", 11550, 11900],
        ]
    }
    clusters = arrival.cue_clusters(lines_ms, segments, named, persons, letters)
    # Cue 1 ("未达标啊，我来看看") carries `parts` cleanly split at the comma between guest and host!
    assert clusters[0] is not None and "parts" in clusters[0]
    parts0 = clusters[0]["parts"]
    assert [(p["speaker"], p["text"]) for p in parts0] == [(sv.GUEST_LABEL, "未达标啊，"), (sv.HOST, "我来看看")]

    # Expand split parts into track cues and run Step 4's release_shape(one_speaker=False)
    expanded = []
    for blk, cl in zip(s3_blocks, clusters, strict=True):
        if cl and "parts" in cl:
            for pt in cl["parts"]:
                expanded.append({"start_s": pt["start_ms"] / 1000, "end_s": pt["end_ms"] / 1000, "text": pt["text"], "speaker": pt["speaker"]})
        else:
            expanded.append({**blk, "speaker": cl["speaker"] if cl else sv.HOST})

    final_s4, lone_s4 = pb.normalize.release_shape(expanded, one_speaker=False)
    assert [(c["speaker"], c["text"]) for c in final_s4] == [
        (sv.GUEST_LABEL, "未达标啊，"),
        (sv.HOST, "我来看看"),
        (sv.GUEST_LABEL, "对，这边矿石已经够了"),
        (sv.HOST, "那我们准备撤退吧"),
    ]
    assert [r["action"] for r in lone_s4] == ["joined_next"]
