"""A reviewer's published-title edit, from the lane's unprivileged side.

The title goes through the same mechanical checks and the two judges as an unpublished clip's retitle (`stage_package._title_fix`).
Everything that touches the publishing side is done by `scripts/lane_publish.py` as root (step10_commands.retitle_*): the plan,
the lock, every network call and every publish-ledger row.  This side only reads the tool's return codes and last stdout line,
and writes what it owns in the clip directory: the title file, the title receipt, the retitle attempt, and the clip state
(`retitle_sent_unverified`, `cover_text_recheck_pending`).  It imports nothing of the publishing side."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import uuid
from collections.abc import MutableMapping
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from . import step10_commands as commands
from . import stage_package, step10_rules, step7_tags, title_acceptance, title_verdicts
from .adapters import RemoteResult
from .publication_id import publication_cid
from .reselect import SUPERSEDED
from .runner import Ctx
from .state import ClipState, StateError, utc_now
from .task_root import confine
from .step10_rules import UploadRulesUnset
from .step_io import _run_remote, _write_atomic

PENDING = "RETITLE_SENT_UNVERIFIED"
SENDING = "RETITLE_SEND_ABOUT_TO_HAPPEN"       # the marker's status between the lane's decision to send and the tool's report of it
MARKER = "cover_text_recheck_pending"
STATE_FIELD = "retitle_sent_unverified"
RECORD = "record.json"
MISMATCH, ALREADY_LIVE = 9, 10  # lane_publish: a retitle read-back not closed (last line `mismatch <kind>`); nothing to edit (`already-live`)
MISMATCH_TEXT = {
    "not-yet": "公开页还是旧标题，未到规则的等待时长，稍后重跑同一命令只读回",
    "not-applied": "公开页仍是旧标题且已超过等待时长，编辑未生效；由人决定是否重发（先用 retitle-not-applied 记下结论）",
    "type-changed": "读回的投稿类型与编辑前不同",
    "other": "公开页读回与计划不符",
    "closed-not-applied": "这次编辑已由人工确认未生效",
    "never-sent": "账本里没有这次编辑的发送记录",
}


def cover_recheck_pending(state: ClipState) -> dict[str, Any] | None:
    """Read the outstanding cover-text check without deciding or clearing it."""
    value = cast("dict[str, Any]", state.data).get(MARKER)
    if value is None:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("title"), str) or not isinstance(value.get("at"), str):
        raise StateError(f"{MARKER} 不完整，不能当作已重判")
    return value


def retitle_state_description(state: ClipState) -> str:
    marker = cast("dict[str, Any]", state.data).get(STATE_FIELD)
    if not marker:
        return ""
    if not isinstance(marker, dict):
        return f"{PENDING} 标记不完整（{marker!r}），先人工查清"
    if marker.get("status") == SENDING:
        return f"{SENDING}：{marker.get('title')}；编辑可能已发出，重跑原 retitle --published 命令查清"
    return f"{PENDING}：{marker.get('title')}（{marker.get('sent_at')}）；重跑原 retitle --published 命令只读回"


def status_lines(state: ClipState) -> list[str]:
    """What `status` says about a published retitle for one clip; a malformed marker is text here, never an exception."""
    lines = []
    try:
        if marker := cover_recheck_pending(state):
            lines.append(f"封面字待按新标题重判：{marker['title']}（{marker['at']}）")
    except StateError as exc:
        lines.append(str(exc))
    if text := retitle_state_description(state):
        lines.append(text)
    return lines


def pending_error(state: ClipState) -> str | None:
    """Why the clip's other commands stop: its own state says a title edit was (about to be) sent and not read back."""
    marker = cast("dict[str, Any]", state.data).get(STATE_FIELD)
    if not marker:
        return None
    title = marker.get("title") if isinstance(marker, dict) else repr(marker)
    return f"{PENDING}：{title} 的改题尚未读回结案，先重跑原 retitle --published 命令"


def _hold(ctx: Ctx) -> None:
    hold = ctx.clip_dir / "upload/HOLD"
    if hold.exists() or hold.is_symlink():
        raise StateError("UPLOAD_HELD：upload/HOLD 存在，不改已发布稿件")


