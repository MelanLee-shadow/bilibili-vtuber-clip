"""Whether a sentence is one the channel owner edited is a property of the sentence: it goes with the sentence into the successor
clip made from a finished clip's subtitles (`trim` from his 删 marks, `revise`), through cutting, shifting in time and renumbering.
Where the predecessor cannot tell (no baseline: the whole push is his), the successor does not either.  A new import with a
baseline decides afresh.  Synthetic sentences; no ssh, ffmpeg, CPA or network."""

from __future__ import annotations

import pytest
from fakes import push_dir
from test_owner_cut_marks import MARKED, make_marked
from test_published_revision import _adapters_for, _published_clip
from test_trim_run import FINAL, X, Y, _text, final_of, run

from src.autoslice.manual_lane import owner_edits, review_owner, revise_run, subtitle_track, trim
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane.runner import Ctx
from src.autoslice.manual_lane.state import ClipState

KEPT = [k for k in range(1, 19) if k not in MARKED]           # the clip's own sentences, X's final.srt (X's import cues are the same)
EDITED_KS = (2, 9, 14)                                        # the sentences (by their number in the 18-cue clip) the owner edited
REVIEW_FIX = {"fixes": {"subtitles": [{"cue_id": n, "text": f"复审改{n}", "reason": "r"} for n in range(1, 16)]}}


def _with_baseline_import(ctx, edited_ks):
    """X's import as an owner push with a baseline: the import file holds X's sentences, `owner_edited` the ones he edited."""
    base = ctx.clip_dir / "import"
    (base / "final.srt").write_text(subtitle_track.format_blocks([FINAL[k - 1] for k in KEPT], labels=False), encoding="utf-8")
    ctx.state.data["imported"]["owner_edited"] = None if edited_ks is None else [KEPT.index(k) + 1 for k in edited_ks]
    ctx.state.save()


def _ctx_of(tmp_path, cid, like):
    state = ClipState.load(tmp_path / "state" / f"{cid}.json")
    return Ctx(state=state, session=state.data["session"], clip_dir=tmp_path / "clips" / cid,
               remote_dir=state.data["clip"]["remote_dir"], adapters=like.adapters)


def _with_track(ctx):
    """The successor of `revise` after its step 3: the verbatim import written as its final track."""
    assert si._step3_import(ctx, ctx.state.data["imported"]).ok
    return ctx


def _owner_texts(ctx):
    """The texts of the final cues the owner's authority covers in clip `ctx` (None: all of them)."""
    track = subtitle_track.read_track(ctx.clip_dir)
    mine = review_owner._owner_numbers(ctx, track)
    return None if mine is None else [subtitle_track.plain_text(track[n - 1]["text"]) for n in sorted(mine)]


# ----- trim from the owner's marks ---------------------------------------------------------------------------------------
def test_trim_keeps_which_sentences_the_owner_edited_and_the_times_moved_do_not_mix_them_up(tmp_path):
    ctx = make_marked(tmp_path)
    _with_baseline_import(ctx, EDITED_KS)
    assert owner_edits.owner_numbers(ctx.clip_dir / "import", ctx.state.data["imported"], final_of(tmp_path, X)) == {
        KEPT.index(k) + 1 for k in EDITED_KS}
    assert run(ctx)["status"] == "TRIMMED"
    ctx_y = _ctx_of(tmp_path, Y, ctx)
    final = final_of(tmp_path, Y)
    assert [c["text"] for c in final] == [_text(k) for k in KEPT]
    assert all(c["start_s"] < FINAL[k - 1]["start_s"] for c, k in zip(final, KEPT) if k > 6)       # the later sentences moved earlier
    assert ctx_y.state.data["imported"]["decided_by"] == "owner"
    assert ctx_y.state.data["imported"]["owner_edited"] == [KEPT.index(k) + 1 for k in EDITED_KS]
    assert _owner_texts(ctx_y) == [subtitle_track.plain_text(_text(k)) for k in EDITED_KS]          # his sentences, and only those


