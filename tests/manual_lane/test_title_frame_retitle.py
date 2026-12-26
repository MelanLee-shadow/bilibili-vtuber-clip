"""Name-quote veto, its exemptions, and the reviewer's offline-fake entry to the lane."""

from __future__ import annotations

import json
import shutil
from copy import deepcopy
from dataclasses import replace
from functools import cache
from pathlib import Path

import pytest
from fakes import (pair_fail, pair_pass, ACCEPTED_JUDGE, FakeCpa, FakeRemote, fake_title_skill, judge_fail, make_ctx, pin_fake_host, srt)
from test_pipeline_fake_e2e import ScriptedCpa
from test_review_once import BOUNDARY, TITLE, TITLE_REWIND, _package, _review, _run, _srt
from test_title_approved import _answer, _asset, _cand, _record, _run as _run_title

from src.autoslice import title_editorial_method
from src.autoslice.manual_lane import cli, stage_package, step6_title, title_acceptance, title_authority, title_history
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane.adapters import Adapters, RemoteResult
from src.autoslice.manual_lane.input_guard import InputUnreadable
from src.autoslice.manual_lane.runner import StepOutcome, run_clip
from src.autoslice.manual_lane.stages import STEPS
from src.autoslice.manual_lane.state import ClipState, clip_run_lock


def test_r5_retitle_refuses_when_superseded_during_judgment(tmp_path, monkeypatch, ready):
    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    title = ctx.clip_dir / "title/title.txt"
    receipt = ctx.clip_dir / title_acceptance.RECEIPT
    old_title, old_receipt = title.read_bytes(), receipt.read_bytes()
    original_steps = ClipState.load(ctx.state.path).data["steps"]

    def supersede(_ctx, _cid):
        fresh = ClipState.load(ctx.state.path)
        fresh.data["clip"].update(status="SUPERSEDED", superseded_by="replacement")
        fresh.data["concurrent_marker"] = "keep"
        fresh.save()
        return False

    monkeypatch.setattr(title_history, "published_status", supersede)
    assert _retitle(tmp_path) == 2
    fresh = ClipState.load(ctx.state.path)
    assert fresh.data["clip"]["status"] == "SUPERSEDED"
    assert fresh.data["concurrent_marker"] == "keep"
    assert "SUPERSEDED" in fresh.data["retitle_attempts"][-1]["outcome"]
    assert fresh.data["steps"] == original_steps
    assert (title.read_bytes(), receipt.read_bytes()) == (old_title, old_receipt)


def test_r5_retitle_checks_fresh_state_after_the_judges_pass(tmp_path, monkeypatch, ready):
    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    title = ctx.clip_dir / "title/title.txt"
    receipt = ctx.clip_dir / title_acceptance.RECEIPT
    before = title.read_bytes(), receipt.read_bytes()
    original_judge = step6_title.title_judge

    def supersede_after_judgment(*args, **kwargs):
        result = original_judge(*args, **kwargs)
        assert not isinstance(result, StepOutcome) and result["overall"] == "PASS"
        fresh = ClipState.load(ctx.state.path)
        fresh.data["clip"].update(status="SUPERSEDED", superseded_by="replacement")
        fresh.save()
        return result

    monkeypatch.setattr(step6_title, "title_judge", supersede_after_judgment)
    assert _retitle(tmp_path) == 2
    fresh = ClipState.load(ctx.state.path)
    assert "SUPERSEDED" in fresh.data["retitle_attempts"][-1]["outcome"]
    assert fresh.data["retitle_attempts"][-1]["cpa"]
    assert (title.read_bytes(), receipt.read_bytes()) == before


@pytest.mark.parametrize("by", ["step6", "review", "reviewer", "online", "online_kept"])
def test_r5_owner_verdict_overrides_receipt_provenance_for_frame(tmp_path, monkeypatch, ready, by):
    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    body = "李豆沙说“今天不下播了”"
    _asset(tmp_path, monkeypatch, approved_title_body=body)
    title = "【李豆沙】" + body
    _put_title_receipt(ctx, title, by)
    result = step6_title.title_current(ctx, [], frame_only=True)
    assert isinstance(result, str) and "频道主" in result
    assert step6_title.NAME_QUOTE_REASON in result
    assert title_acceptance.accepted(ctx.clip_dir)["by"] == by


def test_r5_a_different_owner_verdict_does_not_exempt_the_frame(tmp_path, monkeypatch, ready):
    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    _asset(tmp_path, monkeypatch, approved_title_body="她半分钟后真的破防了")
    _put_title_receipt(ctx, "【李豆沙】李豆沙“今天不下播了”", "step6")
    result = step6_title.title_current(ctx, [], frame_only=True)
    assert isinstance(result, StepOutcome) and result.reason == title_acceptance.NOT_ACCEPTED


def test_r5_owner_frame_does_not_bypass_a_stale_receipts_cover_check(tmp_path, monkeypatch, ready):
    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    body = "李豆沙“今天不下播了”"
    _asset(tmp_path, monkeypatch, approved_title_body=body)
    _put_title_receipt(ctx, "【李豆沙】" + body, "online")
    bad_cover = {**ACCEPTED_JUDGE, "cover": {"overall": "FAIL", "fail_reasons": ["封面不符"]}}
    monkeypatch.setattr(title_acceptance, "stale", lambda clip, _current: title_acceptance.accepted(clip))
    monkeypatch.setattr(step6_title, "cover_lines_on_cover", lambda _ctx: ["封面字"])
    monkeypatch.setattr(step6_title, "title_judge", lambda *_args, **_kwargs: bad_cover)
    result = step6_title.title_current(ctx, [])
    assert isinstance(result, StepOutcome) and not result.ok and "封面不符" in result.note
    assert step6_title.NAME_QUOTE_REASON in result.note


@pytest.mark.parametrize("by", ["step6", "owner", "online"])
@pytest.mark.parametrize("error", [title_editorial_method.AuthorityError, OSError])
def test_r5_unreadable_owner_verdict_stops_the_frame_recheck(tmp_path, monkeypatch, ready, by, error):
    """the frame recheck went on by the receipt's `by` alone when the owner's verdicts could not be read."""
    from src.autoslice.manual_lane import title_verdicts

    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    _put_title_receipt(ctx, "【李豆沙】李豆沙“今天不下播了”", by)
    monkeypatch.setattr(title_verdicts, "load_verdicts", lambda: (_ for _ in ()).throw(error("verdict unreadable")))
    with pytest.raises(InputUnreadable, match="频道主裁定.*verdict unreadable"):
        step6_title.title_current(ctx, [], frame_only=True)


def test_r5_invalid_encoding_in_owner_verdict_stops_the_frame_recheck(tmp_path, monkeypatch, ready):
    from src.autoslice.manual_lane import title_verdicts

    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    _put_title_receipt(ctx, "【李豆沙】李豆沙“今天不下播了”", "step6")
    bad = tmp_path / "invalid-verdict.json"
    bad.write_bytes(b"\xff")
    monkeypatch.setattr(title_verdicts, "VERDICTS", bad)
    with pytest.raises(InputUnreadable, match="utf-8"):
        step6_title.title_current(ctx, [], frame_only=True)


def test_r5_lock_busy_revision_run_still_checks_frame_on_resume(tmp_path, monkeypatch, ready):
    from src.autoslice.manual_lane import step10_check, step10_run

    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    _put_title_receipt(ctx, "【李豆沙】李豆沙“今天不下播了”", "step6")
    upload = step10_run._Run(ctx, ctx.clip_dir / "pkg")
    upload.state.update(done=["plan"], commands=[{"command": "run#1", "rc": 4}])
    with pytest.raises(step10_check.Stop) as stopped:
        upload._title_current()
    assert stopped.value.reason == title_acceptance.NOT_ACCEPTED
    assert step6_title.NAME_QUOTE_REASON in stopped.value.note


@pytest.mark.parametrize("mismatch", ["both", "package"])      # what goes out is the sealed package's title
def test_r5_upload_rejects_receipt_for_a_different_sealed_title(tmp_path, monkeypatch, ready, mismatch):
    from dataclasses import asdict
    from types import SimpleNamespace

    from src.autoslice.manual_lane import step10_check, step10_route, step10_run

    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    old = "【李豆沙】李豆沙“今天不下播了”"
    current = "【李豆沙】她半分钟后真的破防了"
    _put_title_receipt(ctx, current, "step6")
    if mismatch != "package":
        (ctx.clip_dir / "title/title.txt").write_text(old + "\n", encoding="utf-8")
    package = ctx.clip_dir / "pkg"
    (package / "pkg.title.txt").write_text((current if mismatch == "working" else old) + "\n", encoding="utf-8")
    route = step10_route.Route(step10_route.VIDEO, "clip", "测试", bvid="BVtest")
    ctx.upload_quote = "q"
    upload = step10_run._Run(ctx, package)
    upload.out.mkdir(exist_ok=True)
    (upload.out / step10_run.STATE_FILE).write_text(json.dumps({
        "schema": step10_run.SCHEMA, "seal_sha256": "seal", "route": asdict(route),
        "done": ["audit", "plan"], "commands": [], "polls": 0, "upload_started_at": None,
    }), encoding="utf-8")
    monkeypatch.setattr(step10_run, "load_rules", lambda: SimpleNamespace(
        revision=SimpleNamespace(by="test", quote="test"), upload_tool=(), audit_tool=()))
    for name in ("held", "guests_current", "cover_material"):
        monkeypatch.setattr(step10_run, name, lambda *_args: None)
    monkeypatch.setattr(step10_run, "sealed", lambda *_args: "seal")
    monkeypatch.setattr(step10_run._Run, "_revision", lambda _self: pytest.fail("must not send"))
    with pytest.raises(step10_check.Stop) as stopped:
        upload.execute()
    assert stopped.value.reason == title_acceptance.NOT_ACCEPTED
    assert "不是过判记录里的那条" in stopped.value.note


