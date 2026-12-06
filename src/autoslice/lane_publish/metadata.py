"""Same-BV metadata edits: the title, the tags and the description of a published BV, nothing else.

No video is appended, no cover is uploaded, no new BV is posted, and no package, recording or media file is read: what a
published BV may be edited by is its row in the publication registry alone.  That row must be the one published row of the BV
(a BV the registry does not hold as published is refused, and so is any BV or manuscript the registry holds for review,
`hold_pending_review`).  The edit goes through the creator centre's own edit call with everything else of the archive sent
back as it is (`build_edit_payload`: the parts, the cover, the zone, the source).

metadata-plan        what the BV is to show, against what it shows now; written once.  `--dry-run` prints it and writes
                     nothing.  A value not given stays as it is online; `--fix-source-line` takes the description online and
                     leaves one of the repeated leading source lines (U430, 11-18: first publications 11-15 to 11-18 show
                     `https://live.bilibili.com/` twice).
metadata-run         the edit, under the host's lock; every move goes to the journal first and a run after a stop never
                     edits twice.  Answers 6 until the public page shows the title, tags and description of the plan, 0 after.
metadata-status      0 once the change is live, 6 before.
metadata-verify-live reads the public page and its tags once more; only when all three equal the plan it writes the completion
                     receipt (`same-bv-metadata-edit-completed.v1`, VERIFIED_FRESH_LIVE), and the registry row then binds
                     it (status VERIFIED_SAME_BV_METADATA, the new title).  The receipt binds the receipt the row bound
                     before (`previous`), so the lane's receipt chain walks through it (manual_lane/receipt_chain)."""

from __future__ import annotations

import ast
import datetime as dt
import json
import re
import uuid
from pathlib import Path
from typing import Any

from src.autoslice.manual_lane import receipt_chain
from src.autoslice.publication_authority_store import same_binding
from src.autoslice.manual_lane.title_history import same_clip
from src.autoslice.upload_description import EXPECTED_SOURCE
from src.autoslice.upload_tag_policy import apply_tag_policy

from . import bili, registry
from .common import FAILED, GATE, NOT_YET, OK, REFUSED, Config, Publish, Refused, bind, now, read_json, sha256, write_json

PLAN_SCHEMA = "lane-publish-same-bv-metadata-edit-plan.v1"
COMPLETED = receipt_chain.METADATA_COMPLETED
ROW_STATUS = "VERIFIED_SAME_BV_METADATA"
HOLD = "hold_pending_review"
TITLE_MAX, DESC_MAX = 80, 2000                                   # the creator centre's own limits (tags follow upload_tag_policy)
PREFIX = re.compile(r"^【[^】]+】")                              # the channel's envelope of a title (【花礼】...)

RETITLE_MISMATCH, ALREADY_LIVE = 9, 10          # return codes beyond common.py's: a retitle read-back not closed; nothing to edit
INTENT_KEYS = ("clip_cid", "old_title", "target_title", "reviewer", "reason", "proposal")


class Signal(Refused):
    """A refusal that also leaves a last stdout line (`line`) for the caller to parse."""

    def __init__(self, rc: int, line: str, words: str):
        super().__init__(rc, words)
        self.line = line


class Mismatch(Signal):
    """The retitle read-back does not show the plan, or the ledger has no send for it (`kind`: the word after `mismatch `)."""

    def __init__(self, kind: str, words: str):
        super().__init__(RETITLE_MISMATCH, f"mismatch {kind}", words)
        self.kind = kind


class AlreadyLive(Signal):
    """The live title already is the plan's target: nothing was sent, no ledger row written (last line `already-live`)."""

    def __init__(self, words: str):
        super().__init__(ALREADY_LIVE, "already-live", words)


def _journal(journal: Path, plan_id: str) -> list[dict[str, Any]]:
    if not journal.is_file():
        return []
    rows = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [r for r in rows if r.get("plan_id") == plan_id]


def _note(journal: Path, plan_id: str, event: str, **fields: Any) -> None:
    journal.parent.mkdir(parents=True, exist_ok=True)
    with journal.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"at": now(), "plan_id": plan_id, "event": event, **fields}, ensure_ascii=False) + "\n")


