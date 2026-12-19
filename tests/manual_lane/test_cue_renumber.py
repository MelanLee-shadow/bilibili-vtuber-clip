"""A record that names a sentence by its number goes on naming that sentence when a step leaves out, splits or joins
sentences (12-19 semantictalk_1578370_1685790_12081230_m: step 4 left out a lone 「嗯」 after step 3 had recorded 句47, and
step 8 then read 句47 of the new track).  One conversion in the writer (cue_renumber.follow), none in the readers.

Synthetic names and rows only; the sentences are cut by the real step 4 function (step4_presence.drop_contentless), the real
track writer and, for game_sound, the real step 3.
"""

from __future__ import annotations

import json

from test_entity_settle import ScriptCpa, step
from test_game_sound import CLIP_316670, _clip_ctx, _hearing, _step3_hears

from src.autoslice.manual_lane import entity_settle as es
from src.autoslice.manual_lane import game_sound as gs
from src.autoslice.manual_lane import step3_subtitles, step4_presence
from src.autoslice.manual_lane import subtitle_track as st

AMBIGUOUS = {"bindings": [{"id": "p001", "object": "o1", "also": ["o2"], "why": "两个人都说得通"},
                          {"id": "p002", "object": "o1", "also": ["o2"], "why": "两个人都说得通"}]}


def bindings(ctx):
    return [(b["id"], b["cue"], b["ordinal"]) for b in es.load(ctx.clip_dir)["bindings"]]


def test_a_lone_sound_left_out_before_a_pronoun_sentence_does_not_move_its_record(tmp_path):
    rows = ["谢谢你", "嗯", "他今天来了", "好的呀"]
    ctx, out = step(tmp_path, rows, ScriptCpa({"bindings": AMBIGUOUS["bindings"][:1]}))
    assert out.ok and bindings(ctx) == [("p001", 3, 1)]
    record = es.load(ctx.clip_dir)
    record["bindings"][0]["attested_harmless"] = True            # step 3's pre-burn challenge signed this sentence off
    es.save(ctx.clip_dir, record)
    assert es.unsettled(ctx) == ""
    assert step4_presence.drop_contentless(ctx)                   # step 4: the lone 「嗯」 is not subtitled
    assert [c["text"] for c in st.read_track(ctx.clip_dir)] == ["谢谢你", "他今天来了", "好的呀"]
    assert bindings(ctx) == [("p001", 2, 1)]                      # the record follows its sentence
    assert es.unsettled(ctx) == ""                                # and the sign-off still stands for it, not for 「好的呀」
    record = es.load(ctx.clip_dir)
    del record["bindings"][0]["attested_harmless"]
    es.save(ctx.clip_dir, record)
    assert "句2「他」" in es.unsettled(ctx)


def test_a_split_sentence_gives_each_pronoun_to_the_part_that_holds_it_and_a_review_entry_follows_its_sentence(tmp_path):
    rows = ["嗯", "谢谢你", "他说你好，她说再见", "他也来了"]
    ctx, out = step(tmp_path, rows, ScriptCpa({"bindings": [*AMBIGUOUS["bindings"], {"id": "p003", "object": "o1", "why": ""}]}))
    assert out.ok and bindings(ctx) == [("p001", 3, 1), ("p002", 3, 2), ("p003", 4, 1)]
    # step 9 rewrote 「她也来了」 and settled it (the entry is numbered as the track is then)
    record = es.load(ctx.clip_dir)
    settled = dict(record["bindings"][2], state="default", affects_meaning=False, sentence="她也来了")
    record["review"] = [{"cues": [4], "bindings": [settled], "questions": []}]
    es.save(ctx.clip_dir, record)
    track = st.read_track(ctx.clip_dir)
    a, b = track[2]["start_s"], track[2]["end_s"]
    mid = round((a + b) / 2, 3)
    parts = [{**track[2], "text": "他说你好，", "end_s": mid}, {**track[2], "text": "她说再见", "start_s": mid}]
    st.write_track(ctx.clip_dir, [track[0], track[1], *parts, track[3]], speakers=True)
    after = es.load(ctx.clip_dir)
    assert bindings(ctx) == [("p001", 3, 1), ("p002", 4, 1), ("p003", 5, 1)]
    assert [(c["binding"], c["cue"]) for c in after["changes"]] == [("p003", 5)]
    assert [(q["cue"], q["token"]) for q in after["questions"] if q["kind"] == "binding"] == [(3, "他"), (4, "她")]
    assert [(e["cues"], [b["cue"] for b in e["bindings"]]) for e in after["review"]] == [([5], [5])]
    # the two open pronouns still block, each at its own sentence; the one the review settled does not
    assert "句3「他」" in es.unsettled(ctx)
    assert [b["cue"] for b in es.active_bindings(after)] == [3, 4, 5]


def test_a_review_entry_and_the_records_of_a_read_aloud_follow_a_sentence_left_out_before_them(tmp_path):
    reading = "我还是接着嗑我和三文鱼的CP吧"
    rows = ["嗯", "谢谢你", reading, "他今天来了"]
    ctx, out = step(tmp_path, rows, ScriptCpa({"bindings": [{"id": "p001", "object": "o1", "also": ["o2"], "why": ""}]}))
    assert out.ok and bindings(ctx) == [("p001", 4, 1)]
    subs = ctx.clip_dir / "subs"
    (subs / "read_aloud_records.json").write_text(json.dumps([{"cue": 3, "record": reading, "dt_s": -2.5}]), encoding="utf-8")
    (subs / "read_aloud_copy.json").write_text(json.dumps([{"cue": 3, "at": 5, "written": "嗑", "record_has": "磕", "record": reading, "dt_s": -2.5}]),
                                               encoding="utf-8")
    assert step4_presence.drop_contentless(ctx)
    assert bindings(ctx) == [("p001", 3, 1)]
    assert json.loads((subs / "read_aloud_records.json").read_text(encoding="utf-8")) == [{"cue": 2, "record": reading, "dt_s": -2.5}]
    assert [(r["cue"], r["at"]) for r in json.loads((subs / "read_aloud_copy.json").read_text(encoding="utf-8"))] == [(2, 5)]
    assert "句3「他」" in es.unsettled(ctx)


def test_game_sound_taking_sentences_out_renumbers_the_records_that_came_before_it(tmp_path, monkeypatch):
    ctx = _clip_ctx(tmp_path, CLIP_316670)
    record = "哎这居然没中"        # step 3's read-aloud check recorded the 4th sentence
    (ctx.clip_dir / "subs/read_aloud_records.json").write_text(
        json.dumps([{"cue": 4, "record": record, "dt_s": round(40.0 - 51.16, 3)}]), encoding="utf-8")
    _asked, listen = _hearing()
    _step3_hears(monkeypatch, listen)
    assert step3_subtitles.step3_subtitles(ctx).ok
    assert [c["text"] for c in st.read_track(ctx.clip_dir)] == ["矿工也是很难当", "矿工也是很难当", "哎这居然没中", "冲冲冲"]
    assert json.loads((ctx.clip_dir / "subs/read_aloud_records.json").read_text(encoding="utf-8"))[0]["cue"] == 3
    verdicts = json.loads((ctx.clip_dir / gs.REPORT).read_text(encoding="utf-8"))
    assert [(v["cue"], v["line_s"]) for v in verdicts] == [(None, [47.3, 48.22]), (None, [54.68, 55.76])]      # where the game spoke stays
