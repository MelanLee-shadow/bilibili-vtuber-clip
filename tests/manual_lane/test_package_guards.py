"""The guards at the start of step 8: speech with no subtitle (SPEECH_WITHOUT_SUBTITLES), a sealed package that went online
and must not be deleted (PUBLISHED_PACKAGE_PROTECTED), and sound under every subtitle of the finished clip
(AUDIO_SILENT_UNDER_SUBTITLE; the remote only reports the clip's silences, the fake remote says which).  The finished-media lane is the recorder of test_fmr_calls; the
registry is a fake."""

from __future__ import annotations

import json

import pytest
from fakes import ACCEPTED_JUDGE, quality_fail
from test_fmr_calls import Recorder, _patch, _prepared

from src.autoslice.manual_lane import package_guards, title_acceptance, title_authority, title_history
from src.autoslice.manual_lane import stage_package as sp
from src.autoslice.manual_lane.adapters import RemoteResult


def _srt(rows):
    return "".join(f"{i}\n{_ts(a)} --> {_ts(b)}\n{t}\n\n" for i, (a, b, t) in enumerate(rows, 1))


def _ts(seconds):
    ms = round(seconds * 1000)
    return f"{ms // 3_600_000:02d}:{ms // 60_000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def _clip(tmp_path, final, dictation):
    ctx, _cpa = _prepared(tmp_path)
    (ctx.clip_dir / "subs/final.srt").write_text(_srt(final), encoding="utf-8")
    if dictation is None:
        (ctx.clip_dir / "asr/bcut.srt").unlink()
    else:
        (ctx.clip_dir / "asr/bcut.srt").write_text(_srt(dictation), encoding="utf-8")
    return ctx


FINAL = [(0.0, 2.0, "第一句"), (7.0, 9.0, "第二句")]            # a 5 s gap, 2.0 to 7.0


# ----- D1 ---------------------------------------------------------------------------------------------------------------
def test_speech_in_a_gap_of_three_seconds_or_more_fails_step_8_and_lists_the_stretch_and_its_words(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, FINAL, [(0.0, 2.0, "第一句"), (3.0, 5.5, "这里还有人在说话"), (7.0, 9.0, "第二句")])
    rec = Recorder()
    _patch(monkeypatch, rec)
    out = sp.step8_package(ctx)
    assert not out.ok and out.reason == "SPEECH_WITHOUT_SUBTITLES"
    assert "2.0-7.0s" in out.note and "这里还有人在说话" in out.note
    assert rec.calls == [] and not (ctx.clip_dir / "pkg/final.mp4").exists()            # nothing built


def test_every_stretch_is_listed(tmp_path, monkeypatch):
    final = FINAL + [(14.0, 16.0, "第三句")]
    ctx = _clip(tmp_path, final, [(3.0, 5.5, "第一段没有字幕"), (10.0, 12.0, "第二段也没有字幕")])
    _patch(monkeypatch, Recorder())
    out = sp.step8_package(ctx)
    assert out.reason == "SPEECH_WITHOUT_SUBTITLES" and "共 2 段" in out.note
    assert "2.0-7.0s" in out.note and "9.0-14.0s" in out.note and "第二段也没有字幕" in out.note


def test_a_stretch_the_subtitle_step_was_asked_about_and_left_without_a_line_does_not_stop_the_step(tmp_path, monkeypatch):
    # sung lyrics of an existing song are not subtitled (R9): the agent was shown this very stretch and kept it empty
    final = FINAL + [(14.0, 16.0, "第三句")]
    ctx = _clip(tmp_path, final, [(3.0, 5.5, "马达哒哒哒哒有南达"), (10.0, 12.0, "这一段没有人决定过")])
    package_guards.record_decided(ctx.clip_dir, [{"start_s": 2.0, "end_s": 7.0, "text": "马达哒哒哒哒有南达"}],
                                  [{"start_s": 2.0, "end_s": 7.0, "text": "马达哒哒哒哒有南达"}])
    _patch(monkeypatch, Recorder())
    out = sp.step8_package(ctx)
    assert out.reason == "SPEECH_WITHOUT_SUBTITLES" and "共 1 段" in out.note and "9.0-14.0s" in out.note     # the other one still stops it
    package_guards.record_decided(ctx.clip_dir, [], [])                 # the subtitles were made again and leave no such stretch
    assert not (ctx.clip_dir / package_guards.DECIDED_FILE).exists()


