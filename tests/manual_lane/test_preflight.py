"""`preflight`: what the steps need, checked once before the first clip (preflight.py)."""
import os

import pytest
from fakes import FakeRemote
from src.autoslice.manual_lane import layout as layout_mod
from src.autoslice.manual_lane import preflight as pf
from src.autoslice.manual_lane.adapters import RemoteResult


@pytest.fixture(autouse=True)
def _the_suites_registered_production_root(monkeypatch):
    """The suite's layout names fixture paths (root conftest), so the registered production root these tests judge them
    against is the fixture host's: the frozen workspace of the fixture lies under it as the profile's lies under /opt/bilive."""
    root = os.environ["AUTOSLICE_TEST_LANE_HOST"]
    monkeypatch.setattr(layout_mod, "PRODUCTION_HOST_ROOT", root)
    monkeypatch.setattr(pf, "PRODUCTION_HOST_ROOT", root)


def host(missing=()):
    def script(name, body, remote):
        keys = [line.split("echo PF ")[1].split()[0] for line in body.splitlines() if "echo PF " in line]
        return RemoteResult(0, "".join(f"PF {k} {'MISSING' if k in missing else 'OK'}\n" for k in keys), "")
    return FakeRemote(on_script=script)


def test_the_example_channel_has_everything_the_steps_read():
    report = pf.preflight(host())
    assert report.problems == 0, report.lines
    assert any("标题方法" in line and line.startswith("正常") for line in report.lines)


def test_a_missing_host_tool_is_a_problem_and_an_optional_one_a_note():
    report = pf.preflight(host(missing=("font", "mai", "room")))
    assert report.problems == 1
    assert [line for line in report.lines if line.startswith("缺")][0].count("封面字体") == 1
    notes = [line for line in report.lines if line.startswith("提示")]
    assert any("mai.env" in n for n in notes) and any("还没录过" in n for n in notes)


def test_a_host_that_does_not_answer_is_said():
    report = pf.preflight(FakeRemote(on_script=lambda name, body, remote: RemoteResult(255, "", "ssh: no route")))
    assert report.problems == 1 and "连不上媒体主机" in report.lines[-1]


def test_a_file_the_steps_cannot_load_is_named_with_its_step(monkeypatch):
    from src.autoslice.manual_lane import title_verdicts

    monkeypatch.setattr(title_verdicts, "load_verdicts", lambda: (_ for _ in ()).throw(RuntimeError("no such file")))
    report = pf.preflight(None)
    assert report.problems == 1 and "第 6 步" in [line for line in report.lines if line.startswith("缺")][0]


def test_base_tags_without_the_host_name_are_noted():
    from types import SimpleNamespace

    from src.autoslice.channel_profile import load_channel_profile
    from src.autoslice.manual_lane.layout import REPO_ROOT

    report = pf.Report()
    pf._host_name_in_base_tags(report, lambda: SimpleNamespace(base_tags=("虚拟主播", "直播切片")))
    assert any("base_tags" in line and line.startswith("提示") for line in report.lines)
    quiet = pf.Report()
    pf._host_name_in_base_tags(quiet, lambda: SimpleNamespace(base_tags=(load_channel_profile(REPO_ROOT).display_name, "直播切片")))
    assert quiet.lines == []


def test_a_host_copy_that_differs_from_this_side_is_a_problem():
    # goldfish 4 rsynced after every profile edit by hand; the host's copy of the channel's files is now compared
    seen = {}

    def script(name, body, remote):
        seen["body"] = body
        keys = [line.split("echo PF ")[1].split()[0] for line in body.splitlines() if "echo PF " in line]
        return RemoteResult(0, "".join(f"PF {k} {'MISSING' if k == 'sync' else 'OK'}\n" for k in keys), "")
    report = pf.preflight(FakeRemote(on_script=script))
    digest = pf._channel_tree_digest()
    assert digest is not None and digest[1] in seen["body"] and "LC_ALL=C sort -z" in seen["body"]
    assert any(line.startswith("缺") and "主机仓库副本" in line for line in report.lines)


