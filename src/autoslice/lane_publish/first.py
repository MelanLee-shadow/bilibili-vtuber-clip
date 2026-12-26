"""A first publication: one new BV for one sealed package, never two.

Under the host's lock: refused when the registry already has the package; the ledger records `dispatched` before biliup runs and
`posted` with the BV it got, so a run after a crash resumes from the BV instead of posting again (a `dispatched` without a BV
is refused: whether it reached Bilibili has to be looked at, not guessed).  The BV is posted with the manifest's
`publish_policy`, which has to be the rule's when it is sent (a manifest made under an earlier rule is refused before anything is
sent: STALE_POLICY, step 10 makes it again).  Then: wait until the public page shows it, check that it is of the declared type
the manifest posted it with (`declared_type_problems`, against the manifest and not against today's rule, so a BV sent before a
rule change and still in review is checked for what it was sent as; an archive that is not goes no further, and no other new
BV is posted until the ledger says it was looked at: `declared_type_cleared`), add it to
the channel's collection, check it (one part named as the title, the title), write the receipt `<manifest>.uploaded.json`
(`new-bv-publication-reconciliation-authority.v1`, VERIFIED_PUBLIC, which the lane's receipt chain starts from) and the
registry row that binds it."""

from __future__ import annotations

import datetime as dt
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import bili, cover_rotation, manifest, registry
from .common import (FAILED, GATE, NOT_PUBLIC, QUOTA, REFUSED, Config, Publish, Refused, archive_policy_problem, base, bind, now,
                     read_json, sha256, write_json)
from .authority import FIRST_SCHEMA
from src.autoslice.net.bilibili_member_api import QUOTA_FREQUENCY_CODE
from src.autoslice.upload_description import foreign_urls, without_source_line

SLEEP = time.sleep
CLOCK = time.monotonic          # a test replaces these two


@dataclass(frozen=True)
class Quota:
    max_posts: int
    window_s: int
    block_s: int
    min_gap_s: int

    @classmethod
    def load(cls) -> Quota:
        from src.autoslice.manual_lane.lane_rules import rules

        try:
            doc = rules("upload")["quota"]
            values = [doc[key] for key in ("max_posts", "window_s", "block_s", "min_gap_s")]
        except (KeyError, TypeError) as exc:
            raise Refused(REFUSED, f"lane_rules.json upload.quota 不完整：{exc}") from exc
        if any(type(value) is not int or value <= 0 for value in values):
            raise Refused(REFUSED, f"lane_rules.json upload.quota 的上限和秒数须为正整数：{values!r}")
        return cls(*values)


def _row_epoch(value: Any) -> int:
    """Parse common.now()'s UTC format; an unreadable relevant row cannot establish permission to post."""
    try:
        return int(dt.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc).timestamp())
    except (TypeError, ValueError, OverflowError) as exc:
        raise Refused(GATE, f"投稿账本的时间无法确认：{value!r}；查清前不投新稿") from exc


def _require_quota(rows: list[dict[str, Any]], limits: Quota, epoch: float) -> None:
    """Refuse until the post-count window, the gap since the last first publication and the 21566 block have all expired."""
    posts, rejections, last_post = [], [], None
    for row in rows:
        if row.get("event") == "posted":
            at = _row_epoch(row.get("at"))
            last_post = at if last_post is None else max(last_post, at)
            if at + limits.window_s + 1 > epoch:
                posts.append(at)
        elif row.get("event") == "not_posted" and row.get("quota"):
            at = _row_epoch(row.get("at"))
            if at + limits.block_s + 1 > epoch:
                rejections.append(at)
    # Use the older entry's actual ledger path, parser and 21566 row format.
    legacy_path = base() / registry.LEGACY_LEDGER
    old_rows, problems = registry.read_ledger(legacy_path)
    if problems:
        raise Refused(GATE, f"旧投稿账本无法确认：{'；'.join(problems)}")
    for row in old_rows:
        if row.get("event") != "UPLOAD_ATTEMPT_FINISHED" or row.get("quota_frequency_code") != 21566:
            continue
        at = registry.parse_ledger_time(row.get("at"))
        if at is None:
            raise Refused(GATE, "旧投稿账本的 21566 时间无法确认：查清前不投新稿")
        if at + limits.block_s + 1 > epoch:
            rejections.append(int(at))
    stops = []
    if len(posts) >= limits.max_posts:
        # If already over the limit, wait for enough posts to leave, not just the first one.
        until = sorted(posts)[len(posts) - limits.max_posts] + limits.window_s + 1
        stops.append((until, f"本地账本的滚动窗口内已有 {len(posts)} 条首发，上限 {limits.max_posts}"))
    if last_post is not None and last_post + limits.min_gap_s + 1 > epoch:
        stops.append((last_post + limits.min_gap_s + 1, f"本地账本里上一条首发在 {int(epoch - last_post)} 秒前，"
                                                         f"两条首发至少隔 {limits.min_gap_s} 秒"))
    if rejections:
        stops.append((max(rejections) + limits.block_s + 1, "B 站以 21566 投稿过于频繁拒绝过首发"))
    if stops:
        until = max(stop[0] for stop in stops)
        raise Refused(QUOTA, f"REFUSE: {'；'.join(stop[1] for stop in stops)}；until {until}")