def test_lines_the_owner_decided_to_leave_unsubtitled_do_not_stop_step_8_and_other_speech_still_does(tmp_path, monkeypatch):
    # 11-24 (U469): his labels said 系统音 for the English MVP call; the import dropped it and step 8 stopped on the gap
    from src.autoslice.manual_lane import step_import

    final = FINAL + [(14.0, 16.0, "第三句"), (21.0, 23.0, "第四句")]
    ctx = _clip(tmp_path, final, [(3.0, 5.5, "Ladies and gentlemen MVP"), (10.0, 12.0, "这一段没有人决定过"),
                                  (16.5, 17.5, "Nine eight seven"), (18.5, 20.5, "我还在这里说话呢")])
    push = tmp_path / "push"
    push.mkdir()
    (push / "not_subtitled.json").write_text(json.dumps([
        {"start_s": 3.0, "end_s": 5.5, "text": "Ladies and gentlemen MVP", "reason": "是系统音"},
        {"start_s": 16.5, "end_s": 17.5, "text": "Nine eight seven", "reason": "系统倒数"}], ensure_ascii=False), encoding="utf-8")
    assert "不采用" in step_import._owner_not_subtitled(ctx, {"source": "x"}, push)[0]        # not the owner's: not taken
    assert not (ctx.clip_dir / package_guards.DECIDED_FILE).exists()
    said = step_import._owner_not_subtitled(ctx, {"source": "x", "decided_by": "owner"}, push)
    assert "对上有声无字幕检查的 1 段" in said[0]           # 16-21 also holds speech he did not decide on: not decided
    _patch(monkeypatch, Recorder())
    out = sp.step8_package(ctx)
    assert out.reason == "SPEECH_WITHOUT_SUBTITLES" and "共 2 段" in out.note and "2.0-7.0s" not in out.note
    assert "9.0-14.0s" in out.note and "16.0-21.0s" in out.note
    kept = json.loads((ctx.clip_dir / package_guards.DECIDED_FILE).read_text(encoding="utf-8"))
    assert kept[0]["reason"].startswith("频道主决定不出字幕：是系统音")


def test_laughter_and_fillers_in_the_gap_do_not_stop_the_step(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, FINAL, [(3.0, 4.0, "哈哈哈哈（笑）"), (4.0, 5.0, "嗯，啊……"), (5.0, 6.0, "呃哦")])
    _patch(monkeypatch, Recorder())
    out = sp.step8_package(ctx)
    assert out.ok, out.note


def test_a_gap_under_three_seconds_does_not_stop_the_step(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, [(0.0, 2.0, "第一句"), (4.9, 6.0, "第二句")], [(2.1, 4.8, "这里有一整句的话")])
    _patch(monkeypatch, Recorder())
    assert sp.step8_package(ctx).ok


def test_speech_before_the_first_and_after_the_last_subtitle_is_not_looked_at(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, FINAL, [(0.0, 1.9, "片头有一些话说在前面"), (9.5, 14.0, "片尾也有一些话说在后面")])
    _patch(monkeypatch, Recorder())
    assert sp.step8_package(ctx).ok


def test_dictation_that_is_not_whole_inside_the_gap_and_less_than_four_spoken_characters_do_not_count():
    final = [{"start_s": 0.0, "end_s": 2.0, "text": "a"}, {"start_s": 7.0, "end_s": 9.0, "text": "b"}]
    crossing = [{"start_s": 1.5, "end_s": 4.0, "text": "这句压着前一句的尾巴"}]
    short = [{"start_s": 3.0, "end_s": 4.0, "text": "好的，嗯"}, {"start_s": 5.0, "end_s": 6.0, "text": "对啊"}]
    assert package_guards.gaps_with_speech(final, crossing) == [] and package_guards.gaps_with_speech(final, short) == []
    both = [{"start_s": 3.0, "end_s": 4.0, "text": "好的啊"}, {"start_s": 5.0, "end_s": 6.0, "text": "对吧"}]      # 好的 + 对吧: 4 spoken characters in all
    assert [(g["start_s"], g["end_s"]) for g in package_guards.gaps_with_speech(final, both)] == [(2.0, 7.0)]