def test_an_outline_that_does_not_read_against_the_fill_is_a_problem():
    from src.autoslice.manual_lane.preflight import OUTLINE_MIN_CONTRAST, outline_contrast
    white = "Microsoft YaHei,72,&H00FFFFFF,&H000000FF,&H00FFFFFF,&H70000000,0"
    eye_blue = "Microsoft YaHei,72,&H00FFFFFF,&H000000FF,&H00D9A24A,&H70000000,0"      # 花礼 (U431)
    assert outline_contrast(white) < OUTLINE_MIN_CONTRAST <= outline_contrast(eye_blue)
    import json
    from src.autoslice.manual_lane.layout import REPO_ROOT
    for path in sorted(REPO_ROOT.glob("assets/*/subtitle_burn_style.json")):
        assert outline_contrast(json.loads(path.read_text(encoding="utf-8"))["host"]) >= OUTLINE_MIN_CONTRAST, path


def test_a_host_without_usr_bin_python3_is_a_problem_naming_it_and_timeout_is_not_asked_for():
    report = pf.preflight(host(missing=("python3",)))
    missing = [line for line in report.lines if line.startswith("缺")]
    assert report.problems == 1 and "/usr/bin/python3" in missing[0]
    seen = {}
    pf.preflight(FakeRemote(on_script=lambda name, body, remote: seen.setdefault("body", body) and RemoteResult(0, "", "")))
    assert "timeout -k" not in seen["body"]          # the watchdog is our own program: the host's `timeout` is not a requirement


# ---- the voiceprint workspace lives under the registered production root, and nothing in it leans on a link elsewhere ----
OLD_V8 = {"code_dir": "/home/user/diar-v8-20261031", "python": "/home/user/truth-page-20261031/venv/bin/python",
          "model": "/home/user/truth-page-20261031/model/campp", "score": "/home/user/truth-page-20261031/score_oci3.py"}


def _layout_with_v8(tmp_path, v8):
    import json
    import os

    from src.autoslice.manual_lane.layout import _profile_dir, load_layout
    doc = json.loads((_profile_dir(os.environ) / "manual_lane.json").read_text(encoding="utf-8"))
    doc["speaker_v8"] = v8
    path = tmp_path / "manual_lane.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    own = {k: v for k, v in os.environ.items() if not k.startswith("MANUAL_LANE_SPEAKER_V8_")}      # the suite pins those to fixtures
    return load_layout(own, path=path)


def test_the_registered_profile_keeps_the_voiceprint_workspace_in_the_production_root(tmp_path, monkeypatch):
    import json
    from src.autoslice.manual_lane.layout import _profile_dir
    monkeypatch.setattr(layout_mod, "PRODUCTION_HOST_ROOT", "/opt/bilive")         # the profile's own paths, not the suite's
    doc = json.loads((_profile_dir(os.environ) / "manual_lane.json").read_text(encoding="utf-8"))
    registered = doc.get("speaker_v8") or {}
    own = {k: v for k, v in os.environ.items() if not k.startswith("MANUAL_LANE_SPEAKER_V8_") and k != "MANUAL_LANE_AUTOSLICE_BASE"}
    path = tmp_path / "manual_lane.json"
    doc["speaker_v8"] = {k: v for k, v in registered.items() if not k.startswith("_")}
    path.write_text(json.dumps(doc), encoding="utf-8")
    lay = layout_mod.load_layout(own, path=path)
    assert lay.speaker_v8_off_production() == []
    if lay.is_managed_production():
        assert lay.speaker_v8 and all(v.startswith("/opt/bilive/") for v in lay.speaker_v8.values())
    else:
        assert all(not v.startswith("/opt/bilive") for v in lay.speaker_v8.values())


