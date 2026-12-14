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
    registered = json.loads((_profile_dir(os.environ) / "manual_lane.json").read_text(encoding="utf-8"))["speaker_v8"]
    lay = _layout_with_v8(tmp_path, {k: v for k, v in registered.items() if not k.startswith("_")})
    assert lay.speaker_v8_off_production() == []
    assert all(v.startswith("/opt/bilive/") for v in lay.speaker_v8.values())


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