@pytest.mark.parametrize("title,names,subtitle", [
    ("【李豆沙】李豆沙大喊“今天不下播了”", ["李豆沙"], "[李豆沙] 今天不下播了"),
    ("【李豆沙×礼墨Sumi】礼墨回复“怎么又是我在抓炸弹”", ["李豆沙", "礼墨Sumi"], "[礼墨Sumi] 怎么又是我在抓炸弹"),
    ("【李豆沙】李豆沙刚问“你要勾哪？”", ["李豆沙"], "[李豆沙] 你要勾哪？"),
])
def test_r5_speech_verb_suffix_is_a_frame(title, names, subtitle):
    checks = step6_title.title_checks({"title": title, "on_stage": names}, names, _srt([(0, 2, subtitle)]))
    assert checks["failed"] == ["name_quote_frame"]


@pytest.mark.parametrize("body", [
    "大家都叫李豆沙“老奶”", "李豆沙“骗”她进了恐怖游戏", "李豆沙“骗”，她进了恐怖游戏",
    "李豆沙说“1234”", "安晚的小说“一个人的电影”真的很好看",
])
def test_r5_short_quotes_and_speech_ending_nouns_are_not_frames(body):
    checks = step6_title.title_checks({"title": "【李豆沙】" + body, "on_stage": []}, ["李豆沙", "安晚awa"], "")
    assert "name_quote_frame" not in checks["failed"]


def test_r5_name_collision_stays_a_frame_and_noun_suffixes_do_not():
    names = ["李豆沙", "安晚awa"]
    assert step6_title._name_quote_frame("一锅豆沙“怎么突然着火了”", names, "", [])
    for noun in ("小说", "传说", "学说", "解说"):
        assert not step6_title._name_quote_frame(f"安晚的{noun}“一个人的电影”", names, "", []), noun


@pytest.mark.parametrize("error", [title_editorial_method.AuthorityError, OSError])
def test_r5_review_stops_on_an_unreadable_verdict_instead_of_replacing_the_title(tmp_path, monkeypatch, ready, error):
    """the review's title replaced one the owner may have picked when his verdicts could not be read."""
    from src.autoslice.manual_lane import title_verdicts

    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    before = (ctx.clip_dir / "title/title.txt").read_bytes()
    monkeypatch.setattr(title_verdicts, "load_verdicts", lambda: (_ for _ in ()).throw(error("verdict unreadable")))
    with pytest.raises(InputUnreadable, match="verdict unreadable"):
        stage_package.apply_fixes(ctx, json.loads(_review({"title": "她半分钟后真的破防了"})))
    assert (ctx.clip_dir / "title/title.txt").read_bytes() == before


def _pick_spoken(tmp_path, answers):
    cpa = FakeCpa(answers)
    ctx = make_ctx(tmp_path / "w", remote=FakeRemote(), cpa=cpa)
    for path, text in (("subs/final.srt", "今天天气真好"), ("speaker/speaker.srt", "[李豆沙] 今天天气真好")):
        file = ctx.clip_dir / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(_srt([(0, 2, text)]), encoding="utf-8")
    return ctx, cpa, si.pick_title(ctx)


def test_name_quote_frame_and_nonframes_share_one_check_and_feedback():
    names = ["李豆沙", "礼墨Sumi", "安晚awa", "雾深Girimi"]
    subtitle = _srt([(0, 2, "[李豆沙] 你好今天真开心"), (2, 4, "[礼墨Sumi] 今天就结束了"),
                     (4, 6, "[连线] 没事的，你平时也是这样的"), (6, 8, "[李豆沙] 我喜欢mujica")])
    prefix = "【李豆沙×礼墨Sumi×安晚awa×雾深Girimi】"
    bad = ["李豆沙“你好今天真开心”", '豆沙 "你好今天真开心"', "小李「你好今天真开心」", "礼墨Sumi『今天就结束了』",
           "礼墨“今天就结束了”", '安晚awa "你好今天真开心"', "安晚“你好今天真开心”", "连线“你好今天真开心”", "未具名嘉宾“你好今天真开心”",
           "队友“你好今天真开心”", "联机时礼墨“今天就结束了”", "挖矿队友“你好今天真开心”", "李豆沙自问自答“因为你不够MVP啊”",
           "小礼“你好今天真开心”", "李姐“你好今天真开心”", 'Girimi "你好今天真开心"', "林墨“你好今天真开心”", "“礼墨『你好今天真开心』”"]
    for body in bad:
        cand = {"title": prefix + body, "on_stage": names}
        checks = step6_title.title_checks(cand, names, subtitle, name_aliases=["小礼"])
        assert "name_quote_frame" in checks["failed"], body
        assert step6_title.NAME_QUOTE_REASON in checks["reasons"]
        cand["checks"] = checks
        assert step6_title.NAME_QUOTE_REASON in step6_title._feedback_text([cand])
    good = ["礼墨，你知道我看到消息的时候有多慌吗", "先说好我看恐怖片超吵的哦，“没事的，你平时也是这样的”",
            "我的直播间名字叫做“一个人的电影”吗", "李豆沙自问自答了“你好”",
            "李豆沙：“你好”", '“李豆沙你好”', '"李豆沙你好"', 'mujica“你好”',
            'SuperGirimi“你好”', "不是礼墨的“今天就结束了”"]
    for body in good:
        checks = step6_title.title_checks({"title": prefix + body, "on_stage": names}, names, subtitle,
                                          name_aliases=["小礼"])
        assert "name_quote_frame" not in checks["failed"], body


def test_generated_frame_stops_step6_and_rewrite_feedback_says_how(tmp_path, monkeypatch):
    _asset(tmp_path, monkeypatch, approved=False)
    body = "李豆沙“今天天气真好”"
    ctx, cpa, result = _pick_spoken(tmp_path, [_answer(_cand(body)) for _ in range(3)])
    assert isinstance(result, StepOutcome) and result.reason == title_acceptance.NOT_ACCEPTED
    assert _record(ctx)["chosen"]["checks"]["failed"] == ["name_quote_frame"]
    assert all(step6_title.NAME_QUOTE_REASON in p for p in cpa.title_prompts[1:])
    assert not (ctx.clip_dir / "title/title.txt").exists()


def test_review_checks_use_session_aliases(tmp_path, monkeypatch):
    session = {"recording_date": "2026-10-24", "speaker_mode": "uniform_host", "enablement_evidence": None,
               "participants": [["李豆沙"], ["礼墨Sumi", "小礼"]], "own_uploader_mids": [1]}
    ctx, _cpa, _calls = _package(tmp_path, monkeypatch, _review(), final=srt(3), doubts=[], session=session)
    checks = step6_title.checks_on(ctx, "【李豆沙×礼墨Sumi】小礼“句子1真的结束了”")
    assert "name_quote_frame" in checks["failed"]
    assert step6_title.NAME_QUOTE_REASON in checks["reasons"]


