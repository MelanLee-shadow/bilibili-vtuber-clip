"""A linked clip's step 3 (the playbook) hands step 4 the voiceprint chunks and never writes one line for two voices.

h1211-t2 backtest (维护者's 11-23 labels): the playbook path made no chunk file, so guest_identity lost its voiceprint
names and a mixed MOSS group painted every guest line one guest's name (897000: 40 lines 礼墨Sumi); and its lines held
two people's words (「OK。嗯，好。」, 「怎么办？可以暂停吗？」), 18 such lines against the batch path's 9.  A line is cut at
every sentence end and source-sentence boundary unless the voiceprint holds both sides to one speaker.
"""
from __future__ import annotations

import inspect
import json

import pytest

from agent_fakes import AgentCpa, answer_rows
from fakes import FakeRemote, make_ctx, with_cut_probe
from src.autoslice.manual_lane import playbook_step3 as pb, playbook_turns, step3_subtitles as step3, subtitle_track, variant_c
from src.autoslice.manual_lane.step3_doubts import decided_cues
from src.autoslice.manual_lane.step3_text_classes import merged_timing

HOST, G1, G2 = "主播甲", "嘉宾乙", "嘉宾丙"
CLASSES = [HOST, G1, G2]


def _session(participants=((HOST,), (G1,), (G2,))):
    return {"recording_date": "2020-01-01", "speaker_mode": "linked_collab", "enablement_evidence": "test",
            "participants": [list(p) for p in participants], "own_uploader_mids": [1]}


def _write_chunks(ctx, spans):
    """The voiceprint's chunk files: `spans` = [(start_s, end_s, class)], each one ~1.2 s chunk saying `class` at 0.97."""
    units, preds = [], []
    for i, (a, b, who) in enumerate(spans):
        units.append({"id": f"u{i}", "s": round(a * 1000), "e": round(b * 1000)})
        preds.append({"id": f"u{i}", "ok": True, "probs": {c: (0.97 if c == who else 0.015) for c in CLASSES}})
    folder = ctx.clip_dir / "speaker"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "chunks-units.json").write_text(json.dumps({"units": units}), encoding="utf-8")
    (folder / "chunks-pred.json").write_text(json.dumps({"classes": CLASSES, "predictions": preds}), encoding="utf-8")


def _cues(*items):
    return [{"id": i, "start_s": a, "end_s": b, "text": t} for i, (a, b, t) in enumerate(items, 1)]


def _rows(bcut, **final):
    out = []
    for c in bcut:
        text = final.get(f"c{c['id']}", c["text"])
        out.append({"id": f"d{c['id']:03d}", "cue_id": c["id"], "state": "ADOPT", "current": c["text"],
                    "final_text": text, "dropped": text == "", "confidence": "高", "affects_meaning": False})
    return out


# 「OK。」 is one guest's, 「嗯，好。」 the host's; the agent wrote both into the first line and dropped the second source sentence
SOURCE = _cues((18.7, 19.2, "OK"), (19.3, 19.9, "嗯好"))
MERGED = _rows(SOURCE, c1="OK。嗯，好。", c2="")
# the same shape with two sentences long enough for the voiceprint to be heard on
LONG = _cues((10.0, 12.0, "今天我们去公园玩"), (12.2, 14.4, "然后看到了小狗"))
LONG_MERGED = _rows(LONG, c1="今天我们去公园玩，然后看到了小狗。", c2="")


def _merged_line(source=SOURCE, rows=MERGED):
    return decided_cues(source, rows)[0]


def _lines(ctx, source=LONG, rows=LONG_MERGED):
    return [c["text"] for c in playbook_turns.splitter(ctx)(_merged_line(source, rows))]


def _ctx(tmp_path, session=None):
    return make_ctx(tmp_path, remote=FakeRemote(), cpa=AgentCpa([]), session=session or _session())


