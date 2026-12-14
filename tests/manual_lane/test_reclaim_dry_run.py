"""`auto_run.reclaim_dry_run` (python -m src.autoslice.manual_lane.auto_run --dry-run): what the next round would delete, by the round's own
functions with the deletion left out - and nothing written."""
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

import pytest
from fakes import FakeRemote
from src.autoslice import runtime_gc as gc
from src.autoslice.manual_lane import auto_run as ar
from src.autoslice.manual_lane.adapters import RemoteResult
from test_published_definition import AT, DATE, EVERY, PAIR, PAIR_ROWS, STAMP, discover_day, host_round, media, world

LATER = AT + 8 * 86400     # past final_keep_days


def tree(root: Path) -> dict[str, str]:
    """Every file under `root` (bytes hashed) and every directory: what a dry run must leave exactly as it found it."""
    seen = {}
    for path in sorted(root.rglob("*")):
        seen[str(path)] = "dir" if path.is_dir() else hashlib.sha256(path.read_bytes()).hexdigest()
    return seen


def fixture(tmp_path, monkeypatch):
    """Two published clips with workspace media, local copies, package videos, discovery media; a ledger that already noted a clip."""
    work, task, base, registry = world(tmp_path, monkeypatch, online_json=False, cids=PAIR, rows=PAIR_ROWS)
    discover_day(work, task, monkeypatch)
    for cid in PAIR:
        media(task / "clips" / cid / "fmr_source" / "source.mp4")
        media(task / "clips" / cid / "pkg" / "final.mp4")
        media(task / "clips" / cid / "fmr" / "out" / "x" / "final.mp4")
        (task / "clips" / cid / "pkg" / "final.srt").write_bytes(b"1\n")
    ledger = ar.ledger_path(task)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(json.dumps({"schema": ar.LEDGER_SCHEMA, "clips": {"reg_only": {"runs": 0, "intermediates_deleted": "2026-11-21T00:00:00Z"}}}))
    return work, task, base, registry


def listed(report) -> set[str]:
    return {f["path"] for entries in (*report["by_clip"].values(), *report["by_day"].values()) for e in entries for f in e["files"]}


def test_a_dry_run_deletes_nothing_and_writes_nothing(tmp_path, monkeypatch):
    work, task, base, registry = fixture(tmp_path, monkeypatch)
    before, ledger = tree(tmp_path), ar.ledger_path(task).read_bytes()
    report = ar.reclaim_dry_run(task, now=LATER)
    assert listed(report) and report["total_files"] == len(listed(report)) and report["total_bytes"] > 0
    assert tree(tmp_path) == before and ar.ledger_path(task).read_bytes() == ledger     # the files, the directories, the ledger's bytes
    assert report["already_reclaimed_in_ledger"]["intermediates"] == {"reg_only": "2026-11-21T00:00:00Z"}


def test_a_dry_run_lists_exactly_what_the_round_then_deletes(tmp_path, monkeypatch):
    work, task, base, registry = fixture(tmp_path, monkeypatch)
    media_before = {p for p in tmp_path.rglob("*") if p.is_file() and p.suffix in (".mp4", ".wav")}
    report = ar.reclaim_dry_run(task, now=LATER)
    result = host_round(task, [], now=LATER)                  # the real round: scripts run for real on this machine
    deleted = {str(p) for p in media_before if not p.exists()}
    assert deleted and listed(report) == deleted
    assert {(e["cid"], e["what"]) for entries in report["by_clip"].values() for e in entries} == {
        (r["cid"], r["what"]) for r in result["reclaimed"] if "cid" in r}
    # the clip the ledger already noted is not listed for its intermediates (the round skips it too)
    assert ("reg_only", "intermediates") not in {(e["cid"], e["what"]) for entries in report["by_clip"].values() for e in entries}


