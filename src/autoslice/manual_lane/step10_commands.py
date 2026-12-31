"""The script text of each command step 10 sends to the media host, one function per command.

These are the commands the nine-clip hand run used , in the same spelling: the upload tool (lane_rules upload.tools:
this deployment's authorized_upload.py, or lane_publish.py, which implements the same commands) is run as root with
AUTOSLICE_BASE set, from the deployed repo, through `adapters.root_script` (its wrapper hands what the command wrote back to
the lane's user).  Arguments, their order and the output files follow that run's drivers; only the paths are the clip's
own.  Nothing here decides anything: the tool's own gates (hashes, ledger, registry, quota, season, public readback) are
the only gates, and they are not reimplemented."""

from __future__ import annotations

import os
import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from . import adapters
from .adapters import root_script
from .layout import layout
from .step10_route import COVER, FIRST, VIDEO

@dataclass(frozen=True)
class Job:
    route: str
    bvid: str | None
    package: Path
    out: Path                       # the clip's upload/ directory: manifest, plan, completion receipt, logs
    title: str
    tags: str                       # the comma-joined final tags (first publication only)
    predecessor: str | None
    authorized_by: str
    quote: str
    upload_tool: tuple[str, ...]    # lane_rules upload.tools (step10_rules): the script and its leading arguments
    audit_tool: tuple[str, ...]
    allow_unverified_audio: bool = False

    @property
    def fm(self) -> str:
        return self.package.name

    def package_file(self, suffix: str) -> Path:
        return self.package / f"{self.fm}{suffix}"

    @property
    def audit(self) -> Path:        # the first publication keeps the audit beside its manifest, a revision in the package
        return (self.out if self.route == FIRST else self.package) / "package_audit.json"

    @property
    def manifest(self) -> Path:
        return self.out / {FIRST: "authorized-upload-manifest.json", VIDEO: "replace-manifest.json", COVER: "cover-manifest.json"}[self.route]

    @property
    def _prefix(self) -> str:
        return "same-bv-repair" if self.route == VIDEO else "same-bv-cover-repair"

    @property
    def plan(self) -> Path:
        return self.out / f"{self._prefix}-plan.json"

    @property
    def completed(self) -> Path:
        return self.out / f"{self._prefix}-completed.json"

    @property
    def journal(self) -> str:
        name = "same_bv_repair_ledger.jsonl" if self.route == VIDEO else "same_bv_cover_repair_ledger.jsonl"
        return f"{layout().autoslice_base}/reports/{name}"

    @property
    def uploaded(self) -> Path:     # the first publication's completion receipt, written by the upload command
        return self.manifest.with_name(self.manifest.name + ".uploaded.json")

    def sub(self, name: str) -> str:
        """The upload tool's subcommand of this route: repair-plan / cover-repair-plan, ..."""
        return name if self.route == VIDEO else f"cover-{name}"


def _q(value: object) -> str:
    return shlex.quote(str(value))


def _tool_at(
    out: Path,
    tool: Sequence[str],
    args: Sequence[object],
    redirect: str,
    *,
    read_only: bool = False,
    extra_env: Sequence[str] = (),
) -> str:
    script, *lead = tool
    env_prefix = " ".join([adapters.PROFILE_ENV, *extra_env]).strip()
    cmd = (f"cd {_q(adapters.REMOTE_REPO)} && env {env_prefix} "
           f"{shlex.join([adapters.REMOTE_PY, '-B', f'scripts/{script}', *lead, *map(str, args)])} {redirect}")
    return root_script(cmd.replace("'", "'\\''"), env=(), owned=None if read_only else str(out), recursive=not read_only)


def _tool(
    job: Job,
    tool: Sequence[str],
    args: Sequence[object],
    redirect: str,
    *,
    read_only: bool = False,
    extra_env: Sequence[str] = (),
) -> str:
    return _tool_at(job.out, tool, args, redirect, read_only=read_only, extra_env=extra_env)


def _log(job: Job, name: str) -> str:
    return f"> {_q(job.out / name)} 2>&1"


def recheck(job: Job, package: Path, result: Path, *, manifest_sha256: str, max_seconds: float, max_age_seconds: float) -> str:
    """90-publish 发布准入: the external duplicate check once more right before a first publication, on the final subtitles, with
    this host's upload account as our own uploader; its exit 3 is a complete duplicate (blocked)."""
    from .lane_rules import resolve_asr_plan

    work = package.parent
    asr_plan = resolve_asr_plan()
    audio_provider = ",".join(asr_plan.discover_chain)
    extra_env = [f"MANUAL_LANE_BCUT_ENABLED={'1' if asr_plan.bcut_enabled else '0'}"]
    xasr_dir = os.environ.get("FREE_ASR_XASR_MODEL_DIR") or layout().xasr_model_dir
    if xasr_dir:
        extra_env.append(f"FREE_ASR_XASR_MODEL_DIR={_q(xasr_dir)}")
    return (f"mkdir -p {_q(work / 'evidence')} {_q(work / 'audio')}\n"
            + _tool(job, ("check_external_duplicate_clips.py",),
                    ["--package", package, "--output", result, "--evidence-dir", work / "evidence", "--audio-work-dir",
                     work / "audio", "--asr-cache-dir", layout().external_asr_cache_dir, "--audio-provider", audio_provider,
                     "--upload-account", "required", "--progress", work / "progress.json",
                     "--manifest-sha256", manifest_sha256, "--max-seconds", f"{max_seconds:g}",
                     "--max-age-seconds", f"{max_age_seconds:g}"], _log(job, "dedup-final.log"), extra_env=extra_env))