def _owner(ctx: Ctx, cid: str) -> None:
    loaded = title_acceptance.load_receipt(ctx.clip_dir)
    if loaded.status in {"corrupt", "unaccepted"}:
        raise StateError(loaded.error)
    if (loaded.receipt or {}).get("by") == "owner" or title_verdicts.load_verdicts().approved(cid):
        raise StateError("频道主已定标题；审稿人不能替换")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tags_of_title(ctx: Ctx, scratch: Path, title: str) -> list[str]:
    """The tags that go out in the same edit as the new title: step 7's tool on the new title, the clip's final subtitles and the
    title chain's reading of the clip.  Not generated (tool failed or degraded, tags outside the policy) means the edit is not sent."""
    work = scratch / "tags-in"
    work.mkdir()
    (work / "title.txt").write_text(title + "\n", encoding="utf-8")
    try:
        tags = step7_tags.run_tag_tool(ctx, rd=str(scratch / "remote"), title=work / "title.txt", srt=ctx.clip_dir / "subs/final.srt",
                                       reading=step7_tags.reading_for_tags(ctx), local_out=work / "tags.json", name="s7-tags-retitle")
    except step7_tags.TagToolFailed as exc:
        raise StateError(f"已发布稿件改题未发出：新标题的标签没有生成（{exc}）") from exc
    return [str(t) for t in tags["final_tags"]]


def _scratch_context(ctx: Ctx, scratch: Path) -> Ctx:
    """Keep judge records and cache temporary, while checks still see the real batch and clip inputs."""
    clips = scratch / "clips"
    clips.mkdir()
    for other in ctx.clip_dir.parent.iterdir():
        if other.name != ctx.clip_dir.name:
            (clips / other.name).symlink_to(other, target_is_directory=other.is_dir())
    clip = clips / ctx.clip_dir.name
    clip.mkdir()
    for item in ctx.clip_dir.iterdir():
        if item.name != "cpa":
            (clip / item.name).symlink_to(item, target_is_directory=item.is_dir())
    return replace(ctx, clip_dir=clip, remote_dir=str(scratch / "remote"))


# ----- the root tool: one script per command, answered by return code and last stdout line ---------------------------------
def _tool(ctx: Ctx, name: str, body: str) -> RemoteResult:
    return _run_remote(ctx, f"retitle-{name}", body, timeout=1800)


def _last(result: RemoteResult) -> str:
    return (result.stdout.strip().splitlines() or [""])[-1].strip()


def _words(result: RemoteResult) -> str:
    return (result.stderr.strip() or result.stdout.strip())[-400:]


def _ask(ctx: Ctx, manuscript: str, plan_id: str | None = None) -> tuple[str, str | None]:
    """The tool's read-only answer: (`none`, None) or (`pending|verified|not-applied|unknown`, plan id)."""
    result = _tool(ctx, "pending", commands.retitle_pending(ctx.clip_dir / "upload", cid=manuscript, plan_id=plan_id))
    answer = _last(result)
    if result.rc != 0:
        raise StateError(f"retitle-pending 返回 {result.rc}：{_words(result)}")
    if answer == "none":
        return "none", None
    found = re.fullmatch(r"(pending|verified|not-applied|unknown) (\S+)", answer)
    if not found:
        raise StateError(f"retitle-pending 的回答无法确认：{answer!r}")
    return found.group(1), found.group(2)


def _records(ctx: Ctx) -> list[dict[str, Any]]:
    found = []
    for path in sorted((ctx.clip_dir / "upload").glob(f"retitle-*/{RECORD}")):
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StateError(f"{path} 读不了：{exc}") from exc
        if not isinstance(value, dict):
            raise StateError(f"{path} 不是 JSON 对象")
        found.append(value)
    return found


def _record_for(ctx: Ctx, plan_id: str) -> dict[str, Any]:
    matches = [r for r in _records(ctx) if r.get("plan_id") == plan_id]
    if len(matches) != 1:
        raise StateError(f"{PENDING}：{plan_id} 不是本片发出的改题（本片 upload/ 下没有它的记录），先人工查清")
    return matches[0]


