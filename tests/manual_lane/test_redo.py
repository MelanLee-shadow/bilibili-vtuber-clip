"""The `redo` command's rules that do not need a clip run: which steps are forgotten, the state backup, what is kept, the
protection of a published package, the refusals.  The runs after it (the joined source made again, the cover and subtitles the
owner finished, the media host's own conditions) are in test_same_dir_media_host.py."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fakes import FakeRemote, make_ctx
from test_published_revision import MANUSCRIPT, _adapters_for, _cover_push, _published_clip  # noqa: F401  (MANUSCRIPT: the registry's id)

from src.autoslice.manual_lane import cover_import, redo, revise_run
from src.autoslice.manual_lane.stages import STEPS
from src.autoslice.manual_lane.state import ClipState, StateError

# step number -> the steps that are made again: the step and everything that depends on it, by the table in stages.DEPENDS
CLOSURE = {1: {1, 0, 2, 3, 4, 5, 6, 7, 8, 9, 10}, 0: {0, 2, 3, 4, 5, 6, 7, 8, 9, 10}, 2: {2, 3, 4, 5, 6, 7, 8, 9, 10},
           3: {3, 4, 5, 6, 7, 8, 9, 10}, 4: {4, 5, 6, 7, 8, 9, 10}, 5: {5, 8, 9, 10}, 6: {6, 7, 8, 9, 10}, 7: {7, 8, 9, 10},
           8: {8, 9, 10}, 9: {9, 10}, 10: {10}}
KEY = {step.number: step.key for step in STEPS}


def done_clip(tmp_path, *, upload: bool = False):
    """A clip with steps 1 to 9 done (and 10 when asked), each with one product file of its own."""
    ctx = make_ctx(tmp_path, remote=None, cpa=None)
    for step in STEPS:
        if step.number == 10 and not upload:
            continue
        product = ctx.clip_dir / "products" / f"{step.key}.txt"
        product.parent.mkdir(parents=True, exist_ok=True)
        product.write_text(step.key, encoding="utf-8")
        ctx.state.record(step.key, ok=True, reason="", products={"p": str(product)}, cpa=[], note=step.key)
    ctx.state.data["review"] = {"call": None}
    ctx.state.data["rewind"] = {"by": "review", "steps": ["tags"]}
    ctx.state.data["reviewed_tags"] = {"kept": ["甲"], "removed": []}
    ctx.state.data["dissent"] = [{"kind": "cover"}]
    ctx.state.save()
    return ctx


def no_adapters(_remote_dir):
    from src.autoslice.manual_lane.adapters import Adapters

    return Adapters()


def _redo_adapters(cut_in_closure: bool):
    if not cut_in_closure:
        return no_adapters
    from src.autoslice.manual_lane.adapters import Adapters

    return lambda _remote_dir: Adapters(remote=FakeRemote())


@pytest.mark.parametrize("number", sorted(CLOSURE))
def test_from_a_step_the_forgotten_steps_are_that_step_and_those_that_depend_on_it(tmp_path, number):
    ctx = done_clip(tmp_path)
    before = json.loads(ctx.state.path.read_text(encoding="utf-8"))
    out = redo.redo_clip(task=tmp_path, cid="clip", start=str(number), adapters_for=_redo_adapters(2 in CLOSURE[number]))
    after = ClipState.load(ctx.state.path).data
    wanted = {KEY[n] for n in CLOSURE[number]}
    assert set(out["closure"]) == wanted and set(out["cleared"]) == wanted - {"upload"}      # upload had no record
    assert set(after["steps"]) == set(before["steps"]) - wanted
    for key, record in after["steps"].items():
        assert record == before["steps"][key]                                           # the steps before it: not touched
    # the backup is the state as it was and loads as a state
    assert json.loads(Path(out["backup"]).read_text(encoding="utf-8")) == before
    assert ClipState.load(Path(out["backup"])).data == before
    # the recorded products of the forgotten steps are gone, the others stay
    for step in STEPS:
        assert (ctx.clip_dir / "products" / f"{step.key}.txt").exists() is (step.key not in wanted)
    assert out["start"] == KEY[number] and out["source_rebuilt"] is False
    # the output tells the steps in scope from the steps whose record was actually cleared (upload never had one)
    assert out["not_recorded"] == [key for key in out["closure"] if key not in out["cleared"]] == (["upload"] if "upload" in wanted else [])
    assert f"范围内的步骤（closure）：{', '.join(out['closure'])}" in out["summary"] and "实际清掉记录的步骤（cleared）" in out["summary"]
    assert out["summary"] in (ctx.clip_dir / "PROCESS.md").read_text(encoding="utf-8")


def test_redo_subtitles_archives_unregistered_attempts(tmp_path):
    from src.autoslice.manual_lane.cli import main

    ctx = make_ctx(tmp_path, remote=None, cpa=None)
    ctx.state.data["clip"]["remote_dir"] = str(tmp_path / "media/clip")
    ctx.state.save()
    subs = ctx.clip_dir / "subs"
    subs.mkdir(parents=True, exist_ok=True)
    refused = '{"status": "REFUSED", "events": []}'
    for name in ("agent-trace.json", "agent-trace.b.json"):
        (subs / name).write_text(refused)
    (subs / "agent-trace.stale-1.json").write_text("earlier attempt")
    assert "subtitles" not in ctx.state.data["steps"]
    assert main(["redo", "--task-dir", str(tmp_path), "--cid", "clip", "--from", "subtitles", "--on-media-host"]) == 0
    assert not (subs / "agent-trace.json").exists() and not (subs / "agent-trace.b.json").exists()
    assert (subs / "agent-trace.stale-1.json").read_text() == "earlier attempt"
    assert (subs / "agent-trace.stale-2.json").read_text() == refused
    assert (subs / "agent-trace.b.stale-1.json").read_text() == refused
    assert "已归档 2 份字幕尝试轨迹" in (ctx.clip_dir / "PROCESS.md").read_text()


def test_what_is_not_a_step_product_stays_and_the_review_state_goes_with_the_review(tmp_path):
    ctx = done_clip(tmp_path)
    redo.redo_clip(task=tmp_path, cid="clip", start="package", adapters_for=no_adapters)
    after = ClipState.load(ctx.state.path).data
    assert "review" not in after and "rewind" not in after
    assert after["reviewed_tags"] == {"kept": ["甲"], "removed": []} and after["dissent"] == [{"kind": "cover"}]
    ctx = done_clip(tmp_path / "b")
    redo.redo_clip(task=tmp_path / "b", cid="clip", start="burn", adapters_for=no_adapters)
    assert "review" not in ClipState.load(ctx.state.path).data      # burn's closure holds the review
    ctx = done_clip(tmp_path / "c")
    redo.redo_clip(task=tmp_path / "c", cid="clip", start="subtitles", adapters_for=no_adapters)
    assert ClipState.load(ctx.state.path).data["dissent"] == [{"kind": "cover"}]


@pytest.mark.parametrize("start,cleared", [("review", True), ("speaker", True), ("package", True), ("upload", False)])
def test_the_reviews_listening_rounds_go_with_the_review(tmp_path, start, cleared):
    """11-24 316670: redone from step 4, its review replayed the 11-23 snapshot and rounds kept under listen/wide-held
    (the report still called the three-person collab a solo session, the five held lines were never listened to again)."""
    from src.autoslice.manual_lane import wide_held

    ctx = done_clip(tmp_path)
    old = ctx.clip_dir / wide_held.ROOT / "before/pkg/REVIEW.md"
    old.parent.mkdir(parents=True)
    old.write_text("按单人场次要求，不做说话人拆分", encoding="utf-8")
    (ctx.clip_dir / wide_held.ROOT / "round-1").mkdir()
    (ctx.clip_dir / wide_held.ROOT / "round-1/listen-1.json").write_text("{}", encoding="utf-8")
    (ctx.clip_dir / "listen/other.json").write_text("{}", encoding="utf-8")       # step 3's own listening stays
    redo.redo_clip(task=tmp_path, cid="clip", start=start, adapters_for=no_adapters)
    assert (ctx.clip_dir / wide_held.ROOT).exists() is not cleared
    assert (ctx.clip_dir / "listen/other.json").exists()


@pytest.mark.parametrize("start,cleared", [("review", True), ("speaker", True), ("upload", False)])
def test_the_focused_reviews_saved_questions_go_with_the_review(tmp_path, start, cleared):
    """11-24 316670, 673640: with listen/wide-held gone, the review still found cpa/review-wide-held-N.prompt.txt with
    no record naming it, resumed it as a request in flight and got the 11-23 answer back (the same holds for
    review-held)."""
    from src.autoslice.manual_lane import stage_package

    ctx = done_clip(tmp_path)
    cpa = ctx.clip_dir / "cpa"
    cpa.mkdir(exist_ok=True)
    for call in ("review-held", "review-wide-held-1", "review-wide-held-2"):
        (cpa / f"{call}.prompt.txt").write_text("11-23 的问题", encoding="utf-8")
        (cpa / f"{call}.completion.txt").write_text("{}", encoding="utf-8")
    (cpa / "title.prompt.txt").write_text("x", encoding="utf-8")       # another step's call stays
    redo.redo_clip(task=tmp_path, cid="clip", start=start, adapters_for=no_adapters)
    assert (cpa / "title.prompt.txt").exists()
    for call in ("review-held", "review-wide-held-1"):
        # nothing held and no record of the call: a review made again has nothing to resume
        resumed = stage_package._prepare_focused_call(ctx, {"cpa": []}, [], call)
        assert (resumed is None) is cleared
        assert (cpa / f"{call}.prompt.txt").exists() is not cleared


def _leave_review_residue(ctx):
    """What a review leaves on disk to resume from: its listening rounds and its focused calls' questions."""
    from src.autoslice.manual_lane import wide_held

    old = ctx.clip_dir / wide_held.ROOT / "before/pkg/REVIEW.md"
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_text("按单人场次要求，不做说话人拆分", encoding="utf-8")
    (ctx.clip_dir / "cpa").mkdir(exist_ok=True)
    for call in ("review-held", "review-wide-held-1"):
        (ctx.clip_dir / f"cpa/{call}.prompt.txt").write_text("旧的问题", encoding="utf-8")
    (ctx.clip_dir / "cpa/title.prompt.txt").write_text("x", encoding="utf-8")
    ctx.state.data["review"] = {"call": None}


