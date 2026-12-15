"""`adapters.root_script`: what root wrote under the work root goes back to the lane's user, and the lane's run switches reach the
root subshell through `sudo`'s environment reset.  No network, no real root: the test machine's `sudo` is a shim that resets the
environment like the host's (only PATH and HOME survive), reads "root" as the test user, and `chown` is a recording shim."""

from __future__ import annotations

import dataclasses
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from src.autoslice.manual_lane import adapters, source_read

REPO = Path(__file__).resolve().parents[2]
LANE_USER = "lane-user"
SUDO = f"""#!{sys.executable}
import os, pwd, sys
args = sys.argv[1:]
if args[:1] == ["-n"]:
    args = args[1:]
me = pwd.getpwuid(os.getuid()).pw_name
args = [me if args[i - 1:i] == ["-user"] and a == "root" else a for i, a in enumerate(args)]    # the test user is "root" here
env = {{"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/")}}                     # sudo's env_reset
os.execvpe(args[0], args, env)
"""
CHOWN = """#!{python}
import json, os, sys
LOG = {log!r}                                  # not an environment variable: sudo's reset would drop it
with open(LOG, "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
sys.exit(1 if os.path.exists(LOG + ".fail") else 0)
"""


@pytest.fixture
def host(tmp_path, monkeypatch):
    shims = tmp_path / "shims"
    shims.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    log = tmp_path / "chown.log"
    for name, text in (("sudo", SUDO), ("chown", CHOWN.format(python=sys.executable, log=str(log)))):
        (shims / name).write_text(text)
        (shims / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(shims) + os.pathsep + os.environ["PATH"])
    monkeypatch.setattr(adapters, "REMOTE_SYSTEM_PY", sys.executable)
    monkeypatch.setattr(adapters, "_LAYOUT", dataclasses.replace(adapters._LAYOUT, remote_user=LANE_USER))
    monkeypatch.setattr(adapters, "layout", lambda: dataclasses.replace(adapters._LAYOUT, work_root=str(work)))
    for name in adapters.ROOT_ENV_PASSTHROUGH:
        monkeypatch.delenv(name, raising=False)
    remote = adapters.LocalRemote(scripts_dir=str(tmp_path / "scripts"))
    monkeypatch.setattr(remote, "uses_sudo", lambda: True)
    return type("Host", (), {"work": work, "log": log, "remote": remote, "tmp": tmp_path})()


def _run(host, body, name="t", timeout=30):
    return host.remote.run_script(name=name, body=body, timeout=timeout)


def _handed_back(host) -> set[str]:
    """Paths given to a `chown <user>:<user>` by the hand-back (the shim records every call)."""
    paths: set[str] = set()
    if host.log.exists():
        for line in host.log.read_text().splitlines():
            args = [a for a in json.loads(line) if not a.startswith("-")]
            assert args[0] == f"{LANE_USER}:{LANE_USER}"
            paths.update(args[1:])
    return paths


def _age(*paths: Path) -> None:
    old = time.time() - 3600
    for path in paths:
        os.utime(path, (old, old))


def test_everything_root_wrote_under_the_work_root_is_handed_back_and_nothing_else(host):
    """The 12-05 witness: a run left `measure/b16-cover/vision-budget*.json|lock` and journal entries root-owned."""
    sandbox = host.work / "measure" / "b16-cover"
    journal = host.work / ".cpa-text-journal"
    production = host.work / "2026-12-04" / "clip-1"
    outside = host.tmp / "outside"
    for directory in (sandbox, journal, production, outside):
        directory.mkdir(parents=True)
    old_files = [sandbox / "old-report.json", journal / "old-key.json", production / "final.mp4", outside / "old.txt"]
    for path in old_files:
        path.write_text("kept")
    _age(*old_files, sandbox, journal, production, host.work / "measure", host.work / "2026-12-04", outside)
    command = (f"cd {sandbox} && echo '{{}}' > vision-budget.json && : > vision-budget.lock && echo 1 > vision-budget-free2.json "
               f"&& : > vision-budget-free2.lock && mkdir {host.work}/new-dir && echo k > {journal}/new-key.json "
               f"&& echo n > {outside}/new.txt")
    assert _run(host, adapters.root_script(command, env=())).rc == 0
    handed = _handed_back(host)
    expected = {sandbox / name for name in ("vision-budget.json", "vision-budget.lock", "vision-budget-free2.json",
                                            "vision-budget-free2.lock")} | {host.work / "new-dir", journal / "new-key.json"}
    assert expected <= {Path(p) for p in handed}
    # not written by this run: left alone (the production clip, the old journal entry and report); not under the work root: not looked at
    assert not ({str(p) for p in old_files} & handed) and not any(p.startswith(str(host.tmp / "outside")) for p in handed)
    assert str(production) not in handed and str(host.work / "2026-12-04") not in handed