def _last(rows: list[dict[str, Any]], *events: str) -> dict[str, Any] | None:
    found = [r for r in rows if r["event"] in events]
    return found[-1] if found else None


def _row(*, bvid: str | None, cid: str | None) -> dict[str, Any]:
    """The one published registry row the edit takes its authority from (see the module docstring)."""
    try:
        entries = registry.load()["entries"]
    except (OSError, ValueError) as exc:
        raise Refused(GATE, f"读不到出版登记，不改：{type(exc).__name__}: {exc!s:.400}") from exc
    if bvid:
        rows = registry.rows_for(entries, bvid=bvid)
    else:
        rows = [r for r in registry.rows_for(entries) if same_clip(str(r.get("candidate_id") or ""), str(cid))]
    if len(rows) != 1:
        raise Refused(GATE, f"出版登记里 {bvid or cid} 的已发布行有 {len(rows)} 条，应为 1 条：没有已发布登记就没有改的依据，不改")
    row = rows[0]
    held = [r for r in entries if r.get("status") == HOLD
            and (r.get("bvid") == row["bvid"] or r.get("candidate_id") == row["candidate_id"])]
    if held:
        raise Refused(GATE, f"出版登记里 {row['bvid']}（{row['candidate_id']}）有搁置待审的记录（{HOLD}：{held[0].get('note') or '无备注'}）："
                            "放行前不改")
    projection = row.get("publication_reconciliation") or {}
    if projection.get("content_coverage") is not None:
        raise Refused(GATE, f"{row['bvid']} 的登记带合并内容覆盖（content_coverage）：元数据修订不处理这种稿件")
    if not isinstance(projection.get("authority"), dict) or type(projection.get("aid")) is not int \
            or type(projection.get("cid")) is not int:
        raise Refused(GATE, f"{row['bvid']} 的登记行没有绑定回执或 aid/cid：不改")
    return row


def _parse_tags(text: str) -> list[str]:
    tags = [t.strip() for t in text.split(",")]
    if not tags or any(not t for t in tags):
        raise Refused(REFUSED, f"标签要用英文逗号分隔、不能有空的：{text!r}")
    return tags


def _tags(text: str, *, live_tags: list[str] | None = None) -> list[str]:
    tags = _parse_tags(text)
    settled = apply_tag_policy(tags, previous=live_tags, on_overflow="refuse")
    if not settled.ok:
        raise Refused(REFUSED, f"标签不符合策略（{'；'.join(settled.reasons)}）：{tags}")
    return list(settled.tags)


def collapse_source_line(desc: str) -> str:
    """The description with a repeated leading source line left once (what Bilibili itself puts ahead of a reposted archive's
    description, sent along too by the first publications of 11-15 to 11-18).  Only archives published as reposts (what the
    pipeline posted before) have the line; one published without a declared type has none and is left as it is."""
    head = EXPECTED_SOURCE + "\n"
    while desc.startswith(head + head):
        desc = desc[len(head):]
    return desc


def _same(a: str | None, b: str | None) -> bool:
    return str(a or "").strip() == str(b or "").strip()