def _review_forgotten(ctx, state):
    from src.autoslice.manual_lane import stage_package, wide_held

    assert not set(stage_package.REVIEW_STATE_KEYS) & set(state.data)
    assert not (ctx.clip_dir / wide_held.ROOT).exists() and (ctx.clip_dir / "cpa/title.prompt.txt").exists()
    for call in ("review-held", "review-wide-held-1"):
        assert stage_package._prepare_focused_call(ctx, {"cpa": []}, [], call) is None


def _forget_by_import(ctx, tmp_path, review_only):
    from src.autoslice.manual_lane.step_import import forget_steps

    forget_steps(ctx.state, ctx.clip_dir, review_only=review_only)
    return ctx.state


def _forget_by_cover(ctx, tmp_path, withdraw):
    cover_import.import_cover(ctx.state, ctx.clip_dir, _cover_push(tmp_path / "push"), decided_by="owner", authority="a")
    if withdraw:
        _leave_review_residue(ctx)
        cover_import.withdraw(ctx.state, ctx.clip_dir, decided_by="owner", reason="r")
    return ctx.state


def _forget_by_redo(ctx, tmp_path):
    redo.redo_clip(task=tmp_path, cid="clip", start="review", adapters_for=no_adapters)
    return ClipState.load(ctx.state.path)


