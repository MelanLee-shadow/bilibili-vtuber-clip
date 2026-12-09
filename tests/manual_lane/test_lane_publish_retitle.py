"""The root side of a published retitle: lane_publish's metadata commands with `--preserve-type`, `--retitle-intent`,
`--retitle-plan-id`, and `retitle-pending` / `retitle-not-applied`, against the fake Bilibili of test_lane_publish.
The return codes and last stdout lines asserted here are the contract the lane's unprivileged side parses."""

from __future__ import annotations

import hashlib
import json

import pytest

from test_lane_publish import _first, host as fake_bili_host  # noqa: F401 - pytest fixture

from src.autoslice.lane_publish import metadata, registry
from src.autoslice.lane_publish.common import Refused
from src.autoslice.lane_publish.cli import main

@pytest.fixture
def host(fake_bili_host):  # noqa: F811
    return fake_bili_host


OLD = "【主播】测试标题"
NEW = "【主播】新的标题"


def _published(host, tmp_path, capsys):
    _, receipt = _first(host, tmp_path / "platform", capsys, title=OLD, name="clip")
    capsys.readouterr()
    return receipt["bvid"]


def _plan(tmp_path, bvid, capsys, *, preserve=True, title=NEW, name="r1"):
    d = tmp_path / name
    args = ["metadata-plan", "--bvid", bvid, "--title", title, "--authorized-by", "维护者", "--quote", "改", "--out", str(d / "plan.json"),
            "--journal", str(d / "journal.jsonl")] + (["--preserve-type"] if preserve else [])
    assert main(args) == 0
    capsys.readouterr()
    return d


def _intent(d, **over):
    value = {"clip_cid": "clip", "old_title": OLD, "target_title": NEW, "reviewer": "甲", "reason": "更清楚", "proposal": NEW}
    value.update(over)
    (d / "intent.json").write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return d / "intent.json"


def _run_args(d, intent):
    return ["metadata-run", "--plan", str(d / "plan.json"), "--journal", str(d / "journal.jsonl"), "--retitle-intent", str(intent)]


def _verify_args(d, plan_id):
    return ["metadata-verify-live", "--plan", str(d / "plan.json"), "--journal", str(d / "journal.jsonl"),
            "--out", str(d / "completed.json"), "--retitle-plan-id", plan_id]


def _events():
    return [r["event"] for r in registry.ledger_rows() if r["event"].startswith("RETITLE")]


def _plan_id(d):
    return json.loads((d / "plan.json").read_text(encoding="utf-8"))["plan_id"]


def test_preserve_type_is_recorded_in_the_plan_only_when_asked(host, tmp_path, capsys):
    bvid = _published(host, tmp_path, capsys)
    assert "retitle_copyright" in json.loads((_plan(tmp_path, bvid, capsys) / "plan.json").read_text())
    assert "retitle_copyright" not in json.loads((_plan(tmp_path, bvid, capsys, preserve=False, name="r2") / "plan.json").read_text())


def test_the_sent_row_is_written_by_the_tool_inside_the_lock_before_the_edit(host, tmp_path, capsys, monkeypatch):
    bvid = _published(host, tmp_path, capsys)
    d = _plan(tmp_path, bvid, capsys)
    seen: list[list[str]] = []
    edit = host.edit_archive

    def watched(payload):
        seen.append(_events())                      # at the moment the edit goes out the row is already in the ledger
        with pytest.raises(Exception, match="busy"):
            with registry.locked():                 # and the lane lock is held by the tool
                pass
        return edit(payload)

    monkeypatch.setattr(host, "edit_archive", watched)
    assert main(_run_args(d, _intent(d))) == 0
    assert capsys.readouterr().out.strip().splitlines()[-1] == "live" and seen == [[registry.RETITLE_SENT]]
    row = registry.pending_retitle(bvid=bvid)
    assert (row["plan_id"], row["bvid"], row["candidate_id"], row["clip_cid"], row["target_title"]) == (
        _plan_id(d), bvid, "clip", "clip", NEW) and row["sent_at"] and row["plan_path"] == str((d / "plan.json").absolute())
    # the plan's own run is not repeated, and no other edit passes while the row stands
    assert main(_run_args(d, d / "intent.json")) == 3
    assert main(["retitle-pending", "--bvid", bvid]) == 0
    assert capsys.readouterr().out.strip().splitlines()[-1] == f"pending {_plan_id(d)}"
    assert len(host.edits) == 1