def test_no_dictation_and_nothing_to_inherit_stops_step_8_instead_of_skipping_the_check(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, FINAL, None)
    _patch(monkeypatch, Recorder())
    out = sp.step8_package(ctx)
    assert not out.ok and out.reason == "SPEECH_CHECK_INPUT_MISSING" and "做不了有声无字幕检查" in out.note


# A trim (0_290910_trim and 14 others): its subtitles are imported, no ASR runs on it, and step 8 skipped the
# check.  Origin x starts at 4 s of the recording; the trim keeps x's 0-20 s and 26-76 s and its cut starts 10 s into the
# joined file, so x's t lands at t - 10 (first piece) or t - 16 (second); x's 21-25 s were cut out.
def _trim(tmp_path, dictation, decided=None):
    ctx = _clip(tmp_path, FINAL, None)
    pieces = [{"index": n, "segment": 1, "recording": "rec.flv", "start_cue": 0, "end_cue": 0, "why": "",
               "source_start_ms": a, "source_end_ms": b, "measured_ms": d - c, "compiled_start_ms": c, "compiled_end_ms": d}
              for n, (a, b, c, d) in enumerate([(4000, 24000, 0, 20000), (30000, 80000, 20000, 70000)])]
    (ctx.clip_dir / "compilation.json").write_text(json.dumps(
        {"schema": "manual-lane.compilation.v1", "cid": "clip", "theme": "", "hook": "", "reason": "",
         "virtual_source": "compilation-clip.flv", "virtual_path": "/r/sources/compilation-clip.flv", "duration_ms": 70000,
         "recordings": [{"segment": 1, "name": "rec.flv", "path": "/r/rec.flv", "bcut_srt": "/r/rec.srt",
                         "bcut_source_zero_ms": 0}],
         "kind": "trim", "origin": {"cid": "x", "removed": [[3, 3]]}, "pieces": pieces}), encoding="utf-8")
    task = ctx.clip_dir.parent.parent
    (task / "state/x.json").write_text(json.dumps({"clip": {"cid": "x", "start_ms": 4000, "end_ms": 80000}}), encoding="utf-8")
    if dictation is not None:
        (task / "clips/x/asr").mkdir(parents=True)
        (task / "clips/x/asr/bcut.srt").write_text(_srt(dictation), encoding="utf-8")
    if decided is not None:
        (task / "clips/x/subs").mkdir(parents=True)
        (task / "clips/x/subs/unsubtitled.json").write_text(json.dumps(decided, ensure_ascii=False), encoding="utf-8")
    return ctx


def test_a_trim_holds_its_subtitles_against_the_dictation_of_the_clip_it_was_cut_from(tmp_path, monkeypatch):
    ctx = _trim(tmp_path, [(10.0, 12.0, "第一句"), (13.0, 15.5, "这里还有人在说话"), (21.0, 25.0, "被剪掉的这段话"),
                           (33.0, 35.0, "第二句")])
    _patch(monkeypatch, Recorder())
    out = sp.step8_package(ctx)
    assert not out.ok and out.reason == "SPEECH_WITHOUT_SUBTITLES"
    assert "2.0-7.0s「这里还有人在说话」" in out.note and "被剪掉" not in out.note


def test_a_trim_whose_kept_gaps_hold_no_speech_passes_and_process_names_the_inherited_dictation(tmp_path, monkeypatch):
    ctx = _trim(tmp_path, [(10.0, 12.0, "第一句"), (21.0, 25.0, "被剪掉的这段话"), (33.0, 35.0, "第二句")])
    _patch(monkeypatch, Recorder())
    out = sp.step8_package(ctx)
    assert out.ok and any("用原片 x 的识别稿按保留区间映射（2 句）" in line for line in out.process)
    got = package_guards.inherited(ctx.clip_dir, ctx.state.data["clip"])
    assert [(c["start_s"], c["end_s"]) for c in got.dictation] == [(0.0, 2.0), (17.0, 19.0)]