def receipt_path(manifest_path: Path) -> Path:
    return manifest_path.with_name(manifest_path.name + ".uploaded.json")


def wait_public(bvid: str, *, wait_s: float, poll_s: float) -> dict[str, Any] | None:
    deadline = CLOCK() + wait_s
    while True:
        view = bili.public_view(bvid)
        if view and view.get("cid"):
            return view
        if CLOCK() >= deadline:
            return None
        SLEEP(poll_s)


def declared_type_problems(view: dict[str, Any], copyright: int) -> list[str]:
    """Why the public page does not show the declared type the BV was posted with ([] when it does): `copyright` is the
    manifest's value and `rights.no_reprint` is 0.  The submission asks for `copyright` 3 (no declared type); should Bilibili store 1 instead,
    the archive would claim to be the uploader's own work and forbid reposting, which the web editor cannot take back.  This
    read-back is the only place that is seen, so a field the page does not give is a problem too, never taken as right."""
    rights = view.get("rights")
    no_reprint = rights.get("no_reprint") if isinstance(rights, dict) else None
    found = []
    if type(view.get("copyright")) is not int or view["copyright"] != copyright:
        found.append(f"线上投稿类型 copyright={view.get('copyright')!r}（投的是 {copyright}）")
    if type(no_reprint) is not int or no_reprint != 0:
        found.append(f"线上 rights.no_reprint={no_reprint!r}（应为 0：不声称自制）")
    return found


TYPE_MISMATCH, TYPE_CLEARED = "declared_type_mismatch", "declared_type_cleared"
STALE_POLICY = "清单的投稿类型不是现行规则"       # step10_run reads these words: it makes the manifest again
STALE_DESCRIPTION = "清单的简介不是现行规则"       # likewise: a manifest made before the description lost its outside links


def manifest_policy(doc: dict[str, Any]) -> dict[str, Any]:
    """The manifest's `publish_policy`: what its BV is (to be) posted with."""
    policy = doc.get("publish_policy")
    if problem := archive_policy_problem(policy):
        raise Refused(REFUSED, f"上传清单的 publish_policy 不成立：{problem}")
    return dict(policy)


def _type_stop() -> dict[str, Any] | None:
    """The ledger row of an archive that went online with another declared type than the rule's and has not been looked at
    since (no `declared_type_cleared` row after it, written by hand like `not_posted`); None when there is none.  While it
    stands no new BV is posted: what happened to one submission would happen to the next."""
    rows = [r for r in registry.ledger_rows() if r.get("event") in (TYPE_MISMATCH, TYPE_CLEARED)]
    return rows[-1] if rows and rows[-1]["event"] == TYPE_MISMATCH else None


def _mismatch(event: str, bvid: str, digest: str, view: dict[str, Any], problems: list[str]) -> Refused:
    """The archive is public and is not what the manifest and the rule say: the ledger keeps what the page showed, and
    nothing is registered."""
    rights = view.get("rights")
    registry.ledger_add(event, manifest_sha256=digest, bvid=bvid, problems=problems,
                        public={"title": view.get("title"), "copyright": view.get("copyright"),
                                "no_reprint": rights.get("no_reprint") if isinstance(rights, dict) else None})
    return Refused(FAILED, f"{bvid} 已公开，但与清单不符（{'；'.join(problems)}）：没有登记，查清后再处理")