def plan(*, bvid: str | None, cid: str | None, title: str | None, tags: str | None, desc_file: Path | None,
         fix_source_line: bool, authorized_by: str, quote: str, out: Path, journal: Path, dry_run: bool,
         preserve_type: bool = False) -> dict[str, Any]:
    if not authorized_by.strip() or not quote.strip():
        raise Refused(REFUSED, "要写明谁要求这次修订、原话是什么（--authorized-by / --quote）")
    row = _row(bvid=bvid, cid=cid)
    bvid = str(row["bvid"])
    registry.require_no_pending_retitle(bvid=bvid, candidate_id=str(row["candidate_id"]))
    projection = row["publication_reconciliation"]
    config = Config.load()
    creator = bili.SESSION(config).archive_view(bvid)
    public = bili.public_view(bvid)
    if public is None:
        raise Refused(GATE, f"{bvid} 现在不是公开状态（审核中或不可见）：等它公开再改")
    if public.get("aid") != projection["aid"] or public.get("cid") != projection["cid"]:
        raise Refused(GATE, f"{bvid} 线上的 aid/cid（{public.get('aid')}/{public.get('cid')}）与登记的"
                            f"（{projection['aid']}/{projection['cid']}）不符：登记与线上不一致，不改")
    archive = creator.get("archive") or {}
    if preserve_type and (type(public.get("copyright")) is not int
                          or type(archive.get("copyright")) is not int
                          or public["copyright"] != archive["copyright"]):
        raise Refused(GATE, "编辑前公开页与创作中心的投稿类型缺失或不一致，不改")
    videos = creator.get("videos") or []
    if len(videos) != 1 or len(public.get("pages") or []) != 1:
        raise Refused(GATE, f"{bvid} 不是单 P 稿件（创作中心 {len(videos)} P）：不改")
    live_tags = [t.strip() for t in str(archive.get("tag") or "").split(",") if t.strip()]
    live_desc = str(archive.get("desc") or "")
    if desc_file is not None and fix_source_line:
        raise Refused(REFUSED, "--desc-file 和 --fix-source-line 只能给一个")
    target_desc = (desc_file.read_text(encoding="utf-8").rstrip("\n") if desc_file is not None
                   else collapse_source_line(live_desc) if fix_source_line else live_desc)
    if tags is None:
        target_tags = live_tags
    else:
        parsed_tags = _parse_tags(tags)
        target_tags = live_tags if parsed_tags == live_tags else _tags(tags, live_tags=live_tags)
    target = {"title": (title if title is not None else str(archive.get("title") or "")).strip(),
              "tags": target_tags, "desc": target_desc}
    if not target["title"] or len(target["title"]) > TITLE_MAX or len(target["desc"]) > DESC_MAX:
        raise Refused(REFUSED, f"标题为空或超过 {TITLE_MAX} 字、或简介超过 {DESC_MAX} 字")
    prefix = PREFIX.match(str(archive.get("title") or ""))
    if prefix and not target["title"].startswith(prefix.group(0)):
        raise Refused(REFUSED, f"新标题要保留线上标题的前缀 {prefix.group(0)}：{target['title']!r}")
    if (target["title"] == archive.get("title") and target["tags"] == live_tags and _same(target["desc"], live_desc)):
        raise Refused(GATE, f"{bvid} 线上的标题、标签、简介已经是这样：没有要改的")
    value: dict[str, Any] = {
        "schema_version": PLAN_SCHEMA, "plan_id": uuid.uuid4().hex, "created_at": now(), "bvid": bvid,
        "candidate_id": row["candidate_id"], "recording_date": row["recording_date"],
        "registry_row": {"status": projection.get("status"), "aid": projection["aid"], "cid": projection["cid"],
                         "title": projection.get("title"), "authority": dict(projection["authority"])},
        "authorization": {"by": authorized_by.strip(), "quote": quote.strip(), "at": now()},
        "before": {"public": {"aid": public.get("aid"), "cid": public.get("cid"), "title": public.get("title"),
                              "desc": public.get("desc")},
                   "creator": {"cids": [v.get("cid") for v in videos], "title": archive.get("title"), "desc": live_desc,
                               "tags": live_tags, "cover": archive.get("cover")}},
        "target": target}
    if preserve_type:
        value["retitle_copyright"] = public["copyright"]
    if not dry_run:
        if out.exists():
            raise Refused(GATE, f"计划只建一次，{out} 已经有了")
        write_json(out, value)
        _note(journal, value["plan_id"], "planned", plan=str(out.absolute()))
        return {**value, "plan_sha256": sha256(out)}      # the caller binds its later run and verify-live to these bytes
    return value


def _load_plan(path: Path, expect_sha256: str | None = None) -> dict[str, Any]:
    if expect_sha256 is not None and (not path.is_file() or sha256(path) != expect_sha256):
        raise Refused(GATE, f"{path} 不是计划时的那个文件（sha256 不符）")
    value = read_json(path, "元数据修订计划")
    if value.get("schema_version") != PLAN_SCHEMA:
        raise Refused(REFUSED, f"{path} 不是 lane_publish 的元数据修订计划")
    return value