def test_the_hand_back_never_changes_the_exit_code_even_when_chown_fails(host):
    (host.tmp / "chown.log.fail").write_text("")
    assert _run(host, adapters.root_script(f"echo x > {host.work}/a; exit 7", env=())).rc == 7
    assert _run(host, adapters.root_script(f"echo x > {host.work}/b", env=())).rc == 0
    assert _run(host, adapters.root_script(f"echo x > {host.work}/c; exit 3", env=(), owned=str(host.work), recursive=True)).rc == 3
    assert {str(host.work / n) for n in "abc"} <= _handed_back(host)           # it was attempted each time


def test_a_command_that_wrote_nothing_hands_back_nothing(host):
    old = host.work / "old.txt"
    old.write_text("x")
    _age(old, host.work)
    assert _run(host, adapters.root_script("true", env=())).rc == 0
    assert _handed_back(host) == set()


def test_a_read_only_call_over_existing_production_files_changes_no_owner(host):
    """Every root run ends with the sweep; a reader (the retitle status/dry-plan kind) only reads, lists and searches existing
    production files, journal entries and directories, so the sweep finds nothing of this run and no owner changes."""
    clip, journal = host.work / "2026-12-04" / "clip-1", host.work / ".cpa-text-journal"
    for directory in (clip / "upload", journal):
        directory.mkdir(parents=True)
    files = [clip / "final.mp4", clip / "upload" / "plan.json", journal / "key.json"]
    for path in files:
        path.write_text("kept")
    _age(*files, clip / "upload", clip, clip.parent, journal, host.work)
    reader = (f"cat {clip}/upload/plan.json {journal}/key.json >/dev/null && ls -laR {host.work} >/dev/null "
              f"&& find {host.work} -name '*.json' -print >/dev/null && sha256sum {clip}/final.mp4 >/dev/null 2>&1 || true")
    assert _run(host, adapters.root_script(reader, env=())).rc == 0
    assert _handed_back(host) == set()


def test_owned_is_still_handed_back_written_or_not_and_recursively(host):
    outside = host.tmp / "elsewhere"
    outside.mkdir()
    assert _run(host, adapters.root_script("true", env=(), owned=str(outside), recursive=True)).rc == 0
    assert json.loads(host.log.read_text().splitlines()[0]) == ["-R", f"{LANE_USER}:{LANE_USER}", str(outside)]


def test_the_scope_is_the_work_root_of_the_running_task_and_the_lane_user_not_a_literal(host, monkeypatch):
    sandbox_root = host.tmp / "task" / ".work-root"
    sandbox_root.mkdir(parents=True)
    monkeypatch.setattr(adapters, "layout", lambda: dataclasses.replace(adapters._LAYOUT, work_root=str(sandbox_root)))
    script = adapters.root_script("true", env=())
    assert f"find {sandbox_root} -xdev -user root -newer" in script and f"chown -h {LANE_USER}:{LANE_USER} {{}} +" in script
    assert str(host.work) not in script


def test_another_caller_of_root_script_gets_the_same_hand_back(host):
    """Unseen member: source_read hands back only its own directory; what else its root command wrote now goes back too."""
    owned_dir, stray = host.work / "reads", host.work / "measure" / "stray.lock"
    stray.parent.mkdir(parents=True)
    body = source_read._as_root(f"mkdir -p {owned_dir}; : > {stray}", str(owned_dir))
    assert _run(host, body).rc == 0
    assert {str(owned_dir), str(stray)} <= _handed_back(host)


# ----- run switches ---------------------------------------------------------------------------------------------------------
def _root_reads(host, names, cmd_extra=""):
    """What the root subshell sees of `names` (a name that is not set shows as UNSET)."""
    out = host.tmp / "seen.txt"
    command = f"{cmd_extra}for n in {' '.join(names)}; do eval \"v=\\${{$n-UNSET}}\"; echo \"$n=$v\"; done > {out}"
    assert _run(host, adapters.root_script(command, env=())).rc == 0
    return dict(line.split("=", 1) for line in out.read_text().splitlines())


