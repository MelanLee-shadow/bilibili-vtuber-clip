"""Step 9's review does not turn the host's lines into a guest's in a clip where presence found no one else.

presence.json (speaker/presence.json, step 4) is the one definition of "is anyone else speaking".  In a clip it judged HOST_ONLY,
the review's host -> guest speaker change is adopted only on evidence of a kind presence counts (STRONG, or a broadcast that
lined up with that very line); otherwise it is logged in the fix log and the line stays as step 4 left it.  Everything else is
as it was: clips with others present, imported clips with no presence.json, guest -> host changes, non-speaker fixes."""

from __future__ import annotations

import pytest
from test_review_once import _package, _review, _srt

from src.autoslice.manual_lane import guest_identity, presence, speaker_v8
from src.autoslice.manual_lane import stage_package as sp
from src.autoslice.manual_lane import subtitle_track

H, G = speaker_v8.HOST, speaker_v8.GUEST_LABEL
LINKED = {"recording_date": "2026-12-06", "participants": [[H], ["礼墨Sumi"]]}
LINES = [(0, 2, H, "我是礼墨，我在卡"), (3, 5, H, "我今天先玩到这"), (6, 8, G, "可以暂停吗？")]
SELF_ID = {"speaker": G, "evidence": "自称", "quote": "我是礼墨"}      # a speaker fix the review's own evidence rule accepts
ALONE = {"verdict": presence.HOST_ONLY, "nonhost_total_s": 0.68, "nonhost_longest_run_s": 0.68, "suspicious": True,
         "reverted": [], "note": "场内没有他人：这些句是主播的，机械改回，没问模型"}


def _ev(kind: str, start=None, end=None) -> dict:
    return {"kind": kind, "start_s": start, "end_s": end, "source": "test", "detail": kind}


def _clip(tmp_path, monkeypatch, verdict: dict | None, *, lines=LINES):
    final = _srt([(a, b, t) for a, b, _s, t in lines])
    speaker = _srt([(a, b, f"[{s}] {t}") for a, b, s, t in lines])
    ctx, _cpa, _ = _package(tmp_path, monkeypatch, _review(), final=final, doubts=[], speaker=speaker, session=LINKED)
    monkeypatch.setattr(guest_identity, "state_owner_rows", lambda state: [])
    if verdict is not None:
        presence.write(ctx.clip_dir, presence.Presence(**verdict))
    return ctx


def _verdict(kind: str = presence.HOST_ONLY, evidence=()) -> dict:
    return {**ALONE, "verdict": kind, "evidence": list(evidence)}


def _fix(cue: int, **answer):
    return {"fixes": {"speakers": [{"cue_id": cue, **(answer or SELF_ID)}]}}


def _labels(ctx):
    return [c.get("speaker") for c in subtitle_track.read_track(ctx.clip_dir)]


# ----- guards: fail on the base, where presence is never read here -----------------------------------------------------

def test_a_host_line_is_not_made_a_guest_line_where_presence_found_no_one_else(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, monkeypatch, _verdict())
    applied = sp.apply_fixes(ctx, _fix(1))
    assert applied["speakers"] == 0
    assert _labels(ctx) == [s for _a, _b, s, _t in LINES]                     # the line stays as step 4 settled it
    assert [(c.get("text")) for c in subtitle_track.read_track(ctx.clip_dir)][0] == LINES[0][3]
    log = [s for s in applied["skipped"] if "speaker/presence.json" in s]
    assert len(log) == 1 and "HOST_ONLY" in log[0] and "第 1 句" in log[0] and "没有他人在场的证据" in log[0]
    assert isinstance(applied["skipped"], list) and "cover" not in log[0]        # a log line, not a gate: the answer goes on


