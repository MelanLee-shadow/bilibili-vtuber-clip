"""Speaker votes (2010-06-10, the 426670 single-person clip): beside the cluster label the other routes vote, and v8
inside its two-person mid band casts no vote (by its own note it is a coin toss).  The label route (MOSS) that v8
(outside the mid band) and MAI both oppose does not keep the label: replayed on 维护者's labelled sentences the two
routes were right on 58 of those 66 and MOSS on 8 (effect.md), so the label is theirs without a CPA reading.  The CPA
is told who each route judged, never which side the label's route leans to.  Synthetic cues on the ordinary entry
(step4_speaker._speaker_clusters): MOSS names cluster S2 the guest (cosine to the host voiceprint 0.31, S1 0.68) and
hears it on the first two cues; MAI and v8 hear the host on all three."""

from __future__ import annotations

import json

from fakes import FakeRemote, make_ctx

from src.autoslice.manual_lane import speaker_v8 as sv
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.layout import layout

H, G = sv.HOST, sv.GUEST_LABEL
CUES = [(0, 3000), (3000, 6000), (6000, 9000)]
TEXTS = ["谢谢我听说送的SC", "小李姐姐一直要我交姐姐费", "只好把流浪小狗都抢了"]


def _run(tmp_path, mid, answers):
    asked = []

    class Cpa:
        def ask(self, *, call_id, prompt_text, model, effort, remote_dir, tries=None, max_output_tokens=None):
            asked.append(prompt_text)
            return {"call_id": call_id, "model": model, "effort": effort, "rc": 0, "elapsed_s": 0.1,
                    "response_text": json.dumps(answers, ensure_ascii=False), "stderr_tail": ""}

    def script(name, body, remote):
        if name == "s4-moss-voiceprint":
            remote.files[f"{layout().speaker_v8_root}/clip-moss/out/centroids.json"] = json.dumps(
                {"S1": {"n": 4, "dur_ms": 8000, "cos": 0.68}, "S2": {"n": 3, "dur_ms": 7000, "cos": 0.31}}).encode()
            return RemoteResult(0, "CLUSTER_COS_DONE\n", "")
        return RemoteResult(0, "", "")

    ctx = make_ctx(tmp_path, remote=FakeRemote(on_script=script), cpa=Cpa())
    (ctx.clip_dir / "witness").mkdir(parents=True)
    for name, segs in (("moss", [(0, 6000, "S2"), (6000, 9000, "S1")]), ("mai", [(0, 9000, "M1")])):
        (ctx.clip_dir / f"witness/{name}.json").write_text(json.dumps({"status": "OK", "segments": [
            {"start_ms": a, "end_ms": b, "speaker": s, "text": "x"} for a, b, s in segs]}), encoding="utf-8")
    v8 = [{"start_ms": a, "end_ms": b, "speaker": H, "conf": 0.84, "units": 3, "host_prob": 0.84, "v8_mid": mid[i]}
          for i, (a, b) in enumerate(CUES)]
    rows, _, _ = si._speaker_clusters(ctx, [{"text": t} for t in TEXTS], [{"start_ms": a, "end_ms": b} for a, b in CUES], v8)
    return rows, asked


def test_v8_in_its_mid_band_is_no_vote_so_moss_against_mai_ties_and_the_context_decides(tmp_path):
    rows, asked = _run(tmp_path, ["tie", "", ""], [{"n": 1, "speaker": H, "evidence": "语境", "reason": "致谢 SC"}])
    assert [r["label_from"] for r in rows] == ["moss", "v8", "moss"] and rows[0]["clusters"] == {"moss": G, "mai": H}
    before = dict(rows[0], speaker=rows[0]["speaker_acoustic"])                         # the fused row, before the reading
    assert sv.acoustic_votes(before) == [G, H] and sv.acoustic_tie(before)             # old code: [G, H, H], no tie
    assert rows[0]["speaker"] == H and rows[0]["speaker_how"] == "打平，按语境"          # old: refused, stays 连线
    assert "1「谢谢我听说送的SC」" in asked[0] and "声音证据打平，可以按语境选一方" in asked[0]
    assert "2「小李姐姐" not in asked[0]                                                 # cue 2 is settled by the two routes


def test_moss_label_outvoted_by_v8_outside_the_mid_band_and_mai_goes_to_their_side_without_the_cpa(tmp_path):
    # the 426670 cues 1-2 with v8 at 0.84 on both: MOSS 连线 against v8 and MAI 李豆沙.  Old code kept 连线 on both (低)
    # and asked the CPA, whose 「声音证据倾向连线」 was the label route's own lean.
    rows, asked = _run(tmp_path, ["", "", ""], [])
    assert asked == []                                                                  # old: one CPA reading of cues 1-2
    assert [r["speaker"] for r in rows] == [H, H, H] and [r["speaker_confidence"] for r in rows] == ["高"] * 3
    assert [r.get("outvoted") for r in rows] == ["moss", "moss", None]
    assert [r["label_from"] for r in rows] == ["v8", "v8", "moss"]                       # cue 3: MOSS and the others agree
    assert rows[0]["clusters"] == {"moss": G, "mai": H} and rows[0]["v8_speaker"] == H     # the tally stays on the row
    assert sv.acoustic_votes(rows[0]) == [H, G, H] and not sv.acoustic_tie(rows[0])


def _fused(label, v8, mai, mid=""):
    """sv.fuse on one cue: MOSS names `label`, v8 says `v8` (its mid band `mid`), MAI says `mai` (None: it has no cluster)."""
    cue = {"speaker": label, "spans": False, "ms": {label: 3000}}
    engines = {"moss": [cue], "mai": [None if mai is None else {"speaker": mai, "spans": False, "ms": {mai: 3000}}]}
    decided = [{"start_ms": 0, "end_ms": 3000, "speaker": v8, "conf": 0.8, "units": 3, "host_prob": 0.8, "v8_mid": mid}]
    return sv.fuse(decided, engines)[0]


def test_two_route_override_needs_both_routes_outside_the_mid_band_against_the_label():
    won = _fused(G, H, H)
    assert (won["speaker"], won["label_from"], won["outvoted"], won["speaker_confidence"]) == (H, "v8", "moss", "高")
    # controls, old and new alike: MAI sides with MOSS (2 to 1 for the label), v8 is in its mid band, MAI has no cluster
    for row in (_fused(G, H, G), _fused(G, H, H, mid="tie"), _fused(G, H, None)):
        assert row["speaker"] == G and row["label_from"] == "moss" and "outvoted" not in row and row["speaker_confidence"] == "低"
    assert _fused(H, G, G)["speaker"] == G                                              # the host label is outvoted the same way
    assert _fused(G, G, H)["speaker"] == G and _fused(G, G, G)["speaker_confidence"] == "高"   # nobody against the label


def test_the_cpa_is_told_each_routes_judgement_not_the_label_routes_lean(tmp_path):
    rows, asked = _run(tmp_path, ["tie", "", ""], [{"n": 1, "speaker": H, "evidence": "无", "reason": "x"}])
    assert "各路声音：MOSS 簇判连线，MAI 簇判李豆沙；v8 的主播概率落在两人中间带，不算一票。声音证据打平" in asked[0]
    assert sv.vote_note(rows[1]) == "各路声音：v8 判李豆沙，MOSS 簇判连线，MAI 簇判李豆沙。声音证据按票数 2 比 1，多数判李豆沙，只有明确的内容证据才能改整句的说话人"
    assert "倾向" not in asked[0]