def test_a_run_switch_of_the_caller_reaches_the_root_subshell_through_sudos_environment_reset(host, monkeypatch):
    monkeypatch.setenv("MANUAL_LANE_AGY_FIRST", "0")
    monkeypatch.setenv("MANUAL_LANE_VISION_MODEL", "it's \"quoted\" $HOME `x`; y")
    monkeypatch.setenv("MANUAL_LANE_FALLBACK_MODEL", "")
    seen = _root_reads(host, ["MANUAL_LANE_AGY_FIRST", "MANUAL_LANE_VISION_MODEL", "MANUAL_LANE_FALLBACK_MODEL", "MANUAL_LANE_AGY_BIN"])
    assert seen == {"MANUAL_LANE_AGY_FIRST": "0", "MANUAL_LANE_VISION_MODEL": "it's \"quoted\" $HOME `x`; y",
                    "MANUAL_LANE_FALLBACK_MODEL": "", "MANUAL_LANE_AGY_BIN": "UNSET"}          # set stays set, even empty; unset stays unset


def test_with_the_switch_off_the_real_agy_reader_in_the_root_subshell_is_off(host, monkeypatch):
    """The tools read the switch with assets/manual_lane/remote/agy_cli.is_enabled, which is ON by default where the deployed repo
    is named (every `remote_python` command names it): before this, a test run on the host went to Antigravity first."""
    monkeypatch.setenv("MANUAL_LANE_AGY_FIRST", "0")
    reader = (f"cd {REPO} && MANUAL_LANE_REMOTE_REPO={REPO} {sys.executable} -B -c "
              "\"import sys; sys.path.insert(0, 'assets/manual_lane/remote'); import agy_cli; print(agy_cli.is_enabled())\"")
    reader = reader.replace("'", "'\\''")                          # root_script puts the command in single quotes (callers do this)
    out = host.tmp / "enabled.txt"
    assert _run(host, adapters.root_script(f"{reader} > {out}", env=())).rc == 0
    assert out.read_text().strip() == "False"
    monkeypatch.delenv("MANUAL_LANE_AGY_FIRST")
    assert _run(host, adapters.root_script(f"{reader} > {out}", env=())).rc == 0
    assert out.read_text().strip() == "True"                                                        # the default the switch overrides


def test_a_command_that_sets_its_own_value_wins_over_the_callers(host, monkeypatch):
    monkeypatch.setenv("MANUAL_LANE_AGY_FIRST", "1")
    assert _root_reads(host, ["MANUAL_LANE_AGY_FIRST"], "export MANUAL_LANE_AGY_FIRST=0; ") == {"MANUAL_LANE_AGY_FIRST": "0"}


def test_models_override_reaches_the_media_reader_only_from_its_synced_checkout(host, monkeypatch):
    controller = host.tmp / "controller"
    media = host.tmp / "media checkout"
    rel = Path("config/agent's models.json")
    monkeypatch.setattr(adapters.channel, "REPO_ROOT", controller)
    monkeypatch.setattr(adapters, "REMOTE_REPO", str(media))
    monkeypatch.setenv("MANUAL_LANE_MODELS_FILE", str(controller / rel))
    for root in (controller, media):
        (root / rel).parent.mkdir(parents=True)
        (root / rel).write_text(json.dumps({"schema": "autoslice.models.v1", "text_model": "chosen"}))
    reader = (f'cd {REPO} && {sys.executable} -B -c "from src.autoslice.manual_lane.lane_rules import rules; '
              '''print(rules('cpa')['model'])"''').replace("'", "'\\''")
    script = adapters.root_script(reader, env=())
    assert str(controller) not in script and "chosen" not in script
    result = _run(host, script)
    assert result.rc == 0 and result.stdout.strip() == "chosen"
    (media / rel).write_text(json.dumps({"schema": "autoslice.models.v1", "text_model": "old"}))
    assert _run(host, script).rc != 0
    (media / rel).unlink()
    assert _run(host, script).rc != 0
    monkeypatch.setenv("MANUAL_LANE_MODELS_FILE", str(host.tmp / "outside.json"))
    with pytest.raises(ValueError, match="inside the repository"):
        adapters.root_script(reader, env=())