def test_a_broadcast_that_lined_up_with_another_line_is_no_evidence_for_this_one(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, monkeypatch, _verdict(evidence=[_ev(presence.BROADCAST, 6.0, 8.0)]))
    applied = sp.apply_fixes(ctx, _fix(1))
    assert applied["speakers"] == 0 and _labels(ctx)[0] == H
    assert any("speaker/presence.json" in s for s in applied["skipped"])


def test_only_the_refused_fix_is_refused_when_one_answer_carries_both(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, monkeypatch, _verdict(evidence=[_ev(presence.BROADCAST, 3.0, 5.0)]))
    applied = sp.apply_fixes(ctx, {"fixes": {"speakers": [{"cue_id": 1, **SELF_ID},
                                                          {"cue_id": 2, "speaker": G, "evidence": "自称", "quote": "我今天"}]}})
    assert applied["speakers"] == 1 and _labels(ctx)[:2] == [H, G]            # 2 lined up with the broadcast, 1 did not
    assert len([s for s in applied["skipped"] if "speaker/presence.json" in s]) == 1


def test_a_lone_sound_with_no_content_evidence_is_logged_with_the_presence_verdict(tmp_path, monkeypatch):
    lines = [*LINES, (9, 10, H, "嗯")]
    ctx = _clip(tmp_path, monkeypatch, _verdict(), lines=lines)       # the witness shape: a lone 「嗯」 someone would call a guest's
    applied = sp.apply_fixes(ctx, _fix(4, speaker=G, evidence="只能出自一方", quote="嗯"))
    assert applied["speakers"] == 0 and _labels(ctx)[3] == H
    assert len([s for s in applied["skipped"] if "speaker/presence.json" in s and "HOST_ONLY" in s]) == 1


# ----- the same change with evidence presence counts: adopted ----------------------------------------------------------

@pytest.mark.parametrize("kind", [presence.GUEST_KNOWN, presence.VIDEO_PLAYING, presence.VOICE_CLUSTER, presence.OWNER_LABEL])
def test_a_host_line_made_a_guest_line_on_presence_evidence_is_adopted(tmp_path, monkeypatch, kind):
    ctx = _clip(tmp_path, monkeypatch, _verdict(evidence=[_ev(kind)]))
    applied = sp.apply_fixes(ctx, _fix(1))
    assert applied["speakers"] == 1 and _labels(ctx) == [G, H, G]
    assert not [s for s in applied["skipped"] if "presence" in s]


def test_a_broadcast_lined_up_with_this_very_line_is_evidence(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, monkeypatch, _verdict(evidence=[_ev(presence.BROADCAST, 0.5, 1.5)]))
    assert sp.apply_fixes(ctx, _fix(1))["speakers"] == 1 and _labels(ctx)[0] == G


def test_weak_cluster_evidence_does_not_count(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, monkeypatch, _verdict(evidence=[_ev(presence.VOICE_CLUSTER_WEAK, 0.0, 9.0)]))
    assert sp.apply_fixes(ctx, _fix(1))["speakers"] == 0 and _labels(ctx)[0] == H


# ----- controls: what is as it was ------------------------------------------------------------------------------------

def test_where_others_are_present_the_change_is_adopted_as_before(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, monkeypatch, _verdict(presence.OTHERS_PRESENT, [_ev(presence.GUEST_KNOWN)]))
    assert sp.apply_fixes(ctx, _fix(1))["speakers"] == 1 and _labels(ctx)[0] == G


def test_an_others_present_verdict_without_evidence_is_not_judged_here(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, monkeypatch, _verdict(presence.OTHERS_PRESENT))
    assert sp.apply_fixes(ctx, _fix(1))["speakers"] == 1 and _labels(ctx)[0] == G


def test_an_imported_clip_without_presence_json_is_as_before(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, monkeypatch, None)
    assert not (ctx.clip_dir / presence.PATH).exists()
    applied = sp.apply_fixes(ctx, _fix(1))
    assert applied["speakers"] == 1 and _labels(ctx)[0] == G and not [s for s in applied["skipped"] if "presence" in s]


