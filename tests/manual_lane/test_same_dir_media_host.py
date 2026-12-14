"""The hand-push commands on the media host itself (`--on-media-host`): the clip's local directory is its remote directory, and
the publication registry / first-publication receipt are root-only.  Every command that makes a clip directory or puts a file
on both sides runs here from the start under the conditions of fakes.RealMediaHost (the `real_media_host` fixture): `revise`
(then `import-cover`, then the steps to the review), `import-cover`, `import-subtitles` and `redo`.  The two-directory
versions of `trim` and of the steps are in test_trim_run.py (parametrized there); nothing here reaches ssh, ffmpeg or CPA."""

from __future__ import annotations

import hashlib
import json
import re

import pytest
from cover_u608_fakes import stub_cover_scripts
from fakes import fake_title_skill
from test_fmr_calls import Recorder, _patch
from test_pipeline_fake_e2e import ScriptedCpa
from test_intro_attestation import closure_attested as _closure      # the published clip's closure, its intro attested
from test_published_revision import _cover_push, _png
from test_review_once import _review
from test_trim_run import DOUBTS, TITLE, X, Y, _script, answer, make_x, run

from src.autoslice.manual_lane import (
    cli,
    compilation,
    cover_import,
    cover_scope,
    redo,
    revise_run,
    revision_authority,
    source_read,
    title_history,
)
from src.autoslice.manual_lane import stage_package as sp
from src.autoslice.manual_lane.runner import Ctx, run_clip
from src.autoslice.manual_lane.stages import STEPS
from src.autoslice.manual_lane.state import ClipState, StateError
from tests.first_publication_fixture import first_publication_registries  # noqa: F401  (the fixture)

REVIEW = _review(verdict="PASS")


def stub_lane(monkeypatch, tmp_path) -> Recorder:
    """What is not under test in the steps: the finished-media lane (a recorder), the title skill's files, the description."""
    fake_title_skill(tmp_path, monkeypatch)
    rec = Recorder()
    _patch(monkeypatch, rec)
    monkeypatch.setattr(sp, "_finish_or_wide", lambda ctx, record, process: sp._finish(ctx, cpa=record["cpa"], process=process))
    stub_cover_scripts(tmp_path, monkeypatch)
    return rec


def cut_done(ctx) -> None:
    """Steps 1, 0 and 2 of the clip done, their products on the media host's disk (cut.mp4 is the host's file)."""
    c = ctx.clip_dir
    for rel, text in {"boundary/decision.json": "{}", "dedup/result.json": json.dumps({"decision": "UNKNOWN", "block_upload": False}),
                      "cut/probe.json": json.dumps({"format": {"duration": "90.0"}, "streams": []}), "cut/cut.mp4": "cut"}.items():
        (c / rel).parent.mkdir(parents=True, exist_ok=True)
        (c / rel).write_text(text, encoding="utf-8")
    for key, rel in (("boundary", "boundary/decision.json"), ("dedupe", "dedup/result.json"), ("cut", "cut/probe.json")):
        ctx.state.record(key, ok=True, reason="", products={key: str(c / rel)}, cpa=[], note="n")
    ctx.state.save()


def finished(host, ctx, cid):
    """A context for the clip `cid` whose steps run on the host."""
    state = ClipState.load(host.task / "state" / f"{cid}.json")
    return Ctx(state=state, session=state.data["session"], clip_dir=host.clip_dir(cid), remote_dir=host.remote_dir(cid),
               adapters=ctx.adapters)


def files_of(clip_dir) -> set[str]:
    """What a clip directory holds, without the host's script files and redo's own backups."""
    return {str(p.relative_to(clip_dir)) for p in clip_dir.rglob("*")
            if p.is_file() and p.relative_to(clip_dir).parts[0] not in ("steps", "redo")}