def test_every_candidate_carries_the_three_checks(tmp_path, monkeypatch):
    work, task, base, registry = world(tmp_path, monkeypatch, online_json=False, cids={**PAIR, "fresh": EVERY["fresh"], "kept": EVERY["fresh"]},
                                       rows=[{**row, "reconciled_at": STAMP} for row in PAIR_ROWS])
    recording = media(work / DATE / "pub" / "22966160_20261120-20-15-17.flv")
    (task / "clips" / "kept" / "upload").mkdir(parents=True)
    (task / "clips" / "kept" / "upload" / "HOLD").write_text("kept")      # kept back: the day is done with it (terminal.day_done), listed only
    media(task / "clips" / "pub" / "pkg" / "final.mp4")
    report = ar.reclaim_dry_run(task, now=AT + 3600)          # inside final_keep_days
    entry = next(e for e in report["by_clip"]["pub"] if e["what"] == "intermediates")
    assert str(recording) in entry["checks"]["recording"]
    assert entry["checks"]["day_open"] == {"not_done": ["fresh"], "abandoned": [], "hold": ["kept"]}
    assert entry["checks"]["final_in_retention"] == ["pub", "reg_only"]
    assert set(entry["flags"]) == {"recording", "day_open", "final_in_retention"}
    assert not [e for e in report["by_clip"]["pub"] if e["what"] == "final"]       # not due: still in retention