def _set_marker(ctx: Ctx, record: dict[str, Any], status: str) -> None:
    """The clip's own record that this plan's edit is about to be sent (SENDING) or was sent and not read back (PENDING)."""
    state = ClipState.load(ctx.state.path)
    data = cast("dict[str, Any]", state.data)
    current = data.get(STATE_FIELD)
    if isinstance(current, dict) and current.get("plan_id") == record["plan_id"] and current.get("status") == status:
        return
    data[STATE_FIELD] = {"status": status, "title": record["target_title"], "sent_at": utc_now(), "plan_id": record["plan_id"]}
    state.save()


def _clear_marker(ctx: Ctx) -> None:
    state = ClipState.load(ctx.state.path)
    cast("dict[str, Any]", state.data).pop(STATE_FIELD, None)
    state.save()


def _restore_state(ctx: Ctx, original: bytes) -> None:
    """Nothing was sent: put the clip's state file back byte for byte as this command found it (the clip run lock is held, so
    nobody else wrote it meanwhile).  Loading, popping the marker and saving would leave a changed `updated_at`."""
    with ctx.state.lock:
        _write_atomic(ctx.state.path, original.decode("utf-8"))


def _drop_unsent(record: dict[str, Any]) -> None:
    """The plan directory of a plan nothing was ever sent for.  Once a send row was written the directory is the evidence and
    stays, also when the tool closed the send as not applied."""
    shutil.rmtree(confine(record["plan_dir"], "the retitle plan directory"), ignore_errors=True)


def _verify(ctx: Ctx, record: dict[str, Any]) -> RemoteResult:
    plan_dir = Path(confine(record["plan_dir"], "the retitle plan directory"))
    return _tool(ctx, "verify", commands.retitle_verify(
        plan_dir, plan=plan_dir / "plan.json", journal=plan_dir / "journal.jsonl", completed=plan_dir / "completed.json",
        plan_id=record["plan_id"], plan_sha256=record["plan_sha256"]))


def _kind(result: RemoteResult) -> str | None:
    """`mismatch <kind>` of a read-back the tool did not close, from its return code and last line."""
    last = _last(result)
    return last.removeprefix("mismatch ") if result.rc == MISMATCH and last.startswith("mismatch ") else None


def _resume(ctx: Ctx, record: dict[str, Any]) -> int:
    """Read the live page back (the tool closes its ledger row when it shows the plan); never sends an edit."""
    _set_marker(ctx, record, PENDING)
    result = _verify(ctx, record)
    if result.rc == 0:
        return _finish(ctx, record)
    print(f"{PENDING}：{MISMATCH_TEXT.get(_kind(result) or '', '读回未完成')}：{_words(result)}")
    return 2


def _same_request(record: dict[str, Any], *, proposal: str, reviewer: str, reason: str) -> None:
    if (record.get("proposal"), record.get("reviewer"), record.get("reason")) != (proposal.strip(), reviewer.strip(), reason.strip()):
        raise StateError(f"{PENDING}：已有另一项改题未结案，只能重跑原命令读回")


def _clear_stale_compliance(clip_dir: Path, data: MutableMapping[str, object]) -> None:
    """Drop stale pre-retitle compliance receipt & state summary after local title/title.txt overwrite."""
    (clip_dir / "compliance/result.json").unlink(missing_ok=True)
    data.pop("compliance", None)


def _assert_retitle_compliance(title: str, tags: list[str]) -> None:
    """Block out-of-band published retitle before dispatch if title/tags hit deterministic HIGH redlines."""
    from . import channel, compliance_detectors

    hits = compliance_detectors.scan_published_retitle_redlines(title, tags, channel.compliance_config())
    if hits:
        detail = "；".join(h.reason for h in hits[:3])
        raise StateError(f"已发布稿件改题未发出：新标题或标签命中合规高危红线（{detail}）")


