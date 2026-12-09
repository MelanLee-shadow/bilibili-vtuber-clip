"""scripts/clouddrive_upload_fatal_sentinel.sh: one alert per fatal upload, never a copy of the recording
(维护者 2010-05-19: 失败只重传，不留补救目录)."""
from __future__ import annotations

from datetime import date
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "clouddrive_upload_fatal_sentinel.sh"

CLOUD_PATH = "/云盘/李豆沙录播-oci3/22966160/2010-05-19/22966160_20100519-21-10-14.flv"
FATAL_LOG = (
    "\x1b[2m2010-05-19 14:48:36.308\x1b[0m \x1b[31mERROR\x1b[0m "
    "\x1b[2mcloudapi::transfers\x1b[0m\x1b[2m:\x1b[0m upload error for "
    f"{CLOUD_PATH}: UploadError(Fatal(\"upload_complete error: etag mismatch\"))"
)
HEALTHY_LOG = (
    "2010-05-19 14:00:00.000 INFO cloudapi::transfers: upload finished for "
    "/云盘/李豆沙录播-oci3/22966160/2010-05-19/other.mp4"
)


def _run(tmp_path: Path, *, docker_log: str, persisted_log: str | None = None,
         local_original: bool = True) -> tuple[subprocess.CompletedProcess[str], Path]:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(exist_ok=True)
    docker = fake_bin / "docker"
    docker.write_text('#!/bin/sh\ncat "$SENTINEL_TEST_DOCKER_LOG"\n', encoding="utf-8")
    docker.chmod(0o755)
    log_file = tmp_path / "docker-canned.log"
    log_file.write_text(docker_log + "\n", encoding="utf-8")
    persisted = tmp_path / "persisted-logs"
    if persisted_log is not None:
        persisted.mkdir(exist_ok=True)
        (persisted / f"{date.today():%Y-%m-%d}.log").write_text(persisted_log + "\n", encoding="utf-8")
    spool = tmp_path / "spool"
    if local_original:
        held = spool / CLOUD_PATH.split("/", 3)[3]
        held.parent.mkdir(parents=True, exist_ok=True)
        held.write_bytes(b"recording-bytes")
    alert = tmp_path / "base" / "reports" / "ALERT_UPLOAD_FATAL.txt"
    env = {**os.environ,
           "UPLOAD_SENTINEL_BASE": str(tmp_path / "base"),
           "UPLOAD_SENTINEL_ALERT": str(alert),
           "UPLOAD_SENTINEL_SEEN": str(tmp_path / "base" / "sentinel.seen"),
           "UPLOAD_SENTINEL_LOG_DIR": str(persisted),
           "UPLOAD_SENTINEL_LOCAL_ORIGINAL_ROOT": str(spool),
           "UPLOAD_SENTINEL_DOCKER_BIN": str(docker),
           "SENTINEL_TEST_DOCKER_LOG": str(log_file)}
    completed = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, env=env, timeout=60,
                               cwd=tmp_path)
    return completed, alert


def _files(root: Path) -> set[Path]:
    return {p for p in root.rglob("*") if p.is_file()}


def test_fatal_upload_with_a_local_original_is_left_to_the_mover(tmp_path):
    completed, alert = _run(tmp_path, docker_log=FATAL_LOG)
    assert completed.returncode == 0, completed.stderr
    body = alert.read_text(encoding="utf-8")
    assert "upload FATAL for " + CLOUD_PATH in body and "the mover uploads it again" in body
    assert "NEEDS HUMAN" not in body


def test_fatal_upload_without_a_local_original_needs_a_human_and_copies_nothing(tmp_path):
    before = _files(tmp_path)
    completed, alert = _run(tmp_path, docker_log=FATAL_LOG, local_original=False)
    assert completed.returncode == 0, completed.stderr
    assert "NEEDS HUMAN" in alert.read_text(encoding="utf-8")
    made = {p.relative_to(tmp_path).as_posix() for p in _files(tmp_path) - before}
    assert made == {"bin/docker", "docker-canned.log", "base/reports/ALERT_UPLOAD_FATAL.txt", "base/sentinel.seen"}


def test_the_script_has_no_rescue_copy_path():
    source = SCRIPT.read_text(encoding="utf-8")
    assert "RESCUE_ROOT" not in source and "cp " not in source and "rsync" not in source


def test_docker_and_persisted_log_duplicate_alerts_once(tmp_path):
    completed, alert = _run(tmp_path, docker_log=FATAL_LOG, persisted_log=FATAL_LOG)
    assert completed.returncode == 0, completed.stderr
    assert alert.read_text(encoding="utf-8").count("upload FATAL for " + CLOUD_PATH) == 1


def test_persisted_log_alone_is_read(tmp_path):
    completed, alert = _run(tmp_path, docker_log="", persisted_log=FATAL_LOG)
    assert completed.returncode == 0, completed.stderr
    assert "upload FATAL for " + CLOUD_PATH in alert.read_text(encoding="utf-8")


def test_second_run_does_not_repeat_the_alert(tmp_path):
    _run(tmp_path, docker_log=FATAL_LOG)
    completed, alert = _run(tmp_path, docker_log=FATAL_LOG)
    assert completed.returncode == 0, completed.stderr
    assert alert.read_text(encoding="utf-8").count("upload FATAL for " + CLOUD_PATH) == 1


def test_healthy_logs_produce_no_alert(tmp_path):
    completed, alert = _run(tmp_path, docker_log=HEALTHY_LOG)
    assert completed.returncode == 0, completed.stderr
    assert not alert.exists()


def test_missing_persisted_log_directory_is_compatible(tmp_path):
    completed, alert = _run(tmp_path, docker_log="")
    assert completed.returncode == 0, completed.stderr
    assert not alert.exists()


def test_default_log_directory_is_a_public_placeholder() -> None:
    line = next(line for line in SCRIPT.read_text(encoding="utf-8").splitlines() if line.startswith("LOG_DIR="))
    assert line == 'LOG_DIR="${UPLOAD_SENTINEL_LOG_DIR:-/path/to/clouddrive2/config/log}"'


def test_path_traversal_is_ignored(tmp_path):
    completed, alert = _run(tmp_path, docker_log=FATAL_LOG.replace(CLOUD_PATH, "/../../outside.flv"),
                            local_original=False)
    assert completed.returncode == 0, completed.stderr
    assert not alert.exists()