def test_the_command_line_prints_the_report_and_needs_dry_run(tmp_path, monkeypatch, capsys):
    work, task, base, registry = fixture(tmp_path, monkeypatch)
    before = tree(tmp_path)
    assert ar.main(["--dry-run", "--task-dir", str(task), "--registry", str(registry), "--autoslice-base", str(base), "--now", str(LATER)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["schema"] == "manual-lane.reclaim-dry-run.v1" and report["total_files"] > 0 and tree(tmp_path) == before
    with pytest.raises(SystemExit):
        ar.main(["--task-dir", str(task)])


def test_the_recordings_a_dry_run_lists_are_the_ones_the_round_deletes_and_it_marks_nothing(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import discover, discover_media

    work, task, base, registry = world(tmp_path, monkeypatch, online_json=False, cids=PAIR, rows=PAIR_ROWS)
    shims = tmp_path / "shims"                                # the host's GNU stat, fuser and timeout, for a machine that has none
    shims.mkdir()
    for name, body in (("stat", 'f="${@: -1}"; wc -c < "$f" | tr -d " "'), ("fuser", "exit 1"), ("timeout", 'shift; exec "$@"')):
        (shims / name).write_text(f"#!/bin/bash\n{body}\n")
        (shims / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{shims}:{os.environ['PATH']}")
    direct, arch, spool = (tmp_path / n / "room" for n in ("direct", "archive", "spool"))
    for root in (direct, arch, spool):
        (root / DATE).mkdir(parents=True)
    big = b"0" * 2_000_000
    DONE, HELD = "22966160_20261120-20-15-17", "22966160_20261120-21-00-01"
    for name in (DONE, HELD):
        (direct / DATE / f"{name}.flv").write_bytes(big)
        (arch / DATE / f"{name}.flv").write_bytes(big)
    (spool / DATE / f"{HELD}.flv").write_bytes(big)              # the mover has not let go of it
    discover.ledger_path(task).parent.mkdir(parents=True, exist_ok=True)
    discover.ledger_path(task).write_text(json.dumps({"schema": discover.LEDGER_SCHEMA, "days": {DATE: {
        "status": "COMPLETE", "segments": [{"path": str(direct / DATE / f"{n}.flv")} for n in (DONE, HELD)]}}}))
    topology = tmp_path / "topology.json"
    topology.write_text(json.dumps({"spool_root": str(tmp_path / "spool")}))
    monkeypatch.setattr(ar, "TOPOLOGY_FILE", topology)
    monkeypatch.setattr(ar, "layout", lambda: type("L", (), {"room_id": "room", "session_root": lambda self, d: str(work / d)})())
    monkeypatch.setattr(discover_media, "direct_room", lambda: str(direct))
    monkeypatch.setattr(discover_media, "archive_dir", lambda d: f"{arch}/{d}")
    monkeypatch.setattr(ar, "root_script", lambda cmd, env: cmd + "\n")
    before = tree(tmp_path)
    report = ar.reclaim_dry_run(task, now=AT + 3600)
    assert tree(tmp_path) == before                           # the day was not marked, nothing went
    day, = (e for e in report["by_day"][DATE] if e["what"] == "recordings")
    assert [f["path"] for f in day["files"]] == [str(direct / DATE / f"{DONE}.flv")] and day["checks"]["recording"] == [day["files"][0]["path"]]
    real = ar.reclaim_recordings(task, {"clips": {}}, FakeRemote(on_script=lambda n, body, r: RemoteResult(*(lambda d: (d.returncode, d.stdout, d.stderr))(
        subprocess.run(["bash", "-c", body], capture_output=True, text=True)))))
    assert real[0]["deleted"] == [f"{DONE}.flv"] and not (direct / DATE / f"{DONE}.flv").exists() and (direct / DATE / f"{HELD}.flv").exists()


def test_a_dry_run_reads_the_registry_through_the_root_boundary_when_this_user_cannot(tmp_path, monkeypatch):
    """OCI3 an ordinary user could not read one row's receipt, so the registry was asked through the root boundary; that
    script only reads (its wrapper removes its own temp stamp) and must run in a dry run, which refuses only deleting reclaim scripts."""
    import sys

    from src.autoslice.manual_lane import adapters, title_history
    from src.autoslice.manual_lane.layout import REPO_ROOT

    work, task, base, registry = world(tmp_path, monkeypatch, online_json=False, cids=PAIR, rows=PAIR_ROWS)
    from lane_registry import register

    register(monkeypatch, tmp_path, PAIR_ROWS, runtime=True)       # the host's overlay: what a process of its own reads too
    asked = []

    def cannot_read(request):
        asked.append(request)
        raise PermissionError(13, "Permission denied", "authorized-upload-manifest.json")
    monkeypatch.setattr(title_history, "serve", cannot_read)         # this user's own read fails ...
    monkeypatch.setattr(adapters, "root_watchdog_prefix", lambda: "")   # ... the boundary is the host's `sudo -n`, which a test has not
    monkeypatch.setattr(adapters, "REMOTE_PY", sys.executable)
    monkeypatch.setattr(adapters, "REMOTE_REPO", str(REPO_ROOT))
    monkeypatch.setattr(adapters, "PROFILE_ENV", f"AUTOSLICE_BASE={base}")
    seen = []
    original = ar._DryRemote.run_script
    monkeypatch.setattr(ar._DryRemote, "run_script", lambda self, *, name, body, timeout: seen.append(name) or original(self, name=name, body=body, timeout=timeout))
    before = tree(tmp_path)
    report = ar.reclaim_dry_run(task, now=LATER)
    assert asked and "s11-lane-published" in seen and {"pub", "reg_only"} <= set(report["by_clip"])     # read by the boundary, and listed
    assert {e["what"] for e in report["by_clip"]["pub"]} >= {"intermediates"}
    assert tree(tmp_path) == before


def test_a_dry_run_still_refuses_a_reclaim_script_that_deletes_but_not_another_script_that_removes_its_own_file(tmp_path):
    remote = ar._DryRemote(scripts_dir=str(tmp_path / "scripts"))
    for name in ("auto-reclaim-c1", "auto-reclaim-discover-2026-11-20", "auto-reclaim-recordings-2026-11-20"):
        assert name.startswith(ar.RECLAIM_SCRIPT)
        for body in ("find /x -type f -delete", "rm -f /x"):
            with pytest.raises(AssertionError):
                remote.run_script(name=name, body=body, timeout=5)
    assert remote.run_script(name="s11-lane-published", body='t=$(mktemp); echo read; rm -f "$t"', timeout=5).stdout == "read\n"
