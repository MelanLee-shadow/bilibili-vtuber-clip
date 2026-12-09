#!/usr/bin/env python3
# brief-contract: writes local:<out-dir>/<commit>.deleter-diff.json local:<out-dir>/<commit>.deleter-runs.json oci3:/dev/shm/deleter-preview-<random>/ (only when the target commit is not installed on the host; removed before the call returns) ; reads: oci3:/usr/local/sbin/oci3-runtime-gc oci3:/opt/bilive/runtime-gc/<sha>/ oci3:/opt/bilive/autoslice/current/repo/ oci3:/opt/bilive/autoslice/versions/<commit>/repo/ oci3:the dry-run output of each deleter ; modes: dry-run-only (an apply flag is refused by the driver and by the host runner) ; logs: stdout ; expects_change: none-on-oci3
"""Before a deploy: what would the target commit's deleters delete that the installed deleters do not?

A deploy swaps the code of every scheduled deleter (runtime-gc through its pin, the lane's reclaim through `current`).
The next tick then applies whatever the new selection logic picks, with nobody having looked at that list (2010-06-10:
70 clip directories, 5265 files).  This is the one preview all of them go through (`DELETERS`): each deleter's own
dry-run is run from the installed code and from the target commit's code on the same host, at the same moment
(installed - target - installed again, so a file that only crosses a clock boundary between the runs is not "new");
what only the target would delete is written to `<out-dir>/<commit>.deleter-diff.json` (by clip directory, by extension,
the exact files).  A non-empty diff is refused until the deploy is re-run with `--ack <sha256 of that file>`.  An empty
diff passes.  It never applies anything and never changes what the host runs.

What it cannot see: `runtime_gc.collect` reads the lane profiles from `<base>/current/repo/profiles` (the installed
tree), so a work root that only the target's profiles name shows up after `current` has moved, not here.

Exit 0 = nothing extra, or the extra is acknowledged; 3 = refused (extra, not acknowledged); 1 = could not preview.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import shlex
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable, NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.autoslice.base_default import PRODUCTION_BASE  # the one definition of the production layout
from src.autoslice.models.deployed_code_root import deployed_code_root_reference
from src.autoslice.version_retirement import GC_WRAPPER, PRODUCTION_GC_ROOT
from src.autoslice.version_retirement import Layout as HostPaths

REMOTE_PROGRAM = Path(__file__).resolve().parent / "lib" / "deleter_preview_remote.py"
BOOTSTRAP = "import base64,sys;exec(compile(base64.b64decode(sys.argv[1]),'deleter_preview_remote','exec'))"
TREE = ("src", "scripts", "ops", "assets", "profiles", "config")  # what a dry-run of either deleter reads from its code root
APPLY_FLAGS = frozenset({"--scheduled", "--apply-plan", "--apply", "--apply-as-root"})
SCHEMA = "deleter-preview-diff.v1"
EXIT_REFUSED, EXIT_ERROR = 3, 1
SCRATCH_TREE = "{tree}"  # the host's placeholder for the target commit's code when it is not installed there
TAIL = 600


class PreviewError(RuntimeError):
    """The preview could not be made: nothing can be said about what the target would delete, so the deploy stops."""


class Entry(NamedTuple):
    path: str
    bytes: int
    group: str
    reason: str


@dataclass(frozen=True)
class Layout:
    """Where the deleters and their code live on the host (the production values)."""
    base: str = PRODUCTION_BASE
    gc_root: str = str(PRODUCTION_GC_ROOT)
    wrapper: str = str(HostPaths().sbin / GC_WRAPPER)
    python: str = f"{PRODUCTION_BASE}/venv-main/bin/python"
    task_dir: str = "/home/user/manual-work/lane/task"
    lane_user: str | None = "ubuntu"
    scratch: str = "/dev/shm"


# --- what each deleter's own dry-run says, as one list of entries -----------------------------------------------------

def gc_entries(stdout: str) -> list[Entry]:
    """`runtime_gc.py --json /dev/stdout`: the plan (what an apply would unlink), then a one-line summary."""
    plan, _end = json.JSONDecoder().raw_decode(stdout.lstrip())
    if plan.get("schema_version") != "runtime-lifecycle-gc.v1":
        raise ValueError(f"not a runtime-gc plan: {plan.get('schema_version')!r}")
    return [Entry(row["path"], int(row["identity"]["size"]), row.get("owner") or str(PurePosixPath(row["path"]).parent), row["lifecycle"])
            for row in plan["targets"]]


def lane_entries(stdout: str) -> list[Entry]:
    """`auto_run --dry-run`: the files the next round's three reclaims would delete, by clip and by recording day."""
    report = json.loads(stdout)
    if report.get("schema") != "manual-lane.reclaim-dry-run.v1":
        raise ValueError(f"not a lane reclaim dry-run: {report.get('schema')!r}")
    found: dict[str, Entry] = {}
    for key, label in (("by_clip", "{}"), ("by_day", "day {}")):
        for name, entries in report[key].items():
            for entry in entries:
                if entry.get("status") == "FAILED":
                    raise ValueError(f"{entry['what']} of {name} could not be listed: {entry.get('detail', '')[-TAIL:]}")
                for item in entry["files"] if isinstance(entry.get("files"), list) else ():
                    found.setdefault(item["path"], Entry(item["path"], int(item["bytes"]), label.format(name), entry["what"]))
    return list(found.values())