def test_a_stretch_the_origin_decided_to_leave_without_a_line_goes_with_the_trim(tmp_path, monkeypatch):
    ctx = _trim(tmp_path, [(10.0, 12.0, "第一句"), (13.0, 15.5, "啦啦啦啦啦啦"), (33.0, 35.0, "第二句")],
                decided=[{"start_s": 12.0, "end_s": 17.0, "text": "啦啦啦啦啦啦", "reason": "唱歌"}])
    _patch(monkeypatch, Recorder())
    out = sp.step8_package(ctx)
    assert out.ok and any("原片已决定不出字幕的 1 段同样映射" in line for line in out.process)


def test_a_trim_whose_origin_has_no_dictation_stops_step_8_naming_the_missing_file(tmp_path, monkeypatch):
    ctx = _trim(tmp_path, None)
    _patch(monkeypatch, Recorder())
    out = sp.step8_package(ctx)
    assert not out.ok and out.reason == "SPEECH_CHECK_INPUT_MISSING" and "clips/x/asr/bcut.srt" in out.note


def test_with_a_dictation_file_process_has_no_such_line(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, FINAL, [(0.0, 2.0, "第一句")])
    _patch(monkeypatch, Recorder())
    out = sp.step8_package(ctx)
    assert out.ok and not any("未做有声无字幕检查" in line for line in out.process)


# ----- D2 ---------------------------------------------------------------------------------------------------------------
def _old_package(ctx, *, sealed):
    old = sp.package_dir(ctx)
    old.mkdir(parents=True, exist_ok=True)
    (old / "marker").write_text("first publication evidence", encoding="utf-8")
    if sealed:
        (old / "review_manifest.json").write_text("{}", encoding="utf-8")
    return old


def _registry(monkeypatch, *rows):
    monkeypatch.setattr(title_history, "load_publication_registry", lambda: {"entries": list(rows)})


PUBLISHED = {"candidate_id": "fm-20261024-clip", "status": "published", "bvid": "BV1"}


@pytest.mark.parametrize("candidate", ["fm-20261024-clip", "clip"])
def test_a_sealed_package_of_a_published_manuscript_is_not_deleted_and_step_8_fails(tmp_path, monkeypatch, candidate):
    ctx, _ = _prepared(tmp_path)
    old = _old_package(ctx, sealed=True)
    _registry(monkeypatch, {**PUBLISHED, "candidate_id": candidate})
    rec = Recorder()
    _patch(monkeypatch, rec)
    out = sp.step8_package(ctx)
    assert not out.ok and out.reason == "PUBLISHED_PACKAGE_PROTECTED" and "已发布的包不许覆盖" in out.note and "`revise` 建后继片" in out.note
    assert (old / "marker").read_text(encoding="utf-8") == "first publication evidence" and (old / "review_manifest.json").is_file()
    assert rec.calls == []


def test_a_sealed_package_that_is_not_published_is_rebuilt_as_before(tmp_path, monkeypatch):
    ctx, _ = _prepared(tmp_path)
    old = _old_package(ctx, sealed=True)
    _registry(monkeypatch, {**PUBLISHED, "status": "hold_pending_review"}, {**PUBLISHED, "candidate_id": "fm-20261024-clip2", "bvid": "B2"})
    rec = Recorder()
    _patch(monkeypatch, rec)
    assert sp.step8_package(ctx).ok
    assert [c[0] for c in rec.calls] == ["init", "check"] and not (old / "marker").exists()


def test_an_unsealed_package_of_a_published_manuscript_is_rebuilt_as_before(tmp_path, monkeypatch):
    ctx, _ = _prepared(tmp_path)
    old = _old_package(ctx, sealed=False)
    _registry(monkeypatch, PUBLISHED)
    rec = Recorder()
    _patch(monkeypatch, rec)
    assert sp.step8_package(ctx).ok and not (old / "marker").exists()


