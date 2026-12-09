from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]


def test_new_crawler_entrypoints_parse():
    for script in (
        "crawl_streamer_registry.py",
        "crawl_community_names.py",
        "crawl_streamer_dynamics.py",
    ):
        completed = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / script), "--help"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr


def test_oss_export_refuses_to_replace_a_git_checkout(tmp_path):
    exporter = ROOT / "scripts/export_oss_snapshot.py"
    if not exporter.is_file():
        pytest.skip("private snapshot exporter is intentionally absent from OSS")
    target = tmp_path / "public-checkout"
    (target / ".git").mkdir(parents=True)
    sentinel = target / "keep.txt"
    sentinel.write_text("must survive", encoding="utf-8")

    completed = subprocess.run(
        [sys.executable, str(exporter), str(target)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 2
    assert ".git" in completed.stdout
    assert sentinel.read_text(encoding="utf-8") == "must survive"