@dataclass(frozen=True)
class Deleter:
    id: str
    code: str                                  # "gc" or "lane": which installed code tree the deleter runs from
    units: tuple[str, ...]                     # the repo files that make it run after a deploy (a guard test pins every unit to a deleter)
    entry: str
    selection: str
    command: Callable[[Layout, str], list[str]]  # dry-run argv for a code root
    cwd: Callable[[str], str]
    user: Callable[[Layout], str | None]
    parse: Callable[[str], list[Entry]]


PRODUCTION = Layout()
GC, LANE = "gc", "lane"
DELETERS = (
    Deleter("runtime-gc", GC, ("config/runtime-gc/oci3-disk-guard-runtime-gc.conf",),
            "oci3-disk-guard.service ExecStartPre (timer, every 15 min) -> /usr/local/sbin/oci3-runtime-gc -> scripts/runtime_gc.py --scheduled; "
            "the producer's request_terminal_gc hook runs the same collect() when a candidate turns terminal",
            "src/autoslice/runtime_gc.py collect()",
            lambda layout, root: [layout.python, "-B", f"{root}/scripts/runtime_gc.py", "--json", "/dev/stdout"],
            lambda _root: "/", lambda _layout: None, gc_entries),
    Deleter("lane-reclaim", LANE, ("config/lane-auto/oci3-lane-auto.service",),
            "oci3-lane-auto.timer (every 30 min) -> scripts/manual_lane.py auto -> auto_run.reclaim / reclaim_discover / reclaim_recordings",
            "src/autoslice/manual_lane/auto_run.py reclaim(), reclaim_discover(), reclaim_recordings()",
            lambda layout, _root: [layout.python, "-B", "-m", "src.autoslice.manual_lane.auto_run", "--dry-run",
                                  "--task-dir", layout.task_dir, "--now", "{now}"],
            lambda root: root, lambda layout: layout.lane_user, lane_entries),
)
# Every other scheduled unit of the repo, and why it has no preview (tests/test_deleter_preview.py pins each unit to one table or the other).
RECORDING_INSTALLER = ("installed by scripts/install_oci3_recording_health.sh (commit-bound, its own receipt), not by the main deploy")
NOT_PREVIEWED = {
    "ops/recording/bilive-recording-spool-mover.service":
        f"deletes archived recording segments only after the 115+123 proofs, a per-file hash and a persisted authorization; {RECORDING_INSTALLER}; "
        "no dry-run mode yet, so a change of its selection travels without a preview",
    "ops/recording/oci3-disk-guard-recording-spool.conf": f"--disk-guard-only only measures and warns; {RECORDING_INSTALLER}",
    "ops/recording/bilive-recording-consumers.service": f"the recorder; {RECORDING_INSTALLER}",
    "ops/recording/bilive-recording-consumers.oci3.service": f"the recorder; {RECORDING_INSTALLER}",
    "ops/recording/oci3-lane-spool-copy.service": "copies closed segments to the lane; removes only its own .copy_pending marker",
    "ops/recording/bilive-record-health.cron": f"audit only; {RECORDING_INSTALLER}",
    "ops/recording/bilive-record-health.oci3.cron": f"audit only; {RECORDING_INSTALLER}",
    "config/scheduled_crawlers.v1.json": "read-only crawlers (state and cache files written through temporary files), no media",
}


# --- diff, report, acknowledgement --------------------------------------------------------------------------------------

def extra_entries(target: list[Entry], baselines: list[list[Entry]]) -> list[Entry]:
    """What only the target would delete: a path that no installed run lists."""
    known = {entry.path for entries in baselines for entry in entries}
    return sorted((entry for entry in target if entry.path not in known), key=lambda entry: entry.path)


def _counts(entries: list[Entry], key: Callable[[Entry], str]) -> dict[str, dict[str, int]]:
    total: dict[str, dict[str, int]] = defaultdict(lambda: {"files": 0, "bytes": 0})
    for entry in entries:
        total[key(entry)]["files"] += 1
        total[key(entry)]["bytes"] += entry.bytes
    return dict(sorted(total.items()))