def _finish(ctx: Ctx, record: dict[str, Any]) -> int:
    """The live title is the new one and the tool closed its ledger row: that is a fact, so what this side owns is written
    whatever happened locally meanwhile (an owner's decision, a changed title or receipt are noted, not obeyed).  Idempotent."""
    try:
        notes: list[str] = []
        title_file = ctx.clip_dir / "title/title.txt"
        current = title_file.read_text(encoding="utf-8").strip() if title_file.is_file() else ""
        if current not in {record["old_title"], record["target_title"]}:
            notes.append(f"本地标题在等待期间变成了「{current}」，已按线上已核实的标题覆盖")
        loaded = title_acceptance.load_receipt(ctx.clip_dir)
        if loaded.status in {"corrupt", "unaccepted"}:
            notes.append(f"原标题回执不可用（{loaded.error}），已按线上已核实的标题重写")
        else:
            receipt = loaded.receipt or {}
            ours = (receipt.get("by") == "reviewer" and receipt.get("title") == record["target_title"]
                    and receipt.get("reviewer") == record["reviewer"] and receipt.get("review_reason") == record["reason"])
            if receipt.get("by") == "owner":
                notes.append("原标题回执是频道主定的，已按线上已核实的标题覆盖")
            elif not ours and _sha256(ctx.clip_dir / title_acceptance.RECEIPT) != record["receipt_sha256"]:
                notes.append("标题回执在等待期间改变，已按线上已核实的标题覆盖")
        try:
            if title_verdicts.load_verdicts().approved(str(ctx.state.data["clip"]["cid"])):
                notes.append("频道主在等待期间（或之前）选定了标题，线上已是审稿人的标题，请频道主过目")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            notes.append(f"频道主裁定读不了（{exc}）")
        prepared = record["prepared"]
        title_acceptance.write(ctx.clip_dir, record["target_title"], "reviewer", prepared["judge"],
                               cover_lines=prepared.get("cover_lines"), involved=prepared.get("involved"),
                               retitle_evidence=prepared.get("retitle_evidence"), reviewer=record["reviewer"],
                               review_reason=record["reason"], atomic=True)
        _write_atomic(title_file, record["target_title"] + "\n")
        state = ClipState.load(ctx.state.path)
        data = cast("dict[str, Any]", state.data)
        _clear_stale_compliance(ctx.clip_dir, data)
        data[MARKER] = {"title": record["target_title"], "at": utc_now()}
        data.pop(STATE_FIELD, None)
        attempts = data.setdefault("retitle_attempts", [])
        if not any(attempt.get("id") == record["plan_id"] for attempt in attempts):
            attempt = {"id": record["plan_id"], "by": record["reviewer"], "reason": record["reason"],
                       "old": record["old_title"], "proposed": record["proposal"], "new": record["target_title"],
                       "outcome": "通过（已发布，线上读回）", "cpa": record["calls"], "tags": record.get("tags")}
            if notes:
                attempt["notes"] = notes
            attempts.append(attempt)
        state.save()
        print(json.dumps({"cid": ctx.clip_dir.name, "bvid": record["bvid"], "title": record["target_title"],
                          "receipt": str(Path(record["plan_dir"]) / "completed.json"), MARKER: data[MARKER], "notes": notes},
                         ensure_ascii=False))
        return 0
    except (OSError, ValueError, KeyError, TypeError, StateError) as exc:
        print(f"{PENDING}：读回已成立，本地结案未完成（重跑原命令会接着写）：{exc}")
        return 2