@pytest.mark.parametrize("error", [PermissionError("root only"), OSError("gone"), ValueError("PUBLICATION_REGISTRY_SCHEMA_INVALID")])
def test_a_registry_that_cannot_be_read_stops_step_8_and_leaves_the_sealed_package(tmp_path, monkeypatch, error):
    ctx, _ = _prepared(tmp_path)
    old = _old_package(ctx, sealed=True)

    def unreadable():
        raise error

    monkeypatch.setattr(title_history, "load_publication_registry", unreadable)
    rec = Recorder()
    _patch(monkeypatch, rec)
    out = sp.step8_package(ctx)
    assert not out.ok and out.reason == "PUBLISHED_PACKAGE_PROTECTED" and "读不到出版登记" in out.note
    assert (old / "marker").is_file() and rec.calls == []


def test_a_registry_that_is_never_asked_when_there_is_no_sealed_package(tmp_path, monkeypatch):
    ctx, _ = _prepared(tmp_path)
    monkeypatch.setattr(title_history, "load_publication_registry", lambda: pytest.fail("the registry was read"))
    _patch(monkeypatch, Recorder())
    assert sp.step8_package(ctx).ok
    _old_package(ctx, sealed=False)
    assert sp.step8_package(ctx).ok


def test_a_successors_sealed_package_is_not_protected_by_the_originals_publication_alone(tmp_path, monkeypatch):
    """The successor's package carries the manuscript's name but is its own: published manuscript is not enough.  A registry that
    names the manuscript published yet no receipt chain to say which packages went online is "cannot tell": refused, not let through
    (which packages count as online: test_package_used_online.py)."""
    ctx, _ = _prepared(tmp_path)
    ctx.state.data["clip"]["cid"] = "clip_trim"
    old = _old_package(ctx, sealed=True)
    assert old.name == "fm-20261024-clip"
    _registry(monkeypatch, PUBLISHED)
    _patch(monkeypatch, Recorder())
    out = sp.step8_package(ctx)
    assert out.reason == "PUBLISHED_PACKAGE_PROTECTED" and "无法判定" in out.note and (old / "marker").is_file()


def _through_the_media_host(tmp_path, monkeypatch, answer):
    """The registry is root-only here: the check goes through the media host's projection (as the title history does)."""
    ctx, _ = _prepared(tmp_path)
    old = _old_package(ctx, sealed=True)
    monkeypatch.setattr(title_history, "load_publication_registry", lambda: (_ for _ in ()).throw(PermissionError("root-only")))
    seen = []

    def script(name, body, remote):
        seen.append((name, json.loads(remote.files[f"{ctx.remote_dir}/title/history_request.json"])))
        return answer

    ctx.adapters.remote.on_script = lambda name, body, remote: script(name, body, remote) if name == "s8-published-status" else RemoteResult(0, "", "")
    _patch(monkeypatch, Recorder())
    return ctx, old, seen


def test_a_root_only_registry_is_read_through_the_media_hosts_projection(tmp_path, monkeypatch):
    ctx, old, seen = _through_the_media_host(tmp_path, monkeypatch, RemoteResult(0, json.dumps({"published": True}), ""))
    out = sp.step8_package(ctx)
    assert out.reason == "PUBLISHED_PACKAGE_PROTECTED" and "已发布的包不许覆盖" in out.note and (old / "marker").is_file()
    assert seen == [("s8-published-status", {"candidate_id": "clip", "check_published": True})]


def test_the_projection_saying_not_published_lets_step_8_rebuild(tmp_path, monkeypatch):
    ctx, old, _seen = _through_the_media_host(tmp_path, monkeypatch, RemoteResult(0, json.dumps({"published": False}), ""))
    assert sp.step8_package(ctx).ok and not (old / "marker").exists()


@pytest.mark.parametrize("answer", [RemoteResult(1, "", "sudo: a password is required"), RemoteResult(0, "not json", ""),
                                    RemoteResult(0, json.dumps({"published": "yes"}), "")])
def test_a_projection_that_fails_or_answers_badly_stops_step_8_and_leaves_the_package(tmp_path, monkeypatch, answer):
    ctx, old, _seen = _through_the_media_host(tmp_path, monkeypatch, answer)
    out = sp.step8_package(ctx)
    assert out.reason == "PUBLISHED_PACKAGE_PROTECTED" and "读不到出版登记" in out.note and (old / "marker").is_file()