@pytest.mark.parametrize("forget", [
    _forget_by_redo,
    lambda ctx, tmp: _forget_by_import(ctx, tmp, review_only=False),      # import-subtitles, a dissent applied
    lambda ctx, tmp: _forget_by_import(ctx, tmp, review_only=True),       # the same import, only decided_by changed
    lambda ctx, tmp: _forget_by_cover(ctx, tmp, withdraw=False),
    lambda ctx, tmp: _forget_by_cover(ctx, tmp, withdraw=True)], ids=["redo", "import", "import-review-only", "cover",
                                                                     "cover-withdrawn"])
def test_every_path_that_forgets_the_review_leaves_it_nothing_to_resume(tmp_path, forget):
    """11-24 review of 160dec605: an import, a dissent applied, a cover imported or withdrawn forgot the review's state
    and left its listening rounds and focused questions, which the next review resumed (stage_package.forget_review)."""
    ctx = done_clip(tmp_path)
    _leave_review_residue(ctx)
    _review_forgotten(ctx, forget(ctx, tmp_path))


def test_no_module_forgets_the_reviews_state_by_hand():
    """A new path that forgets the review must call stage_package.forget_review, not pop its keys itself."""
    import re

    root = Path(__file__).resolve().parents[2] / "src/autoslice/manual_lane"
    by_hand = re.compile(r"""\.pop\(\s*["']review["']|["']review["']\s*,\s*["']rewind["']""")
    allowed = {"stage_package.py",      # forget_review and REVIEW_STATE_KEYS themselves
               "revise_run.py"}         # NOT_CARRIED: a successor clip starts in a new directory, nothing to resume
    found = [f"{p.name}:{n}" for p in sorted(root.glob("*.py")) if p.name not in allowed
             for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if by_hand.search(line)]
    assert found == []