def test_a_guest_line_made_the_hosts_is_as_before_where_presence_found_no_one(tmp_path, monkeypatch):
    lines = [(a, b, s, "我是主播，可以暂停吗" if i == 2 else t) for i, (a, b, s, t) in enumerate(LINES)]
    ctx = _clip(tmp_path, monkeypatch, _verdict(), lines=lines)
    applied = sp.apply_fixes(ctx, _fix(3, speaker=H, evidence="自称", quote="我是主播"))
    assert applied["speakers"] == 1 and _labels(ctx)[2] == H and not [s for s in applied["skipped"] if "presence" in s]


def test_a_non_speaker_fix_is_applied_as_before_where_presence_found_no_one(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, monkeypatch, _verdict())
    applied = sp.apply_fixes(ctx, {"fixes": {"subtitles": [{"cue_id": 2, "text": "我今天先玩到这吧"}]}})
    assert applied["subtitles"] == 1 and applied["speakers"] == 0
    assert subtitle_track.read_track(ctx.clip_dir)[1]["text"] == "我今天先玩到这吧" and _labels(ctx) == [s for _a, _b, s, _t in LINES]
    assert not [s for s in applied["skipped"] if "presence" in s]


def test_a_text_edit_stays_when_its_speaker_change_is_refused(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, monkeypatch, _verdict())
    answer = {"fixes": {"subtitles": [{"cue_id": 1, "text": "我是礼墨，我在卡了"}], "speakers": [{"cue_id": 1, **SELF_ID}]}}
    applied = sp.apply_fixes(ctx, answer)
    track = subtitle_track.read_track(ctx.clip_dir)
    assert applied["speakers"] == 0 and track[0].get("speaker") == H and track[0]["text"] == "我是礼墨，我在卡了"
    assert any("speaker/presence.json" in s for s in applied["skipped"])


# ----- unlinked solo session with step-4 non-host cues (witness semantictalk_986580_1133680_12072100_m) ----------------

SOLO = {"recording_date": "2026-12-07", "participants": [[H]]}


def _solo_clip(tmp_path, monkeypatch, verdict: dict | None, *, lines):
    final = _srt([(a, b, t) for a, b, _s, t in lines])
    speaker = _srt([(a, b, f"[{s}] {t}") for a, b, s, t in lines])
    ctx, _cpa, _ = _package(tmp_path, monkeypatch, _review(), final=final, doubts=[], speaker=speaker, session=SOLO)
    monkeypatch.setattr(guest_identity, "state_owner_rows", lambda state: [])
    if verdict is not None:
        presence.write(ctx.clip_dir, presence.Presence(**verdict))
    return ctx


def test_unlinked_solo_clip_reverts_false_guest_cluster_line_to_host_and_exposes_speakers_in_prompt(tmp_path, monkeypatch):
    lines = [(0, 6, G, "捏麻麻滴是我的自尊"), (7, 11, H, "因为我每次唱这个歌"), (12, 16, H, "晚风吹动着竹林")]
    verdict = _verdict(presence.OTHERS_PRESENT, [_ev(presence.VOICE_CLUSTER, 0.13, 91.12)])
    ctx = _solo_clip(tmp_path, monkeypatch, verdict, lines=lines)
    prompt = sp.review_prompt(ctx)
    assert "[连线] 捏麻麻滴是我的自尊" in prompt and "单人场次，不查" not in prompt
    applied = sp.apply_fixes(ctx, _fix(1, speaker=H, evidence="只能出自一方", quote="捏麻麻滴是我的自尊"))
    assert applied["speakers"] == 1 and _labels(ctx) == [H, H, H]
    assert not any("单人场次或缺少完整说话人轨道" in s for s in applied["skipped"])


