"""Offline regressions for the adjudicated third quota-guard round."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path

import pytest

from src.autoslice.lane_publish import bili, first, manifest, registry
from src.autoslice.lane_publish.cli import main
from src.autoslice.lane_publish.common import Refused
from src.autoslice.manual_lane import auto_run, cli, step10_run
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.runner import run_clip
from src.autoslice.manual_lane.state import ClipState
from test_auto_round import _auto_cli, _released, clip
from test_lane_publish import _first, _made, _sha
from test_lane_publish import host as host
from test_step10_upload import World, _runner_steps


def test_01_upload_matches_expected_manifest_under_lock(host, tmp_path, capsys):
    man = _made(host, tmp_path)
    expected = _sha(man)
    # A replacement is a valid manifest with different bytes, not a broken package.
    doc = json.loads(man.read_text())
    doc["quote"] = "a later authorization"
    man.write_text(json.dumps(doc))
    assert main(["upload", "--manifest", str(man), "--expect-sha256", expected]) == 3
    assert "没有投出" in capsys.readouterr().err
    assert not host.runs


def test_01_verify_checks_the_same_expected_manifest_bytes(host, tmp_path, capsys):
    man = _made(host, tmp_path)
    expected = _sha(man)
    man.write_text(man.read_text() + "\n")
    assert main(["verify", "--manifest", str(man), "--expect-sha256", expected]) == 3
    assert "没有投出" in capsys.readouterr().err
    assert not host.runs


def test_01_release_and_upload_use_bytes_read_by_verify(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first")
    original = w.host.remote.on_script
    verified = []

    def replace_after_verify(name, body, remote):
        result = original(name, body, remote)
        if name == "s10-verify":
            man = w.out / "authorized-upload-manifest.json"
            verified.append(_sha(man))
            man.write_text('{"replacement":true}')
        return result

    w.host.remote.on_script = replace_after_verify
    w.run()
    release = json.loads((w.out / "upload_state.json").read_text())["human_release"]["manifest_sha256"]
    assert release == verified[0]
    assert w.host.args("s10-verify")[-2:] == ["--expect-sha256", verified[0]]
    assert w.host.args("s10-upload")[-2:] == ["--expect-sha256", verified[0]]


def test_01_unattended_retry_reverifies_a_changed_manifest(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[8, 0])
    clock = [1000.0]
    monkeypatch.setattr(step10_run, "_epoch", lambda: clock[0])
    w.ctx.unattended = True
    w.host.quota_words = "blocked until 2000"
    assert w.run().reason == "UPLOAD_WAITING_QUOTA"
    man = w.out / "authorized-upload-manifest.json"
    man.write_text('{"replacement":true}')
    clock[0] = 2000.0
    assert w.run().ok
    assert w.host.names.count("s10-verify") == 2
    assert w.host.args("s10-verify", 1)[-2:] == ["--expect-sha256", _sha(man)]
    assert w.host.args("s10-upload", 1)[-2:] == ["--expect-sha256", _sha(man)]


def test_01_continuation_stops_if_verify_detects_replaced_manifest(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[8])
    clock = [1000.0]
    monkeypatch.setattr(step10_run, "_epoch", lambda: clock[0])
    w.host.quota_words = "blocked until 2000"
    assert w.run().reason == "UPLOAD_WAITING_QUOTA"
    path = w.out / "upload_state.json"
    state = json.loads(path.read_text())
    state["done"].remove("verify")
    path.write_text(json.dumps(state))
    w.ctx.unattended = True
    w.ctx.continue_released = True
    clock[0] = 2000.0
    original = w.host.remote.on_script

    def stale_verify(name, body, remote):
        if name == "s10-verify":
            (w.out / "verify.log").write_text("清单已不是放行/核验时的那份，没有投出")
            return RemoteResult(3, "", "")
        return original(name, body, remote)

    w.host.remote.on_script = stale_verify
    assert w.run().reason == "UPLOAD_RELEASE_STALE"
    assert w.host.names.count("s10-upload") == 1


def test_01_matching_manifest_is_read_while_upload_lock_is_held(host, tmp_path, monkeypatch, capsys):
    man = _made(host, tmp_path)
    original = manifest.load_checked

    def checked(path, *, expect_sha256=None):
        with pytest.raises(Refused, match="lock is busy"):
            with registry.first_upload_locked():
                pytest.fail("manifest must be read under the upload lock")
        return original(path, expect_sha256=expect_sha256)

    monkeypatch.setattr(manifest, "load_checked", checked)
    assert main(["upload", "--manifest", str(man), "--expect-sha256", _sha(man)]) == 0
    assert len(host.runs) == 1
    capsys.readouterr()


def test_01_step10_passes_release_hash_and_stale_upload_stops(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[8, 3])
    clock = [1000.0]
    monkeypatch.setattr(step10_run, "_epoch", lambda: clock[0])
    w.host.quota_words = "blocked until 2000"
    assert w.run().reason == "UPLOAD_WAITING_QUOTA"
    state = json.loads((w.out / "upload_state.json").read_text())
    digest = state["human_release"]["manifest_sha256"]
    assert w.host.args("s10-upload")[-2:] == ["--expect-sha256", digest]
    w.ctx.unattended = True
    w.ctx.continue_released = True
    clock[0] = 2000.0
    w.host.stale_words = "清单已不是放行/核验时的那份，没有投出"
    assert w.run().reason == "UPLOAD_RELEASE_STALE"
    assert w.host.args("s10-upload", 1)[-2:] == ["--expect-sha256", digest]


@pytest.mark.parametrize("result", ["noise", "fraction", "partial", "unbalanced", "other_module", "echo_only", "conflict",
                                   "zero", "empty", "read_error", "timeout", "refused", "quota", "quota_echo", "quota_module"])
def test_02_only_explicit_current_response_closes_dispatch(host, tmp_path, monkeypatch, capsys, result):
    man = _made(host, tmp_path)
    log_path = man.parent / "biliup-upload.log"
    log_path.write_text("ResponseData { code: 21566 }\n")  # previous invocation
    response = {"noise": "transport failed 21566\n", "fraction": "ResponseData { code: 21566.5 }\n",
                "partial": "ResponseData { code: 21566, partial\n",
                "unbalanced": "ResponseData { code: 21566, data: {}\n",
                "other_module": "other-module: ResponseData { code: 21566 }\n",
                "echo_only": "Error: ResponseData { code: 21566 }\n",
                "conflict": "ResponseData { code: 21566 }\nResponseData { code: 0 }\n",
                "zero": "ResponseData { code: 0 }\n",
                "empty": "", "read_error": "ResponseData { code: 21566 }\n", "timeout": "",
                "refused": "ResponseData { code: 1234 }\n", "quota": "ResponseData { code: 21566 }\n",
                "quota_echo": "ResponseData { code: 21566 }\nError: ResponseData { code: 21566 }\n",
                "quota_module": 'biliup::uploader::bilibili: ResponseData { code: 21566, message: "频繁" }\n'}[result]

    def run(_argv, *, cwd, log, timeout):
        with log.open("a", encoding="utf-8") as out:
            out.write(response)
        if result == "timeout":
            raise subprocess.TimeoutExpired("biliup", timeout)
        return 1

    monkeypatch.setattr(bili, "RUN", run)
    if result == "read_error":
        original = Path.open

        def open_path(path, *args, **kwargs):
            if path == log_path and args and args[0] == "rb":
                raise OSError("simulated read error")
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, "open", open_path)
    rc = main(["upload", "--manifest", str(man)])
    words = capsys.readouterr().err
    rows = registry.ledger_rows()
    if result in ("refused", "quota", "quota_echo", "quota_module"):
        assert rc == (5 if result == "refused" else 8)
        assert rows[-1]["event"] == "not_posted"
        assert rows[-1]["quota"] is (result != "refused")
    else:
        assert rc == 5 and "创作中心" in words
        assert rows[-1]["event"] == "dispatched"
        assert main(["quota", "--manifest", str(man)]) == 3
        assert "没有 BV" in capsys.readouterr().err


@pytest.mark.parametrize("change", ["hold", "supersede", "both"])
def test_04_recheck_revocation_after_busy_lock(tmp_path, monkeypatch, change):
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[4, 0])
    original = w.host.remote.on_script

    def revoke_after_busy(name, body, remote):
        result = original(name, body, remote)
        if name == "s10-upload" and result.rc == 4:
            if change in ("hold", "both"):
                (w.out / "HOLD").write_text("held")
            if change in ("supersede", "both"):
                state = ClipState.load(w.ctx.state.path)
                state.data["clip"].update(status="SUPERSEDED", superseded_by="new-clip")
                state.save()
        return result

    w.host.remote.on_script = revoke_after_busy
    result = run_clip(w.ctx, _runner_steps(w), upload=True, quote="q", deps={9: (), 10: (9,)})
    assert result.reason == ("UPLOAD_HELD" if change == "hold" else "UPLOAD_SUPERSEDED")
    assert w.host.names.count("s10-upload") == 1
    if change in ("supersede", "both"):       # held and replaced at once: the stop must not write over the replacement mark
        disk = ClipState.load(w.ctx.state.path)
        assert disk.data["clip"]["status"] == "SUPERSEDED"
        assert disk.data["clip"]["superseded_by"] == "new-clip"


def test_06_human_release_is_saved_during_quiet_quota_wait(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[8])
    monkeypatch.setattr(step10_run, "_epoch", lambda: 1000.0)
    w.host.quota_words = "blocked until 2000"
    w.ctx.unattended = True
    assert w.run().reason == "UPLOAD_WAITING_QUOTA"
    path = w.out / "upload_state.json"
    before = json.loads(path.read_text())
    assert "human_release" not in before
    names = list(w.host.names)
    w.ctx.unattended = False
    assert w.run().reason == "UPLOAD_WAITING_QUOTA"
    after = json.loads(path.read_text())
    assert after["human_release"]["manifest_sha256"] == _sha(w.out / "authorized-upload-manifest.json")
    assert [row["command"] for row in after["commands"][len(before["commands"]):]] == ["verify"]
    assert w.host.names[len(names):] == ["s10-verify"]


def test_07_preflight_reports_ledger_bvid(host, tmp_path, monkeypatch, capsys):
    man = _made(host, tmp_path)
    monkeypatch.setattr(first, "wait_public", lambda *_a, **_k: None)
    assert main(["upload", "--manifest", str(man)]) == 7
    capsys.readouterr()
    assert main(["quota", "--manifest", str(man)]) == 0
    assert "posted BV1test00001" in capsys.readouterr().out
    assert len(host.runs) == 1


def test_07_verified_receipt_preflight_does_not_say_available(host, tmp_path, capsys):
    _, receipt = _first(host, tmp_path, capsys)
    man = tmp_path / "upload1/authorized-upload-manifest.json"
    assert main(["quota", "--manifest", str(man)]) == 0
    assert capsys.readouterr().out.strip() == f"posted {receipt['bvid']}"
    assert len(host.runs) == 1


def test_07_posted_ledger_skips_new_duplicate_after_unrecorded_command(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[7, 0])
    assert w.run().reason == "UPLOAD_WAITING_LIVE"
    path = w.out / "upload_state.json"
    state = json.loads(path.read_text())
    state["commands"] = [row for row in state["commands"] if row["command"] != "upload"]
    state["recheck"]["completed_epoch"] = 1
    path.write_text(json.dumps(state))
    w.host.recheck = {"decision": "FULL_DUPLICATE", "block_upload": True,
                      "videos": [{"bvid": "BVother", "title": "other", "decision": "FULL_DUPLICATE"}]}
    original = w.host.remote.on_script

    def preflight_posted(name, body, remote):
        if name == "s10-quota":
            original(name, body, remote)
            return RemoteResult(0, "posted BV1test00001\n", "")
        return original(name, body, remote)

    w.host.remote.on_script = preflight_posted
    calls = w.host.names.count("s10-recheck")
    assert w.run().ok
    assert w.host.names.count("s10-recheck") == calls
    assert w.host.names.count("s10-upload") == 2


@pytest.mark.parametrize("problem", ["json", "read_error", "missing"])
def test_08_bad_upload_state_does_not_stop_round_and_is_reported(tmp_path, monkeypatch, capsys, problem):
    for cid in ("bad", "good"):
        clip(tmp_path, cid, {"review": {"status": "DONE"},
                             "upload": {"status": "STOPPED", "reason": auto_run.WAITING_QUOTA}})
        _released(tmp_path, cid)
    clip(tmp_path, "fresh")
    bad = tmp_path / "clips/bad/upload/upload_state.json"
    if problem == "json":
        bad.write_text("{broken")
    elif problem == "missing":
        bad.unlink()
    else:
        original = Path.read_text

        def read_text(path, *args, **kwargs):
            if path == bad:
                raise OSError("simulated inaccessible state")
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read_text)
    calls = _auto_cli(monkeypatch, paused=True)
    assert cli.cmd_auto(argparse.Namespace(task_dir=str(tmp_path), on_media_host=True, upload=True)) == 0
    report = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert sorted(cid for cid, *_ in calls) == ["fresh", "good"]
    assert report["release_unreadable"] == ["bad"]
    assert report["continued_released"] == ["good"]


@pytest.mark.parametrize("where", ["quota", "upload"])
def test_09_stale_policy_during_continuation_requires_new_release(tmp_path, monkeypatch, where):
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[8, 3])
    clock = [1000.0]
    monkeypatch.setattr(step10_run, "_epoch", lambda: clock[0])
    w.host.quota_words = "blocked until 2000"
    assert w.run().reason == "UPLOAD_WAITING_QUOTA"
    w.ctx.unattended = True
    w.ctx.continue_released = True
    clock[0] = 2000.0
    original = w.host.remote.on_script

    def stale(name, body, remote):
        if where == "quota" and name == "s10-quota":
            return RemoteResult(3, "", step10_run.STALE_POLICY)
        return original(name, body, remote)

    w.host.remote.on_script = stale
    assert w.run().reason == "UPLOAD_RELEASE_STALE"
    state = json.loads((w.out / "upload_state.json").read_text())
    assert "mk" not in state["done"] and "verify" not in state["done"]


def test_09_release_stale_without_ledger_is_reported_and_recorded(tmp_path, monkeypatch, capsys):
    clip(tmp_path, "lost", {"review": {"status": "DONE"},
                            "upload": {"status": "STOPPED", "reason": auto_run.RELEASE_STALE}})
    calls = _auto_cli(monkeypatch, paused=True)
    assert cli.cmd_auto(argparse.Namespace(task_dir=str(tmp_path), on_media_host=True, upload=True)) == 0
    report = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert not calls and report["release_stale"] == ["lost"]
    assert [(row["cid"], row["reason"], row["times"]) for row in report["stuck"]] == [
        ("lost", auto_run.RELEASE_STALE, 1)]
    ledger = json.loads(auto_run.ledger_path(tmp_path).read_text())
    assert ledger["clips"]["lost"]["stopped"]["times"] == 1


def test_11_verified_receipt_returns_without_runtime_configuration(host, tmp_path, monkeypatch, capsys):
    _, receipt = _first(host, tmp_path, capsys)
    man = tmp_path / "upload1/authorized-upload-manifest.json"
    missing = tmp_path / "missing-runtime"
    monkeypatch.setenv("AUTOSLICE_BASE", str(missing))
    assert main(["upload", "--manifest", str(man)]) == 0
    assert json.loads(capsys.readouterr().out) == receipt
    assert not missing.exists() and len(host.runs) == 1


@pytest.mark.parametrize(("path", "phrases"), [
    ("docs/pipeline/90-publish.md", ("默认位置的旧入口", "自定义 `--ledger`", "先合并成功投稿数", "ResponseData { code: N", "已有 BV 待续接")),
    ("docs/pipeline/manual-lane-supervision.md", ("release_unreadable", "按第 1 次", "等待配额时人工运行")),
])
def test_docs_describe_release_and_quota_boundaries(path, phrases):
    root = Path(os.environ.get("QUOTA_GUARD_DOCS_ROOT", Path(__file__).resolve().parents[2]))
    text = (root / path).read_text(encoding="utf-8")
    for phrase in phrases:
        assert phrase in text


def test_preflight_answer_is_read_from_the_last_stdout_line_only():
    """A warning on stderr or an earlier stdout line must not turn a clear answer into a failed command."""
    import inspect

    from src.autoslice.manual_lane import step10_run

    source = inspect.getsource(step10_run._Run._upload)
    assert "self.last.stdout.strip().splitlines()" in source
    assert 'words == "available"' not in source


LINE = "2026-11-29 02:24:19  INFO biliup::uploader::bilibili: "
REFUSAL = 'ResponseData { code: 21566, data: None, message: "投稿过于频繁，建议将APP升级至最新版本后再试", ttl: Some(1) }'


@pytest.mark.parametrize("extra, expected", [
    ("2026-11-29 02:24:13  INFO biliup::uploader::line: pre_upload: {\"name\":\"聊聊 ResponseData.mp4\"}\n"
     "2026-11-29 02:24:18  INFO biliup::uploader: Upload completed: 聊聊 ResponseData.mp4 => cost 5.21s\n", 21566),
    ("", 21566),
    (LINE + "ResponseData { code: 21566, data: None, mess\n", None),      # a response cut short beside a whole one: unknown
])
def test_a_title_naming_the_word_does_not_hide_an_explicit_refusal(tmp_path, monkeypatch, extra, expected):
    from types import SimpleNamespace

    log, video, cover = tmp_path / "biliup-upload.log", tmp_path / "v.mp4", tmp_path / "c.png"
    video.write_bytes(b"x")
    cover.write_bytes(b"x")
    cookies = tmp_path / "ck" / "cookies.json"
    cookies.parent.mkdir()
    cookies.write_text("{}")

    def run(argv, *, cwd, log, timeout):
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(extra + LINE + REFUSAL + "\nError: " + REFUSAL + "\n")
        return 1

    monkeypatch.setattr(bili, "RUN", run)
    out = bili.upload(SimpleNamespace(biliup_bin="/bin/true", cookies=cookies), video=video, cover=cover, title="聊聊 ResponseData",
                      tags=["a"], desc="d", policy={"copyright": 3, "source": "", "tid": 27}, log=log)
    assert out == (1, None, expected)