def test_canonicalization_cannot_introduce_a_frame_after_candidate_checks(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import writing_canon

    _asset(tmp_path, monkeypatch, approved=False)
    monkeypatch.setattr(writing_canon, "settle_title_cover", lambda ctx, title, cover, calls, **kwargs:
                        ("【李豆沙】李豆沙“句子1真的结束了”", cover, "规范化测试"))
    ctx, _cpa, result = _run_title(tmp_path, [_answer(_cand("她半分钟后真的破防了"))])
    assert isinstance(result, StepOutcome) and result.reason == title_acceptance.NOT_ACCEPTED
    assert step6_title.NAME_QUOTE_REASON in result.note and not (ctx.clip_dir / "title/title.txt").exists()


def test_owner_approved_frame_is_recorded_and_still_leaves_step6(tmp_path, monkeypatch):
    body = "李豆沙“今天天气真好”"
    _asset(tmp_path, monkeypatch, approved_title_body=body)
    ctx, _cpa, result = _pick_spoken(tmp_path, [_answer(_cand(body)) for _ in range(3)])
    chosen = _record(ctx)["chosen"]
    assert chosen["checks"]["failed"] == ["name_quote_frame"]
    assert chosen["owner_approved"] and not isinstance(result, StepOutcome)
    receipt = title_acceptance.load_receipt(ctx.clip_dir).receipt
    assert receipt["by"] == "owner" and receipt["title"] == "【李豆沙】" + body
    assert title_acceptance.problem(ctx.clip_dir) == ""
    skipped, calls = [], []
    assert not stage_package._title_fix(ctx, "她半分钟后真的破防了", skipped, calls)
    assert "channel owner chose" in skipped[0] and not calls
    assert title_acceptance.accepted(ctx.clip_dir)["title"] == "【李豆沙】" + body


@pytest.mark.parametrize("by", ["online", "online_kept"])
def test_online_frame_is_an_objection_and_keeps_the_title(tmp_path, monkeypatch, by):
    ctx, _cpa, _calls = _package(tmp_path, monkeypatch, _review(), final=srt(3), doubts=[])
    title = "【李豆沙】李豆沙“句子1真的结束了”"
    (ctx.clip_dir / "title/title.txt").write_text(title + "\n", encoding="utf-8")
    title_acceptance.write(ctx.clip_dir, title, by, ACCEPTED_JUDGE,
                           objections=["之前的异议"] if by == "online_kept" else [])
    note = step6_title.title_current(ctx, [])
    receipt = title_acceptance.accepted(ctx.clip_dir)
    assert receipt["by"] == "online_kept" and step6_title.NAME_QUOTE_REASON in receipt["objections"]
    if by == "online_kept":
        assert "之前的异议" in receipt["objections"]
    assert title in (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8")
    assert step6_title.NAME_QUOTE_REASON in note and title_acceptance.problem(ctx.clip_dir) == ""


def test_an_online_frame_is_kept_with_its_objection_and_no_judge(tmp_path, monkeypatch):
    """A published title a revision keeps is not judged (title_acceptance UNJUDGED,): a frame the mechanical
    check finds is recorded with it (`online_kept`), and no judge is asked."""
    ctx, _cpa, _calls = _package(tmp_path, monkeypatch, _review(), final=srt(3), doubts=[])
    title = "【李豆沙】李豆沙“句子1真的结束了”"
    (ctx.clip_dir / "title/title.txt").write_text(title + "\n", encoding="utf-8")
    title_acceptance.write(ctx.clip_dir, title, "online", ACCEPTED_JUDGE)
    assert "name_quote_frame" in step6_title.title_checks({"title": title, "on_stage": ["李豆沙"]},
                                                          ["李豆沙"], srt(3))["failed"]
    monkeypatch.setattr(step6_title, "title_judge", lambda *a, **k: pytest.fail("a kept published title is not judged"))
    result = step6_title.title_current(ctx, [])
    assert isinstance(result, str) and "照样沿用" in result
    receipt = title_acceptance.accepted(ctx.clip_dir)
    assert receipt["by"] == "online_kept" and step6_title.NAME_QUOTE_REASON in receipt["objections"]


def test_channel_projections_and_review_and_writer_receive_the_rule(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[2]
    rule = "「名字＋引号里的原话」这种署名框"
    for channel in ("huali", "sumi", "sumire"):
        source = root / "assets" / channel / "title_method/references/writer-prompt.md"
        method = json.loads((root / "assets" / channel / "title_editorial_method.json").read_text(encoding="utf-8"))
        assert rule in source.read_text(encoding="utf-8") and rule in method["writer"]
    template = (root / "docs/oss/assets/_template/title_method/references/writer-prompt.md").read_text(encoding="utf-8")
    assert rule in template and "李豆沙" not in template

    # Project a changed section 四 and feed the actual writer and review prompt builders.
    skill = fake_title_skill(tmp_path, monkeypatch)
    changed_line = ("判断时只问一句：**标题的最后一个分句是谁的话？** 是她的，或片里别人冲她说的，可以；"
                    "是编辑的点评或反问，作废。「名字“原话”」这种署名框不用，李豆沙“……”、礼墨“……”、队友“……”都算")
    path = skill / "references/writer-prompt.md"
    text = path.read_text(encoding="utf-8").replace("标题依据本片事实。", "标题依据本片事实。\n" + changed_line)
    path.write_text(text, encoding="utf-8")
    projection = tmp_path / "title_editorial_method.json"
    projection.write_text(json.dumps(title_editorial_method.projection_data(
        title_editorial_method.extract_title_editorial_method(skill)), ensure_ascii=False), encoding="utf-8")
    assert changed_line in title_authority.load_title_editorial_method().writer
    _asset(tmp_path, monkeypatch, approved=False)
    _writer_ctx, writer, _result = _run_title(tmp_path / "writer", [_answer(_cand("她半分钟后真的破防了"))])
    assert changed_line in writer.title_prompts[0]
    ctx, _cpa, _calls = _package(tmp_path / "clip-task", monkeypatch, _review(), final=srt(3), doubts=[])
    assert changed_line in stage_package.review_prompt(ctx)


def _ready(tmp_path, monkeypatch, *, cpa=None):
    pin_fake_host(monkeypatch)
    if cpa is None:
        cpa = ScriptedCpa({"boundary": BOUNDARY, "title": [TITLE],
                           "review": [_review(verdict="PASS"), _review(verdict="PASS")]})
    ctx, remote, report = _run(tmp_path, monkeypatch, cpa)
    assert report.stopped_at is None
    return _bind_ready(ctx, remote, cpa, monkeypatch)


@pytest.fixture(scope="module")
def ready(tmp_path_factory):
    """Build the default clip once, lazily under the lane's per-test offline fixtures.
    Custom judges and other test modules still use the independent _ready run."""
    root = tmp_path_factory.mktemp("retitle")

    @cache
    def template():
        with pytest.MonkeyPatch.context() as patch:
            ctx, remote, cpa = _ready(root, patch)
            return ctx, remote, cpa, stage_package._fmr, stage_package.description_text

    def restore(tmp_path, monkeypatch):
        original, host, judge, fmr, description = template()
        pin_fake_host(monkeypatch)
        monkeypatch.setattr(stage_package, "_fmr", fmr)
        monkeypatch.setattr(stage_package, "description_text", description)

        # The state, cover route and package manifest contain absolute product paths.
        shutil.copytree(root, tmp_path, dirs_exist_ok=True)
        for rel in ("state/clip.json", "clips/clip/title/candidates.json", "clips/clip/pkg/clip.member.json"):
            path = tmp_path / rel
            path.write_bytes(path.read_bytes().replace(bytes(root), bytes(tmp_path)))
        state = ClipState.load(tmp_path / "state/clip.json")

        # Fresh locks, thread-local storage, logs and answer queues for each test.
        remote = FakeRemote(on_script=host.on_script)
        remote.files = host.files.copy()
        remote.scripts = host.scripts.copy()
        cpa = ScriptedCpa(deepcopy(judge.answers))
        cpa._rows = judge._rows.copy()
        adapters = Adapters(remote=remote, cpa=cpa, danmaku=deepcopy(original.adapters.danmaku))
        ctx = replace(original, clip_dir=tmp_path / "clips/clip", state=state, session=state.data["session"], adapters=adapters)
        return _bind_ready(ctx, remote, cpa, monkeypatch)

    return restore


def _bind_ready(ctx, remote, cpa, monkeypatch):
    monkeypatch.setattr(cli, "_ctx", lambda task, cid, **kwargs: replace(
        ctx, state=ClipState.load(task / "state" / f"{cid}.json")))
    monkeypatch.setattr(title_history, "published_status", lambda ctx, cid: False)
    # A lock is a persistent coordination file; create it before snapshots for refusal tests.
    with clip_run_lock(ctx.state.path):
        pass
    return ctx, remote, cpa


def _retitle(task, title="她半分钟后真的破防了", by="审核甲", reason="更清楚"):
    return cli.main(["retitle", "--task-dir", str(task), "--cid", "clip",
                     "--title", title, "--by", by, "--reason", reason, "--on-media-host"])


def _snapshot(task):
    return {p.relative_to(task).as_posix(): p.read_bytes()
            for p in task.rglob("*") if p.is_file()}


def _assert_refusal_unchanged(task, before, *, outcome="拒绝"):
    after = _snapshot(task)
    state_path, process_path = "state/clip.json", "clips/clip/PROCESS.md"
    assert after[process_path].startswith(before[process_path])
    assert "人工改题" in after[process_path][len(before[process_path]):].decode("utf-8")
    old, new = json.loads(before[state_path]), json.loads(after[state_path])
    attempts = new.pop("retitle_attempts")
    assert attempts and attempts[-1]["outcome"].startswith(outcome)
    new["updated_at"] = old["updated_at"]
    assert new == old
    for path in before.keys() - {state_path, process_path}:
        assert after[path] == before[path], path
    extra = after.keys() - before.keys()
    allowed = set()
    for call in attempts[-1]["cpa"]:
        assert call["call_id"].startswith("retitle-")
        allowed.update(str(Path(call["file"] + suffix).relative_to(task)) for suffix in (".prompt.txt", ".completion.txt"))
        allowed.add(str(Path(call["cache_path"]).relative_to(task)))
    assert extra <= allowed


def test_reviewer_title_passes_both_judges_then_rebuilds_and_reviews_again(tmp_path, monkeypatch, ready):
    ctx, remote, cpa = ready(tmp_path, monkeypatch)
    previous = title_acceptance.accepted(ctx.clip_dir)
    title_acceptance.write(ctx.clip_dir, previous["title"], "step6", previous["judge"],
                           cover_lines=previous.get("cover_lines"), retitle_evidence="换个新标题", pair=pair_pass(previous["title"], previous.get("cover_lines") or ()))
    original_reviews = cpa.calls.count("review")
    assert _retitle(tmp_path) == 0
    receipt = title_acceptance.accepted(ctx.clip_dir)
    assert receipt["by"] == "reviewer" and receipt["reviewer"] == "审核甲" and receipt["review_reason"] == "更清楚"
    assert receipt["retitle_evidence"] == "换个新标题"
    assert receipt["title"] == "【李豆沙】她半分钟后真的破防了"
    assert receipt["judge"]["overall"] == "PASS" and receipt["pair"]["overall"] == "PASS"
    title_prompts = [p for call, p in cpa._rows if call.startswith("retitle-")]
    assert len(title_prompts) == 3 and any("破防了" in p and "半分钟" in p for p in title_prompts)
    new_state = ClipState.load(ctx.state.path)
    assert all(key not in new_state.data["steps"] for key in TITLE_REWIND)
    assert "review" not in new_state.data
    new_ctx = replace(ctx, state=new_state)
    before = len(remote.scripts)
    report = run_clip(new_ctx, STEPS)
    assert report.stopped_at is None, report.reason
    names = [name for name, _ in remote.scripts[before:]]
    assert names.count("s7-tags") == 1 and cpa.calls.count("review") == original_reviews + 1
    assert "她半分钟后真的破防了" in (ctx.clip_dir / "pkg/title.txt").read_text(encoding="utf-8")
    assert title_acceptance.problem(ctx.clip_dir) == ""
    with monkeypatch.context() as m:
        m.setattr(title_acceptance, "stale", lambda clip_dir, current: title_acceptance.accepted(clip_dir))
        assert isinstance(step6_title.title_current(new_ctx, []), str)
    refreshed = title_acceptance.accepted(ctx.clip_dir)
    assert refreshed["by"] == "reviewer" and refreshed["reviewer"] == "审核甲" and refreshed["review_reason"] == "更清楚"


def test_reviewer_title_supplies_the_imported_covers_actual_lines(tmp_path, monkeypatch, ready):
    ctx, _remote, cpa = ready(tmp_path, monkeypatch)
    state = ClipState.load(ctx.state.path)
    state.data["imported_cover"] = {"lines": ["导入的第一行", "导入的第二行"]}
    state.save()
    candidates = ctx.clip_dir / "title/candidates.json"
    data = json.loads(candidates.read_text(encoding="utf-8"))
    data["cover_lines"] = ["导入的第一行", "导入的第二行"]
    candidates.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert _retitle(tmp_path, "【李豆沙】她半分钟后真的破防了") == 0
    prompts = [p for call, p in cpa._rows if call.startswith("retitle-") and "-pair" not in call]
    assert len(prompts) == 1 and all("导入的第一行" in p and "导入的第二行" in p for p in prompts)
    receipt = title_acceptance.accepted(ctx.clip_dir)
    assert receipt["by"] == "reviewer" and "cover" not in receipt["judge"]


@pytest.mark.parametrize("passes", [True, False])
def test_reviewer_judge_keeps_call_records_in_the_clips_ordinary_directory(tmp_path, monkeypatch, ready, passes):
    ctx, remote, _cpa = ready(tmp_path, monkeypatch)

    class RemoteWritingCpa(FakeCpa):
        def ask(self, **kwargs):
            with remote._lock:
                remote.files[f"{kwargs['remote_dir']}/cpa/{kwargs['call_id']}.out.json"] = b"temporary"
            return super().ask(**kwargs)

    cpa = RemoteWritingCpa([], pair=[] if passes else [pair_fail()])
    monkeypatch.setattr(cli, "_ctx", lambda task, cid, **kwargs: replace(
        ctx, state=ClipState.load(ctx.state.path), adapters=replace(ctx.adapters, cpa=cpa)))
    before = dict(remote.files)
    assert _retitle(tmp_path) == (0 if passes else 2)
    assert all(remote.files[path] == value for path, value in before.items())
    extra = remote.files.keys() - before.keys()
    assert len(extra) == 3 and all(path.startswith(ctx.remote_dir + "/cpa/retitle-") for path in extra)
    assert not any(name.startswith("retitle-clean-") for name, _ in remote.scripts)


def test_retitle_same_local_and_remote_directory_never_cleans_it(tmp_path, monkeypatch, ready):
    ctx, remote, _cpa = ready(tmp_path, monkeypatch)
    original_script = remote.on_script
    remote.on_script = lambda name, body, adapter: (RemoteResult(1, "", "cleanup refused")
        if name.startswith("retitle-clean-") else original_script(name, body, adapter))
    marker = ctx.clip_dir / "keep.txt"
    marker.write_text("original clip contents", encoding="utf-8")
    monkeypatch.setattr(cli, "_ctx", lambda task, cid, **kwargs: replace(
        ctx, state=ClipState.load(ctx.state.path), remote_dir=str(ctx.clip_dir)))
    assert _retitle(tmp_path) == 0
    assert marker.read_text(encoding="utf-8") == "original clip contents"
    assert title_acceptance.problem(ctx.clip_dir) == ""
    assert not any(name.startswith("retitle-clean-") for name, _ in remote.scripts)


@pytest.mark.parametrize("reason_kind", ["frame", "banned", "publish", "fact", "pair", "cover"])
def test_reviewer_refusal_leaves_original_files_unchanged(tmp_path, monkeypatch, ready, capsys, reason_kind):
    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    if reason_kind in {"fact", "pair", "cover"}:
        from fakes import cover_fail
        cpa = FakeCpa([], judge=[judge_fail("事实不符")] if reason_kind == "fact" else
                      [cover_fail("封面不符")] if reason_kind == "cover" else [],
                      pair=[pair_fail()] if reason_kind == "pair" else [])
        monkeypatch.setattr(cli, "_ctx", lambda task, cid, **kwargs: replace(
            ctx, state=ClipState.load(ctx.state.path), adapters=replace(ctx.adapters, cpa=cpa)))
    titles = {"frame": "李豆沙“句子1真的结束了”", "banned": "她直接变成一颗星星",
              "publish": "[李豆沙]她半分钟后真的破防了"}
    before = _snapshot(tmp_path)
    assert _retitle(tmp_path, titles.get(reason_kind, "她半分钟后真的破防了")) == 2
    output = capsys.readouterr().out
    expected = {"frame": "name_quote_frame", "banned": "title breaks", "publish": "talk_title_prefix_missing",
                "fact": "事实不符", "pair": "题封成对", "cover": "封面不符"}
    assert expected[reason_kind] in output
    _assert_refusal_unchanged(tmp_path, before)


def test_refused_retitle_can_refresh_the_history_readers_working_files(tmp_path, monkeypatch, ready):
    published_status = title_history.published_status
    ctx, remote, _cpa = ready(tmp_path, monkeypatch)
    monkeypatch.setattr(title_history, "published_status", published_status)
    monkeypatch.setattr(title_history, "serve", lambda _request: (_ for _ in ()).throw(PermissionError("test")))
    original_script = remote.on_script

    def reader(name, body, adapter):
        if name == "s8-published-status":
            return RemoteResult(0, '{"published": false}', "")
        return original_script(name, body, adapter)

    remote.on_script = reader
    request = f"{ctx.remote_dir}/title/history_request.json"
    remote.files[request] = b"previous reader request"
    before = _snapshot(tmp_path)
    assert _retitle(tmp_path, "她直接变成一颗星星") == 2
    _assert_refusal_unchanged(tmp_path, before)
    assert json.loads(remote.files[request]) == {"candidate_id": "clip", "check_published": True}
    assert f"{ctx.remote_dir}/title/history_reader.py" in remote.files


@pytest.mark.parametrize("title,by,reason", [("", "审核甲", "理由"), ("标题", "", "理由"), ("标题", "审核甲", "")])
def test_retitle_argument_errors_are_not_attempts(tmp_path, monkeypatch, ready, title, by, reason):
    _ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    before = _snapshot(tmp_path)
    assert _retitle(tmp_path, title, by, reason) == 2
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("protection", ["verdict", "owner_receipt", "published_registry", "published_state",
                                        "published_upload", "published_file", "superseded", "lock"])
def test_reviewer_refuses_owner_published_or_busy_clip(tmp_path, monkeypatch, ready, capsys, protection):
    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    if protection == "verdict":
        _asset(tmp_path, monkeypatch)
    elif protection == "owner_receipt":
        current = (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8")
        title_acceptance.write(ctx.clip_dir, current, "owner", None)
    elif protection == "published_registry":
        monkeypatch.setattr(title_history, "published_status", lambda ctx, cid: True)
    elif protection == "published_state":
        state = ClipState.load(ctx.state.path)
        state.data["revised_from"] = {"cid": "original"}
        state.save()
    elif protection in {"published_upload", "superseded"}:
        state = ClipState.load(ctx.state.path)
        if protection == "published_upload":
            state.data["steps"]["upload"] = {"status": "DONE"}
        else:
            state.data["clip"].update(status="SUPERSEDED", superseded_by="replacement")
        state.save()
    elif protection == "published_file":
        online = ctx.clip_dir / "upload/online.json"
        online.parent.mkdir(parents=True, exist_ok=True)
        online.write_text("{}", encoding="utf-8")
    before = _snapshot(tmp_path)
    if protection == "lock":
        with clip_run_lock(ctx.state.path):
            locked = _snapshot(tmp_path)
            assert _retitle(tmp_path) == 2
            after = _snapshot(tmp_path)
            process_path = "clips/clip/PROCESS.md"
            assert after[process_path].startswith(locked[process_path])
            assert "CLIP_RUN_LOCK_BUSY" in after[process_path][len(locked[process_path]):].decode("utf-8")
            assert {k: v for k, v in after.items() if k != process_path} == {
                k: v for k, v in locked.items() if k != process_path}
        assert {k: v for k, v in _snapshot(tmp_path).items() if k != process_path} == {
            k: v for k, v in before.items() if k != process_path}
    else:
        assert _retitle(tmp_path) == 2
        _assert_refusal_unchanged(tmp_path, before)
    output = capsys.readouterr().out
    expected = ("CLIP_RUN_LOCK_BUSY" if protection == "lock" else "SUPERSEDED" if protection == "superseded" else
                "频道主已定标题" if protection in {"verdict", "owner_receipt"} else "只改标题")
    assert expected in output


def test_reviewer_receipt_must_remain_judged_and_have_attribution(tmp_path):
    title = "【李豆沙】一条新标题"
    (tmp_path / "title").mkdir()
    (tmp_path / "title/title.txt").write_text(title + "\n", encoding="utf-8")
    title_acceptance.write(tmp_path, title, "reviewer", ACCEPTED_JUDGE, reviewer="审核甲", review_reason="更清楚")
    assert title_acceptance.problem(tmp_path) == ""
    receipt = json.loads((tmp_path / title_acceptance.RECEIPT).read_text(encoding="utf-8"))
    receipt["judge"]["overall"] = "FAIL"
    (tmp_path / title_acceptance.RECEIPT).write_text(json.dumps(receipt), encoding="utf-8")
    assert title_acceptance.problem(tmp_path)
    del receipt["review_reason"]
    (tmp_path / title_acceptance.RECEIPT).write_text(json.dumps(receipt), encoding="utf-8")
    assert title_acceptance.load_receipt(tmp_path).status == "corrupt"


def test_a_quoted_word_inside_her_sentence_after_a_name_is_not_the_frame():
    from src.autoslice.manual_lane import step6_title

    names = ["李豆沙", "礼墨Sumi", "安晚awa"]
    assert not step6_title._name_quote_frame("安晚awa再好也有“死对头”", names, "", ["安晚"])
    assert not step6_title._name_quote_frame("安晚awa“死对头”", names, "", ["安晚"])
    assert step6_title._name_quote_frame("安晚awa“死对头又来了”", names, "", ["安晚"])
    assert step6_title._name_quote_frame("李豆沙自问自答“因为你不够MVP啊”", names, "", [])           # a line after a lead-in


@pytest.mark.parametrize("body,frame", [
    ("李豆沙“骗”她进了恐怖游戏", False),
    ("礼墨Sumi“假装”没听见她说话", False),
    ("李豆沙说“难 顶”了", False),
    ('礼墨说"1234"a', False),
    ("李豆沙答『好 呀』7", False),
    ("礼墨说「12345」了", True),
    ("礼墨“只有你在抓炸弹啊”哪有！", True),
    ("李豆沙“你好”", False),
    ("礼墨“今天直播就到这里结束了” 李豆沙“禁止结束了”", True),
    ("李豆沙自问自答“你好”", False),
    ("李豆沙“骗” 她进了恐怖游戏", False),
    ("李豆沙“骗”，她进了恐怖游戏", False),
    ("李豆沙“骗了她还没结束", True),
])
def test_frame_distinguishes_short_emphasis_from_a_quoted_line(body, frame):
    names = ["李豆沙", "礼墨Sumi"]
    checks = step6_title.title_checks({"title": "【李豆沙×礼墨Sumi】" + body, "on_stage": names}, names, "")
    assert ("name_quote_frame" in checks["failed"]) is frame


@pytest.mark.parametrize("body,names,subtitle", [
    ("李豆沙“骗”她进了恐怖游戏", ["李豆沙"], "[李豆沙] 我骗她进了恐怖游戏"),
    ("礼墨Sumi“假装”没听见她说话", ["李豆沙", "礼墨Sumi"], "[礼墨Sumi] 我假装没听见她说话"),
])
def test_quoted_emphasis_passes_the_complete_title_checks(body, names, subtitle):
    prefix = "【李豆沙×礼墨Sumi】" if len(names) > 1 else "【李豆沙】"
    checks = step6_title.title_checks({"title": prefix + body, "on_stage": names}, names, _srt([(0, 2, subtitle)]))
    assert checks["failed"] == []


def _put_title_receipt(ctx, title, by, *, cover=None, evidence=None):
    path = ctx.clip_dir / "title/title.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(title + "\n", encoding="utf-8")
    title_acceptance.write(ctx.clip_dir, title, by, None if by == "owner" else ACCEPTED_JUDGE,
                           cover_lines=cover, retitle_evidence=evidence, pair=pair_pass(title, cover or ()),
                           objections=["原有异议"] if by == "online_kept" else (),
                           reviewer="审核甲" if by == "reviewer" else None,
                           review_reason="更清楚" if by == "reviewer" else None)


def test_rerun_owner_verdict_overrides_an_older_owner_receipt(tmp_path, monkeypatch):
    from test_title_keep import _answer as keep_answer, _step6_ctx

    _asset(tmp_path, monkeypatch)
    ctx, _cpa, _remote = _step6_ctx(tmp_path / "task", [keep_answer("她半分钟后真的破防了")])
    _put_title_receipt(ctx, "【李豆沙】这一段她越讲越心虚了", "owner")
    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == "【李豆沙】她半分钟后真的破防了"
    assert _record(ctx)["chosen"]["owner_approved"] is True
    assert title_acceptance.accepted(ctx.clip_dir)["by"] == "step6"


def test_rerun_keeps_reviewer_candidate_when_retitle_evidence_is_already_satisfied(tmp_path, monkeypatch):
    from test_title_keep import _answer as keep_answer, _step6_ctx

    _asset(tmp_path, monkeypatch, approved=False, retitle_evidence="换个新标题")
    ctx, cpa, _remote = _step6_ctx(tmp_path / "task", [keep_answer("这一段她越讲越心虚了")])
    old = "【李豆沙】她半分钟后真的破防了"
    _put_title_receipt(ctx, old, "reviewer", cover=["破防了", "半分钟就崩"], evidence="换个新标题")
    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[0] == old and _record(ctx)["chosen"]["prior_accepted"] is True
    assert any(old in prompt for call, prompt in cpa._rows if call.startswith("title-judge"))
    receipt = title_acceptance.accepted(ctx.clip_dir)
    assert (receipt["by"], receipt["reviewer"], receipt["review_reason"]) == ("reviewer", "审核甲", "更清楚")


def test_rerun_judges_the_title_and_cover_lines_it_actually_keeps(tmp_path, monkeypatch):
    from test_title_keep import _answer as keep_answer, _step6_ctx

    _asset(tmp_path, monkeypatch, approved=False)
    ctx, cpa, _remote = _step6_ctx(tmp_path / "task", [keep_answer("她半分钟后真的破防了")])
    old = "【李豆沙】她把小猫抱回家了"
    _put_title_receipt(ctx, old, "owner", cover=["小猫", "抱回家"])
    real_judge = step6_title.title_judge
    judged = []

    def capture_judge(ctx, call_id, lines, title, cover, calls, **kwargs):
        judged.append((title, list(cover)))
        return real_judge(ctx, call_id, lines, title, cover, calls, **kwargs)

    monkeypatch.setattr(step6_title, "title_judge", capture_judge)
    picked = si.pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert picked[:2] == (old, ["小猫", "抱回家"])
    prompts = [prompt for call, prompt in cpa._rows if call.startswith("title-judge")]
    assert len(prompts) == 3
    assert judged == [(old, ["小猫", "抱回家"])]
    assert title_acceptance.accepted(ctx.clip_dir)["by"] == "step6"


def test_rerun_keeps_reviewer_provenance(tmp_path, monkeypatch):
    from test_title_keep import _answer as keep_answer, _step6_ctx

    _asset(tmp_path, monkeypatch, approved=False)
    ctx, _cpa, _remote = _step6_ctx(tmp_path / "task", [keep_answer("这一段她越讲越心虚了")])
    old = "【李豆沙】她半分钟后真的破防了"
    path = ctx.clip_dir / "title/title.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(old + "\n", encoding="utf-8")
    title_acceptance.write(ctx.clip_dir, old, "reviewer", ACCEPTED_JUDGE, reviewer="审核甲", review_reason="更清楚",
                           cover_lines=["破防了", "半分钟就崩"], pair=pair_pass(old, ["破防了", "半分钟就崩"] or ()))
    result = si.pick_title(ctx)
    assert not isinstance(result, StepOutcome), result
    receipt = title_acceptance.accepted(ctx.clip_dir)
    assert (receipt["title"], receipt["by"], receipt["reviewer"], receipt["review_reason"]) == (old, "reviewer", "审核甲", "更清楚")


@pytest.mark.parametrize("by", ["step6", "review", "reviewer"])
def test_old_automatic_receipt_with_frame_stops_at_title_current(tmp_path, monkeypatch, by):
    ctx, _cpa, _calls = _package(tmp_path, monkeypatch, _review(), final=srt(3), doubts=[])
    title = "【李豆沙】李豆沙“句子1真的结束了”"
    (ctx.clip_dir / "title/title.txt").write_text(title + "\n", encoding="utf-8")
    title_acceptance.write(ctx.clip_dir, title, by, ACCEPTED_JUDGE,
                           reviewer="审核甲" if by == "reviewer" else None,
                           review_reason="更清楚" if by == "reviewer" else None)
    result = step6_title.title_current(ctx, [])
    assert isinstance(result, StepOutcome) and not result.ok
    assert result.reason == title_acceptance.NOT_ACCEPTED and step6_title.NAME_QUOTE_REASON in result.note


def test_retitle_receipt_write_failure_does_not_change_existing_products(tmp_path, monkeypatch, ready):
    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    before_title = (ctx.clip_dir / "title/title.txt").read_bytes()
    before_receipt = (ctx.clip_dir / title_acceptance.RECEIPT).read_bytes()
    before_state = json.loads(ctx.state.path.read_text(encoding="utf-8"))
    original = title_acceptance.write

    def fail_receipt(*args, **kwargs):
        if len(args) > 2 and args[2] == "reviewer":
            raise OSError("injected receipt failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(title_acceptance, "write", fail_receipt)
    assert _retitle(tmp_path) == 2
    assert (ctx.clip_dir / "title/title.txt").read_bytes() == before_title
    assert (ctx.clip_dir / title_acceptance.RECEIPT).read_bytes() == before_receipt
    after = json.loads(ctx.state.path.read_text(encoding="utf-8"))
    assert after["steps"] == before_state["steps"] and after.get("review") == before_state.get("review")


def test_retitle_refuses_failed_imported_cover_judge(tmp_path, monkeypatch, ready, capsys):
    from fakes import cover_fail

    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    state = ClipState.load(ctx.state.path)
    state.data["imported_cover"] = {"lines": ["导入的第一行", "导入的第二行"]}
    state.save()
    cpa = FakeCpa([], judge=[cover_fail("封面内容不符")])
    monkeypatch.setattr(cli, "_ctx", lambda task, cid, **kwargs: replace(
        ctx, state=ClipState.load(ctx.state.path), adapters=replace(ctx.adapters, cpa=cpa)))
    old = (ctx.clip_dir / "title/title.txt").read_bytes()
    assert _retitle(tmp_path) == 2
    assert "封面内容不符" in capsys.readouterr().out
    assert (ctx.clip_dir / "title/title.txt").read_bytes() == old


def test_review_proposal_cannot_replace_reviewer_title_and_is_an_objection(tmp_path, monkeypatch, ready):
    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    assert _retitle(tmp_path) == 0
    state = ClipState.load(ctx.state.path)
    ctx = replace(ctx, state=state)
    proposal = "半分钟后她破防了"
    applied = stage_package.apply_fixes(ctx, json.loads(_review({"title": proposal})))
    assert not applied["title"] and any("reviewer" in line.lower() for line in applied["skipped"])
    assert any(d["kind"] == "title" and d["proposed"] == proposal for d in state.data["dissent"])
    assert title_acceptance.accepted(ctx.clip_dir)["by"] == "reviewer"


def test_frame_requires_a_speech_verb_for_nonadjacent_quotes():
    names = ["李豆沙", "礼墨Sumi", "安晚awa"]

    def check(title):
        return step6_title._name_quote_frame(title, names, "", [])

    assert check("李豆沙自问自答“今天不下播了”")
    assert check("礼墨说“今天不下播了”")
    assert check("李豆沙刚问“你要勾哪？”")
    assert not check("安晚awa再好也有“难以逾越的缺点”")
    assert not check("安晚awa再好也有“死对头”")
    for verb in step6_title.NAME_QUOTE_SPEECH_VERBS:
        assert check(f"李豆沙 {verb} “今天不下播了”"), verb
        assert check(f"李豆沙昨天刚{verb} “今天不下播了”"), verb
        assert not check(f"李豆沙昨天刚刚{verb} “今天不下播了”"), verb
    assert not check("李豆沙刚问，『今天不下播了』")
    assert not check("李豆沙刚问+『今天不下播了』")


@pytest.mark.parametrize("missing", ["stopped", "cover_file", "blank_lines"])
def test_retitle_requires_finished_step6_and_nonblank_cover(tmp_path, monkeypatch, ready, capsys, missing):
    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    if missing == "stopped":
        state = ClipState.load(ctx.state.path)
        state.data["steps"]["title_cover"]["status"] = "STOPPED"
        state.save()
    elif missing == "cover_file":
        (ctx.clip_dir / "cover/cover.png").unlink()
    else:
        candidates = ctx.clip_dir / "title/candidates.json"
        data = json.loads(candidates.read_text(encoding="utf-8"))
        data["cover_lines"] = ["", "  "]
        candidates.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    old = (ctx.clip_dir / "title/title.txt").read_bytes()
    assert _retitle(tmp_path) == 2
    assert "run" in capsys.readouterr().out.lower()
    assert (ctx.clip_dir / "title/title.txt").read_bytes() == old


@pytest.mark.parametrize("passed", [True, False])
def test_retitle_records_judge_calls_and_process_for_success_and_refusal(tmp_path, monkeypatch, ready, passed):
    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    if not passed:
        cpa = FakeCpa([], pair=[pair_fail()])
        monkeypatch.setattr(cli, "_ctx", lambda task, cid, **kwargs: replace(
            ctx, state=ClipState.load(ctx.state.path), adapters=replace(ctx.adapters, cpa=cpa)))
    before = ClipState.load(ctx.state.path).cpa_call_count()
    assert _retitle(tmp_path) == (0 if passed else 2)
    after = ClipState.load(ctx.state.path)
    assert after.cpa_call_count() == before + 3
    process = (ctx.clip_dir / "PROCESS.md").read_text(encoding="utf-8")
    assert all(text in process for text in ("审核甲", "更清楚", "半分钟后她破防了", "她半分钟后真的破防了"))
    assert "PASS" in process if passed else "题封成对" in process


@pytest.mark.parametrize("phase", ["receipt_rename", "title_rename", "forget_review", "audit"])
def test_retitle_commit_failures_report_the_actual_partial_state(tmp_path, monkeypatch, ready, phase):
    import os

    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    wide = ctx.clip_dir / "listen/wide-held"
    wide.mkdir(parents=True, exist_ok=True)
    (wide / "old.json").write_text("old listening", encoding="utf-8")
    focused = ctx.clip_dir / "cpa/review-held.prompt.txt"
    focused.write_text("old question", encoding="utf-8")
    before = _snapshot(tmp_path)
    old_title = (ctx.clip_dir / "title/title.txt").read_bytes()
    old_receipt = (ctx.clip_dir / title_acceptance.RECEIPT).read_bytes()
    if phase in {"receipt_rename", "title_rename"}:
        original = os.replace
        target = ctx.clip_dir / (title_acceptance.RECEIPT if phase == "receipt_rename" else "title/title.txt")

        def fail_replace(source, destination):
            if Path(destination) == target:
                raise OSError("injected rename failure")
            return original(source, destination)

        monkeypatch.setattr(os, "replace", fail_replace)
    elif phase == "forget_review":
        original = stage_package.forget_review

        def fail_forget(*args):
            original(*args)
            raise OSError("injected review deletion failure")

        monkeypatch.setattr(stage_package, "forget_review", fail_forget)
    else:
        original = cli._retitle_audit
        failed = False

        def fail_audit(*args, **kwargs):
            nonlocal failed
            original(*args, **kwargs)
            if not failed:
                failed = True
                raise OSError("injected audit failure")

        monkeypatch.setattr(cli, "_retitle_audit", fail_audit)
    assert _retitle(tmp_path) == 2
    assert not list((ctx.clip_dir / "title").glob(".*.tmp"))
    if phase == "receipt_rename":
        assert (ctx.clip_dir / "title/title.txt").read_bytes() == old_title
        assert (ctx.clip_dir / title_acceptance.RECEIPT).read_bytes() == old_receipt
        _assert_refusal_unchanged(tmp_path, before, outcome="错误")
    elif phase == "title_rename":
        assert (ctx.clip_dir / "title/title.txt").read_bytes() == old_title
        assert "不是过判记录里的那条" in title_acceptance.problem(ctx.clip_dir)
        monkeypatch.setattr(os, "replace", original)
        assert _retitle(tmp_path) == 0
        assert title_acceptance.problem(ctx.clip_dir) == ""
    else:
        assert title_acceptance.problem(ctx.clip_dir) == ""
        state = ClipState.load(ctx.state.path)
        assert state.data["retitle_attempts"][-1]["outcome"].startswith("错误" if phase == "forget_review" else "通过")
        assert not focused.exists()


@pytest.mark.parametrize("restart", ["run", "retitle"])
@pytest.mark.parametrize("has_metadata", [False, True])
def test_ordinary_entries_leave_old_retitle_directories_untouched(tmp_path, monkeypatch, ready, restart, has_metadata):
    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    legacy = ctx.clip_dir / (".retitle-" + "a" * 32)
    legacy.mkdir()
    (legacy / "keep.txt").write_text("do not touch", encoding="utf-8")
    if has_metadata:
        (legacy / "meta.json").write_text("{}", encoding="utf-8")
    if restart == "run":
        fresh = replace(ctx, state=ClipState.load(ctx.state.path))
        run_clip(fresh, STEPS, until=1)
    else:
        assert _retitle(tmp_path) == 0
    assert (legacy / "keep.txt").read_text(encoding="utf-8") == "do not touch"
    assert title_acceptance.problem(ctx.clip_dir) == ""


def test_reviewer_title_that_fails_on_step6_rerun_uses_the_next_candidate(tmp_path, monkeypatch):
    from test_title_keep import _answer as keep_answer, _step6_ctx

    _asset(tmp_path, monkeypatch, approved=False)
    ctx, _cpa, _remote = _step6_ctx(tmp_path / "task", [keep_answer("这一段她越讲越心虚了")])
    title = "【李豆沙】李豆沙“句子1真的结束了”"
    path = ctx.clip_dir / "title/title.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(title + "\n", encoding="utf-8")
    title_acceptance.write(ctx.clip_dir, title, "reviewer", ACCEPTED_JUDGE, reviewer="审核甲", review_reason="更清楚")
    result = si.pick_title(ctx)
    assert not isinstance(result, StepOutcome), result
    assert path.read_text(encoding="utf-8").strip() == "【李豆沙】这一段她越讲越心虚了"
    assert title_acceptance.accepted(ctx.clip_dir)["by"] == "step6"


def test_current_skill_receipt_still_fails_frame_before_package_and_upload(tmp_path, monkeypatch, ready):
    from src.autoslice.manual_lane import step10_check, step10_run

    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    title = "【李豆沙】李豆沙“句子1真的结束了”"
    (ctx.clip_dir / "title/title.txt").write_text(title + "\n", encoding="utf-8")
    title_acceptance.write(ctx.clip_dir, title, "step6", ACCEPTED_JUDGE)
    monkeypatch.setattr(title_acceptance, "stale", lambda *_args: None)
    package = stage_package.step8_package(ctx)
    assert not package.ok and package.reason == title_acceptance.NOT_ACCEPTED
    upload = step10_run._Run(ctx, ctx.clip_dir / "pkg")
    upload.state["done"] = []
    with pytest.raises(step10_check.Stop) as stopped:
        upload._title_current()
    assert stopped.value.reason == title_acceptance.NOT_ACCEPTED
    assert step6_title.NAME_QUOTE_REASON in stopped.value.note


@pytest.mark.parametrize("by", ["step6", "review", "reviewer", "owner", "online", "online_kept"])
def test_resumed_plan_checks_frame_before_upload_without_rejudging(tmp_path, monkeypatch, ready, by):
    from dataclasses import asdict

    from src.autoslice.manual_lane import step10_check, step10_route, step10_run

    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    title = "【李豆沙】李豆沙“句子1真的结束了”"
    (ctx.clip_dir / "title/title.txt").write_text(title + "\n", encoding="utf-8")
    title_acceptance.write(ctx.clip_dir, title, by, None if by == "owner" else ACCEPTED_JUDGE,
                           objections=["原有异议"] if by == "online_kept" else (),
                           reviewer="审核甲" if by == "reviewer" else None,
                           review_reason="更清楚" if by == "reviewer" else None)
    out = ctx.clip_dir / "upload"
    out.mkdir(exist_ok=True)
    route = step10_route.Route(step10_route.VIDEO, "clip", "测试已建计划", bvid="BVtest")
    state = {"schema": step10_run.SCHEMA, "seal_sha256": "seal", "route": asdict(route),
             "done": ["audit", "mk", "verify", "plan-dry", "plan", "status", "run-dry"],
             "commands": [], "polls": 0, "upload_started_at": None}
    (out / step10_run.STATE_FILE).write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(step10_run, "load_rules", lambda: object())
    monkeypatch.setattr(step10_run, "held", lambda _ctx: None)
    monkeypatch.setattr(step10_run, "sealed", lambda _ctx, _package: "seal")
    monkeypatch.setattr(step10_run, "guests_current", lambda _ctx: None)
    monkeypatch.setattr(step10_run, "cover_material", lambda _ctx: None)
    monkeypatch.setattr(title_acceptance, "stale", lambda *_args: pytest.fail("a made plan must not trigger a rejudge"))
    from types import SimpleNamespace

    def fake_job(_self, _route, *, allow_unverified_audio):
        assert allow_unverified_audio is False
        return SimpleNamespace(title=title)

    monkeypatch.setattr(step10_run._Run, "_job", fake_job)

    class ReachedPoll(Exception):
        pass

    monkeypatch.setattr(step10_run._Run, "_revision", lambda self: self._poll())
    monkeypatch.setattr(step10_run._Run, "_poll", lambda _self: (_ for _ in ()).throw(ReachedPoll()))
    upload = step10_run._Run(ctx, ctx.clip_dir / "pkg")
    if by in {"step6", "review", "reviewer"}:
        with pytest.raises(step10_check.Stop) as stopped:
            upload.execute()
        assert stopped.value.reason == title_acceptance.NOT_ACCEPTED
        assert step6_title.NAME_QUOTE_REASON in stopped.value.note
    else:
        with pytest.raises(ReachedPoll):
            upload.execute()
        if by == "owner":
            assert any(step6_title.NAME_QUOTE_REASON in note for note in upload.notes)
            assert title_acceptance.accepted(ctx.clip_dir)["by"] == "owner"
        else:
            assert step6_title.NAME_QUOTE_REASON in title_acceptance.objections(ctx.clip_dir)
            if by == "online_kept":
                assert "原有异议" in title_acceptance.objections(ctx.clip_dir)
    assert not upload.cpa


@pytest.mark.parametrize("started", ["first_upload", "revision_poll", "revision_done"])
def test_started_upload_is_not_interrupted_by_frame_recheck(tmp_path, monkeypatch, ready, started):
    from src.autoslice.manual_lane import step10_run

    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    upload = step10_run._Run(ctx, ctx.clip_dir / "pkg")
    upload.state["done"] = ["plan"]
    if started == "first_upload":
        upload.state["upload_started_at"] = "started"
    elif started == "revision_poll":
        upload.state["commands"].append({"command": "run#1", "rc": 6})
    else:
        upload.state["done"].append("run")
    monkeypatch.setattr(step6_title, "title_current", lambda *_args, **_kwargs: pytest.fail("upload already started"))
    upload._title_current()


def test_review_rerun_records_reviewer_title_objection_in_review_md(tmp_path, monkeypatch):
    cpa = ScriptedCpa({"boundary": BOUNDARY, "title": [TITLE],
                       "review": [_review(verdict="PASS"), _review({"title": "半分钟后她破防了"})]})
    ctx, _remote, _cpa = _ready(tmp_path, monkeypatch, cpa=cpa)
    assert _retitle(tmp_path) == 0
    fresh = replace(ctx, state=ClipState.load(ctx.state.path))
    report = run_clip(fresh, STEPS)
    assert report.stopped_at is None
    assert title_acceptance.accepted(ctx.clip_dir)["by"] == "reviewer"
    assert any(d["kind"] == "title" and "半分钟后她破防了" in d["proposed"]
               for d in fresh.state.data["review"]["dissent"])
    text = (ctx.clip_dir / "pkg/REVIEW.md").read_text(encoding="utf-8")
    assert "审稿人定题" in text and "半分钟后她破防了" in text and "保留审稿人写法" in text


def test_successful_retitle_leaves_old_cleanup_directories_untouched(tmp_path, monkeypatch, ready):
    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    legacy = ctx.clip_dir / (".retitle-done-" + "b" * 32)
    legacy.mkdir()
    (legacy / "keep.txt").write_text("do not touch", encoding="utf-8")
    assert _retitle(tmp_path) == 0
    fresh = replace(ctx, state=ClipState.load(ctx.state.path))
    run_clip(fresh, STEPS, until=1)
    assert (legacy / "keep.txt").read_text(encoding="utf-8") == "do not touch"
    assert title_acceptance.accepted(ctx.clip_dir)["by"] == "reviewer"


def test_reviewer_rerun_does_not_attribute_a_canonicalized_different_title(tmp_path, monkeypatch):
    from test_title_keep import _answer as keep_answer, _step6_ctx
    from src.autoslice.manual_lane import writing_canon

    _asset(tmp_path, monkeypatch, approved=False)
    ctx, _cpa, _remote = _step6_ctx(tmp_path / "task", [keep_answer("这一段她越讲越心虚了")])
    old = "【李豆沙】她半分钟后真的破防了"
    path = ctx.clip_dir / "title/title.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(old + "\n", encoding="utf-8")
    title_acceptance.write(ctx.clip_dir, old, "reviewer", ACCEPTED_JUDGE, reviewer="审核甲", review_reason="更清楚",
                           cover_lines=["破防了", "半分钟就崩"], pair=pair_pass(old, ["破防了", "半分钟就崩"] or ()))
    monkeypatch.setattr(writing_canon, "settle_title_cover", lambda _ctx, _title, cover, _calls, **kwargs:
                        ("【李豆沙】这一段她越讲越心虚了", cover, "规范化要求"))
    result = si.pick_title(ctx)
    assert not isinstance(result, StepOutcome), result
    assert path.read_text(encoding="utf-8").strip() == "【李豆沙】这一段她越讲越心虚了"
    assert title_acceptance.accepted(ctx.clip_dir)["by"] == "step6"


def test_fresh_title_explicitly_releases_reviewer_decision(tmp_path, monkeypatch):
    from test_title_keep import _answer as keep_answer, _no_adapters, _step6_ctx
    from src.autoslice.manual_lane import redo

    _asset(tmp_path, monkeypatch, approved=False)
    ctx, _cpa, _remote = _step6_ctx(tmp_path / "task", [keep_answer("这一段她越讲越心虚了")])
    old = "【李豆沙】她半分钟后真的破防了"
    path = ctx.clip_dir / "title/title.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(old + "\n", encoding="utf-8")
    title_acceptance.write(ctx.clip_dir, old, "reviewer", ACCEPTED_JUDGE, reviewer="审核甲", review_reason="更清楚")
    ctx.state.record("title_cover", ok=True, reason="", products={"title": str(path)}, cpa=[], note="")
    redo.redo_clip(task=tmp_path / "task", cid="clip", start="title_cover", adapters_for=_no_adapters, fresh_title=True)
    ctx.state = ClipState.load(ctx.state.path)
    result = si.pick_title(ctx)
    assert not isinstance(result, StepOutcome), result
    receipt = title_acceptance.accepted(ctx.clip_dir)
    assert receipt["title"] != old and receipt["by"] == "step6"


def test_interrupted_rewind_keeps_concurrent_lock_refusal_in_process(tmp_path, monkeypatch, ready):
    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    original = stage_package.forget_review

    def refuse_while_committing(*args):
        original(*args)
        assert _retitle(tmp_path, by="另一个审稿人") == 2
        raise OSError("injected failure after concurrent refusal")

    monkeypatch.setattr(stage_package, "forget_review", refuse_while_committing)
    assert _retitle(tmp_path) == 2
    process = (ctx.clip_dir / "PROCESS.md").read_text(encoding="utf-8")
    assert "另一个审稿人" in process and "CLIP_RUN_LOCK_BUSY" in process
    assert "injected failure after concurrent refusal" in process
    assert ClipState.load(ctx.state.path).data["retitle_attempts"][-1]["outcome"].startswith("错误")


@pytest.mark.parametrize("passed", [True, False])
def test_retitle_uses_the_clips_original_judge_and_remote(tmp_path, monkeypatch, ready, passed):
    from src.autoslice.manual_lane.adapters import LocalRemote, SshCpaJudge

    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    remote = LocalRemote(scripts_dir=ctx.remote_dir + "/steps")
    fake = FakeCpa([], pair=[] if passed else [pair_fail()])
    observed = []

    def ask(self, **kwargs):
        observed.append((self, self.remote, kwargs["remote_dir"], kwargs["call_id"]))
        return fake.ask(**kwargs)

    monkeypatch.setattr(SshCpaJudge, "ask", ask)
    judge = SshCpaJudge(remote)
    adapters = replace(ctx.adapters, remote=remote, cpa=judge)
    monkeypatch.setattr(cli, "_ctx", lambda task, cid, **kwargs: replace(
        ctx, state=ClipState.load(ctx.state.path), adapters=adapters))
    assert _retitle(tmp_path) == (0 if passed else 2)
    assert len(observed) == 3
    assert all(used is judge and used_remote is remote and directory == ctx.remote_dir and call_id.startswith("retitle-")
               for used, used_remote, directory, call_id in observed)
    assert remote.scripts_dir == ctx.remote_dir + "/steps"


def test_remote_judge_uses_the_ordinary_journal_without_a_retitle_lease(tmp_path, monkeypatch):
    from src.autoslice.manual_lane.adapters import SshCpaJudge

    scripts = []
    fake_remote = FakeRemote(on_script=lambda name, body, adapter:
                             (scripts.append(body) or RemoteResult(1, "", "offline fake")))
    monkeypatch.setattr(fake_remote, "put", lambda *_args: None)
    judge = SshCpaJudge(fake_remote)
    judge.ask(call_id="retitle-offline-title-judge-1", prompt_text="test", model="offline", effort="low", remote_dir="/clip")
    assert scripts and "--journal-dir" in scripts[0] and ".cpa-text-journal" in scripts[0]
    assert ".retitle-" not in scripts[0] and "flock -s 9" not in scripts[0]


def test_retitle_usage_and_fallback_are_visible_in_status_and_process(tmp_path, monkeypatch, ready, capsys):
    from src.autoslice.manual_lane import step_io

    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)

    class FallbackCpa(FakeCpa):
        def ask(self, **kwargs):
            if not kwargs["call_id"].endswith("--fallback"):
                return {"rc": 1, "complete": False, "reason": "CPA_QUOTA_REFUSED: test", "response_text": ""}
            kwargs["call_id"] = kwargs["call_id"].removesuffix("--fallback")
            result = super().ask(**kwargs)
            result["usage"] = {"input_tokens": 123, "output_tokens": 45}
            return result

    cpa = FallbackCpa([])
    # the chain has one definition (fallback_model_of; step_io.next_fallback_model and _cpa_fallback_of both read it)
    monkeypatch.setattr(step_io, "fallback_model_of", lambda model: "" if model == "fake-fallback" else "fake-fallback")
    monkeypatch.setattr(cli, "_ctx", lambda task, cid, **kwargs: replace(
        ctx, state=ClipState.load(ctx.state.path), adapters=replace(ctx.adapters, cpa=cpa)))
    assert _retitle(tmp_path) == 0
    state = ClipState.load(ctx.state.path)
    calls = state.data["retitle_attempts"][-1]["cpa"]
    assert len(calls) == 3 and all(c["usage"]["input_tokens"] == 123 for c in calls)
    assert all(Path(c["file"] + ".prompt.txt").is_file() for c in calls)
    assert "fake-fallback" in (ctx.clip_dir / "PROCESS.md").read_text(encoding="utf-8")
    assert cli.main(["status", "--task-dir", str(tmp_path), "--cid", "clip"]) == 0
    output = capsys.readouterr().out
    assert "retitle 审核甲 通过 cpa=3" in output and "title-judge→fake-fallback" in output
    assert f"cpa_calls_total={state.cpa_call_count()}" in output


@pytest.mark.parametrize("passes", [True, False])
def test_retitle_preserves_supersede_saved_after_initial_load(tmp_path, monkeypatch, ready, passes):
    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)

    def supersede_during_judgment(_ctx, _cid):
        current = ClipState.load(ctx.state.path)
        current.data["clip"].update(status="SUPERSEDED", superseded_by="replacement")
        current.data["concurrent_marker"] = "preserve this unrelated update"
        current.save()
        return False

    monkeypatch.setattr(title_history, "published_status", supersede_during_judgment)
    title = "她半分钟后真的破防了" if passes else "她直接变成一颗星星"
    assert _retitle(tmp_path, title) == 2
    current = ClipState.load(ctx.state.path)
    assert current.data["clip"]["status"] == "SUPERSEDED"
    assert current.data["clip"]["superseded_by"] == "replacement"
    assert current.data["concurrent_marker"] == "preserve this unrelated update"
    assert current.data["retitle_attempts"][-1]["outcome"].startswith("拒绝")


def test_retitle_interrupted_after_receipt_stops_step8_and_can_be_retried(tmp_path, monkeypatch, ready):
    import os

    class Interrupted(BaseException):
        pass

    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    old_title = (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8")
    receipt = ctx.clip_dir / title_acceptance.RECEIPT
    original = os.replace

    def interrupt_after_receipt(source, destination):
        result = original(source, destination)
        if Path(destination) == receipt:
            raise Interrupted()
        return result

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", interrupt_after_receipt)
        with pytest.raises(Interrupted):
            _retitle(tmp_path)
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8") == old_title
    assert title_acceptance.accepted(ctx.clip_dir)["title"] == "【李豆沙】她半分钟后真的破防了"
    assert "不是过判记录里的那条" in title_acceptance.problem(ctx.clip_dir)
    stopped = stage_package.step8_package(replace(ctx, state=ClipState.load(ctx.state.path)))
    assert not stopped.ok and "不是过判记录里的那条" in stopped.note
    assert _retitle(tmp_path) == 0
    assert title_acceptance.problem(ctx.clip_dir) == ""
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == "【李豆沙】她半分钟后真的破防了"


def test_retitle_interrupted_after_title_can_retry_and_finish_the_rewind(tmp_path, monkeypatch, ready):
    import os

    class Interrupted(BaseException):
        pass

    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    title_path = ctx.clip_dir / "title/title.txt"
    original = os.replace

    def interrupt_after_title(source, destination):
        result = original(source, destination)
        if Path(destination) == title_path:
            raise Interrupted()
        return result

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", interrupt_after_title)
        with pytest.raises(Interrupted):
            _retitle(tmp_path)
    assert title_acceptance.problem(ctx.clip_dir) == ""
    assert all(ClipState.load(ctx.state.path).step(key).get("status") == "DONE" for key in TITLE_REWIND)
    assert _retitle(tmp_path) == 0
    assert all(key not in ClipState.load(ctx.state.path).data["steps"] for key in TITLE_REWIND)


@pytest.mark.parametrize("by,reason", [("审核乙", "更清楚"), ("审核甲", "另一个理由")])
def test_identical_title_does_not_transfer_reviewer_authority(tmp_path, monkeypatch, ready, by, reason):
    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    assert _retitle(tmp_path) == 0
    receipt = (ctx.clip_dir / title_acceptance.RECEIPT).read_bytes()
    assert _retitle(tmp_path, by=by, reason=reason) == 2
    assert (ctx.clip_dir / title_acceptance.RECEIPT).read_bytes() == receipt


def test_speech_suffix_does_not_mistake_book_titles_for_attribution():
    names = ["李豆沙", "礼墨Sumi", "安晚awa"]
    for text in ("安晚的小说“一个人的电影”真的很好看", "礼墨推荐小说“死对头又来了”",
                 "安晚awa再好也有“死对头又来了”", "李豆沙昨天读“今天不下播了”"):
        assert not step6_title._name_quote_frame(text, names, "", []), text
    for text in ("李豆沙自问自答“今天不下播了”", "礼墨说“今天不下播了”", "李豆沙刚问“你要勾哪？”",
                 "礼墨 反问 『今天不下播了』", "李豆沙昨天说“今天不下播了”", "礼墨自称说“今天不下播了”"):
        assert step6_title._name_quote_frame(text, names, "", []), text


@pytest.mark.parametrize("proposal", ["她半分钟后真的破防了", "【李豆沙】她半分钟后真的破防了"])
def test_review_repeating_reviewer_title_does_not_record_an_objection(tmp_path, monkeypatch, ready, proposal):
    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    assert _retitle(tmp_path) == 0
    state = ClipState.load(ctx.state.path)
    applied = stage_package.apply_fixes(replace(ctx, state=state), json.loads(_review({"title": proposal})))
    assert not applied["title"]
    assert not any(d["kind"] == "title" for d in state.data.get("dissent", []))
    assert not any("named reviewer" in line for line in applied["skipped"])


def test_review_with_a_different_prefix_remains_an_objection(tmp_path, monkeypatch, ready):
    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    assert _retitle(tmp_path) == 0
    state = ClipState.load(ctx.state.path)
    proposal = "【李豆沙×礼墨Sumi】她半分钟后真的破防了"
    stage_package.apply_fixes(replace(ctx, state=state), json.loads(_review({"title": proposal})))
    assert any(d["kind"] == "title" and d["proposed"] == proposal for d in state.data["dissent"])


def test_retitle_first_judge_failure_records_all_calls_in_state_and_process(tmp_path, monkeypatch, ready):
    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)

    class FirstCallFails(FakeCpa):
        def ask(self, **kwargs):
            record = super().ask(**kwargs)
            if kwargs["call_id"].endswith(("-1", "-1--fallback")):      # the model and its fallback (§8) both fail
                record.update(rc=1, response_text="", stderr_tail="offline first failure")
            return record

    cpa = FirstCallFails([])
    monkeypatch.setattr(cli, "_ctx", lambda task, cid, **kwargs: replace(
        ctx, state=ClipState.load(ctx.state.path), adapters=replace(ctx.adapters, cpa=cpa)))
    before = _snapshot(tmp_path)
    assert _retitle(tmp_path) == 2
    _assert_refusal_unchanged(tmp_path, before)
    attempt = ClipState.load(ctx.state.path).data["retitle_attempts"][-1]
    calls = attempt["cpa"]
    assert len(calls) == 1 and calls[0]["rc"] == 1          # the fact judge failed: no pair judge after it
    assert attempt["proposed"] == "她半分钟后真的破防了" and "offline first failure" in attempt["outcome"]
    process = (ctx.clip_dir / "PROCESS.md").read_text(encoding="utf-8")
    assert all(call["call_id"] in process for call in calls)


def test_r6_frame_names_come_from_the_subtitles_speakers_too_and_lead_ins_are_speech():
    names = ["李豆沙"]
    subs = "1 0:01.00 [礼墨Sumi] 怎么又是我在抓炸弹\n"
    assert step6_title._name_quote_frame("礼墨“怎么又是我在抓炸弹”", names, subs, [])
    assert not step6_title._name_quote_frame("礼墨“怎么又是我在抓炸弹”", names, "", [])       # nobody of that name anywhere
    assert not step6_title._name_quote_frame("李豆沙的频道“午夜恐怖游戏直播间”突然停播了", names, "", [])
    assert step6_title._name_quote_frame("李豆沙回复“怎么又是我在抓炸弹”", names, "", [])
    assert step6_title._name_quote_frame("李豆沙大喊“今天真的不下播了”", names, "", [])


def test_r6_the_owners_title_is_recognised_in_its_canonical_spelling(tmp_path, monkeypatch, ready):
    ctx, _remote, _cpa = ready(tmp_path, monkeypatch)
    monkeypatch.setattr(step6_title.normalize, "canon_text", lambda text: (text.replace("李豆莎", "李豆沙"), []))
    _asset(tmp_path, monkeypatch, approved_title_body="李豆莎说“今天晚上真的不下播了”")
    _put_title_receipt(ctx, "【李豆沙】李豆沙说“今天晚上真的不下播了”", "step6")
    result = step6_title.title_current(ctx, [], frame_only=True)
    assert isinstance(result, str) and "频道主" in result