def test_the_review_of_the_successor_adopts_changes_to_untouched_sentences_and_only_objects_to_the_edited_ones(tmp_path):
    ctx = make_marked(tmp_path)
    _with_baseline_import(ctx, EDITED_KS)
    run(ctx)
    ctx_y = _ctx_of(tmp_path, Y, ctx)
    answer, dissent = review_owner.split(ctx_y, REVIEW_FIX, [])
    objected = [d["cue"] for d in dissent or []]
    assert [KEPT[n - 1] for n in objected] == list(EDITED_KS)                                      # recorded as objections, his writing stays
    adopted = [f["cue_id"] for f in answer["fixes"]["subtitles"]]
    assert adopted == [n for n in range(1, 16) if n not in objected]                               # the rest is adopted as for any clip


def test_a_predecessor_that_cannot_tell_which_sentences_were_edited_gives_a_successor_that_cannot_either(tmp_path):
    ctx = make_marked(tmp_path)                                    # an owner push without a baseline: owner_edited is not recorded as a list
    assert ctx.state.data["imported"].get("owner_edited") is None
    assert run(ctx)["status"] == "TRIMMED"
    ctx_y = _ctx_of(tmp_path, Y, ctx)
    assert ctx_y.state.data["imported"]["owner_edited"] is None and _owner_texts(ctx_y) is None
    answer, dissent = review_owner.split(ctx_y, REVIEW_FIX, [])
    assert len(dissent or []) == 15 and "subtitles" not in answer["fixes"]                         # every change is an objection, as now


def test_a_baseline_import_into_the_successor_decides_afresh(tmp_path):
    ctx = make_marked(tmp_path)
    _with_baseline_import(ctx, EDITED_KS)
    run(ctx)
    ctx_y = _ctx_of(tmp_path, Y, ctx)
    rows = [(c["start_s"], c["end_s"], "李豆沙", c["text"]) for c in final_of(tmp_path, Y)]
    push = push_dir(tmp_path / "again", ctx_y.state.data["clip"], rows)
    (push / "subs/baseline.srt").write_text(subtitle_track.format_blocks(
        [{**c, "text": "改前的话" if i == 4 else c["text"]} for i, c in enumerate(final_of(tmp_path, Y), 1)], labels=False), encoding="utf-8")
    rec = si.record_import(ctx_y.state, ctx_y.clip_dir, push, source="s", authority="U130", decided_by="owner")
    assert rec["owner_edited"] == [4]                                                              # the new push's baseline, not the carried list


# ----- the pure parts ----------------------------------------------------------------------------------------------------
def test_carried_follows_each_sentence_and_says_nothing_where_the_predecessor_did_not():
    assert owner_edits.carried([1, 2, 3, 4], {2, 4}) == [2, 4]
    assert owner_edits.carried([1, 3, 4], {3}) == [2]                          # sentence 2 was cut: the rest are renumbered
    assert owner_edits.carried([1, None, 4], {4}) == [2, 3]                    # a cue with no origin is not shown to be untouched
    assert owner_edits.carried([1, 2], None) is None and owner_edits.carried([1, 2], set()) == []


def test_kept_origin_names_the_final_cue_each_kept_row_is_whatever_was_cut_and_wherever_the_marks_sit():
    cues = [{"id": n, "start_s": 2.0 * n, "end_s": 2.0 * n + 1.0, "text": f"c{n}"} for n in range(1, 6)]
    marks = [{"id": 1, "start_s": 3.0, "end_s": 3.5, "text": "m"}]            # between final cues 1 and 2
    table, spans = trim.with_marks(cues, marks)
    assert [c["text"] for c in table] == ["c1", "m", "c2", "c3", "c4", "c5"] and spans == [(2, 2)]
    assert trim.kept_origin(cues, marks, spans) == [1, 2, 3, 4, 5]
    assert trim.kept_origin(cues, (), [(2, 3)]) == [1, 4, 5]                    # cutting real cues 2..3 renumbers the rest
    assert trim.kept_origin(cues, marks, [(2, 3)]) == [1, 3, 4, 5]               # ... a span of the table that holds a mark and a cue


# ----- revise ------------------------------------------------------------------------------------------------------------
THREE = [(0.0, 2.0, "甲乙丙丁"), (2.0, 4.0, "戊己庚辛"), (4.0, 6.0, "壬癸子丑")]


