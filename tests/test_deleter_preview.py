"""scripts/deleter_preview.py: what the target commit's scheduled deleters would delete beyond the installed ones.

2010-06-10: a deploy moved runtime-gc's pin to code that recognised pipeline clips as published; the first tick applied it
(70 clip directories, 5265 files) with nobody having seen the list.  The host here is a directory tree; `ssh` and `sudo` are
shims that run the call locally, so the real driver, the real host runner (scripts/lib/deleter_preview_remote.py, sent as
base64 the way production sends it) and real `git archive` take part.  Only the two deleters' dry-runs are stubs, and what
they print is built from the real collector's plan (runtime_gc.collect) and the lane's report schema.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from scripts import deleter_preview as dp
from src.autoslice import runtime_gc as gc

ROOT = Path(__file__).resolve().parents[1]
OLD = "a" * 40
DAY = "2010-05-26"
GC_STUB = textwrap.dedent('''\
    import json, pathlib, sys
    here = pathlib.Path(__file__).resolve().parent
    counter = here / "calls"
    n = int(counter.read_text()) + 1 if counter.exists() else 1
    counter.write_text(str(n))
    if (here / "fail").exists():
        print("this version has no such mode", file=sys.stderr)
        raise SystemExit(2)
    plans = json.loads((here / "plans.json").read_text())
    plan = plans[min(n, len(plans)) - 1]
    assert sys.argv[1:] == ["--json", "/dev/stdout"], sys.argv      # the plan goes to stdout, a summary line follows (as runtime_gc.main does)
    pathlib.Path("/dev/stdout").write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\\n")
    print(json.dumps({"status": "DRY_RUN", "target_files": len(plan["targets"])}))
    ''')
LANE_STUB = textwrap.dedent('''\
    import json, pathlib, sys
    here = pathlib.Path(__file__).resolve().parents[3]
    counter = here / "calls"
    n = int(counter.read_text()) + 1 if counter.exists() else 1
    counter.write_text(str(n))
    assert sys.argv[1] == "--dry-run" and sys.argv[2] == "--task-dir" and sys.argv[4] == "--now" and float(sys.argv[5]), sys.argv
    reports = json.loads((here / "config/reports.json").read_text())
    print(json.dumps(reports[min(n, len(reports)) - 1], ensure_ascii=False, indent=2))
    ''')
NONE = {"schema": "manual-lane.reclaim-dry-run.v1", "dry_run": True, "by_clip": {}, "by_day": {}, "total_files": 0, "total_bytes": 0}


def put(path: Path, content: bytes = b"media") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def age_everything(root: Path, days: float = 10) -> None:
    """Files and directories alike: a directory written just now is a recent write of everything in it."""
    stamp = time.time() - days * gc.DAY
    for directory, _dirs, files in os.walk(root):
        for name in files:
            os.utime(Path(directory, name), (stamp, stamp))
        os.utime(directory, (stamp, stamp))


def clip_plans(tmp_path: Path, known: int, new: int) -> tuple[dict, dict, set[str]]:
    """The real collector's plan for `known + new` rejected pipeline clips (each with a banner jpg, an audio mp3 and a cover png);
    the plan of code that only recognises the first `known` of them; and the files only the newer code names."""
    base = tmp_path / "autoslice-world"
    cids = [f"semantictalk_{i}_{i + 100}_11242130" for i in range(known + new)]
    for cid in cids:
        for name in ("work/banner/banner.jpg", "listen/out/audio/seg0001.mp3", "cover/frames/f1.png"):
            put(base / "out" / DAY / cid / name)
    put(base / "state" / f"{DAY}.json", json.dumps({"picks": [{"candidate_id": cid, "status": "candidate_rejected"} for cid in cids]}).encode())
    age_everything(base)
    full = gc.collect(base, home=base / "absent-home", live=gc.Activity(), free_bytes=30 * gc.GIB)
    assert len(full["targets"]) == 3 * (known + new)
    older = {**full, "targets": [row for row in full["targets"] if any(cid in row["path"] for cid in cids[:known])]}
    return older, full, {row["path"] for row in full["targets"]} - {row["path"] for row in older["targets"]}


def lane_report(clips: dict[str, list[str]], days: dict[str, list[str]] | None = None) -> dict:
    def entry(what: str, paths: list[str], **key) -> dict:
        return {**key, "what": what, "files": [{"path": path, "bytes": 1000} for path in paths]}
    return {**NONE, "by_clip": {cid: [entry("intermediates", paths, cid=cid)] for cid, paths in clips.items()},
            "by_day": {day: [entry("discover", paths, date=day)] for day, paths in (days or {}).items()}}


class Host:
    """A stand-in for the OCI3 host (directory tree + shims for ssh/sudo) and a git checkout to deploy from."""

    def __init__(self, tmp_path: Path, monkeypatch):
        self.tmp = tmp_path
        self.root = tmp_path / "host"
        self.scratch = self.root / "shm"
        self.scratch.mkdir(parents=True)
        self.layout = dp.Layout(base=str(self.root / "autoslice"), gc_root=str(self.root / "runtime-gc"), wrapper=str(self.root / "oci3-runtime-gc"),
                                python=sys.executable, task_dir=str(self.root / "lane-task"), lane_user=None, scratch=str(self.scratch))
        shims = tmp_path / "shims"
        shims.mkdir()
        (shims / "ssh").write_text('#!/bin/sh\nshift\nexec /bin/sh -c "$1"\n')
        (shims / "sudo").write_text('#!/bin/sh\n[ "$1" = -n ] && shift\nexec "$@"\n')
        (shims / "python3").symlink_to(sys.executable)
        for shim in shims.iterdir():
            shim.chmod(0o755)
        monkeypatch.setenv("PATH", f"{shims}{os.pathsep}{os.environ['PATH']}")
        self.out = tmp_path / "out"
        self.lines: list[str] = []

    def write_trees(self, gc_root: Path, lane_root: Path, gc_plans: list[dict], lane_reports: list[dict]) -> None:
        (gc_root / "scripts").mkdir(parents=True, exist_ok=True)
        (gc_root / "scripts/runtime_gc.py").write_text(GC_STUB)
        (gc_root / "scripts/plans.json").write_text(json.dumps(gc_plans))
        (lane_root / "src/autoslice/manual_lane").mkdir(parents=True, exist_ok=True)
        (lane_root / "src/autoslice/manual_lane/auto_run.py").write_text(LANE_STUB)
        (lane_root / "config").mkdir(exist_ok=True)
        (lane_root / "config/reports.json").write_text(json.dumps(lane_reports))

    def install(self, commit: str, gc_plans: list[dict], lane_reports: list[dict], *, current: bool = True, pinned: bool = True) -> None:
        """`commit`'s code installed the way the deployer and the GC installer leave it."""
        gc_root = Path(self.layout.gc_root) / commit
        lane_root = Path(self.layout.base) / "versions" / commit / "repo"
        self.write_trees(gc_root, lane_root, gc_plans, lane_reports)
        (gc_root / "SOURCE_COMMIT").write_text(commit + "\n")
        (lane_root / "DEPLOYED_COMMIT").write_text(commit + "\n")
        if current:
            link = Path(self.layout.base) / "current"
            link.unlink(missing_ok=True)
            link.symlink_to(f"versions/{commit}")
        if pinned:
            Path(self.layout.wrapper).write_text(f"#!/bin/sh\nexec python -B {self.layout.gc_root}/{commit}/scripts/runtime_gc.py --scheduled\n")

    def checkout(self, gc_plans: list[dict], lane_reports: list[dict]) -> tuple[Path, str]:
        """A git checkout whose HEAD is the target commit (not installed on the host)."""
        repo = self.tmp / "checkout"
        repo.mkdir(exist_ok=True)
        self.write_trees(repo, repo, gc_plans, lane_reports)
        for part in ("ops", "assets", "profiles", "config"):
            (repo / part).mkdir(exist_ok=True)
            (repo / part / "keep").write_text(part)
        git = ["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
        subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-qm", "target"], check=True)
        return repo, subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()

    def preview(self, commit: str, repo: Path, ack: str | None = None) -> int:
        self.lines.clear()
        return dp.preview("oci3", commit, repo, self.out, ack, layout=self.layout, emit=self.lines.append)

    def diff_path(self, commit: str) -> Path:
        return self.out / f"{commit}.deleter-diff.json"

    def sha(self, commit: str) -> str:
        return hashlib.sha256(self.diff_path(commit).read_bytes()).hexdigest()


@pytest.fixture
def host(tmp_path, monkeypatch) -> Host:
    return Host(tmp_path, monkeypatch)


# --- (a) the incident: the target recognises more published clips than the installed deleter ---------------------------

def test_target_that_recognises_more_clips_is_refused_lists_the_difference_and_deletes_nothing(host, capsys):
    older, newer, extra = clip_plans(host.tmp, known=3, new=12)
    host.install(OLD, [older], [NONE])
    repo, commit = host.checkout([newer], [NONE])
    assert host.preview(commit, repo) == dp.EXIT_REFUSED
    document = json.loads(host.diff_path(commit).read_text())
    item = next(row for row in document["deleters"] if row["id"] == "runtime-gc")
    assert item["installed"] == OLD
    assert {entry["path"] for entry in item["entries"]} == extra and document["extra_files"] == 36
    assert {ext: count["files"] for ext, count in item["by_extension"].items()} == {".jpg": 12, ".mp3": 12, ".png": 12}
    assert len(item["by_group"]) == 12 and all(count["files"] == 3 for count in item["by_group"].values())
    assert item["extra_bytes"] == 36 * 5 == document["extra_bytes"]
    assert next(row for row in document["deleters"] if row["id"] == "lane-reclaim")["extra_files"] == 0
    err = capsys.readouterr().err
    assert f"--deleter-diff-ack {host.sha(commit)}" in err and "REFUSE" in err and str(host.diff_path(commit)) in err
    assert all(Path(path).exists() for path in extra), "a preview must not delete anything"
    assert list(host.scratch.iterdir()) == [], "the target tree sent to the host is removed before the call returns"


def test_the_acknowledgement_must_be_the_sha256_of_exactly_this_diff(host):
    older, newer, _extra = clip_plans(host.tmp, known=3, new=12)
    host.install(OLD, [older], [NONE])
    repo, commit = host.checkout([newer], [NONE])
    assert host.preview(commit, repo) == dp.EXIT_REFUSED
    sha = host.sha(commit)
    assert host.preview(commit, repo, ack=sha) == 0                         # same extra, same bytes, same sha256
    assert any(line.startswith("DELETER_PREVIEW_ACKED") and sha in line for line in host.lines)
    for wrong in ("0" * 64, sha[:-1] + ("0" if sha[-1] != "0" else "1"), hashlib.sha256(b"").hexdigest()):
        assert host.preview(commit, repo, ack=wrong) == dp.EXIT_REFUSED
    assert host.sha(commit) == sha


def test_an_acknowledgement_of_an_earlier_diff_does_not_cover_a_changed_one(host):
    older, newer, _extra = clip_plans(host.tmp, known=3, new=12)
    host.install(OLD, [older], [NONE])
    target = "c" * 40
    host.install(target, [newer], [NONE], current=False, pinned=False)       # the target is installed (e.g. staged) this time
    assert host.preview(target, host.tmp / "no-checkout-needed") == dp.EXIT_REFUSED
    reviewed = host.sha(target)
    assert host.preview(target, host.tmp / "no-checkout-needed", ack=reviewed) == 0
    more = dict(newer)
    more["targets"] = [*newer["targets"], {**newer["targets"][0], "path": newer["targets"][0]["path"] + ".extra"}]
    (Path(host.layout.gc_root) / target / "scripts/plans.json").write_text(json.dumps([more]))
    assert host.preview(target, host.tmp / "no-checkout-needed", ack=reviewed) == dp.EXIT_REFUSED
    assert host.sha(target) != reviewed


# --- (b) nothing extra passes ---------------------------------------------------------------------------------------------

def test_no_difference_passes_without_an_acknowledgement(host):
    older, _newer, _extra = clip_plans(host.tmp, known=5, new=0)
    host.install(OLD, [older], [NONE])
    repo, commit = host.checkout([older], [NONE])
    assert host.preview(commit, repo) == 0
    assert host.lines[-1].startswith("DELETER_PREVIEW_OK extra_files=0")
    assert json.loads(host.diff_path(commit).read_text())["extra_files"] == 0
    assert host.preview(commit, repo, ack="0" * 64) == 0                    # an empty diff has nothing to acknowledge, a stale ack does no harm
    assert list(host.scratch.iterdir()) == []


def test_a_file_that_only_becomes_eligible_between_the_runs_is_not_new(host):
    older, newer, _extra = clip_plans(host.tmp, known=3, new=1)
    host.install(OLD, [older, newer], [NONE])       # the second installed run (after the target's) lists the fourth clip: its clock ran out meanwhile
    repo, commit = host.checkout([newer], [NONE])
    assert host.preview(commit, repo) == 0
    assert dp.extra_entries(dp.gc_entries(json.dumps(newer)), [dp.gc_entries(json.dumps(older))]), "one installed run alone would have called it new"


def test_an_installed_target_is_previewed_without_sending_or_writing_anything(host):
    older, _newer, _extra = clip_plans(host.tmp, known=2, new=0)
    host.install(OLD, [older], [NONE])
    host.layout = dp.Layout(**{**host.layout.__dict__, "scratch": str(host.root / "no-such-scratch")})   # creating a scratch tree here would fail
    assert host.preview(OLD, host.tmp / "no-checkout") == 0


# --- (c) a deleter other than runtime-gc is held back the same way ---------------------------------------------------------

def test_the_lane_reclaim_is_stopped_by_the_same_preview(host):
    older, _newer, _extra = clip_plans(host.tmp, known=2, new=0)
    host.install(OLD, [older], [lane_report({"cid1": ["/w/cid1/a.mp4"]})])
    grown = lane_report({"cid1": ["/w/cid1/a.mp4", "/w/cid1/b.wav"], "cid2": ["/w/cid2/c.mp4"]}, {"2010-06-04": ["/w/2010-06-04/discover/d.mp4"]})
    repo, commit = host.checkout([older], [grown])
    assert host.preview(commit, repo) == dp.EXIT_REFUSED
    document = json.loads(host.diff_path(commit).read_text())
    gc_item, lane = document["deleters"]
    assert gc_item["id"] == "runtime-gc" and gc_item["extra_files"] == 0 and lane["id"] == "lane-reclaim"
    assert [entry["path"] for entry in lane["entries"]] == ["/w/2010-06-04/discover/d.mp4", "/w/cid1/b.wav", "/w/cid2/c.mp4"]
    assert set(lane["by_group"]) == {"cid1", "cid2", "day 2010-06-04"}
    assert {ext: count["files"] for ext, count in lane["by_extension"].items()} == {".mp4": 2, ".wav": 1}
    assert host.preview(commit, repo, ack=host.sha(commit)) == 0


# --- an installed deleter that cannot answer proves nothing; a target that cannot answer stops the deploy ------------------

def test_an_installed_deleter_without_a_dry_run_leaves_everything_the_target_would_delete_extra(host):
    _older, newer, _extra = clip_plans(host.tmp, known=1, new=1)
    host.install(OLD, [newer], [NONE])
    (Path(host.layout.gc_root) / OLD / "scripts/fail").write_text("")
    repo, commit = host.checkout([newer], [NONE])
    assert host.preview(commit, repo) == dp.EXIT_REFUSED
    item = json.loads(host.diff_path(commit).read_text())["deleters"][0]
    assert item["extra_files"] == 6
    runs = json.loads((host.out / f"{commit}.deleter-runs.json").read_text())["deleters"][0]
    assert len(runs["installed_problems"]) == 2 and "exited 2" in runs["installed_problems"][0]


def test_a_target_dry_run_that_fails_or_is_unreadable_is_an_error_not_an_empty_diff(host):
    older, _newer, _extra = clip_plans(host.tmp, known=1, new=0)
    host.install(OLD, [older], [NONE])
    repo, _commit = host.checkout([older], [NONE])
    (repo / "scripts/plans.json").write_text("not json")
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", "commit", "-qam", "broken"], check=True)
    broken = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    with pytest.raises(dp.PreviewError, match="runtime-gc target dry-run exited"):
        host.preview(broken, repo)
    assert not host.diff_path(broken).exists()
    assert list(host.scratch.iterdir()) == []


def test_main_checks_the_commit_and_turns_a_preview_error_into_exit_1(monkeypatch, tmp_path, capsys):
    with pytest.raises(SystemExit) as refused:
        dp.main(["--host", "oci3", "--commit", "abc", "--out-dir", str(tmp_path)])
    assert refused.value.code == 2
    monkeypatch.setattr(dp, "preview", lambda *_args, **_kwargs: (_ for _ in ()).throw(dp.PreviewError("no host")))
    assert dp.main(["--host", "oci3", "--commit", "d" * 40, "--out-dir", str(tmp_path)]) == dp.EXIT_ERROR
    assert "could not be made: no host" in capsys.readouterr().err


# --- a preview never applies ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("flag", sorted(dp.APPLY_FLAGS))
def test_no_apply_flag_reaches_a_deleter_from_the_driver_or_the_host_runner(host, flag):
    for deleter in dp.DELETERS:
        assert not dp.APPLY_FLAGS & set(deleter.command(host.layout, "/root")), deleter.id
    hostile = dp.Deleter("x", dp.GC, (), "", "", lambda _layout, _root: ["python", "runtime_gc.py", flag], lambda _root: "/", lambda _layout: None, dp.gc_entries)
    with pytest.raises(dp.PreviewError, match="may not apply"):
        dp.jobs_for(hostile, "/installed", "/target", host.layout)
    request = {"op": "run", "jobs": [{"id": "x", "argv": ["echo", flag], "cwd": "/"}], "tree": False, "scratch": str(host.scratch)}
    with pytest.raises(dp.PreviewError, match="never applies"):
        dp.ssh_remote("oci3", request)


# --- the preview runs what the host really runs; no scheduled unit goes unclassified ---------------------------------------------

def unit_files() -> set[str]:
    return {str(path.relative_to(ROOT)) for pattern in ("config/**/*.service", "config/**/*.conf", "config/**/*.cron",
                                                        "ops/**/*.service", "ops/**/*.conf", "ops/**/*.cron") for path in ROOT.glob(pattern)} | {"config/scheduled_crawlers.v1.json"}


def test_every_scheduled_unit_of_the_repo_is_a_previewed_deleter_or_says_why_not():
    previewed = {unit for deleter in dp.DELETERS for unit in deleter.units}
    assert unit_files() == previewed | set(dp.NOT_PREVIEWED), "a new scheduled unit needs a decision: preview it (DELETERS) or say why not (NOT_PREVIEWED)"
    assert not previewed & set(dp.NOT_PREVIEWED)
    assert all((ROOT / unit).is_file() for unit in previewed | set(dp.NOT_PREVIEWED))
    assert all(len(reason) > 20 for reason in dp.NOT_PREVIEWED.values())


def test_the_preview_commands_are_the_ones_the_scheduled_units_run():
    lane = (ROOT / "config/lane-auto/oci3-lane-auto.service").read_text()
    exec_line = next(line for line in lane.splitlines() if line.startswith("ExecStart="))
    argv = exec_line.removeprefix("ExecStart=").split()
    assert argv[0] == dp.Layout().python and argv[argv.index("--task-dir") + 1] == dp.Layout().task_dir
    assert "User=ubuntu" in lane and dp.Layout().lane_user == "ubuntu" and f"WorkingDirectory={dp.Layout().base}/current/repo" in lane
    dropin = (ROOT / "config/runtime-gc/oci3-disk-guard-runtime-gc.conf").read_text()
    assert f"ExecStartPre=-{dp.Layout().wrapper}" in dropin
    wrapper = (ROOT / "config/runtime-gc/oci3-runtime-gc").read_text()
    assert dp.Layout().python in wrapper and "scripts/runtime_gc.py --scheduled" in wrapper
    runtime_gc = dp.DELETERS[0].command(dp.Layout(), "/opt/bilive/runtime-gc/x")
    assert runtime_gc[:3] == [dp.Layout().python, "-B", "/opt/bilive/runtime-gc/x/scripts/runtime_gc.py"]
    lane_dry_run = dp.DELETERS[1].command(dp.Layout(), "/r")
    assert lane_dry_run[:4] == [dp.Layout().python, "-B", "-m", "src.autoslice.manual_lane.auto_run"] and "--dry-run" in lane_dry_run


# --- the parsers read what the deleters really print ---------------------------------------------------------------------------

def test_gc_entries_read_a_real_plan_followed_by_the_summary_line(tmp_path):
    _older, newer, _extra = clip_plans(tmp_path, known=2, new=1)
    output = json.dumps(newer, ensure_ascii=False, indent=2) + "\n" + json.dumps({"status": "DRY_RUN", "target_files": 9}) + "\n"
    entries = dp.gc_entries(output)
    assert {entry.path for entry in entries} == {row["path"] for row in newer["targets"]} and len(entries) == 9
    assert all(entry.bytes == 5 and entry.group.startswith(str(tmp_path / "autoslice-world/out")) for entry in entries)
    with pytest.raises(ValueError, match="not a runtime-gc plan"):
        dp.gc_entries(json.dumps({"status": "REFUSED", "removed": [], "error": "x"}))
