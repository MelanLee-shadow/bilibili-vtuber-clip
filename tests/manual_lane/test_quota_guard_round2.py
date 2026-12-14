"""Offline regression tests for the second quota-guard review."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from src.autoslice.lane_publish import bili, cover_rotation, first, registry
from src.autoslice.lane_publish.cli import main
from src.autoslice.lane_publish.common import GATE, Config, Refused
from src.autoslice.manual_lane import step10_run
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.runner import run_clip
from test_lane_publish import _first, _made, _quota_clock, _quota_stamp, _repost_rule, _sha
from test_lane_publish import host as host
from test_step10_upload import World, _runner_steps


def _legacy_ledger(host) -> Path:
    """The old upload tool's ledger file, which the lane still reads (registry.LEGACY_LEDGER)."""
    path = host.base / registry.LEGACY_LEDGER
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _legacy_row(ledger: Path, entry: dict) -> None:
    """One row as the old tool wrote it: compact JSON, one line, appended."""
    with ledger.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")


def test_round2_legacy_21566_blocks_lane_and_unreadable_is_unknown(host, tmp_path, monkeypatch, capsys):
    clock = _quota_clock(monkeypatch)
    man = _made(host, tmp_path)
    ledger = _legacy_ledger(host)
    _legacy_row(ledger, {"event": "UPLOAD_ATTEMPT_FINISHED", "quota_frequency_code": 21566,
                         "at": _quota_stamp(clock[0] - 20)})
    for command in ("quota", "upload"):
        assert main([command, "--manifest", str(man)]) == 8
        assert "21566" in capsys.readouterr().err
    assert not host.runs
    ledger.write_text("{bad json}\n")
    assert main(["quota", "--manifest", str(man)]) == 3
    assert "ledger" in capsys.readouterr().err.lower()
    assert not host.runs


def test_round2_only_the_new_log_segment_decides_quota(host, tmp_path, monkeypatch, capsys):
    clock = _quota_clock(monkeypatch)
    man = _made(host, tmp_path)
    replies = iter(("ResponseData { code: 21566 }\n", "unrelated transport failure\n"))

    def append(_argv, *, cwd, log, timeout):
        with Path(log).open("a", encoding="utf-8") as handle:
            handle.write(next(replies))
        return 1

    monkeypatch.setattr(bili, "RUN", append)
    assert main(["upload", "--manifest", str(man)]) == 8
    capsys.readouterr()
    clock[0] += 86402
    assert main(["upload", "--manifest", str(man)]) == 5
    assert registry.ledger_rows()[-1]["event"] == "dispatched"
    assert "创作中心" in capsys.readouterr().err
    assert main(["quota", "--manifest", str(man)]) == 3
    assert "没有 BV" in capsys.readouterr().err
    assert (man.parent / "biliup-upload.log").read_text().count("21566") == 1


def test_round2_only_the_new_log_segment_decides_bvid(host, tmp_path, monkeypatch):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"video")
    cover = tmp_path / "cover.png"
    cover.write_bytes(b"cover")
    log = tmp_path / "upload.log"
    log.write_text('ResponseData { "bvid": String("BV1234567890") }\n')

    def append(_argv, *, cwd, log, timeout):
        with log.open("a", encoding="utf-8") as handle:
            handle.write("connection failed\n")
        return 1

    monkeypatch.setattr(bili, "RUN", append)
    assert bili.upload(Config.load(), video=video, cover=cover, title="test", tags=[], desc="",
                       policy={"tid": 27, "copyright": 3, "source": ""}, log=log) == (1, None, None)


@pytest.mark.parametrize("missing_time", [False, True])
def test_round2_recheck_expires_after_quota_wait_and_old_states(tmp_path, monkeypatch, missing_time):
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[8, 0])
    clock = [1000.0]
    monkeypatch.setattr(step10_run, "_epoch", lambda: clock[0])
    w.host.quota_words = "account blocked until 30000"
    assert w.run().reason == "UPLOAD_WAITING_QUOTA"
    state_path = w.out / "upload_state.json"
    state = json.loads(state_path.read_text())
    if missing_time:
        state.get("recheck", {}).pop("completed_epoch", None)
        state_path.write_text(json.dumps(state))
    w.host.recheck = {"decision": "FULL_DUPLICATE", "block_upload": True,
                      "videos": [{"bvid": "BVother", "title": "existing", "decision": "FULL_DUPLICATE"}]}
    clock[0] = 30000.0
    assert w.run().reason == "UPLOAD_EXTERNAL_FULL_DUPLICATE"
    assert w.host.names.count("s10-recheck") == 2
    assert w.host.names.count("s10-upload") == 1