def test_a_name_outside_the_list_does_not_cross(host, monkeypatch):
    for name in ("MANUAL_LANE_SCORER", "MANUAL_LANE_WHOLE_WITNESS", "MANUAL_LANE_REUSE_ONLY", "MANUAL_LANE_NEW_SWITCH", "SOME_OTHER"):
        monkeypatch.setenv(name, "x")
    names = ["MANUAL_LANE_SCORER", "MANUAL_LANE_WHOLE_WITNESS", "MANUAL_LANE_REUSE_ONLY", "MANUAL_LANE_NEW_SWITCH", "SOME_OTHER"]
    assert set(_root_reads(host, names).values()) == {"UNSET"}


def test_credentials_never_cross_and_never_appear_in_the_script(host, monkeypatch):
    secrets = {"CPA_API_KEY": "sk-secret-1", "MOEAI_TOKEN": "tok-secret-2", "BILI_COOKIE": "ck-secret-3", "MANUAL_LANE_CPA_KEY": "sk-4"}
    for name, value in secrets.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("MANUAL_LANE_AGY_FIRST", "0")
    assert set(_root_reads(host, list(secrets)).values()) == {"UNSET"}
    script = adapters.root_script("true", env=["cpa"])
    assert not any(value in script for value in secrets.values()) and "MANUAL_LANE_AGY_FIRST=0" in script


CREDENTIAL_WORDS = re.compile(r"KEY|TOKEN|COOKIE|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH|SESSDATA|BEARER|SESSION|\.ENV$", re.IGNORECASE)


def test_the_list_holds_run_switches_and_no_credential_name():
    names = adapters.ROOT_ENV_PASSTHROUGH
    assert len(set(names)) == len(names) and "MANUAL_LANE_AGY_FIRST" in names
    assert all(re.fullmatch(r"MANUAL_LANE_[A-Z0-9_]+", n) for n in names)                 # named one by one, no pattern, one prefix
    assert not [n for n in names if CREDENTIAL_WORDS.search(n)]
    # the credential files of the host are sourced by name inside the subshell (`<base>/<name>.env`); none of those names is listed
    assert not {Path(adapters._LAYOUT.env_file(e)).stem.upper() for e in ("cpa", "moss", "mai")} & set(names)


def test_every_run_switch_the_remote_tools_read_is_either_listed_or_known_to_be_set_by_the_generator():
    """A new MANUAL_LANE_* name read by a tool that runs in the root subshell must be decided here, not forgotten."""
    read = set()
    imported = [REPO / "src" / "autoslice" / "manual_lane" / "lane_rules.py", REPO / "src" / "autoslice" / "provider_failure_class.py"]
    for tool in [*(REPO / "assets" / "manual_lane" / "remote").glob("*.py"), *imported]:      # the tools and the modules they import
        read |= set(re.findall(r"MANUAL_LANE_[A-Z0-9_]+", tool.read_text(encoding="utf-8")))
    set_by_generator = {"MANUAL_LANE_REMOTE_REPO", "MANUAL_LANE_INTRO_DIR", "MANUAL_LANE_PIN_INTRO",      # remote_python / step5_burn
                        "MANUAL_LANE_AGENT_SELF_VISION",  # step4_other_voices, only for subtitle-frame
                        "MANUAL_LANE_ROUTE_SALT", "MANUAL_LANE_LOCAL_USER"}  # step3_materials / root_script
    assert read - set_by_generator <= set(adapters.ROOT_ENV_PASSTHROUGH), read - set_by_generator - set(adapters.ROOT_ENV_PASSTHROUGH)


def test_the_script_still_runs_in_a_shell_with_nothing_set_and_keeps_its_structure(host):
    """Without a local adapter the command still needs the elevated watchdog header."""
    script = adapters.root_script("echo hi", env=["cpa"])
    assert "_lane_command='echo hi'" in script and "bash -c 'set -a; if " in script
    assert "set +a; export PYTHONDONTWRITEBYTECODE=1; unset MANUAL_LANE_LOCAL_USER;" in script
    out = subprocess.run(["bash", "-c", "MANUAL_LANE_WATCHDOG=''\n" + script], capture_output=True, text=True, check=False)
    assert out.returncode != 0 and "MANUAL_LANE_WATCHDOG" in out.stderr           # outside an adapters script it still stops loudly