# ----- AUDIO_SILENT_UNDER_SUBTITLE ----------------------------------------------------------------------------------------
AUDIO_FINAL = [(0.0, 2.0, "第一句"), (3.0, 3.5, "短"), (4.0, 8.0, "第三句")]      # line 2 is shorter than a second


def _audio_clip(tmp_path, silences, *, offset_ms=0, final=AUDIO_FINAL):
    ctx = _clip(tmp_path, final, [])
    (ctx.clip_dir / "burn/intro_result.json").write_text(
        json.dumps({"status": "PREPENDED", "intro_id": "Z1", "intro_offset_ms": offset_ms}), encoding="utf-8")
    ctx.adapters.remote.silences = silences
    return ctx


def test_a_subtitle_that_lies_whole_in_a_digital_silence_fails_step_8_with_its_number_and_time(tmp_path, monkeypatch):
    ctx = _audio_clip(tmp_path, [[3.9, 8.0]])
    rec = Recorder()
    _patch(monkeypatch, rec)
    out = sp.step8_package(ctx)
    assert not out.ok and out.reason == "AUDIO_SILENT_UNDER_SUBTITLE" and "第 3 句 4.0-8.0s" in out.note
    assert rec.calls == [] and not (ctx.clip_dir / "pkg/final.mp4").exists()            # nothing built


def test_the_intro_offset_moves_the_subtitles_onto_the_finished_clip_clock(tmp_path, monkeypatch):
    silences = [[14.0, 18.0]]                       # the same silence, 10 s later in the clip because of the intro
    _patch(monkeypatch, Recorder())
    assert sp.step8_package(_audio_clip(tmp_path / "late", silences, offset_ms=10_000)).reason == "AUDIO_SILENT_UNDER_SUBTITLE"
    assert sp.step8_package(_audio_clip(tmp_path / "early", silences, offset_ms=0)).ok         # without the offset it is not under line 3


def test_a_clip_with_sound_everywhere_passes_and_process_says_the_check_was_done(tmp_path, monkeypatch):
    _patch(monkeypatch, Recorder())
    out = sp.step8_package(_audio_clip(tmp_path, []))
    assert out.ok and "成片字幕下有声音：2 句已查" in out.process


def test_silence_between_the_subtitles_is_not_a_fault(tmp_path, monkeypatch):
    _patch(monkeypatch, Recorder())
    assert sp.step8_package(_audio_clip(tmp_path, [[2.0, 4.0], [8.0, 60.0]])).ok


def test_a_silence_over_part_of_a_subtitle_or_over_a_short_one_is_not_a_fault(tmp_path, monkeypatch):
    _patch(monkeypatch, Recorder())
    assert sp.step8_package(_audio_clip(tmp_path / "part", [[5.0, 8.0]])).ok            # line 3 has sound in 4.0-5.0
    assert sp.step8_package(_audio_clip(tmp_path / "short", [[3.0, 3.5]])).ok           # line 2 is 0.5 s long


def test_a_check_that_gave_no_result_stops_step_8_with_its_own_reason(tmp_path, monkeypatch):
    ctx = _audio_clip(tmp_path, [])
    ctx.adapters.remote.run_script = lambda *, name, body, timeout: RemoteResult(1, "", "no audio stream")
    _patch(monkeypatch, Recorder())
    out = sp.step8_package(ctx)
    assert not out.ok and out.reason == "AUDIO_CHECK_FAILED" and "no audio stream" in out.note


# ----- the title went out only if both judges passed (skill 八.3-4; owner, U471) ---------------------------
def _title_refused(ctx, monkeypatch):
    rec = Recorder()
    _patch(monkeypatch, rec)
    out = sp.step8_package(ctx)
    return out, rec


