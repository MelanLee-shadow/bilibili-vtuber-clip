"""OCI3 half of scripts/deleter_preview.py (stdlib only, python 3.10; the driver sends it to `python3 -B -c` as root).

Read-only. `probe` says which deleter code is installed; `run` executes the dry-run commands the driver names and
hands their output back.  It never applies: a command that carries an apply flag is refused here as well as in the
driver.  The only thing it creates is the scratch tree for a target commit that is not installed yet (under the
request's `scratch` directory), removed before it answers.
"""
from __future__ import annotations

import base64
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

APPLY_FLAGS = frozenset({"--scheduled", "--apply-plan", "--apply", "--apply-as-root"})
TAIL = 4000


def _read(path: Path | str) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return None


def probe(request: dict) -> dict:
    gc_root, base, commit = Path(request["gc_root"]), Path(request["base"]), request["commit"]
    found = re.search(re.escape(str(gc_root)) + r"/([0-9a-f]{40})/scripts/runtime_gc\.py", _read(request["wrapper"]) or "")
    pinned = found.group(1) if found and _read(gc_root / found.group(1) / "SOURCE_COMMIT") == found.group(1) else None
    return {"gc_pinned": pinned,
            "gc_target_installed": _read(gc_root / commit / "SOURCE_COMMIT") == commit,
            "lane_current": _read(base / "current" / "repo" / "DEPLOYED_COMMIT"),
            "lane_target_installed": _read(base / "versions" / commit / "repo" / "DEPLOYED_COMMIT") == commit}


def _command(job: dict, argv: list[str]) -> list[str]:
    environment = ["PYTHONDONTWRITEBYTECODE=1"]
    if job.get("user"):
        home = pwd.getpwnam(job["user"]).pw_dir
        return ["runuser", "-u", job["user"], "--", "env", f"HOME={home}", *environment, *argv]
    return ["env", *environment, *argv]


def run(request: dict) -> dict:
    tree = None
    try:
        if request.get("tree"):
            tree = tempfile.mkdtemp(prefix="deleter-preview-", dir=request["scratch"])
            os.chmod(tree, 0o755)
            subprocess.run(["tar", "--no-same-owner", "-xf", "-", "-C", tree], stdin=sys.stdin.buffer, check=True)
        now = repr(time.time())
        results = {}
        for job in request["jobs"]:
            argv = [part.replace("{tree}", tree or "{tree}").replace("{now}", now) for part in job["argv"]]
            if APPLY_FLAGS & set(argv):
                raise SystemExit(f"REFUSED: a preview never applies: {job['id']}")
            if tree is None and any("{tree}" in part for part in [*argv, job["cwd"]]):
                raise SystemExit(f"REFUSED: {job['id']} needs the target tree and none was sent")
            clean_env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "AUTOSLICE_RUNTIME_VERSION_ROOT")}
            done = subprocess.run(_command(job, argv), cwd=job["cwd"].replace("{tree}", tree or "{tree}"), env=clean_env,
                                  capture_output=True, text=True, errors="replace", timeout=job.get("timeout", 900), check=False)
            results[job["id"]] = {"rc": done.returncode, "stdout": done.stdout, "stderr_tail": done.stderr[-TAIL:]}
        return {"jobs": results}
    finally:
        if tree is not None:
            shutil.rmtree(tree, ignore_errors=True)


def main(encoded: str) -> None:
    request = json.loads(base64.b64decode(encoded))
    print(json.dumps({"probe": probe, "run": run}[request["op"]](request), ensure_ascii=False))


if __name__ == "__main__":  # `python3 -B -c <bootstrap> <this file, base64> <request, base64>`
    main(sys.argv[2])