def test_the_merged_line_is_cut_where_the_voiceprint_hears_two_people(tmp_path):
    ctx = _ctx(tmp_path)
    _write_chunks(ctx, [(9.9, 12.1, G1), (12.1, 14.5, HOST)])
    lines = playbook_turns.splitter(ctx)(_merged_line(LONG, LONG_MERGED))
    assert [(c["text"], c["start_s"], c["end_s"]) for c in lines] == [("今天我们去公园玩，", 10.0, 12.0), ("然后看到了小狗。", 12.2, 14.4)]


def test_the_merged_line_stays_one_when_the_voiceprint_says_one_person_on_both_sides(tmp_path):
    ctx = _ctx(tmp_path)
    _write_chunks(ctx, [(9.9, 14.5, HOST)])
    assert _lines(ctx) == ["今天我们去公园玩，然后看到了小狗。"]


def test_no_voiceprint_is_no_evidence_of_one_person(tmp_path):
    assert _lines(_ctx(tmp_path)) == ["今天我们去公园玩，", "然后看到了小狗。"]        # no chunk files


def test_a_guest_the_classifier_has_no_class_for_is_no_evidence_either(tmp_path):
    ctx = _ctx(tmp_path, _session(((HOST,), (G1,), ("陌生人",))))
    _write_chunks(ctx, [(9.9, 14.5, HOST)])
    assert len(_lines(ctx)) == 2


def test_two_guests_the_voiceprint_tells_apart_are_two_lines_not_one_guest(tmp_path):
    ctx = _ctx(tmp_path)
    _write_chunks(ctx, [(9.9, 12.1, G1), (12.1, 14.5, G2)])
    assert len(_lines(ctx)) == 2


def test_a_side_the_chunks_hardly_cover_is_not_held_to_one_speaker(tmp_path):
    ctx = _ctx(tmp_path)
    _write_chunks(ctx, [(9.9, 12.1, HOST)])        # nothing is heard of the second sentence
    assert len(_lines(ctx)) == 2


def test_a_short_side_is_not_held_to_one_speaker_whatever_the_voiceprint_says(tmp_path):
    ctx = _ctx(tmp_path)
    _write_chunks(ctx, [(18.6, 20.0, HOST)])        # 「OK。」 0.5 s, 「嗯，好。」 0.6 s: one person to the voiceprint, two in the clip
    assert _lines(ctx, SOURCE, MERGED) == ["OK。", "嗯，好。"]


def test_a_clip_with_one_voice_is_left_alone(tmp_path):
    ctx = _ctx(tmp_path, _session(((HOST,),)))
    assert _lines(ctx, SOURCE, MERGED) == ["OK。嗯，好。"]


def test_a_sentence_end_inside_one_recogniser_cue_is_a_cut_too(tmp_path):
    """The recogniser ran two speakers into one cue; the agent kept both sentences in its line (no segments at all)."""
    cue = {"id": 14, "start_s": 28.52, "end_s": 30.16, "text": "怎么办？可以暂停吗？"}
    pieces = playbook_turns.splitter(_ctx(tmp_path))([cue])
    assert [c["text"] for c in pieces] == ["怎么办？", "可以暂停吗？"]
    assert pieces[0]["start_s"] == 28.52 and pieces[1]["end_s"] == 30.16 and pieces[0]["end_s"] == pieces[1]["start_s"]
    assert 28.52 < pieces[0]["end_s"] < 30.16


def test_a_long_run_the_voiceprint_holds_to_one_person_is_not_cut_at_its_sentence_ends(tmp_path):
    ctx = _ctx(tmp_path)
    _write_chunks(ctx, [(0.0, 6.0, HOST)])
    cue = {"id": 1, "start_s": 0.0, "end_s": 6.0, "text": "今天我们去公园玩。然后看到了小狗。特别可爱。"}
    assert len(playbook_turns.splitter(ctx)([cue])) == 1