def test_a_title_with_no_acceptance_receipt_stops_step_8(tmp_path, monkeypatch):
    """A writer of title.txt that skipped the judges (the old forced pick, a writer added later) stops here."""
    ctx = _clip(tmp_path, FINAL, [])
    (ctx.clip_dir / title_acceptance.RECEIPT).unlink()
    out, rec = _title_refused(ctx, monkeypatch)
    assert not out.ok and out.reason == "TITLE_NOT_ACCEPTED" and "从第 6 步重做" in out.note
    assert rec.calls == [] and not (ctx.clip_dir / "pkg/final.mp4").exists()


def test_a_title_changed_after_it_was_judged_stops_step_8(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, FINAL, [])
    (ctx.clip_dir / "title/title.txt").write_text("【李豆沙】后来手改的标题\n", encoding="utf-8")
    out, rec = _title_refused(ctx, monkeypatch)
    assert out.reason == "TITLE_NOT_ACCEPTED" and "不是过判记录里的那条" in out.note and rec.calls == []


@pytest.mark.parametrize("judge", [
    {"overall": "FAIL", "fail_reasons": ["写法（第四节）：流水账"], "runs": [], "quality": []},
    {"overall": "PASS", "fail_reasons": [], "runs": [{"overall": "PASS"}], "quality": []},          # no writing judge
    {"overall": "PASS", "fail_reasons": [], "runs": [{"overall": "PASS"}],
     "quality": [{"overall": "PASS"}, {"overall": "FAIL", "fail_reasons": ["流水账"]}]},
])
def test_a_title_the_judges_did_not_both_pass_stops_step_8(tmp_path, monkeypatch, judge):
    ctx = _clip(tmp_path, FINAL, [])
    title_acceptance.write(ctx.clip_dir, "【李豆沙】标题", "step6", judge)
    out, rec = _title_refused(ctx, monkeypatch)
    assert out.reason == "TITLE_NOT_ACCEPTED" and rec.calls == []


def test_the_owners_own_title_and_an_accepted_title_pass_the_title_guard(tmp_path):
    ctx = _clip(tmp_path, FINAL, [])
    assert title_acceptance.problem(ctx.clip_dir) == ""
    title_acceptance.write(ctx.clip_dir, "【李豆沙】标题", "owner", None)        # no judge overrules the owner
    assert title_acceptance.problem(ctx.clip_dir) == ""
    with pytest.raises(ValueError):
        title_acceptance.write(ctx.clip_dir, "【李豆沙】标题", "forced", None)



# ----- a title judged by another version of the skill is judged by the current one (owner, U471) ----------
OLDER_SKILL = [{"name": "lidousha-title-cover/SKILL.md", "path": "SKILL.md", "sha256": "0" * 64}]


def _judged_by_older_skill(ctx, by="step6"):
    """The receipt 316670 and 673640 carried after skill 230a913: both judges passed, reading the version before."""
    title_acceptance.write(ctx.clip_dir, "【李豆沙】标题", by, {**ACCEPTED_JUDGE, "authorities": OLDER_SKILL})


def test_a_title_judged_by_an_older_skill_is_judged_again_and_goes_on_when_both_judges_pass(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, FINAL, [])
    _judged_by_older_skill(ctx)
    out, rec = _title_refused(ctx, monkeypatch)
    assert out.ok, out.note
    asked = [c for c in ctx.adapters.cpa.calls if "current-title-judge" in c]
    assert sorted(asked) == ["current-title-judge-1", "current-title-judge-q1", "current-title-judge-q2"]
    receipt = json.loads((ctx.clip_dir / title_acceptance.RECEIPT).read_text(encoding="utf-8"))
    assert receipt["by"] == "step6" and receipt["judge"]["authorities"] == title_authority.judge_authorities()
    assert any("按现行技能重判" in line for line in out.process) and len(out.cpa) == 3


def test_a_title_the_current_skill_fails_stops_step_8_before_anything_is_built(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, FINAL, [])
    _judged_by_older_skill(ctx)
    ctx.adapters.cpa.quality = [quality_fail("流水账")]
    out, rec = _title_refused(ctx, monkeypatch)
    assert not out.ok and out.reason == "TITLE_NOT_ACCEPTED"
    assert "另一版标题技能" in out.note and "从第 6 步重做" in out.note
    assert rec.calls == [] and not (ctx.clip_dir / "pkg/final.mp4").exists()
    assert json.loads((ctx.clip_dir / title_acceptance.RECEIPT).read_text(encoding="utf-8"))["judge"]["authorities"] == OLDER_SKILL