# ----- revise, then import-cover, then the steps to the review ---------------------------------------------------------------
def test_revise_on_the_media_host_then_the_cover_import_and_the_steps_run_to_the_review(
        tmp_path, monkeypatch, real_media_host, first_publication_registries):  # noqa: F811
    host = real_media_host
    fixture = _closure(tmp_path, monkeypatch, title="【李豆沙】半分钟后她破防了")     # clip is published (the title the lane makes: never edited)
    boundary = host.root_only_registry(unreadable=[fixture["base"], fixture["registry_path"]])      # ... and its files are root-only
    rec = stub_lane(monkeypatch, tmp_path)
    cpa = ScriptedCpa({"title": [TITLE], "review": [REVIEW]})
    settled = [{**d, "affects_meaning": bool(d["affects_meaning"])} for d in DOUBTS]      # a ready-made doubt table says true/false
    ctx = make_x(host.task, cpa, host=host, script=_script(y_rd=host.remote_dir("clip_r2")), doubts=settled)
    cut_done(ctx)
    (ctx.clip_dir / "burn").mkdir(exist_ok=True)       # a published original ran step 5: its intro receipt is there
    (ctx.clip_dir / "burn/intro_result.json").write_text('{"intro_id": null}', encoding="utf-8")
    x_tree = {p: p.read_bytes() for p in host.clip_dir("clip").rglob("*") if p.is_file() and p.parent.name != "steps"}

    got = revise_run.revise_clip(task=host.task, cid="clip", reason="字幕错字", adapters_for=host.adapters_for(cpa))
    assert got == "clip_r2"
    # the cut directory was copied once, by the host, and the local copy did not meet it again
    assert (host.clip_dir("clip_r2") / "cut/cut.mp4").read_text() == "cut" and (host.clip_dir("clip_r2") / "cut/probe.json").is_file()
    assert [n for n, _b in host.remote.scripts if n == "revise-copy-cut"] == ["revise-copy-cut"]
    assert {p: p.read_bytes() for p in x_tree if p.exists()} == x_tree     # the original's own files: not one changed
    assert [n for n, _r in boundary.calls] == ["s8-published-status"]

    ctx_y = finished(host, ctx, "clip_r2")
    cover_import.import_cover(ctx_y.state, ctx_y.clip_dir, _cover_push(tmp_path / "push"), decided_by="owner", authority="U7")
    report = run_clip(ctx_y, STEPS)
    assert report.stopped_at is None, (report.stopped_at, report.reason)
    assert report.halted_before_upload is True and 9 in report.passed
    assert (ctx_y.clip_dir / "cover/cover.png").read_bytes() == _png() and "review" in ctx_y.state.data["steps"]
    authority = json.loads((ctx_y.clip_dir / revision_authority.AUTHORITY_FILE).read_text(encoding="utf-8"))
    assert authority["candidate_id"] == "fm-20261024-clip"
    check = next(c for c in rec.calls if c[0] == "check")                 # the receipt is replayed inside the boundary only
    assert "--authority-shape-only" in check
    # s10-registry-row: step 6 asks whether an in-place edit gave the manuscript another title since (title_history.edited_title)
    assert {n for n, _r in boundary.calls} == {"s8-published-status", "s6-published-titles", "s7-online-tags", "s8-first-publication",
                                               "s8-first-digests", "s10-registry-row", "s5-online-intro"}


# ----- import-cover ------------------------------------------------------------------------------------------------------------
def test_import_cover_on_the_media_host_runs_the_clip_to_the_review_with_that_cover(tmp_path, monkeypatch, real_media_host):
    host = real_media_host
    monkeypatch.setattr(title_history, "load_publication_registry", lambda: {"entries": []})
    host.root_only_registry()
    rec = stub_lane(monkeypatch, tmp_path)
    ctx = make_x(host.task, ScriptedCpa({"title": [TITLE], "review": [REVIEW]}), host=host, script=_script(y_rd=host.remote_dir(X)))
    cut_done(ctx)
    push = _cover_push(tmp_path / "push")
    assert cli.main(["import-cover", "--task-dir", str(host.task), "--cid", X, "--source-dir", str(push),
                     "--decided-by", "owner", "--authority", "U7"]) == 0
    ctx = finished(host, ctx, X)
    report = run_clip(ctx, STEPS)
    assert report.stopped_at is None, (report.stopped_at, report.reason)
    assert 9 in report.passed and hashlib.sha256((ctx.clip_dir / "cover/cover.png").read_bytes()).hexdigest() == hashlib.sha256(_png()).hexdigest()
    assert [c[0] for c in rec.calls] == ["init", "check"] and ctx.state.step("review")["status"] == "DONE"      # held doubts: not sealed