def run(ctx: Ctx, *, cid: str, proposal: str, reviewer: str, reason: str) -> int:
    """Called with the clip lock held.  A sent edit is resumed by read-back alone; nothing here sends an edit twice."""
    _hold(ctx)
    manuscript = publication_cid(cid)
    data = cast("dict[str, Any]", ctx.state.data)
    marker = data.get(STATE_FIELD)
    try:
        if marker and not isinstance(marker, dict):
            raise StateError(f"{PENDING} 标记不完整（{marker!r}），先人工查清")
        kind, plan = _ask(ctx, manuscript, str(marker.get("plan_id")) if marker else None)
        if kind == "pending":
            record = _record_for(ctx, str(plan))
            _same_request(record, proposal=proposal, reviewer=reviewer, reason=reason)
            return _resume(ctx, record)
        if marker:               # the tool's ledger holds no unresolved edit: how does it hold the marker's plan?
            record = _record_for(ctx, str(plan))
            if kind == "verified":
                result = _verify(ctx, record)
                if result.rc != 0:
                    raise StateError(f"{PENDING}：账本里已核实，但读回没有通过（{_words(result)}）")
                return _finish(ctx, record)
            if kind == "not-applied":
                _clear_marker(ctx)
                print(f"{PENDING}：上次编辑已确认未生效，未结案状态已清除（计划目录留作凭据）；要重发请再运行一次同一命令")
                return 2
            # no send row and no conclusion for this plan in the ledger: it never went out.  The marker was written by an earlier
            # process, so the state file's bytes from before it are not known: only the field can be cleared, and that is
            # not "no side effect" (the state file's `updated_at` stays changed).
            _clear_marker(ctx)
            _drop_unsent(record)
            print(f"{PENDING}：账本里没有 {record['plan_id']} 的发送记录，按从未发出处理，已清除片状态标记和计划目录，继续作为新请求")
        if ctx.state.data["clip"].get("status") == SUPERSEDED:
            raise StateError(f"{cid} is SUPERSEDED; retitle the replacement")
        _owner(ctx, cid)
        auth = step10_rules.basis(step10_rules.load(), first=False, quote=None)     # no words are typed for a retitle: the standing revision rule
        title_file = ctx.clip_dir / "title/title.txt"
        old = title_file.read_text(encoding="utf-8").strip()
        receipt_sha = _sha256(ctx.clip_dir / title_acceptance.RECEIPT)
        from . import cover_import
        from .step6_title import cover_lines_on_cover

        imported = cover_import.imported_cover(ctx)
        cover = imported.get("lines") if imported is not None else cover_lines_on_cover(ctx)
        if (ctx.state.step("title_cover").get("status") != "DONE" or not (ctx.clip_dir / "cover/cover.png").is_file()
                or not isinstance(cover, list) or not cover or any(not isinstance(x, str) or not x.strip() for x in cover)):
            raise StateError("第 6 步或封面不完整，请先运行本片（run）")
        with tempfile.TemporaryDirectory(prefix=".published-retitle-", dir=ctx.clip_dir.parent.parent) as tmp:
            scratch = Path(tmp)
            candidate_ctx = _scratch_context(ctx, scratch)
            token = uuid.uuid4().hex
            prepared: dict[str, Any] = {}
            skipped: list[str] = []
            calls: list[Any] = []
            if not stage_package._title_fix(candidate_ctx, proposal, skipped, calls, by="reviewer", reviewer=reviewer.strip(),
                                            review_reason=reason.strip(), call_id=f"retitle-{token}-title-judge",
                                            prepared=prepared, allow_published=True):
                raise StateError("；".join(skipped) or "标题与现有标题相同")
            tags = _tags_of_title(candidate_ctx, scratch, prepared["title"])
            _assert_retitle_compliance(prepared["title"], tags)
            plan_dir = ctx.clip_dir / "upload" / f"retitle-{token}"
            plan_path, journal = plan_dir / "plan.json", plan_dir / "journal.jsonl"
            plan_args = dict(cid=manuscript, title=prepared["title"], tags=",".join(tags), authorized_by=auth.by, quote=auth.quote,
                             plan=plan_path, journal=journal)
            dry = _tool(ctx, "plan-dry", commands.retitle_plan(plan_dir, dry_run=True, **plan_args))
            if dry.rc != 0:
                raise StateError(f"已发布稿件改题未发出：plan 返回 {dry.rc}：{_words(dry)}")
            try:
                before = json.loads(dry.stdout)["before"]
                live_titles = (before["public"]["title"], before["creator"]["title"])
            except (ValueError, KeyError, TypeError) as exc:
                raise StateError(f"plan 的回答无法读取：{exc!r}") from exc
            if live_titles != (old, old):
                raise StateError("本地标题与线上标题不一致，请先查清")
            if ClipState.load(ctx.state.path).data["clip"].get("status") == SUPERSEDED:
                raise StateError(f"{cid} is SUPERSEDED; retitle the replacement")
            _hold(ctx)
            _owner(ctx, cid)
            keep = False
            upload_dir_existed = plan_dir.parent.exists()
            try:
                plan_dir.mkdir(parents=True)
                made = _tool(ctx, "plan", commands.retitle_plan(plan_dir, dry_run=False, **plan_args))
                if made.rc != 0:
                    raise StateError(f"已发布稿件改题未发出：plan 返回 {made.rc}：{_words(made)}")
                try:
                    planned = json.loads(made.stdout)
                    plan_id, bvid, plan_sha = str(planned["plan_id"]), str(planned["bvid"]), str(planned["plan_sha256"])
                except (ValueError, KeyError, TypeError) as exc:
                    raise StateError(f"plan 的回答无法读取：{exc!r}") from exc
                # Keep the exact judge records with the sent plan, never in the clip's ordinary products before dispatch.
                for source, dest in ((candidate_ctx.clip_dir / "cpa", plan_dir / "cpa"), (scratch / "cache", plan_dir / "cache"),
                                     (scratch / "tags-in", plan_dir / "tags")):
                    if source.is_dir():
                        shutil.copytree(source, dest)
                for call in calls:
                    for key in ("file", "cache_path"):
                        if isinstance(call.get(key), str):
                            original = Path(call[key])
                            if original.is_relative_to(candidate_ctx.clip_dir / "cpa"):
                                call[key] = str(plan_dir / "cpa" / original.relative_to(candidate_ctx.clip_dir / "cpa"))
                            elif original.is_relative_to(scratch / "cache"):
                                call[key] = str(plan_dir / "cache" / original.relative_to(scratch / "cache"))
                intent = {"clip_cid": cid, "old_title": old, "target_title": prepared["title"], "proposal": proposal.strip(),
                          "reviewer": reviewer.strip(), "reason": reason.strip(), "hold_path": str(ctx.clip_dir / "upload/HOLD")}
                record = {**intent, "plan_id": plan_id, "bvid": bvid, "plan_dir": str(plan_dir), "plan_sha256": plan_sha,
                          "prepared": prepared, "tags": tags, "calls": calls, "receipt_sha256": receipt_sha,
                          "state_path": str(ctx.state.path.absolute())}
                del record["hold_path"]
                (plan_dir / "intent.json").write_text(json.dumps(intent, ensure_ascii=False) + "\n", encoding="utf-8")
                (plan_dir / RECORD).write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")
                _hold(ctx)
                _owner(ctx, cid)
                if _sha256(ctx.clip_dir / title_acceptance.RECEIPT) != receipt_sha or title_file.read_text(encoding="utf-8").strip() != old:
                    raise StateError("标题或回执在审阅后改变，不编辑")
                if ClipState.load(ctx.state.path).data["clip"].get("status") == SUPERSEDED:
                    raise StateError(f"{cid} is SUPERSEDED; retitle the replacement")
                keep = True        # from here the edit may be on its way: the marker and this plan's files are what a read-back needs
                original_state = ctx.state.path.read_bytes()
                _set_marker(ctx, record, SENDING)
                sent = _tool(ctx, "run", commands.retitle_run(plan_dir, plan=plan_path, journal=journal,
                                                              intent=plan_dir / "intent.json", plan_sha256=plan_sha))
                if sent.rc == ALREADY_LIVE and _last(sent) == "already-live":
                    _restore_state(ctx, original_state)
                    keep = False
                    raise StateError("线上标题已经等于这次提议的标题，本次没有发出任何编辑、没有发送记录，已放弃；"
                                     "是谁改的、要不要补记，请人查清")
                if sent.rc not in (0, 6):
                    kind, named = _ask(ctx, manuscript, plan_id)   # not reported sent: what does the ledger hold for this plan
                    if kind == "unknown":
                        _restore_state(ctx, original_state)
                        keep = False
                        raise StateError(f"已发布稿件改题未发出（线上没有改动）：run 返回 {sent.rc}：{_words(sent)}")
                    if kind == "not-applied":
                        _clear_marker(ctx)
                        raise StateError(f"创作中心明确拒绝了这次编辑（已记入账本，计划目录留作凭据）：{_words(sent)}")
                    if kind not in ("pending", "verified") or named != plan_id:
                        raise StateError(f"无法确认编辑是否发出：run 返回 {sent.rc}（{_words(sent)}）；重跑原命令再查")
                return _resume(ctx, record)
            finally:
                if not keep:
                    shutil.rmtree(plan_dir, ignore_errors=True)
                    if not upload_dir_existed:
                        try:
                            plan_dir.parent.rmdir()
                        except OSError:
                            pass
    except UploadRulesUnset as exc:
        raise StateError(str(exc)) from exc
    except (RuntimeError, TypeError, KeyError) as exc:
        if isinstance(exc, StateError):
            raise
        raise StateError(f"已发布稿件改题未发出：{type(exc).__name__}: {exc}") from exc