def _owner_x(tmp_path, monkeypatch, *, edited, final):
    """The published clip, its sentences the owner's: its import has THREE sentences (`edited` the numbers he edited, None:
    no baseline), its final track `final` (a review or normalisation may have split one)."""
    ctx, _scripts = _published_clip(tmp_path, monkeypatch)
    srt = subtitle_track.format_blocks([{"start_s": a, "end_s": b, "text": t} for a, b, t in final], labels=False)
    spk = subtitle_track.format_blocks([{"start_s": a, "end_s": b, "text": t, "speaker": "李豆沙"} for a, b, t in final], labels=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt, encoding="utf-8")
    (ctx.clip_dir / "speaker/speaker.srt").write_text(spk, encoding="utf-8")
    base = ctx.clip_dir / "import"
    base.mkdir()
    (base / "final.srt").write_text(subtitle_track.format_blocks([{"start_s": a, "end_s": b, "text": t} for a, b, t in THREE], labels=False),
                                    encoding="utf-8")
    ctx.state.data["imported"] = {"source": "owner-push", "from": "/p", "authority": "U1", "at": "t", "files": {}, "decided_by": "owner",
                                 "owner_edited": edited}
    ctx.state.save()
    return ctx


def test_revise_keeps_which_sentences_the_owner_edited_even_where_the_final_track_split_one(tmp_path, monkeypatch):
    split = [THREE[0], (2.0, 3.0, "戊己"), (3.0, 4.0, "庚辛"), THREE[2]]                # sentence 2 of the import is two final cues
    ctx = _owner_x(tmp_path, monkeypatch, edited=[2], final=split)
    assert _owner_texts(ctx) == ["戊己", "庚辛"]
    assert revise_run.revise_clip(task=tmp_path, cid="clip", reason="r", adapters_for=_adapters_for(ctx.adapters.remote)) == "clip_r2"
    ctx_y = _with_track(_ctx_of(tmp_path, "clip_r2", ctx))
    assert ctx_y.state.data["imported"]["decided_by"] == "owner" and ctx_y.state.data["imported"]["owner_edited"] == [2, 3]
    assert _owner_texts(ctx_y) == ["戊己", "庚辛"]
    answer, dissent = review_owner.split(ctx_y, {"fixes": {"subtitles": [{"cue_id": n, "text": f"改{n}", "reason": "r"} for n in (1, 2, 4)]}}, [])
    assert [d["cue"] for d in dissent or []] == [2] and [f["cue_id"] for f in answer["fixes"]["subtitles"]] == [1, 4]


def test_revise_of_a_clip_whose_owner_push_had_no_baseline_stays_all_his(tmp_path, monkeypatch):
    ctx = _owner_x(tmp_path, monkeypatch, edited=None, final=THREE)
    revise_run.revise_clip(task=tmp_path, cid="clip", reason="r", adapters_for=_adapters_for(ctx.adapters.remote))
    ctx_y = _with_track(_ctx_of(tmp_path, "clip_r2", ctx))
    assert ctx_y.state.data["imported"]["owner_edited"] is None and _owner_texts(ctx_y) is None


def test_revise_of_a_clip_that_is_not_owner_decided_records_no_edit_list(tmp_path, monkeypatch):
    ctx, _scripts = _published_clip(tmp_path, monkeypatch)
    ctx.state.data["imported"].pop("decided_by")
    ctx.state.save()
    revise_run.revise_clip(task=tmp_path, cid="clip", reason="r", adapters_for=_adapters_for(ctx.adapters.remote))
    rec = ClipState.load(tmp_path / "state/clip_r2.json").data["imported"]
    assert "decided_by" not in rec and "owner_edited" not in rec


@pytest.mark.parametrize("edited", [[], [1, 2, 3]])
def test_the_extremes_follow_too(tmp_path, monkeypatch, edited):
    ctx = _owner_x(tmp_path, monkeypatch, edited=edited, final=THREE)
    revise_run.revise_clip(task=tmp_path, cid="clip", reason="r", adapters_for=_adapters_for(ctx.adapters.remote))
    assert _owner_texts(_with_track(_ctx_of(tmp_path, "clip_r2", ctx))) == [t for i, (_a, _b, t) in enumerate(THREE, 1) if i in edited]



# ----- the owner's labels by name follow the sentences too (guest_identity.owner_lines; U467) ------------------------------
def _named(ctx, cues):
    """X's import brought his label of each sentence by name (speaker_label_page apply -> speaker/speakers.json)."""
    import json

    rows = [{"start_s": c["start_s"], "end_s": c["end_s"], "text": c["text"], "speaker": f"人{i}"} for i, c in enumerate(cues, 1)]
    path = ctx.clip_dir / "import" / "speakers.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    ctx.state.data["imported"]["files"]["speakers.json"] = str(path)
    ctx.state.save()
    return rows