@pytest.mark.parametrize("fault", ["missing", "title", "no-preserve", "hold"])
def test_a_refused_run_writes_no_row_and_sends_nothing(host, tmp_path, capsys, fault):
    bvid = _published(host, tmp_path, capsys)
    d = _plan(tmp_path, bvid, capsys, preserve=fault != "no-preserve")
    over = {"missing": {"reason": ""}, "title": {"target_title": "别的"}}.get(fault, {})
    if fault == "hold":
        (tmp_path / "HOLD").write_text("held")
        over = {"hold_path": str(tmp_path / "HOLD")}
    rc = main(_run_args(d, _intent(d, **over)))
    assert rc == (3 if fault == "hold" else 2) and not host.edits and not _events()


def test_an_explicit_platform_refusal_closes_the_row_and_an_unanswered_edit_does_not(host, tmp_path, capsys, monkeypatch):
    bvid = _published(host, tmp_path, capsys)
    d = _plan(tmp_path, bvid, capsys)
    monkeypatch.setattr(host, "edit_archive", lambda _p: (_ for _ in ()).throw(OSError("connection reset")))
    assert main(_run_args(d, _intent(d))) == 5
    assert _events() == [registry.RETITLE_SENT] and registry.pending_retitle(bvid=bvid)       # no answer: unresolved
    # the person's conclusion closes it (refused for a plan the ledger does not hold, or without who and why)
    assert main(["retitle-not-applied", "--plan-id", "p-none", "--by", "甲", "--reason", "查过"]) == 3
    assert main(["retitle-not-applied", "--plan-id", _plan_id(d), "--by", "甲", "--reason", ""]) == 2
    assert main(["retitle-not-applied", "--plan-id", _plan_id(d), "--by", "甲", "--reason", "创作中心没有这次改动"]) == 0
    assert capsys.readouterr().out.strip().splitlines()[-1] == f"not-applied {_plan_id(d)}"
    closed = registry.retitle_terminal(_plan_id(d))
    assert closed["confirmed_by"] == "甲" and registry.pending_retitle(bvid=bvid) is None
    assert main(["retitle-not-applied", "--plan-id", _plan_id(d), "--by", "甲", "--reason", "again"]) == 3      # nothing left to close
    # an explicit refusal by the platform is the conclusion itself, written by the tool
    d2 = _plan(tmp_path, bvid, capsys, name="r2")
    monkeypatch.setattr(host, "edit_archive", lambda _p: (_ for _ in ()).throw(RuntimeError("edit failed: {'code': 21001, 'message': 'x'}")))
    assert main(_run_args(d2, _intent(d2))) == 5
    last = registry.ledger_rows()[-1]
    assert (last["event"], last["confirmed_by"], last["plan_id"]) == (registry.RETITLE_NOT_APPLIED, "platform", _plan_id(d2))
    assert "21001" in last["reason"] and registry.pending_retitle(bvid=bvid) is None


@pytest.mark.parametrize("kind", ["not-yet", "not-applied", "type-changed", "other"])
def test_a_readback_that_does_not_show_the_plan_exits_9_with_its_kind_and_stays_open(host, tmp_path, capsys, monkeypatch, kind):
    bvid = _published(host, tmp_path, capsys)
    d = _plan(tmp_path, bvid, capsys)
    edit = host.edit_archive
    old_public = dict(host.public[bvid])

    def edited(payload):
        result = edit(payload)
        host.public[bvid] = old_public
        return result

    monkeypatch.setattr(host, "edit_archive", edited)
    assert main(_run_args(d, _intent(d))) == 6                         # edit sent; the public page has not changed yet
    capsys.readouterr()
    if kind == "not-applied":
        monkeypatch.setattr(metadata.Publish, "load", lambda: type("Wait", (), {"public_wait_s": 0})())
    if kind == "type-changed":
        host.public[bvid] = {**old_public, "copyright": 1}
    if kind == "other":
        host.public[bvid] = {**old_public, "title": "【主播】第三个标题"}
    assert main(_verify_args(d, _plan_id(d))) == 9
    assert capsys.readouterr().out.strip().splitlines()[-1] == f"mismatch {kind}"
    assert _events() == [registry.RETITLE_SENT] and not (d / "completed.json").exists()