def _still_bound(value: dict[str, Any]) -> dict[str, Any]:
    """The registry row of the plan's BV, still the one the plan was made against (no other repair has moved it since)."""
    row = _row(bvid=value["bvid"], cid=None)
    if not same_binding(row["publication_reconciliation"]["authority"], value["registry_row"]["authority"]):
        raise Refused(GATE, f"计划之后 {value['bvid']} 的登记行换了回执（别的修订已经上线）：按现在的线上重新建计划")
    return row


def _shows(view: dict[str, Any] | None, tags: list[str], value: dict[str, Any]) -> list[str]:
    """What of the plan's target the public page does not show (empty: all of it)."""
    target = value["target"]
    if not view:
        return ["公开页不可见"]
    wrong = []
    if len(view.get("pages") or []) != 1 or view.get("cid") != value["before"]["public"]["cid"]:
        wrong.append(f"cid/分P 变了（{view.get('cid')}）")
    if view.get("title") != target["title"]:
        wrong.append(f"标题是 {view.get('title')!r}")
    if not _same(view.get("desc"), target["desc"]):
        wrong.append(f"简介是 {str(view.get('desc'))[:200]!r}")
    if sorted(tags) != sorted(target["tags"]):
        wrong.append(f"标签是 {tags}")
    if "retitle_copyright" in value and view.get("copyright") != value["retitle_copyright"]:
        wrong.append(f"投稿类型变了（原为 {value['retitle_copyright']}，现为 {view.get('copyright')!r}）")
    return wrong


def _read_live(bvid: str) -> tuple[dict[str, Any] | None, list[str]]:
    view = bili.public_view(bvid)
    return view, (bili.public_tags(bvid) if view else [])


def status(*, plan_path: Path, journal: Path) -> int:
    value = _load_plan(plan_path)
    return OK if _last(_journal(journal, value["plan_id"]), "live") else NOT_YET


def _intent(path: Path, value: dict[str, Any]) -> dict[str, Any]:
    """The retitle intent the caller wrote: what the ledger row records, and the plan it is for."""
    if "retitle_copyright" not in value:
        raise Refused(REFUSED, "改题须用 metadata-plan --preserve-type 做的计划")
    intent = read_json(path, "改题意图")
    for key in INTENT_KEYS:
        if not isinstance(intent.get(key), str) or not intent[key].strip():
            raise Refused(REFUSED, f"改题意图缺 {key}")
    if intent["target_title"] != value["target"]["title"] or intent["old_title"] != value["before"]["public"]["title"]:
        raise Refused(REFUSED, "改题意图与计划的新旧标题不符")
    hold = intent.get("hold_path")
    if hold is not None and not isinstance(hold, str):
        raise Refused(REFUSED, "改题意图的 hold_path 应是路径")
    return intent


def _is_refusal_code(code: int) -> bool:
    """A conservative class rule, not a catalogue of the platform's codes: any non-zero integer answer to the edit is the platform
    refusing it, except the server-side / unknown-outcome class, |code| in 500..599 (-500, -503, -504, 500, 502, ...), which
    leaves the edit unresolved exactly like a transport error."""
    return code != 0 and not 500 <= abs(code) <= 599


def _explicit_refusal(exc: BaseException) -> str | None:
    """The creator centre's own refusal of the edit (`edit failed: {...}`, see `_is_refusal_code`), else None: a transport failure,
    no answer or an unknown outcome is not a conclusion."""
    text = str(exc)
    if not isinstance(exc, RuntimeError) or not text.startswith("edit failed: "):
        return None
    try:
        answer = ast.literal_eval(text.removeprefix("edit failed: "))
    except (ValueError, SyntaxError):
        return None
    if not isinstance(answer, dict) or type(answer.get("code")) is not int or not _is_refusal_code(answer["code"]):
        return None
    return f"{answer['code']} {answer.get('message')}"