def test_a_title_judged_by_the_current_skill_or_the_owners_own_is_not_judged_again(tmp_path, monkeypatch):
    ctx = _clip(tmp_path / "current", FINAL, [])
    out, _rec = _title_refused(ctx, monkeypatch)
    assert out.ok and not [c for c in ctx.adapters.cpa.calls if "title-judge" in c]
    owner = _clip(tmp_path / "owner", FINAL, [])
    title_acceptance.write(owner.clip_dir, "【李豆沙】标题", "owner", None)
    out, _rec = _title_refused(owner, monkeypatch)
    assert out.ok and not [c for c in owner.adapters.cpa.calls if "title-judge" in c]


def test_a_kept_published_title_is_judged_again_by_the_writing_judge_alone(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, FINAL, [])
    _judged_by_older_skill(ctx, by="online")
    out, _rec = _title_refused(ctx, monkeypatch)
    assert out.ok, out.note
    assert sorted(c for c in ctx.adapters.cpa.calls if "title-judge" in c) == ["current-title-judge-q1", "current-title-judge-q2"]
    assert json.loads((ctx.clip_dir / title_acceptance.RECEIPT).read_text(encoding="utf-8"))["by"] == "online"


def test_a_kept_published_title_the_current_skill_fails_stays_with_the_objection(tmp_path, monkeypatch):
    """60-title: a revision changes its title only by the owner's word, so a skill change does not send it back to step 6
    (which would only keep it again): the receipt becomes online_kept with the writing judge's reasons."""
    ctx = _clip(tmp_path, FINAL, [])
    _judged_by_older_skill(ctx, by="online")
    ctx.adapters.cpa.quality = [quality_fail("流水账")]
    out, _rec = _title_refused(ctx, monkeypatch)
    assert out.ok, out.note
    receipt = json.loads((ctx.clip_dir / title_acceptance.RECEIPT).read_text(encoding="utf-8"))
    assert receipt["by"] == "online_kept" and any("流水账" in why for why in receipt["objections"])
    assert title_acceptance.objections(ctx.clip_dir) == receipt["objections"]
    assert any("照样沿用、不换题" in line for line in out.process)


# ----- ENTITY_UNSETTLED -------------------------------------------------------------------------------------------------
PRONOUN_FINAL = [(0.0, 2.0, "他今天来了"), (2.5, 4.0, "第二句")]


def test_a_clip_with_pronouns_whose_entity_settlement_never_ran_stops_step_8_and_says_so(tmp_path, monkeypatch):
    ctx = _clip(tmp_path, PRONOUN_FINAL, PRONOUN_FINAL)
    rec = Recorder()
    _patch(monkeypatch, rec)
    out = sp.step8_package(ctx)
    assert not out.ok and out.reason == "ENTITY_UNSETTLED" and "没有执行" in out.note
    assert rec.calls == [] and not (ctx.clip_dir / "pkg/final.mp4").exists()            # nothing built


def test_a_suspended_settlement_stops_step_8_and_open_items_only_pass(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import entity_settle

    ctx = _clip(tmp_path, PRONOUN_FINAL, PRONOUN_FINAL)
    _patch(monkeypatch, Recorder())
    base = {"schema": entity_settle.SCHEMA, "objects": [], "changes": [], "calls": [], "error": "", "questions": [], "bindings": []}
    entity_settle.save(ctx.clip_dir, {**base, "status": "suspended", "error": "the call failed"})
    out = sp.step8_package(ctx)
    assert not out.ok and out.reason == "ENTITY_UNSETTLED" and "the call failed" in out.note
    # settled, the pronoun left open (kept as written, asked in the question list): the step passes
    entity_settle.save(ctx.clip_dir, {**base, "status": "settled", "bindings": [
        {"sentence": "他今天来了", "ordinal": 1, "token": "他", "state": "open", "kept": "no_gender"}]})
    assert sp.step8_package(ctx).reason != "ENTITY_UNSETTLED"