@pytest.mark.parametrize("start", ["cut", "subtitles", "tags"])
def test_tags_made_again_do_not_take_an_earlier_reviews_tag_choice(tmp_path, start):
    # 11-18: the recut 1677890_trim lost 「养」 again; step 7 applied the removal the review made before the redo
    ctx = done_clip(tmp_path)
    redo.redo_clip(task=tmp_path, cid="clip", start=start, adapters_for=_redo_adapters(start == "cut"))
    after = ClipState.load(ctx.state.path).data
    assert "reviewed_tags" not in after and after["dissent"] == [{"kind": "cover"}]


def test_the_owners_imported_files_are_never_deleted_even_when_a_step_recorded_them(tmp_path):
    ctx = done_clip(tmp_path)
    cover_import.import_cover(ctx.state, ctx.clip_dir, _cover_push(tmp_path / "push"), decided_by="owner", authority="a")
    imported = ctx.clip_dir / "import_cover/cover.png"
    ctx.state.record("title_cover", ok=True, reason="", products={"cover": str(imported), "outside": str(tmp_path / "bcut.srt")},
                     cpa=[], note="")
    redo.redo_clip(task=tmp_path, cid="clip", start="title_cover", adapters_for=no_adapters)
    assert imported.is_file() and (tmp_path / "bcut.srt").is_file()
    assert ClipState.load(ctx.state.path).data["imported_cover"]["files"]["cover.png"] == str(imported)


def test_a_step_given_by_name_or_number_and_an_unknown_one_is_refused(tmp_path):
    done_clip(tmp_path)
    assert redo.redo_clip(task=tmp_path, cid="clip", start="title_cover", adapters_for=no_adapters)["start"] == "title_cover"
    with pytest.raises(StateError, match="no step 'nope'"):
        redo.redo_clip(task=tmp_path, cid="clip", start="nope", adapters_for=no_adapters)


def test_an_uploaded_clip_and_a_superseded_one_are_refused_and_nothing_changes(tmp_path):
    ctx = done_clip(tmp_path, upload=True)
    before = ctx.state.path.read_bytes()
    with pytest.raises(StateError, match="uploaded"):
        redo.redo_clip(task=tmp_path, cid="clip", start="review", adapters_for=no_adapters)
    assert ctx.state.path.read_bytes() == before
    ctx.state.data["steps"].pop("upload")
    ctx.state.data["clip"].update(status="SUPERSEDED", superseded_by="clip_r2")
    ctx.state.save()
    before = ctx.state.path.read_bytes()
    with pytest.raises(StateError, match="SUPERSEDED"):
        redo.redo_clip(task=tmp_path, cid="clip", start="review", adapters_for=no_adapters)
    assert ctx.state.path.read_bytes() == before and not (ctx.clip_dir / "redo").exists()


# ----- a published package is protected; its successor is not ----------------------------------------------------------------
@pytest.mark.parametrize("start", ["package", "title_cover", "tags", "burn", "cut"])
def test_a_clip_whose_package_is_published_cannot_be_redone_from_the_package_or_before_it(tmp_path, monkeypatch, start):
    ctx, _scripts = _published_clip(tmp_path, monkeypatch)
    before = ctx.state.path.read_bytes()
    with pytest.raises(StateError, match=r"PUBLISHED_PACKAGE_PROTECTED.*revise"):
        redo.redo_clip(task=tmp_path, cid="clip", start=start, adapters_for=_adapters_for(ctx.adapters.remote))
    assert ctx.state.path.read_bytes() == before and not (ctx.clip_dir / "redo").exists()