def run(*, plan_path: Path, journal: Path, dry_run: bool, retitle_intent: Path | None = None,
        expect_plan_sha256: str | None = None) -> int:
    value = _load_plan(plan_path, expect_plan_sha256)
    plan_id, bvid, target = value["plan_id"], value["bvid"], value["target"]
    if dry_run:
        return OK if _last(_journal(journal, plan_id), "live") else NOT_YET
    if "retitle_copyright" in value and retitle_intent is None:
        raise Refused(GATE, "这是改题计划（--preserve-type）：只能带 --retitle-intent 运行")
    intent = _intent(retitle_intent, value) if retitle_intent is not None else None
    config = Config.load()
    with registry.locked():
        registry.require_no_pending_retitle(bvid=bvid, candidate_id=str(value["candidate_id"]))
        rows = _journal(journal, plan_id)
        if _last(rows, "live"):
            return OK
        if _last(rows, "edited") is None:
            _still_bound(value)
            session = bili.SESSION(config)
            current = session.archive_view(bvid)
            archive = current.get("archive") or {}
            if [v.get("cid") for v in current.get("videos") or []] != value["before"]["creator"]["cids"]:
                raise Refused(GATE, f"计划之后 {bvid} 的分 P 变了：按现在的线上重新建计划")
            already = (archive.get("title") == target["title"] and _same(archive.get("desc"), target["desc"])
                       and [t.strip() for t in str(archive.get("tag") or "").split(",") if t.strip()] == target["tags"])
            if already and intent is not None:
                raise AlreadyLive(f"{bvid} 线上标题、简介和标签已经是计划的目标：这次没有发编辑，没有记发送行")
            if "retitle_copyright" in value:
                before = value["before"]["creator"]
                live, live_tags = _read_live(bvid)
                if (archive.get("title") != before["title"] or not _same(archive.get("desc"), before["desc"])
                        or [t.strip() for t in str(archive.get("tag") or "").split(",") if t.strip()] != before["tags"]
                        or not live or live.get("title") != value["before"]["public"]["title"]
                        or live.get("cid") != value["before"]["public"]["cid"]
                        or live.get("copyright") != value["retitle_copyright"]
                        or sorted(live_tags) != sorted(before["tags"])):
                    raise Refused(GATE, "计划之后线上稿件内容或投稿类型变了，不改")
            last = _last(rows, "edit_started", "edit_failed")
            if not already and last is not None and last["event"] == "edit_started":
                raise Refused(GATE, f"上次编辑 {bvid} 发出后没有结果记录，创作中心也不是计划的样子：先人工看创作中心再决定，"
                                    "不盲目再编辑一次（每次编辑都会重新送审）")
            if not already:
                payload = session.build_edit_payload(current, title=target["title"], tag=",".join(target["tags"]))
                payload["desc"] = target["desc"]
                if "retitle_copyright" in value and archive.get("copyright") != value["retitle_copyright"]:
                    raise Refused(GATE, "编辑前投稿类型已改变，不改")
                if intent is not None:
                    if intent.get("hold_path") and (Path(intent["hold_path"]).exists() or Path(intent["hold_path"]).is_symlink()):
                        raise Refused(GATE, "UPLOAD_HELD：upload/HOLD 存在，不改已发布稿件")
                    registry.ledger_add(registry.RETITLE_SENT, plan_id=plan_id, bvid=bvid, candidate_id=value["candidate_id"],
                                        plan_path=str(plan_path.absolute()), sent_at=now(),
                                        **{k: intent[k] for k in INTENT_KEYS})
                _note(journal, plan_id, "edit_started")
                try:
                    session.edit_archive(payload)
                except (RuntimeError, OSError) as exc:
                    _note(journal, plan_id, "edit_failed", error=str(exc)[:300])
                    if intent is not None and (refusal := _explicit_refusal(exc)):
                        registry.ledger_add(registry.RETITLE_NOT_APPLIED, plan_id=plan_id, bvid=bvid,
                                            confirmed_by="platform", reason=refusal[:300])
                    raise Refused(FAILED, f"创作中心编辑 {bvid} 失败：{exc!s:.300}") from exc
            _note(journal, plan_id, "edited", already=already)
        view, tags = _read_live(bvid)
        if _shows(view, tags, value):
            return NOT_YET
        _note(journal, plan_id, "live", cid=view.get("cid") if view else None)
        return OK