def test_sentence_closers_stay_with_their_sentence_and_a_line_without_a_sentence_end_is_whole(tmp_path):
    ctx = _ctx(tmp_path)
    cue = {"id": 1, "start_s": 0.0, "end_s": 4.0, "text": "他说：「好。」然后走了。"}
    assert [c["text"] for c in playbook_turns.splitter(ctx)([cue])] == ["他说：「好。」", "然后走了。"]
    whole = {"id": 2, "start_s": 0.0, "end_s": 4.0, "text": "要不我们今天，我们今天先玩到这"}
    assert [c["text"] for c in playbook_turns.splitter(ctx)([whole])] == ["要不我们今天，我们今天先玩到这"]


def test_the_cut_keeps_every_character_and_each_piece_its_own_source_clock(tmp_path):
    source = _cues((0., 2., "今天我们去公园玩"), (3., 4., "然后看到了小狗"), (5., 7., "特别可爱"))
    final = _rows(source, c1="今天我们去公园玩，然后看到了小狗，特别可爱", c2="", c3="")
    line = decided_cues(source, final)[0]
    assert len(line) == 1 and len(line[0]["segments"]) == 3
    ctx = _ctx(tmp_path)
    _write_chunks(ctx, [(0., 4., HOST), (5., 7., G1)])           # the first two sentences are one person's
    pieces = playbook_turns.splitter(ctx)(line)
    assert [c["text"] for c in pieces] == ["今天我们去公园玩，然后看到了小狗，", "特别可爱"]
    assert [(c["start_s"], c["end_s"]) for c in pieces] == [(0., 4.), (5., 7.)]
    assert all(sum(s["chars"] for s in c["segments"]) == len([ch for ch in c["text"] if not ch.isspace()]) for c in pieces)
    assert merged_timing(source, final)[1]["segments"][0]["start_s"] == 0.


def test_jianying_acoustic_split_cuts_comma_joined_cue_unless_voiceprint_confirms_one_speaker(tmp_path):
    bcut = _cues((170.35, 172.68, "大意了怎么办"))
    jy = _cues((170.35, 171.95, "大意了"), (172.00, 172.68, "怎么办"))
    decided = [{"id": 1, "start_s": 170.35, "end_s": 172.68, "text": "大意了，怎么办"}]
    # Short second turn (0.68 s) / differing speakers: split at Jianying acoustic boundary (~171.975s)
    ctx_cut = _ctx(tmp_path / "cut")
    _write_chunks(ctx_cut, [(170.35, 171.95, G2), (171.95, 172.68, G1)])
    pieces = playbook_turns.splitter(ctx_cut, bcut, jy)(decided)
    assert [(p["text"], p["start_s"], p["end_s"]) for p in pieces] == [("大意了", 170.35, 171.975), ("怎么办", 171.975, 172.68)]
    # Two long same-speaker segments confirmed by voiceprint: stays one cue with original punctuation
    bcut_long = _cues((10.0, 13.0, "今天我们去公园玩看到一只小狗"))
    jy_long = _cues((10.0, 11.4, "今天我们去公园玩"), (11.5, 13.0, "看到一只小狗"))
    decided_long = [{"id": 1, "start_s": 10.0, "end_s": 13.0, "text": "今天我们去公园玩，看到一只小狗"}]
    ctx_same = _ctx(tmp_path / "same")
    _write_chunks(ctx_same, [(9.9, 13.1, HOST)])
    assert [p["text"] for p in playbook_turns.splitter(ctx_same, bcut_long, jy_long)(decided_long)] == ["今天我们去公园玩，看到一只小狗"]