def test_a_voiceprint_workspace_in_a_work_or_experiment_directory_is_a_problem(tmp_path, monkeypatch):
    # the 12-05 outage: speaker_v8 pointed into truth-page-20261031, an experiment directory that was cleaned up
    lay = _layout_with_v8(tmp_path, OLD_V8)
    assert lay.speaker_v8_off_production() == ["code_dir", "python", "model", "score"]
    monkeypatch.setattr(pf, "layout", lambda: lay)
    report = pf.preflight(host())
    problems = [line for line in report.lines if line.startswith("缺") and "生产根" in line]
    assert len(problems) == 4 and any("speaker_v8.python" in line and "truth-page-20261031" in line for line in problems)
    # a path that only looks like it is under the root
    sneaky = _layout_with_v8(tmp_path, dict(OLD_V8, code_dir="/opt/bilive/../home/user/diar-v8-20261031", score="/opt/bilive-x/score.py"))
    assert sneaky.speaker_v8_off_production() == ["code_dir", "python", "model", "score"]


def test_the_host_side_voice_check_follows_links_out_of_the_production_root(tmp_path, monkeypatch):
    import subprocess
    root = tmp_path / "bilive"
    outside = tmp_path / "home" / "diar-20261030" / "model" / "campp"
    outside.mkdir(parents=True)
    inside = root / "v8"
    (inside / "venv" / "bin").mkdir(parents=True)
    (inside / "venv" / "bin" / "python").symlink_to("/usr/bin/env")      # a venv's python is a link to the system's: fine
    (inside / "model").mkdir()
    (inside / "model" / "campp").symlink_to(outside)                      # the 12-05 shape: the model rides on another directory
    real = inside / "real-model"
    real.mkdir()
    monkeypatch.setattr(pf, "PRODUCTION_HOST_ROOT", str(root))

    def passes(key, path):
        return subprocess.run(["bash", "-c", f"({pf._resolves_in_production(key, str(path))})"], capture_output=True).returncode == 0
    assert passes("python", inside / "venv" / "bin" / "python")
    assert passes("model", real)
    assert not passes("model", inside / "model" / "campp")
    assert not passes("model", inside / "nothing-here")
    assert not passes("python", outside)                                  # python's venv directory is what must be inside


def test_preflight_reports_publish_paused_safeguard_present_as_ok_and_absent_as_non_blocking_note(tmp_path):
    from src.autoslice.manual_lane.auto_run import PAUSE_MARKER

    absent = pf.preflight(host(missing=("pause_switch",)), repo_root=tmp_path)
    assert absent.problems == 0, absent.lines
    assert any(line.startswith("提示") and PAUSE_MARKER in line and "touch " in line for line in absent.lines)
    assert not any(line.startswith("正常") and PAUSE_MARKER in line for line in absent.lines)

    (tmp_path / PAUSE_MARKER).write_text("paused on fresh clone\n", encoding="utf-8")
    by_repo = pf.preflight(host(missing=("pause_switch",)), repo_root=tmp_path)
    assert by_repo.problems == 0, by_repo.lines
    assert any(line.startswith("正常") and PAUSE_MARKER in line and "仓库根" in line for line in by_repo.lines)

    (tmp_path / PAUSE_MARKER).unlink()
    by_host = pf.preflight(host(), repo_root=tmp_path)
    assert by_host.problems == 0, by_host.lines
    assert any(line.startswith("正常") and PAUSE_MARKER in line for line in by_host.lines)