def diff_document(commit: str, rows: list[tuple[Deleter, str | None, list[Entry]]]) -> dict:
    """The file a person confirms: only the target commit, which installed code it was compared with and the exact extra files.
    No clock and no totals of the runs, so the same extra gives the same bytes (and the same sha256) on a second run."""
    deleters = [{"id": deleter.id, "installed": installed, "extra_files": len(extra), "extra_bytes": sum(e.bytes for e in extra),
                 "by_group": _counts(extra, lambda e: e.group),
                 "by_extension": _counts(extra, lambda e: PurePosixPath(e.path).suffix.lower() or "(none)"),
                 "entries": [{"path": e.path, "bytes": e.bytes, "group": e.group, "reason": e.reason} for e in extra]}
                for deleter, installed, extra in rows]
    return {"schema": SCHEMA, "target_commit": commit, "deleters": deleters,
            "extra_files": sum(d["extra_files"] for d in deleters), "extra_bytes": sum(d["extra_bytes"] for d in deleters)}


def canonical(document: dict) -> bytes:
    return (json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


# --- the host ------------------------------------------------------------------------------------------------------------

def ssh_remote(host: str, request: dict, tree: tuple[Path, str] | None = None) -> dict:
    """One call of the host runner (scripts/lib/deleter_preview_remote.py, sent with the call, run as root).  With `tree`, the
    target commit's code (`git archive`) is streamed to it."""
    command = shlex.join(["sudo", "-n", "python3", "-B", "-c", BOOTSTRAP,
                          base64.b64encode(REMOTE_PROGRAM.read_bytes()).decode(), base64.b64encode(json.dumps(request).encode()).decode()])
    archive = None
    try:
        if tree is not None:
            archive = subprocess.Popen(["git", "-C", str(tree[0]), "archive", "--format=tar", tree[1], *TREE],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        done = subprocess.run(["ssh", host, command], stdin=archive.stdout if archive else subprocess.DEVNULL,
                              capture_output=True, text=True, errors="replace", check=False)
        archive_failure = ""
        if archive is not None:
            archive.stdout.close()
            if archive.wait() != 0:
                archive_failure = f"git archive of the target commit failed: {archive.stderr.read().decode(errors='replace')[-TAIL:]}"
    finally:
        if archive is not None and archive.poll() is None:
            archive.kill()
    if done.returncode != 0:  # the host's own failure first: a host that stopped reading also breaks the archive pipe
        raise PreviewError(f"host call {request['op']} failed (rc={done.returncode}): {done.stderr[-TAIL:]}")
    if archive_failure:
        raise PreviewError(archive_failure)
    try:
        return json.loads(done.stdout)
    except ValueError as exc:
        raise PreviewError(f"host call {request['op']} answered something that is not JSON: {done.stdout[-TAIL:]}") from exc


def code_roots(facts: dict, layout: Layout, commit: str) -> dict[str, tuple[str | None, str]]:
    """(installed root or None, target root) per code tree; the target root is SCRATCH_TREE when the commit is not installed."""
    return {GC: (f"{layout.gc_root}/{facts['gc_pinned']}" if facts["gc_pinned"] else None,
                 f"{layout.gc_root}/{commit}" if facts["gc_target_installed"] else SCRATCH_TREE),
            LANE: (str(deployed_code_root_reference(Path(layout.base))) if facts["lane_current"] else None,
                   f"{layout.base}/versions/{commit}/repo" if facts["lane_target_installed"] else SCRATCH_TREE)}


def jobs_for(deleter: Deleter, installed: str | None, target: str, layout: Layout) -> list[dict]:
    jobs = []
    for role, root in (("installed-before", installed), ("target", target), ("installed-after", installed)):
        if root is None:
            continue  # no installed deleter to compare with: everything the target would delete is extra
        argv = deleter.command(layout, root)
        if APPLY_FLAGS & set(argv):
            raise PreviewError(f"{deleter.id}: a preview command may not apply: {argv}")
        jobs.append({"id": f"{deleter.id}:{role}", "argv": argv, "cwd": deleter.cwd(root), "user": deleter.user(layout), "timeout": 900})
    return jobs


def _entries(deleter: Deleter, role: str, results: dict) -> list[Entry] | PreviewError | None:
    done = results.get(f"{deleter.id}:{role}")
    if done is None:
        return None
    if done["rc"] != 0:
        return PreviewError(f"{deleter.id} {role} dry-run exited {done['rc']}: {(done['stderr_tail'] or done['stdout'][-TAIL:])[-TAIL:]}")
    try:
        return deleter.parse(done["stdout"])
    except (ValueError, KeyError, TypeError) as exc:
        return PreviewError(f"{deleter.id} {role} dry-run output is unreadable: {type(exc).__name__}: {exc}")


def preview(host: str, commit: str, repo: Path, out_dir: Path, ack: str | None = None, *, layout: Layout = PRODUCTION,
            remote: Callable[..., dict] = ssh_remote, emit: Callable[[str], None] = print) -> int:
    facts = remote(host, {"op": "probe", "commit": commit, "base": layout.base, "gc_root": layout.gc_root, "wrapper": layout.wrapper})
    roots = code_roots(facts, layout, commit)
    jobs = [job for deleter in DELETERS for job in jobs_for(deleter, *roots[deleter.code], layout)]
    needs_tree = any(target == SCRATCH_TREE for _installed, target in roots.values())
    reply = remote(host, {"op": "run", "jobs": jobs, "tree": needs_tree, "scratch": layout.scratch}, (repo, commit) if needs_tree else None)
    results = reply["jobs"]

    rows, runs = [], []
    installed_ids = {GC: facts["gc_pinned"], LANE: facts["lane_current"]}
    for deleter in DELETERS:
        target = _entries(deleter, "target", results)
        if not isinstance(target, list):
            raise target or PreviewError(f"{deleter.id}: the target dry-run did not run")
        before, after = _entries(deleter, "installed-before", results), _entries(deleter, "installed-after", results)
        usable = [entries for entries in (before, after) if isinstance(entries, list)]
        # An installed run that failed (e.g. an older version without a dry-run mode) proves nothing: what it did not list is extra.
        problems = [str(entries) for entries in (before, after) if isinstance(entries, PreviewError)]
        extra = extra_entries(target, usable)
        rows.append((deleter, installed_ids[deleter.code], extra))
        runs.append({"id": deleter.id, "installed_root": roots[deleter.code][0], "target_root": roots[deleter.code][1],
                     "installed_files": [len(entries) for entries in usable], "target_files": len(target),
                     "target_bytes": sum(e.bytes for e in target), "installed_problems": problems,
                     "target_paths": sorted(entry.path for entry in target)})
        emit(f"DELETER_PREVIEW deleter={deleter.id} installed={installed_ids[deleter.code] or 'none'} "
             f"installed_files={[len(entries) for entries in usable]} target_files={len(target)} extra_files={len(extra)} "
             f"extra_bytes={sum(e.bytes for e in extra)}" + (f" installed_problems={len(problems)}" if problems else ""))

    document = diff_document(commit, rows)
    body = canonical(document)
    sha = hashlib.sha256(body).hexdigest()
    out_dir.mkdir(parents=True, exist_ok=True)
    diff_path, runs_path = out_dir / f"{commit}.deleter-diff.json", out_dir / f"{commit}.deleter-runs.json"
    diff_path.write_bytes(body)
    runs_path.write_bytes(canonical({"target_commit": commit, "deleters": runs}))
    if not document["extra_files"]:
        emit(f"DELETER_PREVIEW_OK extra_files=0 diff={diff_path} sha256={sha}")
        return 0
    summary = (f"extra_files={document['extra_files']} extra_bytes={document['extra_bytes']} diff={diff_path} sha256={sha}")
    for item in document["deleters"]:
        extensions = ", ".join(f"{ext} {count['files']}" for ext, count in item["by_extension"].items())
        emit(f"DELETER_PREVIEW_EXTRA deleter={item['id']} files={item['extra_files']} bytes={item['extra_bytes']} "
             f"groups={len(item['by_group'])} by_extension: {extensions or '-'}")
    if ack == sha:
        emit(f"DELETER_PREVIEW_ACKED {summary}")
        return 0
    why = "does not match this diff" if ack else "was not given"
    print(f"REFUSE: the target commit's deleters would delete files the installed deleters do not ({summary}).\n"
          f"Read {diff_path}; if that is what should go, re-run the same command with --deleter-diff-ack {sha}\n"
          f"(the acknowledgement {why}; a different diff has a different sha256).", file=sys.stderr)
    return EXIT_REFUSED


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--host", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1], help="the checkout `git archive` reads the commit from")
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--ack", help="sha256 of the diff file this deploy accepts")
    args = parser.parse_args(argv)
    if len(args.commit) != 40 or set(args.commit) - set("0123456789abcdef"):
        parser.error("--commit must be a full 40-hex commit")
    try:
        return preview(args.host, args.commit, args.repo, args.out_dir, args.ack)
    except PreviewError as exc:
        print(f"REFUSE: deleter preview could not be made: {exc}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