def test_jianying_acoustic_split_snaps_sentence_end_cut_away_from_linear_char_midpoint(tmp_path):
    bcut = _cues((63.63, 65.89, "那是谁在抓我游戏还在动"))
    jy = _cues((63.63, 64.14, "那是谁在抓"), (64.15, 65.89, "我游戏还在动"))
    decided = [{"id": 1, "start_s": 63.63, "end_s": 65.89, "text": "那是谁在抓？我游戏还在动"}]
    pieces = playbook_turns.splitter(_ctx(tmp_path), bcut, jy)(decided)
    assert [(p["text"], p["start_s"], p["end_s"]) for p in pieces] == [("那是谁在抓", 63.63, 64.145), ("我游戏还在动", 64.145, 65.89)]


# ----- through step 3 -----------------------------------------------------------------------------------------------

def _step3_ctx(tmp_path, monkeypatch, rows):
    cpa = AgentCpa(rows)
    ctx = with_cut_probe(make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa, session=_session()))
    srt = "1\n00:00:18,700 --> 00:00:19,200\nOK\n\n2\n00:00:19,300 --> 00:00:19,900\n嗯好\n"
    for provider in ("bcut", "jianying"):
        path = ctx.clip_dir / f"asr/{provider}.srt"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(srt, encoding="utf-8")
    monkeypatch.setattr(pb, "upload_listen_tools", lambda *_a, **_k: None)
    monkeypatch.setattr(pb, "samples", lambda: 1)
    return ctx


def _merging_rows():
    return answer_rows([
        {"id": "d001", "state": "ADOPT", "final_text": "OK。嗯，好。", "confidence": "高", "affects_meaning": False},
        {"id": "d002", "state": "ADOPT", "final_text": "", "drop": True, "confidence": "高", "affects_meaning": False}])


@pytest.mark.usefixtures("linked_playbook_step3")
def test_step_3_makes_the_voiceprint_chunks_before_the_lines_are_laid_out_and_cuts_by_them(tmp_path, monkeypatch):
    ctx = _step3_ctx(tmp_path, monkeypatch, _merging_rows())
    asked = []

    def chunks(c, cues):
        asked.append([(x["start_s"], x["end_s"]) for x in cues])
        _write_chunks(c, [(18.6, 19.25, G1), (19.25, 20.0, HOST)])
        return {1: [{"s": 18600, "e": 19250, "host_prob": 0.015}, {"s": 19250, "e": 20000, "host_prob": 0.97}]}, ""

    monkeypatch.setattr(step3, "_speaker_chunks", chunks)
    out = step3._step3_body(ctx)
    assert out.ok, out.note
    assert asked == [[(18.7, 19.2), (19.3, 19.9)]]
    assert [b["text"] for b in subtitle_track.parse_blocks((ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8"))] \
        == ["OK。", "嗯，好。"]
    assert any(line.startswith("声纹分段（v8，约 1.2 秒一段）") and "句内像有两人的 1 句" in line for line in out.process)


@pytest.mark.usefixtures("linked_playbook_step3")
def test_a_failed_chunk_run_is_recorded_and_the_lines_still_never_join_two_voices(tmp_path, monkeypatch):
    ctx = _step3_ctx(tmp_path, monkeypatch, _merging_rows())
    monkeypatch.setattr(step3, "_speaker_chunks", lambda _c, _cues: ({}, "声纹分段失败（不影响本步）：rc=1"))
    out = step3._step3_body(ctx)
    assert out.ok, out.note
    assert [b["text"] for b in subtitle_track.parse_blocks((ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8"))] \
        == ["OK。", "嗯，好。"]
    assert any("声纹分段失败" in line for line in out.process)


def test_every_route_of_a_linked_clips_step_3_makes_the_voiceprint_chunks():
    """The class of the h1211 regression: a producer of step 3's output that leaves out a file a later step reads (here
    speaker/chunks-pred.json: step 4's per-chunk labels and guest_identity's voiceprint names) fails silently.  The routes
    that decide a linked clip's subtitles each ask for the chunk pass; a new route is added here or it does not ship."""
    for route in (step3._step3_body, step3._full_listening, variant_c._detect):
        assert "_speaker_chunks" in inspect.getsource(route), route.__qualname__