def _mismatch_kind(view: dict[str, Any] | None, value: dict[str, Any], sent: dict[str, Any]) -> str:
    before = value["before"]["public"]
    if view and view.get("copyright") != value["retitle_copyright"]:
        return "type-changed"
    if view and view.get("title") == before["title"] and view.get("cid") == before["cid"]:
        elapsed = (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(str(sent["sent_at"]).replace("Z", "+00:00"))).total_seconds()
        return "not-applied" if elapsed >= Publish.load().public_wait_s else "not-yet"
    return "other"


def _close_verified(value: dict[str, Any], own: str) -> bool:
    """Under the lock, right before the row: the plan's send is still unresolved, so append RETITLE_VERIFIED (True).  Already
    verified: no second terminal row (False).  Closed as not applied: the mismatch path."""
    if registry.pending_retitle_by_plan(own) is None:
        terminal = registry.retitle_terminal(own)
        if terminal is not None and terminal["event"] == registry.RETITLE_VERIFIED:
            return False
        if terminal is not None:
            raise Mismatch("closed-not-applied", f"{own} 已由 {terminal.get('confirmed_by')} 确认编辑未生效")
        raise Mismatch("never-sent", f"账本里没有 {own} 的改题发送记录")
    registry.ledger_add(registry.RETITLE_VERIFIED, plan_id=own, bvid=value["bvid"], candidate_id=value["candidate_id"],
                        title=value["target"]["title"])
    return True