def test_unlinked_solo_played_media_refuses_new_guest_line_and_live_callin_allows_bidirectional_content_edits(tmp_path, monkeypatch):
    # PLAYED_MEDIA (non-live solo audio/video): refuses HOST -> GUEST; requires content evidence for GUEST -> HOST.
    media_lines = [(0, 6, G, "晚风吹动着竹林"), (7, 11, H, "我是李豆沙，刚刚放了首歌")]
    media_verdict = {**ALONE, "verdict": presence.OTHERS_PRESENT, "regime": "PLAYED_MEDIA",
                     "evidence": [_ev(presence.VIDEO_PLAYING, 0.0, 30.0)],
                     "segments": [{"index": 0, "start_s": 0.0, "end_s": 30.0, "regime": "PLAYED_MEDIA",
                                   "verdict": presence.OTHERS_PRESENT, "nonhost_total_s": 6.0,
                                   "nonhost_longest_run_s": 6.0, "suspicious": False, "reverted": []}]}
    ctx_media = _solo_clip(tmp_path / "media", monkeypatch, media_verdict, lines=media_lines)
    applied_media = sp.apply_fixes(ctx_media, {"fixes": {"speakers": [
        {"cue_id": 1, "speaker": H, "evidence": "只能出自一方", "quote": "晚风吹动着竹林"},
        {"cue_id": 2, "speaker": G, "evidence": "自称", "quote": "我是李豆沙"},
    ]}})
    assert applied_media["speakers"] == 0 and _labels(ctx_media) == [G, H]
    assert any("非连线声源" in s for s in applied_media["skipped"])

    # LIVE_CALLIN (verified viewer call-in cluster): symmetrically requires content evidence both ways and admits valid H -> G.
    callin_lines = [(0, 6, G, "晚风吹动着竹林"), (7, 11, H, "我是连麦水友，我来猜词")]
    callin_verdict = _verdict(presence.OTHERS_PRESENT, [_ev(presence.VOICE_CLUSTER, 0.0, 30.0)])
    ctx_callin = _solo_clip(tmp_path / "callin", monkeypatch, callin_verdict, lines=callin_lines)
    applied_callin = sp.apply_fixes(ctx_callin, {"fixes": {"speakers": [
        {"cue_id": 1, "speaker": H, "evidence": "只能出自一方", "quote": "晚风吹动着竹林"},
        {"cue_id": 2, "speaker": G, "evidence": "自称", "quote": "我是连麦水友"},
    ]}})
    assert applied_callin["speakers"] == 1 and _labels(ctx_callin) == [G, G]
    assert any("没有说话人说自己" in s for s in applied_callin["skipped"])


def test_unlinked_video_playing_clip_still_requires_content_evidence_to_change_guest_to_host(tmp_path, monkeypatch):
    lines = [(0, 5, G, "晚风吹动着竹林"), (6, 10, H, "这段视频太好笑了")]
    verdict = _verdict(presence.OTHERS_PRESENT, [_ev(presence.VIDEO_PLAYING, 0.0, 10.0)])
    ctx = _solo_clip(tmp_path, monkeypatch, verdict, lines=lines)
    applied = sp.apply_fixes(ctx, _fix(1, speaker=H, evidence="只能出自一方", quote="晚风吹动着竹林"))
    assert applied["speakers"] == 0 and _labels(ctx) == [G, H]
    assert any("没有说话人说自己" in s for s in applied["skipped"])


def test_uniform_host_solo_clip_keeps_solo_prompt_and_blocks_speaker_fixes(tmp_path, monkeypatch):
    lines = [(0, 4, H, "我是礼墨，我在模仿她说话"), (5, 8, H, "像不像？")]
    ctx = _solo_clip(tmp_path, monkeypatch, _verdict(), lines=lines)
    assert "2. 说话人：单人场次，不查。" in sp.review_prompt(ctx)
    applied = sp.apply_fixes(ctx, _fix(1, speaker=G, evidence="自称", quote="我是礼墨"))
    assert applied["speakers"] == 0 and _labels(ctx) == [H, H]
    assert any("单人场次或缺少完整说话人轨道" in s for s in applied["skipped"])