def test_a_matching_readback_closes_the_row_once_and_a_person_closed_row_reports_it(host, tmp_path, capsys, monkeypatch):
    bvid = _published(host, tmp_path, capsys)
    d = _plan(tmp_path, bvid, capsys)
    old_public = dict(host.public[bvid])
    edit = host.edit_archive

    def edited(payload):
        result = edit(payload)
        host.public[bvid] = old_public
        return result

    monkeypatch.setattr(host, "edit_archive", edited)
    assert main(_run_args(d, _intent(d))) == 6
    host._publish(bvid)
    assert main(["metadata-verify-live", "--plan", str(d / "plan.json"), "--journal", str(d / "journal.jsonl"),
                 "--out", str(d / "completed.json")]) == 3             # without --retitle-plan-id the guard still stands
    assert main(_verify_args(d, _plan_id(d))) == 0
    assert main(_verify_args(d, _plan_id(d))) == 0                      # again: the same answer, no second ledger row
    assert _events() == [registry.RETITLE_SENT, registry.RETITLE_VERIFIED] and len(host.edits) == 1
    assert main(["retitle-pending", "--cid", "clip"]) == 0
    assert capsys.readouterr().out.strip().splitlines()[-1] == "none"
    # a plan whose row a person closed as not applied reads back as closed, never as done
    d2 = _plan(tmp_path, bvid, capsys, name="r2", title="【主播】再换一个")
    monkeypatch.setattr(host, "edit_archive", lambda _p: (_ for _ in ()).throw(OSError("no answer")))
    assert main(_run_args(d2, _intent(d2, target_title="【主播】再换一个", old_title=NEW))) == 5
    assert main(["retitle-not-applied", "--plan-id", _plan_id(d2), "--by", "甲", "--reason", "没生效"]) == 0
    capsys.readouterr()
    assert main(_verify_args(d2, _plan_id(d2))) == 9
    assert capsys.readouterr().out.strip().splitlines()[-1] == "mismatch closed-not-applied"


def test_an_already_live_title_is_not_sent_has_its_own_code_and_writes_no_row(host, tmp_path, capsys):
    bvid = _published(host, tmp_path, capsys)
    d = _plan(tmp_path, bvid, capsys)
    host.archives[bvid]["title"] = NEW                      # somebody else made the very same edit after the plan
    assert main(_run_args(d, _intent(d))) == metadata.ALREADY_LIVE == 10
    assert capsys.readouterr().out.strip().splitlines()[-1] == "already-live"
    assert not host.edits and not _events() and registry.pending_retitle(bvid=bvid) is None


@pytest.mark.parametrize("code, concluded", [(-500, False), (-503, False), (-504, False), (500, False), (502, False),
                                             (21001, True), (-400, True), (412, True), (-1, True), (499, True), (600, True)])
def test_only_a_non_server_side_code_counts_as_the_platform_refusing(host, tmp_path, capsys, monkeypatch, code, concluded):
    bvid = _published(host, tmp_path, capsys)
    d = _plan(tmp_path, bvid, capsys)
    monkeypatch.setattr(host, "edit_archive", lambda _p: (_ for _ in ()).throw(RuntimeError(f"edit failed: {{'code': {code}, 'message': 'x'}}")))
    assert main(_run_args(d, _intent(d))) == 5
    assert (registry.pending_retitle(bvid=bvid) is None) is concluded
    assert (registry.RETITLE_NOT_APPLIED in _events()) is concluded


def test_a_retitle_plan_runs_only_with_its_intent_and_is_verified_only_with_its_plan_id(host, tmp_path, capsys):
    bvid = _published(host, tmp_path, capsys)
    d = _plan(tmp_path, bvid, capsys)
    plain = ["metadata-run", "--plan", str(d / "plan.json"), "--journal", str(d / "journal.jsonl")]
    assert main(plain) == 3 and not host.edits and not _events()
    assert "改题计划" in capsys.readouterr().err
    assert main(_run_args(d, _intent(d))) == 0
    assert main(["metadata-verify-live", "--plan", str(d / "plan.json"), "--journal", str(d / "journal.jsonl"),
                 "--out", str(d / "completed.json")]) == 3 and not (d / "completed.json").exists()
    assert "改题计划" in capsys.readouterr().err
    assert main(_verify_args(d, _plan_id(d))) == 0
    # closed now, the receipt written: still not verifiable without the plan id
    assert main(["metadata-verify-live", "--plan", str(d / "plan.json"), "--journal", str(d / "journal.jsonl"),
                 "--out", str(d / "completed.json")]) == 3


@pytest.mark.parametrize("racer", ["verified", "not-applied"])
def test_the_state_is_rechecked_under_the_lock_before_the_terminal_row(host, tmp_path, capsys, monkeypatch, racer):
    bvid = _published(host, tmp_path, capsys)
    d = _plan(tmp_path, bvid, capsys)
    old_public, edit = dict(host.public[bvid]), host.edit_archive

    def edited(payload):
        result = edit(payload)
        host.public[bvid] = old_public
        return result

    monkeypatch.setattr(host, "edit_archive", edited)
    assert main(_run_args(d, _intent(d))) == 6
    host._publish(bvid)
    capsys.readouterr()
    real_read, raced = metadata._read_live, []

    def read_then_race(b):
        result = real_read(b)
        if not raced:                       # between this process's read and its lock, another one concludes the plan
            raced.append(True)
            if racer == "verified":
                assert main(_verify_args(d, _plan_id(d))) == 0
            else:
                assert main(["retitle-not-applied", "--plan-id", _plan_id(d), "--by", "甲", "--reason", "查过"]) == 0
        return result

    monkeypatch.setattr(metadata, "_read_live", read_then_race)
    rc = main(_verify_args(d, _plan_id(d)))
    if racer == "verified":
        assert rc == 0 and _events() == [registry.RETITLE_SENT, registry.RETITLE_VERIFIED]
    else:
        assert rc == 9 and capsys.readouterr().out.strip().splitlines()[-1] == "mismatch closed-not-applied"
        assert _events() == [registry.RETITLE_SENT, registry.RETITLE_NOT_APPLIED] and not (d / "completed.json").exists()
        assert registry.rows_for(registry.load()["entries"], bvid=bvid)[0]["publication_reconciliation"]["title"] == OLD