def verify_live(*, plan_path: Path, journal: Path, out: Path, retitle_plan_id: str | None = None,
                expect_plan_sha256: str | None = None) -> dict[str, Any]:
    """With `retitle_plan_id` (a retitle sent by metadata-run --retitle-intent): the plan's own unresolved edit may pass the guard,
    the read-back also checks the declared type, a read-back that does not show the plan stays unresolved (`Mismatch`), and a
    matching one closes the ledger row (RETITLE_VERIFIED) under the same lock as the registry rebind.  A retitle plan
    (--preserve-type) is verified only this way."""
    value = _load_plan(plan_path, expect_plan_sha256)
    own = retitle_plan_id
    if "retitle_copyright" in value and own is None:
        raise Refused(GATE, "这是改题计划（--preserve-type）：只能带 --retitle-plan-id 核验")
    if own is not None and (own != value["plan_id"] or "retitle_copyright" not in value):
        raise Refused(REFUSED, "改题计划号与计划不符，或计划不是 --preserve-type 做的")

    def check_pending() -> None:
        registry.require_no_pending_retitle(bvid=str(value["bvid"]), candidate_id=str(value["candidate_id"]), own_plan_id=own)

    check_pending()
    sent = registry.pending_retitle(bvid=str(value["bvid"]), candidate_id=str(value["candidate_id"])) if own else None
    if own and sent is None:
        terminal = registry.retitle_terminal(own)
        if terminal is None:
            raise Mismatch("never-sent", f"账本里没有 {own} 的改题发送记录")
        if terminal["event"] == registry.RETITLE_NOT_APPLIED:
            raise Mismatch("closed-not-applied", f"{own} 已由 {terminal.get('confirmed_by')} 确认编辑未生效")
    if out.is_file():           # written before: done when the row binds it (a stop between the two is finished below)
        done = read_json(out, "元数据修订完成回执")
        row = _row(bvid=value["bvid"], cid=None)
        if done.get("plan", {}).get("plan_id") == value["plan_id"] \
                and same_binding(row["publication_reconciliation"]["authority"], bind(out)):
            if sent is not None:
                with registry.locked():
                    _close_verified(value, str(own))
            return done
    rows = _journal(journal, value["plan_id"])
    if own is None and (_last(rows, "edited") is None or not _last(rows, "live")):
        raise Refused(GATE, "这个计划还没有在线上生效（metadata-run 还没答 0）：不写完成回执")
    view, tags = _read_live(value["bvid"])
    if wrong := _shows(view, tags, value):
        if sent is not None:
            raise Mismatch(_mismatch_kind(view, value, sent), f"{value['bvid']} 的公开页读回与计划不符：{'；'.join(wrong)}：不结案")
        raise Refused(FAILED, f"{value['bvid']} 的公开页读回与计划不符：{'；'.join(wrong)}：不写完成回执、不改登记")
    assert view is not None
    if sent is not None and (_last(rows, "edited") is None or not _last(rows, "live")):
        _note(journal, value["plan_id"], "edited", recovered=True)
        _note(journal, value["plan_id"], "live", cid=view.get("cid"))
    receipt: dict[str, Any] = {
        "schema_version": COMPLETED, "status": "VERIFIED_FRESH_LIVE", "rc": 0, "bvid": value["bvid"], "aid": view.get("aid"),
        "candidate_id": value["candidate_id"], "recording_date": value["recording_date"],
        "unchanged_cid": value["before"]["public"]["cid"],
        "plan": {"path": str(plan_path.absolute()), "sha256": sha256(plan_path), "plan_id": value["plan_id"]},
        "previous": value["registry_row"]["authority"], "authorization": value["authorization"],
        "target": value["target"], "before": value["before"],
        "live_snapshot": {"public": {"cid": view.get("cid"), "title": view.get("title"), "desc": view.get("desc"),
                                     "tags": tags}},
        "verified_at": now()}
    if "retitle_copyright" in value:
        receipt["live_snapshot"]["public"]["copyright"] = view.get("copyright")
    with registry.locked():
        check_pending()
        if sent is not None:        # the state may have moved since it was read above: closed by a person, or verified
            terminal = registry.retitle_terminal(str(own))
            if registry.pending_retitle_by_plan(str(own)) is None:
                if terminal is not None and terminal["event"] == registry.RETITLE_VERIFIED and out.is_file():
                    return read_json(out, "元数据修订完成回执")
                _close_verified(value, str(own))                       # raises: closed as not applied / no send recorded
        _still_bound(value)
        write_json(out, receipt)
        registry.rebind(value["bvid"], status=ROW_STATUS, receipt=bind(out), aid=int(view["aid"]),
                        cid=int(receipt["unchanged_cid"]), title=str(view.get("title")))
        if sent is not None:
            _close_verified(value, str(own))
    return receipt


def retitle_pending(*, bvid: str | None, cid: str | None, plan_id: str | None = None) -> str:
    """Read-only: `none`, or `pending <plan_id>` (the manuscript's retitle edit that was sent and is not concluded).  With
    `plan_id`, when nothing is pending for the manuscript, how the ledger holds that plan: `verified <id>`, `not-applied <id>`,
    or `unknown <id>` (no send row was ever written for it)."""
    row = registry.pending_retitle(bvid=bvid, candidate_id=cid)
    if row:
        return f"pending {row['plan_id']}"
    if plan_id is None:
        return "none"
    terminal = registry.retitle_terminal(plan_id)
    if terminal is None:
        return f"unknown {plan_id}"
    return f"{'verified' if terminal['event'] == registry.RETITLE_VERIFIED else 'not-applied'} {plan_id}"


def retitle_not_applied(*, plan_id: str, by: str, reason: str) -> None:
    """A person's conclusion that an unanswered retitle edit did not take effect: closes its row so the manuscript can be edited
    again (the next retitle is a new plan, run by a person)."""
    if not by.strip() or not reason.strip():
        raise Refused(REFUSED, "要写明谁确认、什么理由（--by / --reason）")
    with registry.locked():
        pending = registry.pending_retitle_by_plan(plan_id)
        if pending is None:
            raise Refused(GATE, f"账本里没有 {plan_id} 的未结案改题发送记录")
        registry.ledger_add(registry.RETITLE_NOT_APPLIED, plan_id=plan_id, bvid=pending["bvid"],
                            confirmed_by=by.strip(), reason=reason.strip())