def _post(config: Config, doc: dict[str, Any], policy: dict[str, Any], manifest_path: Path, digest: str,
          limits: Quota) -> str:
    registry.ledger_add("dispatched", manifest=str(manifest_path), manifest_sha256=digest, candidate_id=doc["candidate_id"],
                        publish_policy=policy)
    log = manifest_path.parent / "biliup-upload.log"
    rc, bvid, rejection = bili.upload(config, video=Path(doc["video"]["path"]), cover=Path(doc["cover"]["path"]), title=doc["title"],
                                      tags=list(doc["tags"]), desc=without_source_line(doc["description"]), policy=policy, log=log)
    if bvid is None:
        if rejection is None:
            raise Refused(FAILED, f"biliup 返回 {rc}，没有拿到 BV，投稿结果不明：先到创作中心查清是否已有稿件；{log}")
        is_quota = rejection == QUOTA_FREQUENCY_CODE
        at = now()
        registry.ledger_add("not_posted", at=at, manifest_sha256=digest, rc=rc, quota=is_quota)
        if is_quota:
            until = _row_epoch(at) + limits.block_s + 1
            raise Refused(QUOTA, f"REFUSE: B 站以 21566 投稿过于频繁拒绝；biliup 返回 {rc}，没有投出：{log}；until {until}")
        raise Refused(FAILED, f"biliup 返回 {rc}，B 站以 {rejection} 拒绝投稿（没有投出）：{log}")
    registry.ledger_add("posted", manifest_sha256=digest, bvid=bvid, rc=rc)
    return bvid


@dataclass(frozen=True)
class Preflight:
    config: Config
    timing: Publish
    doc: dict[str, Any]
    policy: dict[str, Any]
    digest: str
    bvid: str | None = None
    limits: Quota | None = None
    receipt: dict[str, Any] | None = None


def _preflight(manifest_path: Path, *, expect_sha256: str | None = None) -> Preflight:
    """All gates before a first request, in upload order; this function only reads."""
    config, timing = Config.load(), Publish.load()
    done = receipt_path(manifest_path)
    if done.is_file():
        receipt = read_json(done, "首发回执")
        if receipt.get("status") == "VERIFIED_PUBLIC":
            return Preflight(config, timing, {}, {}, "", receipt=receipt)
    doc = manifest.load_checked(manifest_path, expect_sha256=expect_sha256)
    if "recovery_publication_authority" in doc:
        raise Refused(REFUSED, "这是修订包的清单：已发布稿件的修订走 repair-plan / cover-repair-plan，不投新稿")
    digest, policy = expect_sha256 if expect_sha256 is not None else sha256(manifest_path), manifest_policy(doc)
    entries, rows = registry.load()["entries"], registry.ledger_rows()
    if registry.rows_for(entries, candidate_id=doc["candidate_id"]):
        raise Refused(GATE, f"出版登记里 {doc['candidate_id']} 已经发布过：不投第二个 BV（要改就做后继片走同稿件修订）")
    if held := registry.held_for(entries, candidate_id=doc["candidate_id"]):
        raise Refused(GATE, f"出版登记里 {doc['candidate_id']} 有搁置待审的记录（{registry.HOLD}：{held[0].get('note') or '无备注'}）："
                            "放行前不投")

    # A candidate remains the same clip even when a newly made manifest has a different hash.
    candidate_hashes = {r.get("manifest_sha256") for r in rows
                        if r.get("event") == "dispatched" and r.get("candidate_id") == doc["candidate_id"]}
    posted = [r for r in rows if r.get("event") == "posted" and r.get("manifest_sha256") in candidate_hashes
              and r.get("manifest_sha256") != digest and r.get("bvid")]
    if posted:
        raise Refused(GATE, f"这条片已投出 {posted[-1]['bvid']}：不要再投新稿，修改请走同稿件修订")
    pending: dict[str, dict[str, Any]] = {}
    for row in rows:
        key, event = row.get("manifest_sha256"), row.get("event")
        if not isinstance(key, str) or (key != digest and key not in candidate_hashes):
            continue
        if event == "dispatched":
            pending[key] = row
        elif event == "not_posted" or (event == "posted" and row.get("bvid")):
            pending.pop(key, None)
    if pending:
        last = next(reversed(pending.values()))
        raise Refused(GATE, f"上一次上传在 {last.get('at')} 发出、账本里没有 BV：先查清创作中心是否已有这条稿件；"
                      "确认没有投出，在账本里记一行 not_posted 再重试；已有稿件请走同稿件修订")
    mine = [r for r in rows if r.get("manifest_sha256") == digest and r.get("event") == "posted" and r.get("bvid")]
    if mine:
        return Preflight(config, timing, doc, policy, digest, bvid=str(mine[-1]["bvid"]))
    if held := _type_stop():
        raise Refused(GATE, f"{held.get('bvid')} 在 {held.get('at')} 投出后，线上的投稿类型不是规则值"
                      f"（{'；'.join(held.get('problems') or [])}）：查清之前不再投新稿。处理完那条稿件，"
                      f"在账本里记一行 {TYPE_CLEARED} 再投")
    if policy != timing.archive_policy():
        raise Refused(GATE, f"{STALE_POLICY}：清单写的是 {policy}，现行规则 lane_rules.json upload.publish 是 "
                      f"{timing.archive_policy()}；没有投出。按现行规则重做清单（make-manifest）再投")
    if foreign := foreign_urls(doc["description"]):
        raise Refused(GATE, f"{STALE_DESCRIPTION}：简介里有站外网址 {'、'.join(foreign)}；没有投出。按现行规则重做清单（make-manifest）再投")
    # The wait comes before the cover check: a clip held back for the quota is judged against the clip that is then the last
    # one published, which is only known when its turn comes (the same preflight runs again under the lock before it is sent).
    limits = Quota.load()
    _require_quota(rows, limits, time.time())
    cover_rotation.check(manifest_path, doc, rows, entries)
    return Preflight(config, timing, doc, policy, digest, limits=limits)