def test_a_poisoned_ledger_row_stops_only_the_manuscript_it_names(host, tmp_path, capsys):
    a = _published(host, tmp_path, capsys)
    _, other = _first(host, tmp_path / "platform-b", capsys, title="【主播】另一条", name="clip-b")
    b = other["bvid"]
    capsys.readouterr()
    registry.ledger_add(registry.RETITLE_VERIFIED, plan_id="ghost", bvid=a, candidate_id="clip")   # no send row for it
    with pytest.raises(Refused, match="没有匹配的未结案记录"):
        registry.require_no_pending_retitle(bvid=a)
    with pytest.raises(Refused, match="没有匹配的未结案记录"):
        registry.require_no_pending_retitle(candidate_id="clip")
    registry.require_no_pending_retitle(bvid=b)                      # the other manuscript is unaffected
    assert main(["metadata-plan", "--bvid", b, "--title", "【主播】再换", "--authorized-by", "维护者", "--quote", "改",
                 "--out", str(tmp_path / "pb.json"), "--journal", str(tmp_path / "jb.jsonl"), "--dry-run"]) == 0
    assert main(["metadata-plan", "--bvid", a, "--title", "【主播】再换", "--authorized-by", "维护者", "--quote", "改",
                 "--out", str(tmp_path / "pa.json"), "--journal", str(tmp_path / "ja.jsonl"), "--dry-run"]) == 3
    # duplicate sends and incomplete rows are scoped the same way; only a row naming no BV at all stops everything
    registry.ledger_add(registry.RETITLE_SENT, plan_id="p-dup", bvid=b)                             # no candidate id: incomplete, for b
    with pytest.raises(Refused):
        registry.require_no_pending_retitle(bvid=b)
    registry.ledger_add(registry.RETITLE_SENT, plan_id="p-nobv", candidate_id="clip-b")
    with pytest.raises(Refused, match="没有指明稿件"):
        registry.require_no_pending_retitle(bvid="BV1anything")


def test_the_run_and_verify_are_bound_to_the_plan_file_by_its_hash(host, tmp_path, capsys):
    bvid = _published(host, tmp_path, capsys)
    d = tmp_path / "r1"
    plan_args = ["metadata-plan", "--bvid", bvid, "--title", NEW, "--authorized-by", "维护者", "--quote", "改",
                 "--out", str(d / "plan.json"), "--journal", str(d / "journal.jsonl"), "--preserve-type"]
    assert main(["metadata-plan", *plan_args[1:], "--dry-run"]) == 0
    assert "plan_sha256" not in json.loads(capsys.readouterr().out)
    assert main(plan_args) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["plan_sha256"] == hashlib.sha256((d / "plan.json").read_bytes()).hexdigest()
    assert "plan_sha256" not in json.loads((d / "plan.json").read_text())
    wrong = ["--expect-plan-sha256", "0" * 64]
    assert main([*_run_args(d, _intent(d)), *wrong]) == 3 and not host.edits and not _events()
    assert main([*_run_args(d, d / "intent.json"), "--expect-plan-sha256", printed["plan_sha256"]]) == 0
    assert main([*_verify_args(d, _plan_id(d)), *wrong]) == 3
    assert main([*_verify_args(d, _plan_id(d)), "--expect-plan-sha256", printed["plan_sha256"]]) == 0


def test_retitle_pending_with_a_plan_id_says_how_the_ledger_holds_that_plan(host, tmp_path, capsys, monkeypatch):
    bvid = _published(host, tmp_path, capsys)
    d = _plan(tmp_path, bvid, capsys)

    def last(*args):
        assert main(["retitle-pending", "--bvid", bvid, *args]) == 0
        return capsys.readouterr().out.strip().splitlines()[-1]

    assert last() == "none" and last("--plan-id", "p-x") == "unknown p-x"
    assert main(_run_args(d, _intent(d))) == 0
    assert last("--plan-id", _plan_id(d)) == f"pending {_plan_id(d)}"
    assert main(_verify_args(d, _plan_id(d))) == 0
    capsys.readouterr()
    assert last("--plan-id", _plan_id(d)) == f"verified {_plan_id(d)}" and last() == "none"
