"""Step 10: put the sealed package online by the upload tool, the way the nine-clip hand run did, and read back what is online.

Order (step10_commands has the commands): package audit -> upload manifest -> verify the manifest -> [a revision: plan dry run
(its plan is compared with the package and revision.json, step10_check) -> plan -> status -> run dry run -> run until the tool
says done -> verify live, which writes the completion receipt] | [a first publication: upload] -> read back (step10_readback)
-> online.json.  The road is chosen from the clip's own facts (step10_route).

Waiting is part of the step.  `run` answers 6 (still in progress): the same command is run again after
`upload.wait.poll_interval_s`, at most `max_polls` times; then the step stops at UPLOAD_WAITING_LIVE and the next `run` only
polls on (the plan is never made again).  An upload refused for quota (8) stops at UPLOAD_WAITING_QUOTA with the earliest time to
retry; one refused because another upload holds the tool's lock is run again after the interval (UPLOAD_WAITING_LOCK when the polls
are used up).  A manifest the tool refuses as made under an earlier rule (its type is no longer the rule's, or its description has an
address outside Bilibili; nothing sent) stops at UPLOAD_MANIFEST_STALE and the next `run` makes and verifies the manifest again.  A human first-publication run
records a release bound to the verified manifest; a paused automatic continuation whose manifest or seal has changed stops at
UPLOAD_RELEASE_STALE for renewed human review and release.  Any other unexpected return code fails the step with the tool's own words.  Progress is kept in upload/upload_state.json:
the phases done, the commands run with their return codes and times, the road, and the package seal it was started for.

Before anything is sent: lane_rules `upload` filled in (UPLOAD_RULES_UNSET), no hold on the clip (UPLOAD_HELD: `<clip>/upload/HOLD`,
put there by whoever looked at it), the package sealed, the cover without a vetoed-material
flag.  The audit is the first command; the tool's own gates do the rest."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import re
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import step10_commands as commands
from . import step10_readback as readback
from . import step10_route, title_acceptance
from .adapters import RemoteResult
from .input_guard import INPUT_UNREADABLE
from .runner import Ctx, StepOutcome
from .state import ClipState
from .step10_check import (
    PLAN_MISMATCH,
    Stop,
    audio_verified,
    compliance_verified,
    cover_material,
    guests_current,
    held,
    plan_problems,
    read_json,
    sealed,
    sha,
    stamp,
    stop,
    tail,
)
from .step10_route import FIRST, NONE, Route, RouteRefused
from .step10_rules import COMMAND_TIMEOUT_S, RULES_UNSET, Authorization, UploadRules, UploadRulesUnset, basis
from .step10_rules import load as load_rules
from .step_io import _fail, _run_remote

if TYPE_CHECKING:
    from .state import CpaEvent

STATE_FILE, ONLINE_FILE, SCHEMA = "upload_state.json", "online.json", "manual-lane.upload-state.v1"
COMMAND_FAILED = "UPLOAD_COMMAND_FAILED"
QUOTE_MISSING = "UPLOAD_QUOTE_MISSING"
AUDIT_FAILED = "UPLOAD_AUDIT_FAILED"
PACKAGE_UNREADABLE = "UPLOAD_PACKAGE_UNREADABLE"
WAITING_LIVE = "UPLOAD_WAITING_LIVE"
WAITING_QUOTA = "UPLOAD_WAITING_QUOTA"
WAITING_LOCK = "UPLOAD_WAITING_LOCK"
LOCK_BUSY = "shared upload/repair lock is busy"      # the upload tool's words for its lock held: refused before anything starts
ATTEMPT_UNRESOLVED, RESUMING_TOOL = "UPLOAD_ATTEMPT_UNRESOLVED", "lane_publish.py"
PACKAGE_CHANGED = "UPLOAD_PACKAGE_CHANGED"
READBACK_MISMATCH = "UPLOAD_READBACK_MISMATCH"
NOT_ON_HOST = "UPLOAD_PACKAGE_NOT_ON_MEDIA_HOST"
DUPLICATE = "UPLOAD_EXTERNAL_FULL_DUPLICATE"
RECHECK_UNREADY = "UPLOAD_RECHECK_UNREADY"
RECHECK_INCOMPLETE = "UPLOAD_RECHECK_INCOMPLETE"
MANIFEST_STALE = "UPLOAD_MANIFEST_STALE"
RELEASE_STALE = "UPLOAD_RELEASE_STALE"
STALE_POLICY = "清单的投稿类型不是现行规则"    # lane_publish.first.STALE_POLICY: refused before anything was sent
STALE_DESCRIPTION = "清单的简介不是现行规则"    # lane_publish.first.STALE_DESCRIPTION: likewise
STALE_WORDS = (STALE_POLICY, STALE_DESCRIPTION)
STALE_DIGEST = "清单已不是放行/核验时的那份"

_sleep = time.sleep         # a test replaces these two
_epoch = time.time


def _at(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def human_release(state: dict[str, Any]) -> dict[str, str] | None:
    """A usable release is a human's timestamped binding to one manifest, never inferred from older states."""
    release = state.get("human_release")
    if (isinstance(release, dict) and release.get("initiator") == "human"
            and isinstance(release.get("at"), str) and release["at"]
            and isinstance(release.get("manifest_sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", release["manifest_sha256"])):
        return release
    return None


def _stale_release() -> None:
    stop(RELEASE_STALE, "上传包已不是人放行时的那个，或放行记录不可用：不投，等人再看过后重新运行 run --upload 放行")


class _Run:
    def __init__(self, ctx: Ctx, package: Path):
        self.ctx, self.package = ctx, package
        self.out = ctx.clip_dir / "upload"
        self.rules: UploadRules
        self.route: Route | None = None
        self.job: commands.Job
        self.state: dict[str, Any] = {"commands": []}
        self.last = RemoteResult(0, "", "")
        self.cpa: list[CpaEvent] = []
        self.notes: list[str] = []
        self.quiet_wait = False
        self.posted_bvid: str | None = None
        self.manifest_sha256: str | None = None

    def _title_current(self, title: str | None = None) -> None:
        """Before upload, recheck the title; after a plan exists, recheck only the mechanical frame rule."""
        if (self.state.get("upload_started_at") or "run" in self.state["done"]
                or any(row["command"].startswith("run#") and row["rc"] in (0, 6) for row in self.state["commands"])):
            return
        from .step6_title import title_current

        receipt = title_acceptance.accepted(self.ctx.clip_dir)
        named = str((receipt or {}).get("title") or "").strip()
        if title is not None and named and named != title.strip():     # e.g. a retitle cut off between its two writes
            stop(title_acceptance.NOT_ACCEPTED, f"要上传的标题「{title.strip()}」不是过判记录里的那条（{named}）："
                 "包里还是旧标题；重跑改题或从第 6 步重做后再发")
        said = (title_current(self.ctx, self.cpa, frame_only=True) if "plan" in self.state["done"]
                else title_current(self.ctx, self.cpa))
        if isinstance(said, StepOutcome):
            stop(said.reason or "TITLE_NOT_ACCEPTED", said.note)
        if said:
            self.notes.append(said)

    def _title_objections(self) -> list[str]:
        """What is against the published title a revision keeps (title_acceptance.objections): it goes out unchanged
        (60-title), and the reasons go with the step's record so they reach the owner."""
        return title_acceptance.objections(self.ctx.clip_dir)

    # ----- state and commands ------------------------------------------------------------------------------------------
    def _save(self) -> None:
        self.out.mkdir(parents=True, exist_ok=True)
        tmp = self.out / (STATE_FILE + ".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.out / STATE_FILE)

    def _mark(self, phase: str) -> None:
        self.state["done"].append(phase)
        self._save()

    def _cmd(self, phase: str, body: str, log: str | None, *, accept: tuple[int, ...] | None = (0,), timeout: int = COMMAND_TIMEOUT_S) -> int:
        """Send one script and record it (return code, start, end).  A return code outside `accept` stops the step with the tool's
        words; `accept=None` returns whatever came back for the caller to judge."""
        started = stamp()
        result = self.last = _run_remote(self.ctx, f"s10-{phase.split('#')[0]}", body, timeout=timeout)
        self.state["commands"].append({"command": phase, "rc": result.rc, "started": started, "finished": stamp()})
        self._save()
        if accept is not None and result.rc not in accept:
            words = (tail(self.out / log) if log else "") or (result.stdout + result.stderr)[-700:].strip()
            stop(COMMAND_FAILED, f"{phase} 返回码 {result.rc}（预期 {'/'.join(map(str, accept))}），不重试、不换路线：{words}")
        return result.rc

    def _once(self, phase: str, body: str, log: str, accept: tuple[int, ...] = (0,)) -> None:
        if phase not in self.state["done"]:
            self._cmd(phase, body, log, accept=accept)
            self._mark(phase)

    def _prepare(self, seal: str) -> Route:
        path = self.out / STATE_FILE
        try:        # absent on a first run; there and unreadable is not "no progress": the route is never decided again
            state = read_json(path) if path.exists() else {}
        except (OSError, ValueError) as exc:
            stop(INPUT_UNREADABLE, f"{path} 读不到：{type(exc).__name__}: {exc}；上线进度不明，不重定路线、不重传")
        if self.ctx.continue_released and (state.get("schema") != SCHEMA or state.get("seal_sha256") != seal):
            _stale_release()
        previous_release = state.get("human_release") if self.ctx.unattended else None
        if state.get("schema") == SCHEMA and state.get("seal_sha256") != seal:
            if "plan" in state["done"] or state.get("upload_started_at"):
                stop(PACKAGE_CHANGED, f"{self.out} 里的上线进度是为另一个封存包建的（计划或上传已发出）：包已变，不能沿用，也不重建计划")
            state = {}
        # decided once, kept: after a first publication, deciding again takes the clip for its own successor (BV1ZvWf6dEGZ, 11-15)
        if state.get("schema") == SCHEMA:
            route = Route(**{**state["route"], "flags": tuple(state["route"]["flags"])})
        else:
            try:
                route = step10_route.decide(self.ctx)
            except RouteRefused as exc:
                stop(exc.reason, exc.note)
            state = {"schema": SCHEMA, "seal_sha256": seal, "route": dataclasses.asdict(route), "done": [], "commands": [],
                     "polls": 0, "upload_started_at": None, "quota_retry_epoch": None}
            if previous_release is not None:
                state["human_release"] = previous_release
        self.route, self.state = route, state
        if route.kind != NONE:
            self._save()
        return route

    def _authorization(self, route: Route) -> Authorization:
        """The authorization this upload goes out under and records (step10_rules.basis).  Chosen once with the route and kept in
        the progress file: a resumed run sends and records what the manifest already made was made with."""
        if kept := self.state.get("authorization"):
            return Authorization(**kept)
        hand = not self.ctx.unattended
        if hand and route.kind != NONE and not (self.ctx.upload_quote or "").strip():
            stop(QUOTE_MISSING, "手动上传没有带授权原话（--quote）：不用常设规则顶替，也不发任何命令")
        auth = basis(self.rules, first=route.kind == FIRST, quote=self.ctx.upload_quote if hand else None)
        if route.kind != NONE:
            self.state["authorization"] = auth.record()
        return auth

    def _job(self, route: Route, *, allow_unverified_audio: bool = False) -> commands.Job:
        auth = self._authorization(route)
        name = self.package.name
        try:
            title = (self.package / f"{name}.title.txt").read_text(encoding="utf-8").rstrip("\n")
            tags = ",".join(read_json(self.package / f"{name}.record.json")["upload_tags"]["final_tags"]) if route.kind == FIRST else ""
        except (OSError, ValueError, KeyError, TypeError) as exc:
            stop(PACKAGE_UNREADABLE, f"读不到包里的标题或标签：{type(exc).__name__}: {exc!s:.300}")
        return commands.Job(route=route.kind, bvid=route.bvid, package=self.package, out=self.out, title=title, tags=tags,
                            predecessor=route.predecessor, authorized_by=auth.by, quote=auth.quote,
                            upload_tool=self.rules.upload_tool, audit_tool=self.rules.audit_tool,
                            allow_unverified_audio=allow_unverified_audio)

    # ----- the phases --------------------------------------------------------------------------------------------------
    def _audit(self) -> None:
        rc = self._cmd("audit", commands.audit(self.job), None, accept=None)         # the audit's JSON decides, as in the hand run
        if rc == 2 and "NOT_SEALED" in self.last.stdout:     # sealed here (step10_check), not there: the paths are this machine's
            stop(NOT_ON_HOST, f"包在本机已封存，媒体主机上没有 {self.package}：第 10 步的命令按本机路径在主机上读写，控制端不在"
                 "媒体主机上时发不了；把任务目录放到主机上同一路径，在主机上用 run --on-media-host 发")
        try:
            data = read_json(self.out / "package_audit.json")
        except (OSError, ValueError):
            data = {}
        if rc != 0 or data.get("passed") is not True or data.get("blocking_issue_count"):
            issues = "；".join(str(i)[:200] for i in (data.get("issues") or [])[:5])
            said = issues or tail(self.out / "package_audit.err") or (self.last.stdout + self.last.stderr)[-300:].strip()
            stop(AUDIT_FAILED, f"包审计未通过（返回码 {rc}，passed={data.get('passed')}，阻断项 {data.get('blocking_issue_count')}）：{said}")
        shutil.copyfile(self.out / "package_audit.json", self.package / "package_audit.json")

    def _poll(self) -> None:
        """The run command, again after the interval while the tool says 6; WAITING_LIVE when this call's polls are used up."""
        for attempt in range(1, self.rules.max_polls + 1):
            self.state["polls"] += 1
            n = self.state["polls"]
            if self._cmd(f"run#{n}", commands.run(self.job, log=f"run-{n}.log"), f"run-{n}.log", accept=(0, 6)) == 0:
                return
            if attempt < self.rules.max_polls:
                _sleep(self.rules.poll_interval_s)
        stop(WAITING_LIVE, f"执行命令仍在推进（返回 6）：已轮询 {self.rules.max_polls} 次、间隔 {self.rules.poll_interval_s:g} 秒；"
             "下次 run 只继续轮询，不重新发起改动")

    def _revision(self) -> None:
        job, done = self.job, self.state["done"]
        self._once("mk", commands.make_manifest(job), "make-manifest.log")
        self._once("verify", commands.verify_manifest(job), "verify.log")
        if "plan-dry" not in done:
            self._cmd("plan-dry", commands.plan(job, dry_run=True), "plan-dry.log")
            if problems := plan_problems(job, self.ctx.clip_dir):
                stop(PLAN_MISMATCH, "计划预演与包/revision.json 对不上，不建正式计划：" + "；".join(problems))
            self._mark("plan-dry")
        if "plan" not in done:
            if not job.plan.is_file():            # a plan made before is never made again
                self._cmd("plan", commands.plan(job, dry_run=False), "plan.log")
            self._mark("plan")
        self._once("status", commands.status(job), "status.log", accept=(0, 6))             # 6 = waiting for the run, as expected
        self._once("run-dry", commands.run(job, log="run-dry.log", dry_run=True), "run-dry.log", accept=(0, 6))
        if "run" not in done:
            self._poll()
            self._mark("run")
        if "verify-live" not in done:
            self._cmd("verify-live", commands.verify_live(job), "verify-live.log")
            status = read_json(job.completed).get("status") if job.completed.is_file() else None
            if not str(status).startswith("VERIFIED"):
                stop(COMMAND_FAILED, f"线上核验没有产出已核验的完成回执（{job.completed}，status={status}）")
            self._mark("verify-live")

    def _send(self, job: commands.Job) -> tuple[int, str]:
        """The upload command and the tool's last words.  The tool serialises uploads and repairs by one lock on the host and
        refuses at once when another one holds it (return 4, nothing started): that is a wait, not a failure - the command is
        run again after the interval, and when the polls are used up the step stops at WAITING_LOCK for the next `run`."""
        state = self.state
        for attempt in range(1, self.rules.max_polls + 1):
            if not self._posted_waiting():
                self._recheck(job)
            if self.ctx.continue_released:
                self._check_release()
            with self.ctx.state.lock:       # before the hold: a stop writes the state back, and must not write over the mark
                current = ClipState.load(self.ctx.state.path)
                if current.data["clip"].get("status") == "SUPERSEDED":
                    self.ctx.state.data = current.data
                    stop("UPLOAD_SUPERSEDED", "这条片已被替代，没有发出上传命令")
            held(self.ctx)
            compliance_verified(self.ctx, self.package)
            state["upload_started_at"] = stamp()
            self._save()
            expected = self.manifest_sha256 if job.upload_tool[:1] == (RESUMING_TOOL,) else None
            rc = self._cmd("upload", commands.upload(job, expect_sha256=expected), "upload.log", accept=None)
            words = tail(self.out / "upload.log") or (self.last.stdout + self.last.stderr)[-700:].strip()
            busy = rc == 4 and LOCK_BUSY in words
            if rc in (2, 3, 8) or busy:                                # refused before any attempt: nothing was started
                state["upload_started_at"] = None
            if not busy:
                return rc, words
            self._save()
            if attempt < self.rules.max_polls:
                _sleep(self.rules.poll_interval_s)
        stop(WAITING_LOCK, f"上传工具的共用锁一直被别的上传或修复占着：已等 {self.rules.max_polls} 次、间隔 {self.rules.poll_interval_s:g} 秒；"
             "没有发出任何上传，下次 run 再试")

    def _check_release(self) -> None:
        release = human_release(self.state)
        try:
            digest = sha(self.job.manifest)
        except FileNotFoundError:
            _stale_release()
        if release is None or digest != release["manifest_sha256"]:
            _stale_release()

    def _first_manifest(self) -> None:
        """Prepare the first-publication manifest and bind a human run to its verified bytes."""
        if self.ctx.continue_released:
            self._check_release()
        if not self.job.manifest.is_file() and "mk" in self.state["done"]:
            self.state["done"] = [phase for phase in self.state["done"] if phase not in ("mk", "verify")]
            self._save()
        self._once("mk", commands.make_manifest(self.job), "make-manifest.log")
        verified_now = "verify" not in self.state["done"]
        resumes = self.job.upload_tool[:1] == (RESUMING_TOOL,)
        digest = sha(self.job.manifest)
        previous = human_release(self.state)
        must_verify = (verified_now or (not self.ctx.continue_released and (resumes or not self.ctx.unattended)
                                       and (previous is None or previous["manifest_sha256"] != digest)))
        if must_verify:
            rc = self._cmd("verify", commands.verify_manifest(self.job, expect_sha256=digest if resumes else None),
                           "verify.log", accept=(0, 3))
            if rc == 3:
                words = tail(self.out / "verify.log") or (self.last.stdout + self.last.stderr)[-700:].strip()
                if self.ctx.continue_released and resumes and STALE_DIGEST in words:
                    _stale_release()
                stop(COMMAND_FAILED, f"verify 返回码 3（预期 0），不重试、不换路线：{words}")
            if verified_now:
                self._mark("verify")
        if self.ctx.continue_released:
            self._check_release()
        elif not self.ctx.unattended:
            if not resumes:
                digest = sha(self.job.manifest)
            self.state["human_release"] = {"initiator": "human", "at": stamp(), "manifest_sha256": digest}
            self._save()
        self.manifest_sha256 = previous["manifest_sha256"] if self.ctx.continue_released and previous else digest

    def _recheck(self, job: commands.Job) -> None:
        """Before a first publication: the clip's step-0 duplicate package again, now with the final subtitles (other people's
        clips keep coming after step 0: 花礼 11-18's 千舰嗦面 had seven within an hour).  Only a complete duplicate stops the
        upload (H62); what was found is kept in the upload state for the record."""
        prior_recheck = self.state.get("recheck") or {}
        completed = prior_recheck.get("completed_epoch")
        if ("recheck" in self.state["done"] and prior_recheck.get("manifest_sha256") == self.manifest_sha256
                and isinstance(completed, (int, float)) and not isinstance(completed, bool)
                and 0 <= _epoch() - completed <= self.rules.recheck_max_age_s):
            return
        if isinstance(completed, (int, float)) and not isinstance(completed, bool):
            (self.out / "dedup-final" / "progress.json").unlink(missing_ok=True)
            self.state.pop("recheck", None)
            self._save()
        if "recheck" in self.state["done"]:
            self.state["done"].remove("recheck")
            self._save()
        from .gates import covering_clip
        from .srt_text import parse_srt

        work = self.out / "dedup-final"
        work.mkdir(parents=True, exist_ok=True)
        try:
            base = read_json(self.ctx.clip_dir / "dedup" / "package.json")
            srt = job.package_file(".srt").read_text(encoding="utf-8")
            intro = job.package_file(".intro-receipt.json")
            main_ms = read_json(intro).get("main_duration_ms_before") if intro.is_file() else None
        except (OSError, ValueError) as exc:
            stop(RECHECK_UNREADY, f"上传前复查缺输入（第 0 步的查重包或成片字幕）：{type(exc).__name__}: {exc!s:.200}")
        (work / "final.srt").write_text(srt, encoding="utf-8")
        last = max((c["end_s"] for c in parse_srt(srt)), default=0.0)
        duration = main_ms / 1000 if isinstance(main_ms, (int, float)) else max(float(base["duration_seconds"]), last)
        doc = {**base, "srt": "final.srt", "subtitle_stage": "final", "duration_seconds": round(max(duration, last), 3)}
        (work / "package.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        assert self.manifest_sha256 is not None
        rc = self._cmd("recheck", commands.recheck(job, work / "package.json", work / "result.json",
                                                   manifest_sha256=self.manifest_sha256,
                                                   max_seconds=self.rules.recheck_max_seconds,
                                                   max_age_seconds=self.rules.recheck_max_age_s),
                       "dedup-final.log", accept=(0, 3, 9))
        result = read_json(work / "result.json")
        proven_unfinished = (rc == 9 and result.get("complete") is False and result.get("decision") == "FULL_DUPLICATE"
                             and result.get("block_upload") is True)
        if (rc == 9 or result.get("complete") is False) and not proven_unfinished:
            completed_count, remaining = result.get("completed_count"), result.get("remaining_count")
            parts = result.get("completed_parts", 0)
            if (rc != 9 or result.get("complete") is not False or type(completed_count) is not int or completed_count < 0
                    or type(parts) is not int or parts < 0
                    or (remaining is not None and (type(remaining) is not int or remaining < 0))):
                stop(RECHECK_UNREADY, "上传前查重的未完成回执不完整，不能上传")
            self.state["recheck"] = {"decision": "INCOMPLETE", "completed_count": completed_count,
                                     "completed_parts": parts, "remaining_count": remaining,
                                     "manifest_sha256": self.manifest_sha256}
            self._save()
            left = "未知（搜索未完成）" if remaining is None else str(remaining)
            stalled = result.get("stalled_part")
            why = (f"；{stalled['bvid']} 的第 {stalled['part']} 段单独用完了整个时限，重跑也比不完"
                   if isinstance(stalled, dict) and {"bvid", "part"} <= set(stalled) else "")
            stop(RECHECK_INCOMPLETE, f"上传前查重未完成：比完 {completed_count} 个，剩 {left} 个{why}；下次续比，不上传")
        if not proven_unfinished and result.get("complete") is not True:
            stop(RECHECK_UNREADY, "上传前查重缺少全部候选已比完的回执，不上传")
        compared = result.get("oldest_compared_epoch")
        if not proven_unfinished and (type(compared) not in (int, float) or compared > _epoch() + 1):
            stop(RECHECK_UNREADY, "上传前查重的回执没有各候选的比对时刻，不上传")
        self.state["recheck"] = {"decision": result.get("decision"), "block_upload": result.get("block_upload"),
                                 "manifest_sha256": self.manifest_sha256,
                                 "videos": [{k: v.get(k) for k in ("bvid", "title", "decision")} for v in result.get("videos", [])
                                            if not v.get("excluded")],
                                 "covering": covering_clip(result), "overlap": result.get("overlap")}
        if not proven_unfinished:
            # Fresh enough means every candidate was compared within the allowed age: the oldest comparison dates the result.
            self.state["recheck"]["completed_epoch"] = compared
        self._save()
        if result.get("block_upload"):
            full = [v for v in result.get("videos", []) if v.get("decision") == "FULL_DUPLICATE"]
            stop(DUPLICATE, "上传前复查：他人切片完整包含本片（H62 拦）：" + "；".join(f"{v.get('bvid')}「{v.get('title')}」" for v in full))
        if "recheck" not in self.state["done"]:
            self._mark("recheck")

    def _posted_waiting(self) -> bool:
        if self.job.upload_tool[:1] == (RESUMING_TOOL,):
            return self.posted_bvid is not None
        uploads = [row for row in self.state["commands"] if row["command"] == "upload"]
        return bool(uploads and uploads[-1]["rc"] == 7 and self.job.upload_tool[:1] == (RESUMING_TOOL,))

    def _wait_for_recorded_quota(self) -> None:
        retry = self.state.get("quota_retry_epoch")
        uploads = [row for row in self.state["commands"] if row["command"] == "upload"]
        may_be_posted = (self.job.upload_tool[:1] == (RESUMING_TOOL,) and uploads and uploads[-1]["rc"] == 7)
        if ("upload" not in self.state["done"] and not self.job.uploaded.is_file() and not self._posted_waiting()
                and not may_be_posted and retry and _epoch() < retry):
            self.quiet_wait = True
            stop(WAITING_QUOTA, f"首发配额不足，可重试的最早时间 {_at(retry)}：到时间下次 run 再试")

    def _stale_manifest(self, words: str) -> None:
        self.state["done"] = [p for p in self.state["done"] if p not in ("mk", "verify")]
        self._save()
        if self.ctx.continue_released:
            _stale_release()
        stop(MANIFEST_STALE, f"上传清单是按旧规则（投稿类型或简介）做的，没有投出：{words}；下次 run 按现行规则重做清单再投")

    def _upload(self) -> None:
        job, state = self.job, self.state
        if "upload" not in state["done"]:
            resumes = job.upload_tool[:1] == (RESUMING_TOOL,)
            self._wait_for_recorded_quota()
            if not job.uploaded.is_file():            # a receipt that is there: the upload went through, the step stopped before noting it
                # lane_publish resumes a posted BV from its ledger and itself refuses a dispatch that got none: sent again (11-15)
                if state.get("upload_started_at") and not resumes and LOCK_BUSY not in (tail(self.out / "upload.log") or ""):
                    stop(ATTEMPT_UNRESOLVED, f"上一次 run 在 {state['upload_started_at']} 发出了上传命令，没有留下完成回执：不重发，"
                         "以上传工具的 ledger 为准查清后处理")
                if resumes:
                    rc = self._cmd("quota", commands.quota(job), None, accept=None)
                    words = (self.last.stdout + self.last.stderr).strip()
                    if rc == 8:
                        until = re.search(r"until (\d+(?:\.\d+)?)", words)
                        if not until:
                            stop(COMMAND_FAILED, f"quota 返回 8 但没有 until 时刻：{words}")
                        state["quota_retry_epoch"] = float(until.group(1))
                        self._save()
                        stop(WAITING_QUOTA, f"账号首发配额不足：{words[-300:]}；可重试的最早时间 {_at(state['quota_retry_epoch'])}")
                    if rc == 3 and any(w in words for w in STALE_WORDS):
                        self._stale_manifest(words)
                    if rc != 0:
                        stop(COMMAND_FAILED, f"quota 返回码 {rc}（预期 0 或 8）：{words}")
                    answer = (self.last.stdout.strip().splitlines() or [""])[-1].strip()      # stderr may carry warnings
                    if answer == "available":
                        self.posted_bvid = None
                    elif match := re.fullmatch(r"posted (BV[0-9A-Za-z]{10})", answer):
                        self.posted_bvid = match.group(1)
                    else:
                        stop(COMMAND_FAILED, f"quota 返回内容无法确认：{words}")
                    state["quota_retry_epoch"] = None
                rc, words = self._send(job)
                if rc == 3 and self.ctx.continue_released and STALE_DIGEST in words:
                    _stale_release()
                if rc == 3 and any(w in words for w in STALE_WORDS):
                    self._stale_manifest(words)
                if rc == 7 and resumes:
                    stop(WAITING_LIVE, f"已投出、还没公开（多半在审核）：{words[-300:]}；下次 run 再发同一条 upload，从账本里的 BV 接着核对")
                if rc == 8:
                    until = re.search(r"until (\d+(?:\.\d+)?)", words)
                    state["quota_retry_epoch"] = float(until.group(1)) if until else _epoch() + self.rules.quota_retry_after_s
                    self._save()
                    stop(WAITING_QUOTA, f"上传工具报配额不足（返回 8）：{words[-300:]}；可重试的最早时间 {_at(state['quota_retry_epoch'])}")
                if rc != 0:
                    self._save()
                    stop(COMMAND_FAILED, f"upload 返回码 {rc}（预期 0），不重试、不换路线：{words}")
            try:
                receipt = read_json(job.uploaded)
            except (OSError, ValueError) as exc:
                stop(COMMAND_FAILED, f"没有可读的上传完成回执 {job.uploaded}：{type(exc).__name__}: {exc!s:.200}")
            if receipt.get("status") != "VERIFIED_PUBLIC" or not receipt.get("bvid"):
                stop(COMMAND_FAILED, f"上传的完成回执不是 VERIFIED_PUBLIC：status={receipt.get('status')} bvid={receipt.get('bvid')}")
            state["bvid"] = receipt["bvid"]
            self._mark("upload")
        self.job = dataclasses.replace(job, bvid=state["bvid"])

    # ----- the record --------------------------------------------------------------------------------------------------
    def _online(self, route: Route, *, record: dict[str, Any] | None, problems: list[str]) -> Path:
        job = self.job
        files = {} if route.kind == NONE else {
            "manifest": job.manifest, "package_audit": job.audit, "plan": job.plan, "completed": job.completed, "uploaded": job.uploaded,
            "revision": self.ctx.clip_dir / "revision.json"}
        auth = self._authorization(route)
        doc = {"schema_version": "manual-lane-online.v1", "written_at": stamp(), "route": route.kind, "why": route.why,
               "manuscript": route.manuscript, "bvid": job.bvid, "title": job.title, "package": str(self.package),
               "package_seal_sha256": self.state.get("seal_sha256"), "flags": list(route.flags),
               "authorization": auth.record(),
               "artifacts": {k: {"path": str(p), "sha256": sha(p), "bytes": p.stat().st_size} for k, p in files.items() if p.is_file()},
               "commands": self.state["commands"], "readback": record, "problems": problems,
               "title_objections": self._title_objections()}
        path = self.out / ONLINE_FILE
        self.out.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return path

    def process(self) -> list[str]:
        route = self.route
        lines = [f"路线：{route.why}", *(f"【注意·不拦】{flag}" for flag in route.flags)] if route else []
        lines += [f"【注意·不拦】沿用的线上标题有异议，不换题，换不换由频道主定：{why}" for why in self._title_objections()]
        return lines + self.notes + [f"{c['command']}：返回码 {c['rc']}，{c['started']} → {c['finished']}" for c in self.state["commands"]]

    def execute(self) -> StepOutcome:
        try:
            self.rules = load_rules()
        except UploadRulesUnset as exc:
            stop(RULES_UNSET, str(exc))
        held(self.ctx)
        seal_digest = sealed(self.ctx, self.package)
        compliance_verified(self.ctx, self.package)
        audio_ok = audio_verified(self.ctx, self.package)
        route = self._prepare(seal_digest)
        if self.ctx.continue_released and route.kind != FIRST:
            _stale_release()
        if route.kind == NONE:
            self.job = commands.Job(NONE, route.bvid, self.package, self.out, "", "", None, "", "", (), ())
            path = self._online(route, record=None, problems=[])
            return StepOutcome(True, products={"online": str(path)}, note=f"无需上线：{route.why}", process=self.process())
        guests_current(self.ctx)
        cover_material(self.ctx)
        self.job = self._job(route, allow_unverified_audio=(not audio_ok and not self.ctx.unattended))
        if self.ctx.continue_released:
            self._check_release()
        if route.kind == FIRST and self.ctx.unattended:
            self._wait_for_recorded_quota()
        self._title_current(self.job.title)
        if "audit" not in self.state["done"]:
            self._audit()
            self._mark("audit")
        if route.kind == FIRST:
            self._first_manifest()
            self._upload()
        else:
            self._revision()
        record, problems = readback.verify_online(self.ctx, self.job, route.manuscript)
        path = self._online(route, record=record, problems=problems)
        if problems:
            stop(READBACK_MISMATCH, "回读与应上线的内容不一致（线上已改，不回滚；online.json 记下了读到的）：" + "；".join(problems))
        self._mark("readback")
        return StepOutcome(True, products={"online": str(path)}, process=self.process(), cpa=self.cpa,
                           note=f"已上线并回读核对：{route.kind}，{self.job.bvid}；{self._streak()}"
                           + (f"；沿用的线上标题有 {n} 条异议，交频道主" if (n := len(self._title_objections())) else ""))

    def _streak(self) -> str:
        """The unattended-upload count after this upload (review_streak.json beside the task's state; owner)."""
        from . import channel, review_streak

        try:
            clip = self.ctx.state.data["clip"]
            return review_streak.line(review_streak.write(self.ctx.state.path.parent.parent, channel.asset(review_streak.LEDGER),
                                                          online=(str(clip["recording_date"]), str(clip["cid"]))))
        except (OSError, ValueError, KeyError) as exc:          # the clip is online already: the count is reported missing, not the step failed
            return f"连续无改场次算不出（{type(exc).__name__}: {exc!s:.300}）"


def run(ctx: Ctx, package: Path) -> StepOutcome:
    """Step 10 of the lane (stage_package.step10_upload calls this)."""
    job = _Run(ctx, package)
    try:
        return job.execute()
    except Stop as stop_:
        result = _fail(stop_.reason, stop_.note, cpa=job.cpa, process=[] if job.quiet_wait else job.process())
        result.skip_process_record = job.quiet_wait
        return result