def test_trim_moves_his_names_with_the_sentences_it_keeps(tmp_path):
    from src.autoslice.manual_lane import guest_identity

    ctx = make_marked(tmp_path)
    x_final = final_of(tmp_path, X)
    rows = _named(ctx, x_final)
    assert run(ctx)["status"] == "TRIMMED"
    ctx_y = _ctx_of(tmp_path, Y, ctx)
    y_rows = guest_identity.owner_rows(ctx_y)
    y_final = final_of(tmp_path, Y)
    assert [(r["start_s"], r["end_s"], r["text"]) for r in y_rows] == [(c["start_s"], c["end_s"], c["text"]) for c in y_final]
    by_text = {r["text"]: r["speaker"] for r in rows}
    assert [r["speaker"] for r in y_rows] == [by_text[c["text"]] for c in y_final]       # each kept sentence keeps his name


@pytest.mark.parametrize("fresh", [False, True])
def test_revise_carries_his_names_unless_the_speakers_are_redone(tmp_path, monkeypatch, fresh):
    from src.autoslice.manual_lane import guest_identity

    ctx = _owner_x(tmp_path, monkeypatch, edited=None, final=THREE)
    rows = _named(ctx, [{"start_s": a, "end_s": b, "text": t} for a, b, t in THREE])
    revise_run.revise_clip(task=tmp_path, cid="clip", reason="r", adapters_for=_adapters_for(ctx.adapters.remote), fresh_speakers=fresh)
    got = guest_identity.owner_rows(_ctx_of(tmp_path, "clip_r2", ctx))
    assert got == (None if fresh else rows)          # fresh speakers: step 4 decides them again, his old names do not ride along


# ----- who step 4 named each guest line follows the sentences too (guest_identity.carried_lines) ---------------------------
def _step4_named(ctx, cues):
    """X's step 4 named its guest lines (speaker/persons.json); the successor has no arrival or voiceprint of its own."""
    import json

    rows = [{"start_s": c["start_s"], "end_s": c["end_s"], "text": c["text"], "speaker": "连线", "person": f"人{i}"}
            for i, c in enumerate(cues, 1)]
    (ctx.clip_dir / "speaker").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "speaker/persons.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return rows


def _carried(ctx_y):
    import json

    path = ctx_y.state.data["imported"]["files"].get("guest_names.json")
    return None if path is None else json.loads(open(path, encoding="utf-8").read())


def test_trim_moves_the_guests_step_4_named_with_the_sentences_it_keeps(tmp_path):
    ctx = make_marked(tmp_path)
    rows = _step4_named(ctx, final_of(tmp_path, X))
    assert run(ctx)["status"] == "TRIMMED"
    y_rows, y_final = _carried(_ctx_of(tmp_path, Y, ctx)), final_of(tmp_path, Y)
    assert [(r["start_s"], r["end_s"], r["text"]) for r in y_rows] == [(c["start_s"], c["end_s"], c["text"]) for c in y_final]
    by_text = {r["text"]: r["person"] for r in rows}
    assert [r["speaker"] for r in y_rows] == [by_text[c["text"]] for c in y_final]


@pytest.mark.parametrize("fresh", [False, True])
def test_revise_carries_the_guests_step_4_named_unless_the_speakers_are_redone(tmp_path, monkeypatch, fresh):
    ctx, _scripts = _published_clip(tmp_path, monkeypatch)
    ctx.state.data["imported"].pop("decided_by")        # not his: only step 4's names, no speakers.json of his
    ctx.state.save()
    rows = _step4_named(ctx, subtitle_track.read_track(ctx.clip_dir))
    revise_run.revise_clip(task=tmp_path, cid="clip", reason="r", adapters_for=_adapters_for(ctx.adapters.remote), fresh_speakers=fresh)
    got = _carried(_ctx_of(tmp_path, "clip_r2", ctx))
    assert got == (None if fresh else [{"start_s": r["start_s"], "end_s": r["end_s"], "text": r["text"], "speaker": r["person"]}
                                        for r in rows])