def test_after_the_package_a_published_clip_may_be_redone_and_its_successor_may_be_redone_from_anywhere(tmp_path, monkeypatch):
    ctx, _scripts = _published_clip(tmp_path, monkeypatch)
    adapters_for = _adapters_for(ctx.adapters.remote)
    assert redo.redo_clip(task=tmp_path, cid="clip", start="review", adapters_for=adapters_for)["closure"] == ["review", "upload"]
    assert revise_run.revise_clip(task=tmp_path, cid="clip", reason="r", adapters_for=adapters_for) == "clip_r2"
    for start in ("cut", "package"):
        out = redo.redo_clip(task=tmp_path, cid="clip_r2", start=start, adapters_for=adapters_for)
        assert out["start"] == start
    assert ClipState.load(tmp_path / "state/clip.json").data["clip"]["status"] == "SUPERSEDED"


# ----- the day's list of who is in the call gained a guest after this clip was named from it (collab_guests) ---------

def _named_clip(tmp_path, monkeypatch, *, upload: bool = False):
    import argparse

    from src.autoslice.manual_lane import cli, collab_guests

    ctx = done_clip(tmp_path, upload=upload)
    ctx.session["participants"] = [["李豆沙"], ["礼墨Sumi"]]
    ctx.session["guest_evidence"] = {"record": "r", "guests": ["礼墨Sumi"]}
    ctx.state.save()
    cache = tmp_path / collab_guests.CACHE.format(date=ctx.session["recording_date"])
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({
        "date": "d",
        "chat_guests": ["礼墨Sumi"],
        "guests": ["礼墨Sumi", "安晚awa"],
        "dynamics": {"linked": {"礼墨Sumi": ["矿工"]}},
        "clips": {
            "a": {"voice": {"礼墨Sumi": 0, "安晚awa": 6}, "subtitles": {}, "peers": {"BV0": {"title": "t", "names": ["安晚awa"]}}, "paths": []},
            "b": {"voice": {"礼墨Sumi": 0, "安晚awa": 5}, "subtitles": {}, "peers": {}, "paths": []},
        },
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(cli, "_adapters_for", lambda on_media_host: no_adapters)
    monkeypatch.setattr(cli, "_ctx", lambda task, cid, **_kw: make_ctx_of(task, cid))
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\n大家好\n", encoding="utf-8")
    return ctx, lambda: cli._refresh_guests(argparse.Namespace(on_media_host=False), tmp_path, "clip")


def make_ctx_of(task, cid):
    from src.autoslice.manual_lane.adapters import Adapters
    from src.autoslice.manual_lane.runner import Ctx

    state = ClipState.load(task / "state" / f"{cid}.json")
    return Ctx(state=state, session=state.data["session"], clip_dir=task / "clips" / cid, remote_dir="/r/clip", adapters=Adapters())


def test_a_clip_named_before_the_day_gained_a_guest_is_redone_from_the_speakers_with_her(tmp_path, monkeypatch):
    ctx, refresh = _named_clip(tmp_path, monkeypatch)
    refresh()
    after = ClipState.load(ctx.state.path).data
    assert set(after["steps"]) == {"boundary", "dedupe", "cut", "subtitles"}            # 4 and what depends on it: forgotten
    assert [g[0] for g in after["session"]["participants"]] == ["李豆沙", "礼墨Sumi", "安晚awa"]
    process = (ctx.clip_dir / "PROCESS.md").read_text(encoding="utf-8")
    assert "## 重做 · 从 speaker" in process and "重做原因：本场连线：本片场次写进 安晚awa" in process
    backups = len(list((ctx.clip_dir / "redo").glob("state-*.json")))
    refresh()                                                                             # up to date now: nothing more
    assert len(list((ctx.clip_dir / "redo").glob("state-*.json"))) == backups == 1


def test_a_clip_that_went_online_before_she_was_named_is_left_as_it_is(tmp_path, monkeypatch, capsys):
    ctx, refresh = _named_clip(tmp_path, monkeypatch, upload=True)
    before = ctx.state.path.read_text(encoding="utf-8")
    refresh()
    assert ctx.state.path.read_text(encoding="utf-8") == before and "没有重做" in capsys.readouterr().out + capsys.readouterr().err


def test_an_unattended_round_finds_every_reviewed_clip_behind_after_all_of_them_added_their_evidence(tmp_path, monkeypatch):
    """The round's check (cli._guests_lagging) puts every clip's evidence in before it asks who is behind: on 11-24 no
    one clip held enough to add 安晚awa, the day's clips together did."""
    from src.autoslice.manual_lane import cli, collab_guests

    _named_clip(tmp_path, monkeypatch)
    cache = tmp_path / collab_guests.CACHE.format(date=ClipState.load(tmp_path / "state/clip.json").data["session"]["recording_date"])
    cache.write_text(json.dumps({"date": "d", "guests": ["礼墨Sumi"]}, ensure_ascii=False), encoding="utf-8")
    seen = []

    def behind(ctx):
        seen.append(ctx.state.data["clip"]["cid"])
        cache.write_text(json.dumps({
        "date": "d",
        "chat_guests": ["礼墨Sumi"],
        "guests": ["礼墨Sumi", "安晚awa"],
        "dynamics": {"linked": {"礼墨Sumi": ["矿工"]}},
        "clips": {
            "a": {"voice": {"礼墨Sumi": 0, "安晚awa": 6}, "subtitles": {}, "peers": {"BV0": {"title": "t", "names": ["安晚awa"]}}, "paths": []},
            "b": {"voice": {"礼墨Sumi": 0, "安晚awa": 5}, "subtitles": {}, "peers": {}, "paths": []},
        },
    }, ensure_ascii=False), encoding="utf-8")
        return []
    monkeypatch.setattr(collab_guests, "behind", behind)
    assert cli._guests_lagging(tmp_path, ["clip", "missing"], on_media_host=False) == ["clip"]     # a clip without a state: said, skipped
    assert seen == ["clip"]


def test_a_clip_named_from_unconfirmed_stored_record_is_caught_by_lagging_and_redone_as_solo(tmp_path, monkeypatch):
    import argparse

    from src.autoslice.manual_lane import cli, collab_guests

    ctx = done_clip(tmp_path, upload=False)
    ctx.session["participants"] = [["李豆沙"], ["安晚awa"], ["礼墨Sumi"]]
    ctx.session["guest_evidence"] = {"source": "collab_guests", "record": "r",
                                     "guests": ["安晚awa", "礼墨Sumi"], "by": {"安晚awa": ["chat"], "礼墨Sumi": ["chat"]}}
    ctx.state.save()
    cache = tmp_path / collab_guests.CACHE.format(date=ctx.session["recording_date"])
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({
        "date": ctx.session["recording_date"],
        "chat_guests": ["安晚awa", "礼墨Sumi"],
        "guests": ["安晚awa", "礼墨Sumi"],
        "dynamics": {"linked": {}},
        "clips": {"clip": {"voice": {"安晚awa": 1, "礼墨Sumi": 0}, "subtitles": {}, "peers": {}, "paths": []}},
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(cli, "_adapters_for", lambda on_media_host: no_adapters)
    monkeypatch.setattr(cli, "_ctx", lambda task, cid, **_kw: make_ctx_of(task, cid))
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\n大家好\n", encoding="utf-8")

    assert cli._guests_lagging(tmp_path, ["clip"], on_media_host=False) == ["clip"]
    cli._refresh_guests(argparse.Namespace(on_media_host=False), tmp_path, "clip")
    after = ClipState.load(ctx.state.path).data
    assert set(after["steps"]) == {"boundary", "dedupe", "cut", "subtitles"}
    assert [g[0] for g in after["session"]["participants"]] == ["李豆沙"]
    assert after["session"]["guest_evidence"]["guests"] == []
    process = (ctx.clip_dir / "PROCESS.md").read_text(encoding="utf-8")
    assert "## 重做 · 从 speaker" in process and "移出未证实候选 安晚awa、礼墨Sumi" in process
    backups = len(list((ctx.clip_dir / "redo").glob("state-*.json")))
    cli._refresh_guests(argparse.Namespace(on_media_host=False), tmp_path, "clip")
    assert len(list((ctx.clip_dir / "redo").glob("state-*.json"))) == backups == 1
