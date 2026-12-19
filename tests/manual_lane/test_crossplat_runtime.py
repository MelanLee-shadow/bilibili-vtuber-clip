"""Cold-start paths on the native media host, with synthetic credentials and no network."""

import hashlib
import json
import os
import runpy
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from src.autoslice.manual_lane import adapters, cli, discover_media as media, preflight
from src.autoslice.manual_lane.clip_init import entry_source_name


@pytest.fixture
def local_host(tmp_path, monkeypatch):
    if os.geteuid() == 0:
        pytest.skip("the single-user path requires a non-root effective user")
    base, archive, work = (tmp_path / name for name in ("runtime", "archive", "work"))
    for path in (base, archive, work):
        path.mkdir(mode=0o700)
    lay = replace(media.layout(), autoslice_base=str(base), archive_root=str(archive), work_root=str(work),
                  recordings_direct_root="", speaker_v8={})
    python = Path(lay.remote_py)
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    repo = Path(lay.remote_repo)
    repo.parent.mkdir(parents=True, exist_ok=True)
    repo.symlink_to(preflight.REPO_ROOT)
    for module, key in ((adapters, "_LAYOUT"), (adapters, "layout"), (media, "layout"), (preflight, "layout")):
        monkeypatch.setattr(module, key, lay if key == "_LAYOUT" else lambda: lay)
    sudo = tmp_path / "sudo"
    sudo.write_text("#!/bin/sh\necho 'sudo: synthetic permission denial' >&2\nexit 91\n")
    sudo.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    for name in ("CPA_BASE_URL", "CPA_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    return lay, adapters.LocalRemote(scripts_dir=str(work / "steps"))


def _cpa_env(lay, mode):
    path = Path(lay.env_file("cpa"))
    path.write_text("CPA_BASE_URL=https://fixture.invalid/v1\nCPA_API_KEY=synthetic\n")
    path.chmod(mode)
    return path


@pytest.mark.parametrize("source", ["private_file", "inherited"])
def test_local_wrapper_uses_a_valid_credential_without_sudo(local_host, monkeypatch, source):
    lay, host = local_host
    if source == "private_file":
        _cpa_env(lay, 0o600)
    else:
        monkeypatch.setenv("CPA_BASE_URL", "https://fixture.invalid/v1")
        monkeypatch.setenv("CPA_API_KEY", "synthetic")
    command = '[ "$MANUAL_LANE_LOCAL_USER" = 1 ] && [ "$CPA_API_KEY" = synthetic ] && echo ready'
    assert host.run_script(name="credentials", body=adapters.root_script(command, env=["cpa"]), timeout=5) == (
        adapters.RemoteResult(0, "ready\n", ""))
    monkeypatch.setattr(preflight, "_channel_tree_digest", lambda: None)
    report = preflight.Report()
    preflight.host_checks(report, host, intro=False)
    assert any(line.startswith("正常") and "模型网关凭据" in line for line in report.lines)
    assert any(line.startswith("正常") and "录像根" in line for line in report.lines)
    assert not any("sudo" in line or "synthetic" in line for line in report.lines)
    assert any("RapidOCR" in line and "AUTOSLICE_OCR_PYTHON" in line for line in report.lines)
    ocr = Path(lay.autoslice_base) / "ocr python"
    ocr.write_text("#!/bin/sh\n[ \"$2\" = 'from rapidocr import RapidOCR' ]\n")
    ocr.chmod(0o755)
    monkeypatch.setenv("AUTOSLICE_OCR_PYTHON", str(ocr))
    report = preflight.Report()
    preflight.host_checks(report, host, intro=False)
    assert any(line.startswith("正常") and "RapidOCR" in line for line in report.lines)


@pytest.mark.parametrize("invalid", ["group_write", "group_write_parent", "dangling_link", "foreign_link"])
def test_local_credential_rejects_unsafe_file_even_with_inherited_values(local_host, monkeypatch, invalid):
    lay, host = local_host
    monkeypatch.setenv("CPA_BASE_URL", "https://fixture.invalid/v1")
    monkeypatch.setenv("CPA_API_KEY", "synthetic")
    if invalid == "group_write":
        _cpa_env(lay, 0o660)
    elif invalid == "group_write_parent":
        _cpa_env(lay, 0o600).parent.chmod(0o770)
    else:
        Path(lay.env_file("cpa")).symlink_to("missing" if invalid == "dangling_link" else "/usr/bin/true")
    result = host.run_script(name="unsafe", body=adapters.root_script("echo dispatched", env=["cpa"]), timeout=5)
    assert result.rc == 2 and "unsafe credential" in result.stderr and not result.stdout
    assert "synthetic" not in result.stderr


def test_root_owned_deployment_keeps_sudo(local_host, monkeypatch):
    from types import SimpleNamespace

    lay, host = local_host
    root_file = "/usr/bin/true"
    assert Path(root_file).stat().st_uid == 0
    monkeypatch.setattr(adapters, "_LAYOUT", SimpleNamespace(env_file=lambda _: root_file, remote_user=lay.remote_user))
    assert host.uses_sudo()
    result = host.run_script(name="root-owned", body=adapters.root_script("echo dispatched", env=["cpa"]), timeout=5)
    assert result.rc == 91 and "sudo: synthetic permission denial" in result.stderr and not result.stdout


def test_preflight_retains_permission_stderr_and_probes_icu(local_host, monkeypatch):
    from src.autoslice.manual_lane import subtitle_shape

    _, host = local_host
    monkeypatch.setattr(host, "uses_sudo", lambda: True)
    monkeypatch.setattr(preflight, "_channel_tree_digest", lambda: None)
    report = preflight.Report()
    preflight.host_checks(report, host, intro=False)
    assert any("[cpa] sudo: synthetic permission denial" in line for line in report.lines)
    assert any("[archive] sudo: synthetic permission denial" in line for line in report.lines)

    def missing(_):
        raise RuntimeError("subtitle word segmentation requires the system ICU library")

    monkeypatch.setattr(subtitle_shape, "word_boundaries", missing)
    report = preflight.preflight(None)
    assert any(line.startswith("缺") and "libicu" in line and "第 3 步" in line for line in report.lines)


def test_discovery_lists_both_formats_and_follows_archive_day_links(local_host, tmp_path, monkeypatch):
    lay, host = local_host
    date = "2026-12-11"
    room = Path(lay.archive_room_dir)
    room.mkdir()
    recordings = tmp_path / "recordings with spaces"
    recordings.mkdir()
    (room / date).symlink_to(recordings, target_is_directory=True)
    for index, suffix in enumerate((".flv", ".mp4")):
        name = f"1_20261211-{21 + index:02d}-00-00"
        (recordings / (name + suffix)).write_bytes(b"video")
        (recordings / (name + ".xml")).write_bytes(b"chat")
    assert media.list_dates(host)[0] == [date]
    inventory = media.inventory(host, date)
    assert inventory.exists and not inventory.lone_danmaku
    assert [(Path(s.path).suffix, s.size, s.xml_size) for s in inventory.segments] == [(".flv", 5, 4), (".mp4", 5, 4)]
    name = entry_source_name({"cid": "test", "segment_path": inventory.segments[-1].path})
    assert name == "1_20261211-22-00-00.mp4"
    direct = tmp_path / "direct"
    (direct / date).mkdir(parents=True)
    (direct / date / "1_20261211-21-00-00.mp4").write_bytes(b"direct video")
    monkeypatch.setattr(media, "direct_room", lambda: str(direct))
    direct_segment, archive_segment = media.inventory(host, date).segments
    assert direct_segment.path.startswith(str(direct)) and direct_segment.xml_size is None
    assert archive_segment.xml_size == 4
    (recordings / "undated.mp4").write_bytes(b"video")
    with pytest.raises(media.DiscoverError, match="RECORDING_NAME_WITHOUT_START"):
        media.inventory(host, date)


def test_status_and_listen_queue_on_a_new_channel(tmp_path, monkeypatch, capsys):
    from src.autoslice.manual_lane import channel

    monkeypatch.setattr(channel, "asset", lambda name: tmp_path / name)
    assert cli.main(["status", "--task-dir", str(tmp_path)]) == 0
    status = capsys.readouterr().out
    assert "暂无复核记录" in status and "FileNotFoundError" not in status
    seen = []

    def queue(out, plans, *, remote_for):
        seen.append(remote_for({"remote_dir": str(tmp_path / "media")}))
        return {}

    monkeypatch.setattr(cli, "write_queue", queue)
    args = ["listen-queue", "--task-dir", str(tmp_path)]
    assert cli.main([*args, "--on-media-host"]) == 0 and isinstance(seen[-1], adapters.LocalRemote)
    assert cli.main(args) == 0 and isinstance(seen[-1], adapters.SshRemote)


def test_step7_tool_uses_explicit_local_environment_and_binds_endpoint(local_host, monkeypatch, tmp_path):
    from scripts import suggest_upload_tags

    lay, _ = local_host
    endpoint = "https://fixture.invalid/v1"
    monkeypatch.setenv("CPA_BASE_URL", endpoint + "/")
    monkeypatch.setenv("CPA_API_KEY", "synthetic")
    monkeypatch.setenv("MANUAL_LANE_LOCAL_USER", "1")
    monkeypatch.setenv("MANUAL_LANE_REMOTE_REPO", str(preflight.REPO_ROOT))
    monkeypatch.setenv("AUTOSLICE_BASE", lay.autoslice_base)
    title, srt, out = (tmp_path / name for name in ("title.txt", "final.srt", "tags.json"))
    title.write_text("title")
    srt.write_text("test")
    seen = []

    def build(config):
        seen.append(config)
        return lambda _prompt: pytest.fail("test does not send to the provider")

    def generate(title, srt, *, reading, llm_call):
        assert llm_call.provider_runtime_binding["provider_endpoint_sha256"] == hashlib.sha256(endpoint.encode()).hexdigest()
        return {"status": "OK", "final_tags": ["直播切片"]}

    monkeypatch.setattr(suggest_upload_tags, "build_llm_call", build)
    monkeypatch.setattr(suggest_upload_tags, "generate_upload_tags", generate)
    tool = preflight.REPO_ROOT / "assets/manual_lane/remote/tags_remote.py"
    monkeypatch.setattr(sys, "argv", [str(tool), str(title), str(srt), str(out)])
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "dont_write_bytecode", sys.dont_write_bytecode)
    runpy.run_path(str(tool), run_name="__main__")
    assert json.loads(out.read_text())["status"] == "OK"
    assert seen[0].runtime_root == lay.autoslice_base and seen[0].command_child_env["CPA_API_KEY"] == "synthetic"


def test_review_package_cli_emits_a_real_blocking_result(tmp_path):
    from scripts import audit_review_package as audit

    assert audit._text_len("一 二") == 2 and audit._parse_srt_time("00:00:02,500") == 2.5
    result = subprocess.run([sys.executable, audit.__file__, str(tmp_path), "--json"], capture_output=True, text=True)
    report = json.loads(result.stdout)
    assert result.returncode == 1 and report["passed"] is False and report["blocking_issue_count"] > 0
    assert any("review_manifest.json" in issue for issue in report["issues"])


def test_review_package_cli_passes_through_a_successful_audit(tmp_path, monkeypatch, capsys):
    from scripts.audit_review_package import main
    from src.autoslice.lane_publish import audit

    expected = {"passed": True, "issues": [], "blocking_issue_count": 0}
    monkeypatch.setattr(audit, "audit", lambda package: expected if package == tmp_path else pytest.fail(str(package)))
    assert main([str(tmp_path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == expected