def check_quota(manifest_path: Path) -> str | None:
    """Read-only replay of the same gates as upload, including the account quota last."""
    ready = _preflight(manifest_path.absolute())
    if ready.receipt is not None:
        bvid = ready.receipt.get("bvid")
        if not isinstance(bvid, str) or not bvid:
            raise Refused(GATE, "首发成功回执缺少 BV，不能判断是否可首发")
        return bvid
    return ready.bvid


def upload(manifest_path: Path, *, expect_sha256: str | None = None) -> dict[str, Any]:
    manifest_path = manifest_path.absolute()
    done = receipt_path(manifest_path)
    if done.is_file():
        receipt = read_json(done, "首发回执")
        if receipt.get("status") == "VERIFIED_PUBLIC":
            return receipt
    # Check the runtime before opening the upload lock, which would otherwise create a missing root.
    Config.load()
    with registry.first_upload_locked():
        ready = _preflight(manifest_path, expect_sha256=expect_sha256)
        if ready.receipt is not None:
            return ready.receipt
        config, timing, doc, policy, digest = ready.config, ready.timing, ready.doc, ready.policy, ready.digest
        if ready.bvid is not None:
            bvid = ready.bvid
        else:
            assert ready.limits is not None
            bvid = _post(config, doc, policy, manifest_path, digest, ready.limits)
        view = wait_public(bvid, wait_s=timing.public_wait_s, poll_s=timing.public_poll_s)
        if view is None:
            raise Refused(NOT_PUBLIC, f"{bvid} 已投出，{timing.public_wait_s:g} 秒内还没有公开（多半在审核）：稍后再跑同一条 upload，"
                          "它从这个 BV 接着核对，不会再投一次")
        if wrong_type := declared_type_problems(view, policy["copyright"]):    # before anything more is done to this archive
            raise _mismatch(TYPE_MISMATCH, bvid, digest, view, wrong_type)
        season = doc["season"]
        bili.SESSION(config).season_episode_add(int(season["section_id"]), aid=int(view["aid"]), cid=int(view["cid"]),
                                                title=doc["title"])
        pages = view.get("pages") or []
        problems = [p for p in (
            None if view.get("title") == doc["title"] else f"线上标题「{view.get('title')}」",
            None if len(pages) == 1 else f"分 P 数 {len(pages)}",
            None if pages and pages[0].get("part") == doc["title"] else f"分 P 名「{pages[0].get('part') if pages else None}」") if p]
        if problems:
            raise _mismatch("public_mismatch", bvid, digest, view, problems)
        tags = bili.public_tags(bvid)
        receipt = {
            "schema_version": FIRST_SCHEMA, "status": "VERIFIED_PUBLIC", "bvid": bvid, "aid": int(view["aid"]),
            "cid": int(view["cid"]), "candidate_id": doc["candidate_id"], "recording_date": doc["recording_date"],
            "title": doc["title"], "evidence": {"manifest": bind(manifest_path)}, "season": season,
            "public": {"title": view.get("title"), "pages": len(pages), "tags": tags, "copyright": view["copyright"],
                       "no_reprint": view["rights"]["no_reprint"]},
            "notes": [] if set(doc["tags"]) <= set(tags) else [f"线上标签少了：{sorted(set(doc['tags']) - set(tags))}"],
            "verified_at": now()}
        write_json(done, receipt)
        registry.add_published(candidate_id=doc["candidate_id"], recording_date=doc["recording_date"], bvid=bvid,
                               aid=receipt["aid"], cid=receipt["cid"], title=doc["title"], authority=bind(done))
        registry.ledger_add("published", manifest_sha256=digest, bvid=bvid)
    return receipt