def test_round2_recheck_can_expire_while_waiting_for_upload_lock(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[4, 0])
    rules = Path(os.environ["MANUAL_LANE_RULES"])
    doc = json.loads(rules.read_text())
    doc["upload"]["recheck_max_age_s"] = 5
    rules.write_text(json.dumps(doc))
    clock = [1000.0]
    monkeypatch.setattr(step10_run, "_epoch", lambda: clock[0])
    monkeypatch.setattr(step10_run, "_sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    original = w.host.remote.on_script

    def introduce_duplicate(name, body, remote):
        result = original(name, body, remote)
        if name == "s10-upload" and result.rc == 4:
            w.host.recheck = {"decision": "FULL_DUPLICATE", "block_upload": True,
                              "videos": [{"bvid": "BVother", "title": "existing", "decision": "FULL_DUPLICATE"}]}
        return result

    w.host.remote.on_script = introduce_duplicate
    assert w.run().reason == "UPLOAD_EXTERNAL_FULL_DUPLICATE"
    assert w.host.names.count("s10-recheck") == 2
    assert w.host.names.count("s10-upload") == 1


@pytest.mark.parametrize("kind", ["unresolved", "type", "stale", "cover"])
def test_round2_preflight_and_upload_share_gate_order_and_are_read_only(host, tmp_path, monkeypatch, capsys, kind):
    clock = _quota_clock(monkeypatch)
    if kind == "stale":
        with monkeypatch.context() as old_rule:
            _repost_rule(old_rule)
            man = _made(host, tmp_path)
    else:
        man = _made(host, tmp_path)
    registry.ledger_add("not_posted", at=_quota_stamp(clock[0]), manifest_sha256="other", quota=True)
    expected = {"unresolved": "没有 BV", "type": "投稿类型", "stale": first.STALE_POLICY, "cover": "cover denied"}[kind]
    if kind == "unresolved":
        registry.ledger_add("dispatched", manifest_sha256=_sha(man))
    elif kind == "type":
        registry.ledger_add(first.TYPE_MISMATCH, bvid="BVbad", problems=["bad"])
    elif kind == "cover":
        def deny(*_args):
            raise Refused(GATE, "cover denied")
        monkeypatch.setattr(cover_rotation, "check", deny)
    before = {str(p.relative_to(tmp_path)): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert main(["quota", "--manifest", str(man)]) == 3
    assert expected in capsys.readouterr().err
    after = {str(p.relative_to(tmp_path)): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert after == before
    assert main(["upload", "--manifest", str(man)]) == 3
    assert expected in capsys.readouterr().err
    assert not host.runs


def test_round2_preflight_and_upload_refuse_missing_runtime(host, tmp_path, monkeypatch, capsys):
    man = _made(host, tmp_path)
    monkeypatch.setenv("AUTOSLICE_BASE", str(tmp_path / "missing-runtime"))
    results = []
    for command in ("quota", "upload"):
        rc = main([command, "--manifest", str(man)])
        results.append((rc, capsys.readouterr().err))
    assert results[0] == results[1] and results[0][0] != 0
    assert not (tmp_path / "missing-runtime").exists()


def test_round2_existing_receipt_avoids_upload_lock(host, tmp_path, capsys):
    _first(host, tmp_path, capsys)
    man = tmp_path / "upload1/authorized-upload-manifest.json"
    with registry.first_upload_locked():
        assert main(["quota", "--manifest", str(man)]) == 0
        assert main(["upload", "--manifest", str(man)]) == 0
    assert len(host.runs) == 1


def test_round2_preflight_stale_policy_rebuilds_manifest(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first")
    original = w.host.remote.on_script
    once = [True]

    def stale(name, body, remote):
        if name == "s10-quota" and once[0]:
            once[0] = False
            return RemoteResult(3, "", step10_run.STALE_POLICY + ": old policy")
        return original(name, body, remote)

    w.host.remote.on_script = stale
    assert w.run().reason == "UPLOAD_MANIFEST_STALE"
    state = json.loads((w.out / "upload_state.json").read_text())
    assert "mk" not in state["done"] and "verify" not in state["done"]
    assert w.run().ok
    assert w.host.names.count("s10-mk") == 2


def test_round2_other_uploader_uses_dedicated_retry_interval(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[8])
    rules = Path(os.environ["MANUAL_LANE_RULES"])
    doc = json.loads(rules.read_text())
    doc["upload"]["tools"]["upload"] = ["other_upload.py"]
    doc["upload"]["quota"].update(block_s=86400, retry_after_s=3600)
    rules.write_text(json.dumps(doc))
    w.host.quota_words = "quota refused"
    monkeypatch.setattr(step10_run, "_epoch", lambda: 5000.0)
    assert w.run().reason == "UPLOAD_WAITING_QUOTA"
    assert json.loads((w.out / "upload_state.json").read_text())["quota_retry_epoch"] == 8600.0
    assert "--expect-sha256" not in w.host.args("s10-upload")
    assert "--expect-sha256" not in w.host.args("s10-verify")


@pytest.mark.parametrize("event,fields", [("not_posted", {"quota": True}), ("posted", {"bvid": "BVother"})])
def test_round2_deadline_accounts_for_second_precision(host, tmp_path, monkeypatch, capsys, event, fields):
    clock = _quota_clock(monkeypatch)
    man = _made(host, tmp_path)
    count = 10 if event == "posted" else 1
    for n in range(count):
        registry.ledger_add(event, at=_quota_stamp(clock[0]), manifest_sha256=f"other-{n}", **fields)
    if event == "posted":
        monkeypatch.setattr(cover_rotation, "check", lambda *_args: None)
    clock[0] += 86400.8
    assert main(["quota", "--manifest", str(man)]) == 8
    assert f"until {int(clock[0]) + 1}" in capsys.readouterr().err
    clock[0] += 0.2
    assert main(["quota", "--manifest", str(man)]) == 0


def test_round2_waiting_does_not_append_commands_or_process(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[8])
    clock = [1000.0]
    monkeypatch.setattr(step10_run, "_epoch", lambda: clock[0])
    w.host.quota_words = "blocked until 2000"
    steps = _runner_steps(w)
    assert run_clip(w.ctx, steps, upload=True, quote="q", deps={9: (), 10: (9,)}).reason == "UPLOAD_WAITING_QUOTA"
    w.ctx.unattended = True
    w.ctx.continue_released = True
    state_path = w.out / "upload_state.json"
    process_path = w.ctx.clip_dir / "PROCESS.md"
    state_before = json.loads(state_path.read_text())
    process_before = process_path.read_bytes()
    calls_before = len(w.host.calls)
    assert run_clip(w.ctx, steps, upload=True, quote="q", deps={9: (), 10: (9,)}).reason == "UPLOAD_WAITING_QUOTA"
    assert len(w.host.calls) == calls_before
    assert json.loads(state_path.read_text())["commands"] == state_before["commands"]
    assert process_path.read_bytes() == process_before


@pytest.mark.parametrize("posted", [True, False])
def test_round2_same_candidate_changed_manifest_cannot_create_second_archive(host, tmp_path, monkeypatch, capsys, posted):
    _quota_clock(monkeypatch)
    man = _made(host, tmp_path)
    doc = json.loads(man.read_text())
    registry.ledger_add("dispatched", manifest_sha256="old-manifest", candidate_id=doc["candidate_id"])
    if posted:
        registry.ledger_add("posted", manifest_sha256="old-manifest", bvid="BV1234567890")
    for command in ("quota", "upload"):
        assert main([command, "--manifest", str(man)]) == 3
        words = capsys.readouterr().err
        assert ("BV1234567890" if posted else "发出") in words
        assert "修订" in words or "查清" in words
    assert not host.runs


def test_round2_candidate_after_explicit_not_posted_may_retry_with_new_manifest(host, tmp_path, monkeypatch, capsys):
    _quota_clock(monkeypatch)
    man = _made(host, tmp_path)
    doc = json.loads(man.read_text())
    registry.ledger_add("dispatched", manifest_sha256="old-manifest", candidate_id=doc["candidate_id"])
    registry.ledger_add("not_posted", manifest_sha256="old-manifest", quota=False, rc=1)
    assert main(["upload", "--manifest", str(man)]) == 0
    assert len(host.runs) == 1
    capsys.readouterr()


def test_round2_real_post_then_remade_manifest_never_dispatches_again(host, tmp_path, monkeypatch, capsys):
    man = _made(host, tmp_path)
    monkeypatch.setattr(first, "wait_public", lambda *_args, **_kw: None)
    assert main(["upload", "--manifest", str(man)]) == 7
    capsys.readouterr()
    doc = json.loads(man.read_text())
    original_digest = _sha(man)
    assert main(["make-manifest", "--video", doc["video"]["path"], "--cover", doc["cover"]["path"],
                 "--package-audit", doc["package_attestation"]["package_audit"]["path"], "--title", doc["title"],
                 "--tags", ",".join(doc["tags"]), "--authorized-by", "x", "--quote", "new release", "--out", str(man)]) == 0
    assert _sha(man) != original_digest
    capsys.readouterr()
    for command in ("quota", "upload"):
        assert main([command, "--manifest", str(man)]) == 3
        assert "BV1test00001" in capsys.readouterr().err
    assert len(host.runs) == 1


def test_round2_step_document_describes_lane_and_legacy_quota_sources():
    text = (Path(__file__).resolve().parents[2] / "docs/pipeline/90-publish.md").read_text()
    assert "lane_publish" in text and "not_posted" in text and "posted" in text
    assert "Creator" in text and "21566" in text