def test_local_topology_missing_archive_root_fails_local_only_and_does_not_swallow_host_report(
    tmp_path, monkeypatch, capsys
):
    import json
    from dataclasses import replace

    from src.autoslice.manual_lane import adapters, cli

    prof_dir = tmp_path / "prof"
    prof_dir.mkdir()
    doc = json.loads((layout_mod._profile_dir(os.environ) / "manual_lane.json").read_text(encoding="utf-8"))
    doc["remote_host"] = "localhost"
    doc["autoslice_base"] = str(tmp_path / "rt")
    doc["work_root"] = str(tmp_path / "work")
    doc["danmaku_root"] = str(tmp_path / "danmaku")
    doc.pop("archive_root", None)
    (prof_dir / "manual_lane.json").write_text(json.dumps(doc), encoding="utf-8")

    for k in ("MANUAL_LANE_REMOTE_HOST", "MANUAL_LANE_AUTOSLICE_BASE", "MANUAL_LANE_WORK_ROOT",
              "MANUAL_LANE_ARCHIVE_ROOT", "MANUAL_LANE_DANMAKU_ROOT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(layout_mod, "_profile_dir", lambda _env: prof_dir)
    lay = layout_mod.load_layout(path=prof_dir / "manual_lane.json")
    monkeypatch.setattr(pf, "layout", lambda: lay)
    monkeypatch.setattr(cli, "layout", lambda: lay)
    monkeypatch.setattr(adapters, "layout", lambda: lay)

    local_rep = pf.preflight(None)
    assert local_rep.problems >= 1
    assert any("archive_root" in line and line.startswith("缺") for line in local_rep.lines), local_rep.lines

    # Full host_checks must NOT crash with LayoutError and must emit the full report
    rc = cli.main(["preflight", "--on-media-host"])
    out = capsys.readouterr().out
    assert rc == 2
    assert "问题 " in out and "正常  " in out
    assert "archive_root" in out

    # Setting MANUAL_LANE_ARCHIVE_ROOT satisfies local_checks even when key omitted from JSON
    monkeypatch.setenv("MANUAL_LANE_ARCHIVE_ROOT", str(tmp_path / "rec"))
    local_ok = pf.preflight(None)
    assert not any("manual_lane.json 里这些键还是模板占位值" in line for line in local_ok.lines)
    _ = replace(lay, archive_root=str(tmp_path / "rec"))


@pytest.mark.parametrize(
    "work_root, archive_root, force_sudo",
    [
        ("/path/to/autoslice-work", "/path/to/recordings", False),
        ("replace_me_lane_work_root", "replace_me_recordings_root", False),
        ("replace_me_lane_work_root", "replace_me_recordings_root", True),
    ],
)
def test_preflight_placeholder_paths_never_mkdir_or_swallow_report(
    tmp_path, monkeypatch, capsys, work_root, archive_root, force_sudo
):
    import json

    from src.autoslice.manual_lane import adapters, cli

    prof_dir = tmp_path / "prof"
    prof_dir.mkdir()
    doc = json.loads((layout_mod._profile_dir(os.environ) / "manual_lane.json").read_text(encoding="utf-8"))
    doc["remote_host"] = "localhost"
    doc["autoslice_base"] = "/path/to/autoslice-runtime"
    doc["work_root"] = work_root
    doc["archive_root"] = archive_root
    doc["danmaku_root"] = archive_root
    (prof_dir / "manual_lane.json").write_text(json.dumps(doc), encoding="utf-8")

    for k in ("MANUAL_LANE_REMOTE_HOST", "MANUAL_LANE_AUTOSLICE_BASE", "MANUAL_LANE_WORK_ROOT",
              "MANUAL_LANE_ARCHIVE_ROOT", "MANUAL_LANE_DANMAKU_ROOT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(layout_mod, "_profile_dir", lambda _env: prof_dir)
    lay = layout_mod.load_layout(path=prof_dir / "manual_lane.json")
    monkeypatch.setattr(pf, "layout", lambda: lay)
    monkeypatch.setattr(cli, "layout", lambda: lay)
    monkeypatch.setattr(adapters, "layout", lambda: lay)
    if force_sudo:
        monkeypatch.setattr(adapters.LocalRemote, "uses_sudo", lambda self: True)

    cwd_dir = tmp_path / "cwd"
    cwd_dir.mkdir()
    monkeypatch.chdir(cwd_dir)

    rc = cli.main(["preflight", "--on-media-host"])
    out = capsys.readouterr().out
    assert rc == 2
    assert "问题 " in out and "正常  " in out
    assert "Read-only file system" not in out and "Permission denied" not in out
    assert not (cwd_dir / "replace_me_lane_work_root").exists()
    assert list(cwd_dir.iterdir()) == []


def test_preflight_unwritable_parent_and_readonly_contract_never_crash_or_mkdir(
    tmp_path, monkeypatch, capsys
):
    import json

    from src.autoslice.manual_lane import adapters, cli

    prof_dir = tmp_path / "prof"
    prof_dir.mkdir()
    doc = json.loads((layout_mod._profile_dir(os.environ) / "manual_lane.json").read_text(encoding="utf-8"))
    doc["remote_host"] = "localhost"
    doc["remote_user"] = ""
    doc["autoslice_base"] = ""
    doc["danmaku_host"] = ""
    doc["danmaku_root"] = ""
    doc["work_root"] = "/path/to/autoslice-work"
    doc["archive_root"] = "/path/to/recordings"
    doc["speaker_v8"] = {}
    (prof_dir / "manual_lane.json").write_text(json.dumps(doc), encoding="utf-8")

    for k in (
        "MANUAL_LANE_REMOTE_HOST",
        "MANUAL_LANE_AUTOSLICE_BASE",
        "MANUAL_LANE_WORK_ROOT",
        "MANUAL_LANE_ARCHIVE_ROOT",
        "MANUAL_LANE_DANMAKU_ROOT",
        "MANUAL_LANE_SPEAKER_V8_CODE_DIR",
        "MANUAL_LANE_SPEAKER_V8_PYTHON",
        "MANUAL_LANE_SPEAKER_V8_MODEL",
        "MANUAL_LANE_SPEAKER_V8_SCORE",
    ):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(layout_mod, "_profile_dir", lambda _env: prof_dir)

    # 1. Unwritable 0555 parent with non-placeholder work_root must NOT crash with PermissionError
    ro_parent = tmp_path / "ro_parent"
    ro_parent.mkdir()
    ro_parent.chmod(0o555)
    try:
        monkeypatch.setenv("MANUAL_LANE_WORK_ROOT", str(ro_parent / "sub" / "work"))
        monkeypatch.setenv("MANUAL_LANE_ARCHIVE_ROOT", str(ro_parent / "sub" / "archive"))
        lay = layout_mod.load_layout(path=prof_dir / "manual_lane.json")
        monkeypatch.setattr(pf, "layout", lambda: lay)
        monkeypatch.setattr(cli, "layout", lambda: lay)
        monkeypatch.setattr(adapters, "layout", lambda: lay)
        rc = cli.main(["preflight", "--on-media-host"])
        out = capsys.readouterr().out
        assert rc == 2
        assert "问题 " in out and "正常  " in out
        assert "Permission denied" not in out
    finally:
        ro_parent.chmod(0o700)

    # 2. Writable parent with non-existent non-placeholder work_root must NOT create it on disk
    uncreated_work = tmp_path / "not_created_yet"
    real_archive = tmp_path / "real_archive"
    real_archive.mkdir(mode=0o700)
    monkeypatch.setenv("MANUAL_LANE_WORK_ROOT", str(uncreated_work))
    monkeypatch.setenv("MANUAL_LANE_ARCHIVE_ROOT", str(real_archive))
    lay2 = layout_mod.load_layout(path=prof_dir / "manual_lane.json")
    monkeypatch.setattr(pf, "layout", lambda: lay2)
    monkeypatch.setattr(cli, "layout", lambda: lay2)
    monkeypatch.setattr(adapters, "layout", lambda: lay2)
    rc2 = cli.main(["preflight", "--on-media-host"])
    out2 = capsys.readouterr().out
    assert rc2 == 2
    assert "问题 " in out2 and not uncreated_work.exists()

    # 3. Minimal 2-var setup (WORK_ROOT + ARCHIVE_ROOT + GEMINI_API_KEY) succeeds with RC=0 and 0 preflight/ writes
    real_work = tmp_path / "real_work"
    real_work.mkdir(mode=0o700)
    intro_dir = real_work / "assets" / "intro"
    intro_dir.mkdir(parents=True)
    (intro_dir / "stub.mp4").write_bytes(b"")
    monkeypatch.setenv("MANUAL_LANE_WORK_ROOT", str(real_work))
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-test-key")
    lay3 = layout_mod.load_layout(path=prof_dir / "manual_lane.json")
    monkeypatch.setattr(pf, "layout", lambda: lay3)
    monkeypatch.setattr(cli, "layout", lambda: lay3)
    monkeypatch.setattr(adapters, "layout", lambda: lay3)
    rc3 = cli.main(["preflight", "--on-media-host"])
    out3 = capsys.readouterr().out
    assert rc3 == 0, out3
    assert "问题 0 处" in out3
    assert not (real_work / "preflight").exists()

    # 4. Existing user-owned 0500 read-only work_root must fail writability (RC=2), never false-green (CE-A3-RS-1)
    ro_work = tmp_path / "ro_work"
    ro_work.mkdir(mode=0o700)
    ro_work.chmod(0o500)
    try:
        monkeypatch.setenv("MANUAL_LANE_WORK_ROOT", str(ro_work))
        lay4 = layout_mod.load_layout(path=prof_dir / "manual_lane.json")
        monkeypatch.setattr(pf, "layout", lambda: lay4)
        monkeypatch.setattr(cli, "layout", lambda: lay4)
        monkeypatch.setattr(adapters, "layout", lambda: lay4)
        rc4 = cli.main(["preflight", "--on-media-host"])
        out4 = capsys.readouterr().out
        assert rc4 == 2, out4
        assert "问题 0 处" not in out4
        assert any(ln.startswith("缺") and "工作根" in ln for ln in out4.splitlines()), out4
    finally:
        ro_work.chmod(0o700)


def test_preflight_dual_host_missing_remote_user_and_danmaku_host_fails_with_rc2(
    tmp_path, monkeypatch, capsys
):
    """P1-R4-1 CE-1: dual-host topology missing remote_user/danmaku_host must never report RC=0."""
    import json

    from src.autoslice.manual_lane import cli

    prof_dir = tmp_path / "prof"
    prof_dir.mkdir()
    doc = json.loads((layout_mod._profile_dir(os.environ) / "manual_lane.json").read_text(encoding="utf-8"))
    doc["remote_host"] = "localhost"
    doc["remote_user"] = ""
    doc["autoslice_base"] = ""
    doc["danmaku_host"] = ""
    doc["danmaku_root"] = ""
    doc["work_root"] = "/path/to/autoslice-work"
    doc["archive_root"] = "/path/to/recordings"
    doc["speaker_v8"] = {}
    (prof_dir / "manual_lane.json").write_text(json.dumps(doc), encoding="utf-8")

    for k in (
        "MANUAL_LANE_REMOTE_HOST",
        "MANUAL_LANE_REMOTE_USER",
        "MANUAL_LANE_AUTOSLICE_BASE",
        "MANUAL_LANE_WORK_ROOT",
        "MANUAL_LANE_ARCHIVE_ROOT",
        "MANUAL_LANE_DANMAKU_HOST",
        "MANUAL_LANE_DANMAKU_ROOT",
        "MANUAL_LANE_COVER_SKILL_SCRIPTS",
    ):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("MANUAL_LANE_REMOTE_HOST", "media-box")
    monkeypatch.setenv("MANUAL_LANE_AUTOSLICE_BASE", "/srv/autoslice")
    monkeypatch.setenv("MANUAL_LANE_WORK_ROOT", "/srv/work")
    monkeypatch.setenv("MANUAL_LANE_ARCHIVE_ROOT", "/srv/recordings")
    monkeypatch.setenv("MANUAL_LANE_DANMAKU_ROOT", "/srv/recordings")
    monkeypatch.setattr(layout_mod, "_profile_dir", lambda _env: prof_dir)

    for argv in (["preflight", "--local-only"], ["preflight"], ["preflight", "--on-media-host"]):
        rc = cli.main(argv)
        out = capsys.readouterr().out
        assert rc == 2, f"{argv}: expected RC=2, got {rc}\n{out}"
        assert "问题 0 处" not in out, out
        assert "正常  " in out and "问题 " in out, out
        assert any(ln.startswith("缺") and "remote_user" in ln and "danmaku_host" in ln for ln in out.splitlines()), out
        if "--local-only" not in argv:
            assert any(ln.startswith("缺") and "未执行媒体主机探针" in ln for ln in out.splitlines()), out


@pytest.mark.parametrize(
    "mutation",
    [
        {"cover_skill_scripts": ""},
        {"schema": "wrong.schema.v0"},
        {"free_asr": {"min_interval_s": "not-a-number", "rate_limit_cooldown_s": 1, "attempts": 1, "rate_limit_attempts": 1}},
        {"free_asr": "not-an-object"},
        {"speaker_v8": "not-an-object"},
    ],
)
def test_preflight_single_host_layout_error_never_returns_rc0(
    tmp_path, monkeypatch, capsys, mutation
):
    """P1-R4-1 CE-2: any load_layout() LayoutError in local topology must fail with RC=2 and full diagnostics."""
    import json

    from src.autoslice.manual_lane import cli

    prof_dir = tmp_path / "prof"
    prof_dir.mkdir()
    doc = json.loads((layout_mod._profile_dir(os.environ) / "manual_lane.json").read_text(encoding="utf-8"))
    uncreated_work = tmp_path / "nonexistent_work"
    uncreated_arch = tmp_path / "nonexistent_arch"
    doc["remote_host"] = "localhost"
    doc["remote_user"] = ""
    doc["autoslice_base"] = ""
    doc["danmaku_host"] = ""
    doc["danmaku_root"] = ""
    doc["work_root"] = str(uncreated_work)
    doc["archive_root"] = str(uncreated_arch)
    doc["speaker_v8"] = {}
    doc.update(mutation)
    (prof_dir / "manual_lane.json").write_text(json.dumps(doc), encoding="utf-8")

    for k in (
        "MANUAL_LANE_REMOTE_HOST",
        "MANUAL_LANE_REMOTE_USER",
        "MANUAL_LANE_AUTOSLICE_BASE",
        "MANUAL_LANE_WORK_ROOT",
        "MANUAL_LANE_ARCHIVE_ROOT",
        "MANUAL_LANE_DANMAKU_HOST",
        "MANUAL_LANE_DANMAKU_ROOT",
        "MANUAL_LANE_COVER_SKILL_SCRIPTS",
    ):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(layout_mod, "_profile_dir", lambda _env: prof_dir)

    for argv in (["preflight", "--local-only"], ["preflight"], ["preflight", "--on-media-host"]):
        rc = cli.main(argv)
        out = capsys.readouterr().out
        assert rc == 2, f"{argv} {mutation}: expected RC=2, got {rc}\n{out}"
        assert "问题 0 处" not in out, out
        assert "正常  " in out and "问题 " in out, out
        assert not uncreated_work.exists()
        if "--local-only" not in argv:
            assert any(ln.startswith("缺") and "未执行媒体主机探针" in ln for ln in out.splitlines()), out


def test_cmd_preflight_never_silently_downgrades_host_layout_error(monkeypatch, capsys):
    """Defense-in-depth: if cli.layout() raises LayoutError on non-local-only preflight, RC must be 2."""
    from src.autoslice.manual_lane import cli

    def _boom():
        raise layout_mod.LayoutError("synthetic layout failure")

    monkeypatch.setattr(cli, "layout", _boom)
    rc = cli.main(["preflight"])
    out = capsys.readouterr().out
    assert rc == 2, out
    assert "问题 0 处" not in out, out
    assert any(ln.startswith("缺") and "未执行媒体主机探针" in ln and "synthetic layout failure" in ln for ln in out.splitlines()), out


def test_preflight_skips_host_probe_when_layout_has_placeholders_or_whitespace(tmp_path, monkeypatch):
    """CE-B4-1 & CE-B4-2: placeholder layout must skip host_checks (zero SSH), empty env must not mask optional
    replace_me, and whitespace-only required values must raise LayoutError."""
    import json

    prof_dir = tmp_path / "prof"
    prof_dir.mkdir()
    doc = json.loads((layout_mod._profile_dir(os.environ) / "manual_lane.json").read_text(encoding="utf-8"))
    doc.update(
        {
            "remote_host": "media-box",
            "remote_user": "alice",
            "autoslice_base": "/srv/autoslice",
            "work_root": "/srv/work",
            "archive_root": "replace_me_recordings_root",
            "danmaku_host": "media-box",
            "danmaku_root": "/srv/recordings",
            "speaker_v8": {},
        }
    )
    (prof_dir / "manual_lane.json").write_text(json.dumps(doc), encoding="utf-8")

    for k in (
        "MANUAL_LANE_REMOTE_HOST",
        "MANUAL_LANE_REMOTE_USER",
        "MANUAL_LANE_AUTOSLICE_BASE",
        "MANUAL_LANE_WORK_ROOT",
        "MANUAL_LANE_ARCHIVE_ROOT",
        "MANUAL_LANE_DANMAKU_HOST",
        "MANUAL_LANE_DANMAKU_ROOT",
        "MANUAL_LANE_RECORDINGS_DIRECT_ROOT",
    ):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(layout_mod, "_profile_dir", lambda _env: prof_dir)

    host_called = False

    def _forbid_host(name, body, remote):
        nonlocal host_called
        host_called = True
        return RemoteResult(0, "", "")

    rep = pf.preflight(FakeRemote(on_script=_forbid_host))
    assert not host_called, "host_checks must not run when manual_lane.json still has placeholders"
    assert rep.problems >= 1
    assert any(ln.startswith("缺") and "archive_root" in ln for ln in rep.lines), rep.lines

    # Empty env var must not mask optional replace_me in JSON
    doc["remote_host"] = "local"
    doc["work_root"] = str(tmp_path / "w")
    doc["archive_root"] = str(tmp_path / "a")
    doc["recordings_direct_root"] = "replace_me_direct"
    (prof_dir / "manual_lane.json").write_text(json.dumps(doc), encoding="utf-8")
    monkeypatch.setenv("MANUAL_LANE_RECORDINGS_DIRECT_ROOT", "")
    rep_opt = pf.preflight(None)
    assert rep_opt.problems >= 1
    assert any(ln.startswith("缺") and "recordings_direct_root" in ln for ln in rep_opt.lines), rep_opt.lines

    # Whitespace-only required env var must raise LayoutError in load_layout() when JSON value is empty
    doc["remote_user"] = ""
    (prof_dir / "manual_lane.json").write_text(json.dumps(doc), encoding="utf-8")
    monkeypatch.setenv("MANUAL_LANE_REMOTE_HOST", "media-box")
    monkeypatch.setenv("MANUAL_LANE_REMOTE_USER", "   ")
    with pytest.raises(layout_mod.LayoutError, match="remote_user"):
        layout_mod.load_layout(os.environ)