# ----- import-subtitles --------------------------------------------------------------------------------------------------------
def test_import_subtitles_on_the_media_host_runs_the_clip_to_the_review_from_the_push(tmp_path, monkeypatch, real_media_host):
    host = real_media_host
    monkeypatch.setattr(title_history, "load_publication_registry", lambda: {"entries": []})
    host.root_only_registry()
    stub_lane(monkeypatch, tmp_path)
    ctx = make_x(host.task, ScriptedCpa({"title": [TITLE], "review": [REVIEW]}), host=host, script=_script(y_rd=host.remote_dir(X)))
    cut_done(ctx)
    push = tmp_path / "subs-push"
    rows = [(5.0 * k, 5.0 * k + 4.0, f"推送第{k}句") for k in range(6)]
    for rel, text in (("subs/final.srt", "\n".join(f"{i}\n{_ts(a)} --> {_ts(b)}\n{t}\n" for i, (a, b, t) in enumerate(rows, 1))),
                      ("speaker/speaker.srt", "\n".join(f"{i}\n{_ts(a)} --> {_ts(b)}\n[李豆沙] {t}\n" for i, (a, b, t) in enumerate(rows, 1))),
                      ("subs/doubts.json", "[]")):
        (push / rel).parent.mkdir(parents=True, exist_ok=True)
        (push / rel).write_text(text, encoding="utf-8")
    assert cli.main(["import-subtitles", "--task-dir", str(host.task), "--cid", X, "--source-dir", str(push),
                     "--source", "hand-push", "--authority", "U130", "--decided-by", "owner"]) == 0
    ctx = finished(host, ctx, X)
    assert "subtitles" not in ctx.state.data["steps"] and (ctx.clip_dir / "import/final.srt").is_file()
    report = run_clip(ctx, STEPS)
    assert report.stopped_at is None, (report.stopped_at, report.reason)
    assert 9 in report.passed and "推送第3句" in (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")
    history_root = cover_scope.for_context(ctx)
    assert history_root is not None and history_root.is_relative_to(tmp_path)
    [history] = list(history_root.glob(".cover-history-*.jsonl"))
    rows = [json.loads(line) for line in history.read_text(encoding="utf-8").splitlines()]
    assert [r["route"]["chosen"]["route"] for r in rows[:-1]] == ["claim"] * (len(rows) - 1)   # claims first (cover_claim)
    record = rows[-1]                                                                          # the finished cover's row last
    assert record["task"] == str(host.task.resolve())
    choice = json.loads((ctx.clip_dir / "cover/cand/choose.json").read_text(encoding="utf-8"))
    [chosen] = [row for row in choice["rows"] if row["id"] == choice["chosen"]]
    # the history records the composition the step took (U608: the first fresh one of the frozen order, not a fixed one)
    assert record["route"]["chosen"]["template_id"] == chosen["cover_layout"]["template_id"] is not None


def _ts(seconds: float) -> str:
    return f"00:00:{int(seconds):02d},000"


# ----- redo ----------------------------------------------------------------------------------------------------------------------
def trim_successor_at_the_review(tmp_path, monkeypatch, host, *, imported_cover: bool = False):
    """X trimmed on the media host into `clip_trim`, which has run to step 9; returns (ctx of Y, cpa, recorder, joined-file writes)."""
    monkeypatch.setattr(title_history, "load_publication_registry", lambda: {"entries": []})
    host.root_only_registry()
    rec = stub_lane(monkeypatch, tmp_path)
    cpa = ScriptedCpa({"trim": [answer((5, 6)), answer((5, 6))], "title": [TITLE] * 3, "review": [REVIEW] * 3})
    made: list[bytes] = []
    base = _script(y_rd=host.remote_dir(Y))

    def script(name, body, remote):
        if name == "compile-concat":            # what the real script does: write the joined file (here under the name it is moved to)
            made.append(f"joined-{len(made) + 1}".encode())
            remote.files[re.search(r"^mv \S+\.part (\S+)$", body, re.M).group(1)] = made[-1]
        return base(name, body, remote)

    ctx = make_x(host.task, cpa, host=host, script=script)
    assert run(ctx)["status"] == "TRIMMED"
    ctx_y = finished(host, ctx, Y)
    if imported_cover:
        cover_import.import_cover(ctx_y.state, ctx_y.clip_dir, _cover_push(tmp_path / "push"), decided_by="owner", authority="U7")
    report = run_clip(ctx_y, STEPS)
    assert report.stopped_at is None and 9 in report.passed, (report.stopped_at, report.reason)
    return ctx_y, cpa, rec, made


def test_redo_from_the_cut_makes_the_joined_source_again_from_the_recorded_plan_and_the_steps_run_again(
        tmp_path, monkeypatch, real_media_host):
    host = real_media_host
    ctx_y, cpa, _rec, made = trim_successor_at_the_review(tmp_path, monkeypatch, host)
    joined = host.task / "clips/sources/compilation-clip_trim.flv"
    assert joined.read_bytes() == b"joined-1"
    tree = files_of(ctx_y.clip_dir)
    manifest = compilation.load_manifest(ctx_y.clip_dir)
    plan = [(p["recording"], p["source_start_ms"], p["source_end_ms"]) for p in manifest["pieces"]]
    joined.write_bytes(b"the old, damaged file")                          # the picture of an old version
    asked, scripts = len(cpa._rows), len(host.remote.scripts)

    out = redo.redo_clip(task=host.task, cid=Y, start="cut", adapters_for=host.adapters_for(cpa))
    assert out["source_rebuilt"] is True and joined.read_bytes() == b"joined-2" and made == [b"joined-1", b"joined-2"]
    assert len(cpa._rows) == asked                                        # no model was asked
    cuts = [body for name, body in host.remote.scripts[scripts:] if name == "compile-cut"]
    assert len(cuts) == 1
    # the encode commands are the recorded plan's, each piece from its recording and interval, with today's seam fades
    for index, (recording, start, end) in enumerate(plan):
        expected = source_read.source_cut_script(
            str(host.task / "clips/sources" / recording), start_s=start / 1000, duration_s=(end - start) / 1000,
            output=f"{host.remote_dir(Y)}/compilation/pieces/p{index}.mp4",
            fade=compilation._seam_fade_filter(index, len(plan), end - start))
        assert expected in cuts[0]
    assert [(p["recording"], p["source_start_ms"], p["source_end_ms"]) for p in compilation.load_manifest(ctx_y.clip_dir)["pieces"]] == plan
    assert json.loads((host.task / "clips/sources/compilation-clip_trim.flv.compilation.json").read_text()) == compilation.load_manifest(ctx_y.clip_dir)
    assert not (ctx_y.clip_dir / "cut/probe.json").exists() and "cut" not in ClipState.load(ctx_y.state.path).data["steps"]

    again = run_clip(finished(host, ctx_y, Y), STEPS)
    assert again.stopped_at is None and 9 in again.passed, (again.stopped_at, again.reason)
    assert files_of(ctx_y.clip_dir) == tree                               # the files of a clip that was run once


def test_redo_from_the_cover_step_keeps_the_owners_finished_cover_and_subtitles(tmp_path, monkeypatch, real_media_host):
    host = real_media_host
    ctx_y, cpa, _rec, _made = trim_successor_at_the_review(tmp_path, monkeypatch, host, imported_cover=True)
    before = ClipState.load(ctx_y.state.path).data
    assert hashlib.sha256((ctx_y.clip_dir / "cover/cover.png").read_bytes()).hexdigest() == before["imported_cover"]["png_sha256"]
    final = (ctx_y.clip_dir / "subs/final.srt").read_bytes()

    out = redo.redo_clip(task=host.task, cid=Y, start="title_cover", adapters_for=host.adapters_for(cpa))
    assert out["source_rebuilt"] is False and out["closure"] == ["title_cover", "tags", "package", "review", "upload"]
    after = ClipState.load(ctx_y.state.path).data
    for key in ("imported", "imported_cover", "revised_from", "released", "reviewer_labels", "clip", "session"):
        assert after.get(key) == before.get(key), key
    assert not (ctx_y.clip_dir / "cover/cover.png").exists() and (ctx_y.clip_dir / "import_cover/cover.png").read_bytes() == _png()
    again = run_clip(finished(host, ctx_y, Y), STEPS)
    assert again.stopped_at is None and 9 in again.passed, (again.stopped_at, again.reason)
    assert hashlib.sha256((ctx_y.clip_dir / "cover/cover.png").read_bytes()).hexdigest() == before["imported_cover"]["png_sha256"]
    assert (ctx_y.clip_dir / "subs/final.srt").read_bytes() == final
    assert ClipState.load(ctx_y.state.path).data["imported"] == before["imported"]


def test_a_withdrawn_cover_is_drawn_by_step_6_again_and_a_later_successor_does_not_inherit_it(tmp_path, monkeypatch, real_media_host):
    host = real_media_host
    ctx_y, cpa, _rec, _made = trim_successor_at_the_review(tmp_path, monkeypatch, host, imported_cover=True)
    decided = ClipState.load(ctx_y.state.path).data["imported_cover"]
    choose = ctx_y.clip_dir / "cover/cand/choose.json"
    assert json.loads(choose.read_text(encoding="utf-8"))["chosen"] == "imported"

    assert cli.main(["import-cover", "--task-dir", str(host.task), "--cid", Y, "--withdraw", "--decided-by", "owner",
                     "--reason", "改回流水线出图"]) == 0
    after = ClipState.load(ctx_y.state.path).data
    assert "imported_cover" not in after and set(after["steps"]).isdisjoint(cover_import.REDO)       # step 6 and what stands on it: forgotten
    [withdrawal] = after["withdrawn_covers"]
    assert withdrawal["withdrawn_by"] == "owner" and withdrawal["reason"] == "改回流水线出图" and withdrawal["at"]
    assert withdrawal["cover"] == decided and (ctx_y.clip_dir / "import_cover/cover.png").read_bytes() == _png()       # the import is kept

    again = run_clip(finished(host, ctx_y, Y), STEPS)
    assert again.stopped_at is None and 9 in again.passed, (again.stopped_at, again.reason)
    assert json.loads(choose.read_text(encoding="utf-8"))["chosen"] != "imported"                   # step 6 drew it itself this time
    cands = json.loads((ctx_y.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))
    # drawn by the step's own routes (U608: a free picture first, so no image need be generated)
    assert cands["cover_route"]["method"] != "imported" and cands["cover_route"]["chosen"]["route"] != "imported"

    for argv, words in ((["--withdraw", "--decided-by", "owner"], "--reason"), (["--withdraw", "--reason", "r"], "--decided-by"),
                        (["--withdraw", "--decided-by", "owner", "--reason", "r", "--source-dir", "D"], "--withdraw takes")):
        assert cli.main(["import-cover", "--task-dir", str(host.task), "--cid", Y, *argv]) == 2
    with pytest.raises(StateError, match="no imported cover to withdraw"):
        cover_import.withdraw(ClipState.load(ctx_y.state.path), ctx_y.clip_dir, decided_by="owner", reason="again")


@pytest.mark.parametrize("withdrawn", [False, True], ids=["decided-cover-inherited", "withdrawn-cover-not-inherited"])
def test_a_successor_made_after_the_predecessors_withdrawal_inherits_no_cover(tmp_path, monkeypatch, withdrawn):
    from test_published_revision import _adapters_for, _published_clip

    ctx, _scripts = _published_clip(tmp_path, monkeypatch)
    cover_import.import_cover(ctx.state, ctx.clip_dir, _cover_push(tmp_path / "push"), decided_by="owner", authority="U7")
    if withdrawn:
        cover_import.withdraw(ctx.state, ctx.clip_dir, decided_by="push", reason="r")
    assert revise_run.revise_clip(task=tmp_path, cid="clip", reason="r", adapters_for=_adapters_for(ctx.adapters.remote)) == "clip_r2"
    y = ClipState.load(tmp_path / "state/clip_r2.json").data
    assert ("imported_cover" in y) is (not withdrawn) and (tmp_path / "clips/clip_r2/import_cover").exists() is (not withdrawn)


@pytest.mark.parametrize("start", ["cut", "2"])
def test_the_redo_command_takes_a_step_name_or_number_and_the_media_host_flag(start):
    args = cli.build_parser().parse_args(["redo", "--task-dir", "T", "--cid", "c", "--from", start, "--on-media-host"])
    assert args.func is cli.cmd_redo and args.start == start and args.on_media_host is True