def audit(job: Job) -> str:
    """Seal check, then the package audit as root (JSON to package_audit.json, its stderr to package_audit.err)."""
    seal = job.package / "review_manifest.json"
    return (f"[ -f {_q(seal)} ] || {{ echo NOT_SEALED {_q(job.package)}; exit 2; }}\n"
            f"rm -f {_q(job.package / 'package_audit.json')}\nmkdir -p {_q(job.out)}\n"
            + _tool(job, job.audit_tool, [job.package, "--json"], f"> {_q(job.out / 'package_audit.json')} 2> {_q(job.out / 'package_audit.err')}"))


def make_manifest(job: Job) -> str:
    args: list[object] = ["make-manifest", "--video", job.package_file(".mp4"), "--cover", job.package_file(".cover.png"),
                          "--package-audit", job.audit, "--title", job.title]
    if job.route == FIRST:
        args += ["--tags", job.tags]
    else:
        args += ["--final-human-review", job.package_file(".finished-media-review.json")]
    if job.allow_unverified_audio:
        args.append("--allow-unverified-audio")
    return _tool(job, job.upload_tool, [*args, "--authorized-by", job.authorized_by, "--quote", job.quote, "--out", job.manifest],
                 _log(job, "make-manifest.log"))


def verify_manifest(job: Job, *, expect_sha256: str | None = None) -> str:
    args: list[object] = ["verify", "--manifest", job.manifest]
    if expect_sha256 is not None:
        args += ["--expect-sha256", expect_sha256]
    return _tool(job, job.upload_tool, args, _log(job, "verify.log"))


def plan(job: Job, *, dry_run: bool) -> str:
    args: list[object] = [job.sub("repair-plan"), "--manifest", job.manifest, "--bvid", job.bvid or "", "--out", job.plan, "--journal", job.journal]
    if job.route == VIDEO:
        args.append("--preserve-existing-tags")
    if job.predecessor:
        args += ["--predecessor-completed", job.predecessor]
    if dry_run:
        args.append("--dry-run")
    return _tool(job, job.upload_tool, args, _log(job, "plan-dry.log" if dry_run else "plan.log"))


def status(job: Job) -> str:
    return _tool(job, job.upload_tool, [job.sub("repair-status"), "--plan", job.plan, "--journal", job.journal], _log(job, "status.log"))


def run(job: Job, *, log: str, dry_run: bool = False) -> str:
    args: list[object] = [job.sub("repair-run"), "--plan", job.plan, "--journal", job.journal]
    return _tool(job, job.upload_tool, [*args, *(["--dry-run"] if dry_run else [])], _log(job, log))


def verify_live(job: Job) -> str:
    return _tool(job, job.upload_tool, [job.sub("repair-verify-live"), "--plan", job.plan, "--journal", job.journal, "--out", job.completed],
                 _log(job, "verify-live.log"))


def upload(job: Job, *, expect_sha256: str | None = None) -> str:
    args: list[object] = ["upload", "--manifest", job.manifest]
    if expect_sha256 is not None:
        args += ["--expect-sha256", expect_sha256]
    return _tool(job, job.upload_tool, args, _log(job, "upload.log"))


def quota(job: Job) -> str:
    return _tool(job, job.upload_tool, ["quota", "--manifest", job.manifest], "", read_only=True)


def duration(path: Path) -> str:
    """Seconds of the finished video, as the media host's ffprobe reads it (not root: the package is the lane user's)."""
    return f"ffprobe -v error -show_entries format=duration -of csv=p=0 {_q(path)}\n"


# A reviewer's retitle of a published manuscript (published_retitle.py): the metadata commands of lane_publish.py, run as root
# like every other command here.  Their return codes and last stdout line are in lane_publish/__init__.py.
RETITLE_TOOL = ("lane_publish.py",)


def retitle_plan(out: Path, *, cid: str, title: str, tags: str, authorized_by: str, quote: str, plan: Path, journal: Path,
                 dry_run: bool) -> str:
    """The same-manuscript plan of the new title and the tags made from it (declared type to read back unchanged); the dry run
    only prints it.  `tags` has no default: a title edit that names no tags is not a call this can express."""
    args: list[object] = ["metadata-plan", "--cid", cid, "--title", title, "--tags", tags, "--authorized-by", authorized_by,
                          "--quote", quote, "--out", plan, "--journal", journal, "--preserve-type"]
    if dry_run:
        return _tool_at(out, RETITLE_TOOL, [*args, "--dry-run"], "", read_only=True)
    return _tool_at(out, RETITLE_TOOL, args, "")


def retitle_run(out: Path, *, plan: Path, journal: Path, intent: Path, plan_sha256: str) -> str:
    """Sends the edit; the tool appends the RETITLE_SENT_UNVERIFIED ledger row itself, just before."""
    return _tool_at(out, RETITLE_TOOL, ["metadata-run", "--plan", plan, "--journal", journal, "--retitle-intent", intent,
                                        "--expect-plan-sha256", plan_sha256], "")


def retitle_verify(out: Path, *, plan: Path, journal: Path, completed: Path, plan_id: str, plan_sha256: str) -> str:
    return _tool_at(out, RETITLE_TOOL, ["metadata-verify-live", "--plan", plan, "--journal", journal, "--out", completed,
                                        "--retitle-plan-id", plan_id, "--expect-plan-sha256", plan_sha256], "")


def retitle_pending(out: Path, *, cid: str, plan_id: str | None = None) -> str:
    """Read-only: the last stdout line is `none` or `pending <plan_id>`; with `plan_id` and nothing pending, how the ledger holds
    that plan (`verified|not-applied|unknown <id>`)."""
    return _tool_at(out, RETITLE_TOOL, ["retitle-pending", "--cid", cid, *(["--plan-id", plan_id] if plan_id else [])], "",
                    read_only=True)
