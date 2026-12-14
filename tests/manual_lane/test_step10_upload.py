"""Step 10 puts a sealed package online by the upload tool, in the order and with the arguments the nine-clip hand run used
(; reports/publication-evidence-20261111/).  The remote below plays the upload tool: each script is answered by
name with a return code and the files the tool writes (the output shapes are those of the real logs in that directory).
Nothing reaches ssh, Bilibili or the real upload tool; the registry and the public part list are stubs."""

from __future__ import annotations

import hashlib
import json
import shlex
from pathlib import Path

import pytest
from fakes import FakeCpa, FakeRemote, make_ctx, root_commands, rules_with
from test_package_used_online import _attestation
from test_published_revision import _closure
from test_receipt_chain import Repairs, _bind

from src.autoslice.manual_lane import package_guards, redo, title_history
from src.autoslice.manual_lane import stage_package as sp
from src.autoslice.manual_lane import step10_readback, step10_run
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.layout import layout
from src.autoslice.manual_lane.runner import Step, StepOutcome, run_clip
from src.autoslice.manual_lane.stages import STEPS
from src.autoslice.manual_lane.state import StateError
from tests.first_publication_fixture import _new_bv_fixture, _reconcile_new
from tests.first_publication_fixture import first_publication_registries  # noqa: F401  (the fixture)

TITLE = "【李豆沙】测试标题"
QUOTE_FIRST, QUOTE_REVISION = "首发授权原话", "换源授权原话"       # the standing rules' words (an unattended run's)
HAND_QUOTE = "可以传，你检查过就能传"                              # the words a hand run was given with --quote
RULES = {"authorization": {"authorized_by": "维护者", "first_publication": {"quote": QUOTE_FIRST, "rule_date": "2026-11-11"},
                           "revision": {"quote": QUOTE_REVISION, "rule_date": "2026-11-11"}},
         "wait": {"poll_interval_s": 7, "max_polls": 3},
         "quota": {"max_posts": 10, "window_s": 86400, "block_s": 3600, "retry_after_s": 3600}}
BASE = layout().autoslice_base
VIDEO_BYTES, COVER_BYTES = b"new video", b"new cover"
sha = lambda data: hashlib.sha256(data).hexdigest()


class Host:
    """The media host as step 10 sees it: answers each `s10-*` script like the tool would and keeps what it was asked."""

    def __init__(self, ctx, route, *, run_rcs=(0,), upload_rcs=(0,), audit_passed=True, plan_title=TITLE, status_rc=6, bvid="BV1old"):
        self.ctx, self.route, self.out, self.bvid = ctx, route, ctx.clip_dir / "upload", bvid
        self.after_upload = None
        self.recheck = {"decision": "UNKNOWN", "block_upload": False, "videos": []}   # the duplicate checker's receipt
        self.run_rcs, self.upload_rcs, self.audit_passed, self.plan_title, self.status_rc = list(run_rcs), list(upload_rcs), audit_passed, plan_title, status_rc
        self.calls: list[tuple[str, str, list[str]]] = []      # (script name, tool subcommand, its arguments)
        self.quota_words = "REFUSE: account quota code 21566 blocks every candidate until 9999999999.0"
        self.quota_until = None
        self.posted_bvid: str | None = None
        self.busy_words = "REFUSE: shared upload/repair lock is busy: /opt/bilive/autoslice/upload.lock; retry after the active transaction finishes"
        self.stale_words = "清单的投稿类型不是现行规则：清单写的是 {'tid': 27, 'copyright': 2, 'source': 'https://live.bilibili.com/'}"
        self.remote = FakeRemote(on_script=self.on_script)

    @property
    def names(self) -> list[str]:
        return [n for n, _s, _a in self.calls]

    def args(self, name: str, nth: int = 0) -> list[str]:
        return [a for n, _s, a in self.calls if n == name][nth]

    def _write(self, path, text: str) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(text, encoding="utf-8")

    def _plan(self) -> dict:
        if self.route == "video":
            return {"bvid": self.bvid, "replacement": {"video": {"sha256": sha(VIDEO_BYTES)}, "cover": {"sha256": sha(COVER_BYTES)}},
                    "target_metadata": {"title": self.plan_title}, "before": {"public": {"cid": 111}}}
        return {"bvid": self.bvid, "replacement_cover": {"sha256": sha(COVER_BYTES)}, "unchanged_metadata": {"title": self.plan_title}, "unchanged_cid": 111}

    def on_script(self, name, body, remote):
        if name == "s10-duration":
            return RemoteResult(0, "79.472000\n", "")
        if not name.startswith("s10-"):
            return RemoteResult(0, "", "")
        tokens = shlex.split(root_commands(body)[0])
        k = next(i for i, t in enumerate(tokens) if t.startswith("scripts/") and t.endswith(".py"))
        end = next((i for i in range(k + 1, len(tokens)) if tokens[i] in (">", "2>")), len(tokens))
        tool, args = tokens[k], tokens[k + 1:end]
        sub = args[0] if tool.endswith(("lane_publish.py", "other_upload.py")) else "recheck" if tool.endswith("duplicate_clips.py") else "audit"
        self.calls.append((name, sub, args))
        out = lambda flag: args[args.index(flag) + 1]
        log = tokens[tokens.index(">") + 1] if ">" in tokens else None
        if name == "s10-audit":
            self._write(log, json.dumps({"passed": self.audit_passed, "blocking_issue_count": 0 if self.audit_passed else 1,
                                         "issues": [] if self.audit_passed else ["字幕有问题"]}))
            return RemoteResult(0 if self.audit_passed else 1, "", "")
        if name == "s10-recheck":
            self._write(out("--output"), json.dumps({"complete": True, "oldest_compared_epoch": step10_run._epoch(), **self.recheck}))
            return RemoteResult(3 if self.recheck["block_upload"] else 0, "", "")
        if name == "s10-quota":
            if self.quota_until is not None and step10_run._epoch() < self.quota_until:
                return RemoteResult(8, "", f"account blocked until {self.quota_until}")
            return RemoteResult(0, f"posted {self.posted_bvid}" if self.posted_bvid else "available", "")
        if name == "s10-mk":
            self._write(out("--out"), "{}")
        if name == "s10-plan-dry":
            self._write(log, json.dumps(self._plan()))
        if name == "s10-plan":
            self._write(out("--out"), json.dumps(self._plan()))
        if name == "s10-verify-live":
            done = {"status": "VERIFIED_FRESH_LIVE", **({"new_cid": 222} if self.route == "video" else {"unchanged_cid": 111})}
            self._write(out("--out"), json.dumps(done))
        if name == "s10-status":
            return RemoteResult(self.status_rc, "", "")
        if name == "s10-run":
            rc = self.run_rcs.pop(0) if self.run_rcs else 0
            self._write(log, f"run answered {rc}")
            return RemoteResult(rc, "", "")
        if name == "s10-upload":
            rc = self.upload_rcs.pop(0) if self.upload_rcs else 0
            self._write(log, self.quota_words if rc == 8 else self.busy_words if rc == 4 else self.stale_words if rc == 3
                        else f"upload answered {rc}")
            if rc == 8:
                import re

                until = re.search(r"until (\d+(?:\.\d+)?)", self.quota_words)
                self.quota_until = float(until.group(1)) if until else None
            if rc == 7:
                self.posted_bvid = "BV1test00001"
            if rc == 0:
                self._write(f"{out_manifest(self.out)}.uploaded.json", json.dumps({"status": "VERIFIED_PUBLIC", "bvid": "BV1new", "aid": 5, "cid": 333}))
                if self.after_upload:
                    self.after_upload()                           # what the tool's reconciliation does to the registry
            return RemoteResult(rc, "", "")
        return RemoteResult(0, "", "")


def out_manifest(out: Path) -> str:
    return str(out / "authorized-upload-manifest.json")


class World:
    def __init__(self, tmp_path, monkeypatch, *, route: str, predecessor: str | None = None, cid: str | None = None, real=None,
                 bvid: str = "BV1old", **host):
        self.tmp_path, self.monkeypatch, self.route = tmp_path, monkeypatch, route
        tmp_path.mkdir(parents=True, exist_ok=True)
        rules_with(tmp_path, monkeypatch, upload=RULES)
        if real is None:
            self.ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
        else:       # the media host's conditions: the clip's directory is its remote one (RealMediaHost)
            self.ctx = make_ctx(real.task, remote=real.remote, cpa=FakeCpa([]), remote_dir=str(real.task / "clips" / "clip"))
        self.ctx.upload_quote = HAND_QUOTE      # a hand run (run_clip sets it from --quote); an unattended test sets ctx.unattended
        self.ctx.state.data["clip"]["cid"] = cid or ("clip" if route == "first" else "clip_r2")
        self.host = Host(self.ctx, route, bvid=bvid, **host)
        if real is None:
            self.ctx.adapters.remote = self.host.remote
        else:
            real.script(self.host.on_script)
        self.package = sp.package_dir(self.ctx)
        fm = self.package.name
        self.package.mkdir(parents=True)
        for suffix, data in ((".mp4", VIDEO_BYTES), (".cover.png", COVER_BYTES), (".finished-media-review.json", b"{}")):
            (self.package / f"{fm}{suffix}").write_bytes(data)
        (self.package / f"{fm}.title.txt").write_text(TITLE + "\n", encoding="utf-8")
        (self.package / f"{fm}.record.json").write_text(json.dumps({"upload_tags": {"final_tags": ["甲", "乙"]}}), encoding="utf-8")
        (self.package / "review_manifest.json").write_text('{"seal": 1}', encoding="utf-8")
        (self.package / f"{fm}.srt").write_text("1\n00:00:00,000 --> 00:00:02,000\n一句\n", encoding="utf-8")
        dedup = self.ctx.clip_dir / "dedup"
        dedup.mkdir(parents=True, exist_ok=True)
        (dedup / "package.json").write_text(json.dumps({
            "candidate_id": "clip", "recording_date": "2026-10-24", "participants": [["主播"]], "duration_seconds": 79.5,
            "source_intervals": [{"recording": "r.flv", "start_seconds": 0, "end_seconds": 79.5}], "srt": "window.srt",
            "own_uploader_mids": [], "subtitle_stage": "source_preview"}), encoding="utf-8")
        self.ctx.state.record("review", ok=True, reason="", products={}, cpa=[], note="")
        choose = self.ctx.clip_dir / "cover/cand/choose.json"
        choose.parent.mkdir(parents=True)
        choose.write_text(json.dumps({"material_flag": None}), encoding="utf-8")
        if route != "first":
            predecessor_doc = {"path": predecessor, "new_cid": 9, "authority_equal": True} if predecessor else None
            (self.ctx.clip_dir / "revision.json").write_text(json.dumps({
                "schema_version": "published-revision.v1", "manuscript": "clip", "bvid": bvid, "predecessor_completed": predecessor_doc,
                "revision": {"video_sha256": sha(VIDEO_BYTES), "cover_sha256": "sha256:" + sha(COVER_BYTES)},
                "changed": {"video": route == "video", "cover": route in ("video", "cover")}, "flags": []}), encoding="utf-8")
        self.published = route != "first"
        self.part = {"cid": {"first": 333, "video": 222, "cover": 111}[route], "page": 1, "part": TITLE, "duration": 80}
        self.parts = [self.part]
        self.protected = True
        self.fetched: list[str] = []
        if real is None:
            monkeypatch.setattr(title_history, "published_status", lambda ctx, manuscript: self.published)
            monkeypatch.setattr(title_history, "published_row", lambda ctx, manuscript: {
                "status": "published", "bvid": "BV1new" if route == "first" else bvid, "recording_date": "2026-10-24",
                "reconciliation_status": "VERIFIED_PUBLIC"})
            monkeypatch.setattr(package_guards, "protected", lambda ctx, package: (
                StepOutcome(False, reason="PUBLISHED_PACKAGE_PROTECTED", note="used online") if self.protected else None))
        monkeypatch.setattr(step10_readback, "FETCH", self._fetch)
        self.sleeps: list[float] = []
        monkeypatch.setattr(step10_run, "_sleep", self.sleeps.append)

    def _fetch(self, url: str) -> bytes:
        self.fetched.append(url)
        return json.dumps({"code": 0, "data": self.parts}).encode()

    def run(self) -> StepOutcome:
        return sp.step10_upload(self.ctx)

    @property
    def out(self) -> Path:
        return self.ctx.clip_dir / "upload"

    def online(self) -> dict:
        return json.loads((self.out / "online.json").read_text(encoding="utf-8"))


def arg(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


# ----- the four roads ----------------------------------------------------------------------------------------------------
def test_a_first_publication_runs_audit_manifest_verify_upload_and_reads_back(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first")
    out = w.run()
    assert out.ok, out.note
    assert w.host.names == ["s10-audit", "s10-mk", "s10-verify", "s10-quota", "s10-recheck", "s10-upload"]
    manifest = str(w.out / "authorized-upload-manifest.json")
    mk = w.host.args("s10-mk")
    assert mk == ["make-manifest", "--video", str(w.package / f"{w.package.name}.mp4"), "--cover", str(w.package / f"{w.package.name}.cover.png"),
                  "--package-audit", str(w.out / "package_audit.json"), "--title", TITLE, "--tags", "甲,乙",
                  "--authorized-by", "维护者", "--quote", HAND_QUOTE, "--out", manifest]
    assert w.host.args("s10-verify") == ["verify", "--manifest", manifest, "--expect-sha256", sha(Path(manifest).read_bytes())]
    assert w.host.args("s10-upload") == ["upload", "--manifest", manifest, "--expect-sha256", sha(Path(manifest).read_bytes())]
    assert w.host.args("s10-audit") == ["audit", str(w.package), "--json"]      # the lane's own audit (lane_publish.py audit)
    online = w.online()
    assert online["route"] == "first_publication" and online["bvid"] == "BV1new" and online["problems"] == []
    assert online["authorization"] == {"by": "维护者", "quote": HAND_QUOTE, "rule_date": None, "source": "run --upload --quote"}
    assert w.fetched == ["https://api.bilibili.com/x/player/pagelist?bvid=BV1new"]
    assert out.products == {"online": str(w.out / "online.json")} and any("upload" in line and "返回码 0" in line for line in out.process)


def test_the_note_of_an_upload_carries_the_unattended_upload_count_with_this_clip_in_it(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import review_streak

    w = World(tmp_path, monkeypatch, route="first")
    w.ctx.state.data["clip"]["recording_date"] = "2099-01-01"            # the clip's own step 10 is not marked done yet
    out = w.run()
    assert out.ok and "连续无改场次 1/10" in out.note, out.note
    kept = json.loads((w.ctx.state.path.parent.parent / review_streak.STREAK_FILE).read_text(encoding="utf-8"))
    assert kept["days"][-1] == {"day": "2099-01-01", "clips": 1, "revisions": [], "before_upload": 0, "after_publish": 0,
                                "clean": True, "unrecorded": False}


@pytest.mark.parametrize("predecessor", [None, "/p/same-bv-repair-completed.json"])
def test_a_video_replacement_follows_the_hand_run_with_the_live_tags_kept(tmp_path, monkeypatch, predecessor):
    w = World(tmp_path, monkeypatch, route="video", predecessor=predecessor)
    out = w.run()
    assert out.ok, out.note
    assert w.host.names == ["s10-audit", "s10-mk", "s10-verify", "s10-plan-dry", "s10-plan", "s10-status", "s10-run-dry", "s10-run", "s10-verify-live"]
    fm = w.package.name
    manifest, plan, journal = str(w.out / "replace-manifest.json"), str(w.out / "same-bv-repair-plan.json"), f"{BASE}/reports/same_bv_repair_ledger.jsonl"
    assert w.host.args("s10-mk") == ["make-manifest", "--video", str(w.package / f"{fm}.mp4"), "--cover", str(w.package / f"{fm}.cover.png"),
                                     "--package-audit", str(w.package / "package_audit.json"), "--title", TITLE,
                                     "--final-human-review", str(w.package / f"{fm}.finished-media-review.json"),
                                     "--authorized-by", "维护者", "--quote", HAND_QUOTE, "--out", manifest]
    tail = ["--predecessor-completed", predecessor] if predecessor else []
    head = ["repair-plan", "--manifest", manifest, "--bvid", "BV1old", "--out", plan, "--journal", journal, "--preserve-existing-tags", *tail]
    assert w.host.args("s10-plan-dry") == [*head, "--dry-run"] and w.host.args("s10-plan") == head
    assert w.host.args("s10-status") == ["repair-status", "--plan", plan, "--journal", journal]
    assert w.host.args("s10-run-dry") == ["repair-run", "--plan", plan, "--journal", journal, "--dry-run"]
    assert w.host.args("s10-run") == ["repair-run", "--plan", plan, "--journal", journal]
    assert w.host.args("s10-verify-live") == ["repair-verify-live", "--plan", plan, "--journal", journal, "--out", str(w.out / "same-bv-repair-completed.json")]
    assert (w.package / "package_audit.json").is_file()                     # the revision audit is kept in the package, as the hand run did
    online = w.online()
    assert online["readback"]["cid_before"] == 111 and online["readback"]["cid_expected"] == 222
    assert set(online["artifacts"]) >= {"manifest", "plan", "completed", "revision", "package_audit"}


@pytest.mark.parametrize("predecessor", [None, "/p/same-bv-repair-completed.json"])
def test_a_cover_replacement_uses_the_cover_subcommands_and_no_tags_flag(tmp_path, monkeypatch, predecessor):
    w = World(tmp_path, monkeypatch, route="cover", predecessor=predecessor)
    assert w.run().ok
    manifest, plan, journal = str(w.out / "cover-manifest.json"), str(w.out / "same-bv-cover-repair-plan.json"), f"{BASE}/reports/same_bv_cover_repair_ledger.jsonl"
    tail = ["--predecessor-completed", predecessor] if predecessor else []
    head = ["cover-repair-plan", "--manifest", manifest, "--bvid", "BV1old", "--out", plan, "--journal", journal, *tail]
    assert w.host.args("s10-plan-dry") == [*head, "--dry-run"] and w.host.args("s10-plan") == head
    assert w.host.args("s10-status") == ["cover-repair-status", "--plan", plan, "--journal", journal]
    assert w.host.args("s10-run") == ["cover-repair-run", "--plan", plan, "--journal", journal]
    assert w.host.args("s10-verify-live")[0] == "cover-repair-verify-live"
    assert "--out" in w.host.args("s10-mk") and arg(w.host.args("s10-mk"), "--quote") == HAND_QUOTE
    assert w.online()["authorization"]["quote"] == HAND_QUOTE and w.online()["authorization"]["source"] == "run --upload --quote"
    assert w.online()["readback"]["cid_before"] == w.online()["readback"]["cid_expected"] == 111


def test_neither_video_nor_cover_changed_is_complete_without_any_command(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="cover")
    doc = json.loads((w.ctx.clip_dir / "revision.json").read_text(encoding="utf-8"))
    doc["changed"] = {"video": False, "cover": False}
    (w.ctx.clip_dir / "revision.json").write_text(json.dumps(doc), encoding="utf-8")
    out = w.run()
    assert out.ok and "无需上线" in out.note and w.host.calls == [] and w.fetched == []
    assert w.online()["route"] == "none"


# ----- waiting ------------------------------------------------------------------------------------------------------------
def test_run_answering_6_is_polled_again_at_the_interval_without_a_new_plan(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="video", run_rcs=[6, 6, 0])
    assert w.run().ok
    assert w.host.names.count("s10-run") == 3 and w.host.names.count("s10-plan") == 1 and w.sleeps == [7, 7]
    assert len({tuple(w.host.args("s10-run", i)) for i in range(3)}) == 1               # the same command every time


def test_polls_used_up_stop_at_waiting_live_and_the_next_run_only_polls(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="video", run_rcs=[6, 6, 6])
    first = w.run()
    assert not first.ok and first.reason == "UPLOAD_WAITING_LIVE" and w.host.names.count("s10-run") == 3
    before = list(w.host.names)
    w.host.run_rcs = [0]
    second = w.run()
    assert second.ok, second.note
    assert w.host.names[len(before):] == ["s10-run", "s10-verify-live"]                 # no audit, manifest or plan again
    assert w.host.names.count("s10-plan") == 1 and w.host.names.count("s10-mk") == 1


def test_upload_progress_that_cannot_be_read_stops_the_step_instead_of_deciding_the_route_again(tmp_path, monkeypatch):
    """an unreadable upload_state.json was taken for "no progress", deciding the route again after a plan or
    an upload may have gone out (the BV1ZvWf6dEGZ kind of mistake)."""
    w = World(tmp_path, monkeypatch, route="video", run_rcs=[6, 6, 6])
    assert w.run().reason == "UPLOAD_WAITING_LIVE"
    (w.out / "upload_state.json").write_text('{"schema": ', encoding="utf-8")
    before = len(w.host.calls)
    out = w.run()
    assert not out.ok and out.reason == "INPUT_UNREADABLE" and "upload_state.json 读不到" in out.note
    assert w.host.calls[before:] == []                                              # no command at all


def test_run_answering_5_fails_with_the_tool_words_and_goes_no_further(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="cover", run_rcs=[5])
    out = w.run()
    assert not out.ok and out.reason == "UPLOAD_COMMAND_FAILED" and "返回码 5" in out.note and "run answered 5" in out.note
    assert w.host.names[-1] == "s10-run" and "s10-verify-live" not in w.host.names


def test_quota_refusal_waits_for_the_time_the_tool_gave_then_uploads(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[8, 0])
    clock = [1_000.0]
    monkeypatch.setattr(step10_run, "_epoch", lambda: clock[0])
    first = w.run()
    assert not first.ok and first.reason == "UPLOAD_WAITING_QUOTA" and "2286-11-20T17:46:39Z" in first.note
    count = len(w.host.calls)
    again = w.run()                                                                     # the recorded deadline has not arrived
    assert again.reason == "UPLOAD_WAITING_QUOTA" and w.host.names[count:] == []
    clock[0] = 9_999_999_999.5
    done = w.run()
    assert done.ok, done.note
    assert w.host.names == ["s10-audit", "s10-mk", "s10-verify", "s10-quota", "s10-recheck", "s10-upload",
                            "s10-quota", "s10-recheck", "s10-upload"]


def _quota_preflight_remote(w, *, until: float, clock: list[float]):
    original = w.host.remote.on_script

    def on_script(name, body, remote):
        if name != "s10-quota":
            return original(name, body, remote)
        tokens = shlex.split(root_commands(body)[0])
        script = next(i for i, token in enumerate(tokens) if token.endswith("scripts/lane_publish.py"))
        args = tokens[script + 1:]
        if ">" in args:
            args = args[:args.index(">")]
        w.host.calls.append((name, args[0], args))
        if w.host.posted_bvid:
            return RemoteResult(0, f"posted {w.host.posted_bvid}", "")
        return RemoteResult(8, "", f"account blocked until {until}") if clock[0] < until else RemoteResult(0, "available", "")

    w.host.remote.on_script = on_script


def test_quota_guard_step10_checks_account_before_recheck_and_retries_at_deadline(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first")
    clock = [1000.0]
    monkeypatch.setattr(step10_run, "_epoch", lambda: clock[0])
    _quota_preflight_remote(w, until=1500.0, clock=clock)
    blocked = w.run()
    assert blocked.reason == "UPLOAD_WAITING_QUOTA"
    assert w.host.args("s10-quota") == ["quota", "--manifest", out_manifest(w.out)]
    assert "s10-recheck" not in w.host.names and "s10-upload" not in w.host.names
    assert json.loads((w.out / "upload_state.json").read_text(encoding="utf-8"))["quota_retry_epoch"] == 1500.0
    clock[0] = 1500.0
    done = w.run()
    assert done.ok, done.note
    assert w.host.names.index("s10-quota") < w.host.names.index("s10-recheck") < w.host.names.index("s10-upload")


def test_human_first_publication_records_release_but_unattended_and_revisions_do_not(tmp_path, monkeypatch):
    human = World(tmp_path / "human", monkeypatch, route="first")
    clock = [1000.0]
    _quota_preflight_remote(human, until=1500.0, clock=clock)
    assert human.run().reason == "UPLOAD_WAITING_QUOTA"
    state = json.loads((human.out / "upload_state.json").read_text(encoding="utf-8"))
    release = state["human_release"]
    assert release["initiator"] == "human" and release["at"].endswith("Z")
    assert release["manifest_sha256"] == sha(Path(out_manifest(human.out)).read_bytes())

    automatic = World(tmp_path / "automatic", monkeypatch, route="first")
    automatic.ctx.unattended = True
    _quota_preflight_remote(automatic, until=1500.0, clock=clock)
    assert automatic.run().reason == "UPLOAD_WAITING_QUOTA"
    auto_state = json.loads((automatic.out / "upload_state.json").read_text(encoding="utf-8"))
    assert "human_release" not in auto_state

    revision = World(tmp_path / "revision", monkeypatch, route="video", run_rcs=[6, 6, 6])
    assert revision.run().reason == "UPLOAD_WAITING_LIVE"
    assert "human_release" not in json.loads((revision.out / "upload_state.json").read_text(encoding="utf-8"))


def test_released_continuation_stops_on_changed_manifest_and_manual_rerun_releases_it(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[8, 0])
    clock = [1000.0]
    monkeypatch.setattr(step10_run, "_epoch", lambda: clock[0])
    assert w.run().reason == "UPLOAD_WAITING_QUOTA"
    state_path = w.out / "upload_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    release = {"initiator": "human", "at": "2026-11-28T00:00:00Z",
               "manifest_sha256": sha(Path(out_manifest(w.out)).read_bytes())}
    state["human_release"] = release
    state_path.write_text(json.dumps(state), encoding="utf-8")
    Path(out_manifest(w.out)).write_text('{"title": "changed"}', encoding="utf-8")
    clock[0] = 10_000_000_000.0
    w.ctx.unattended = True
    w.ctx.continue_released = True
    before = len(w.host.calls)
    stopped = w.run()
    assert stopped.reason == "UPLOAD_RELEASE_STALE" and not stopped.ok
    assert "s10-upload" not in w.host.names[before:] and "s10-recheck" not in w.host.names[before:]
    assert json.loads(state_path.read_text(encoding="utf-8"))["human_release"] == release
    w.ctx.state.record("upload", ok=False, reason=stopped.reason, products={}, cpa=[], note=stopped.note)
    from src.autoslice.manual_lane import auto_run
    assert auto_run.released_pending(tmp_path) == []

    w.ctx.unattended = False
    w.ctx.continue_released = False
    before = len(w.host.calls)
    done = w.run()
    assert done.ok, done.note
    assert "s10-verify" in w.host.names[before:]
    renewed = json.loads(state_path.read_text(encoding="utf-8"))["human_release"]
    assert renewed["manifest_sha256"] == sha(Path(out_manifest(w.out)).read_bytes()) != release["manifest_sha256"]
    assert "s10-upload" in w.host.names[before:]


def test_released_continuation_rejects_changed_seal_without_erasing_release(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[8])
    assert w.run().reason == "UPLOAD_WAITING_QUOTA"
    state_path = w.out / "upload_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    release = {"initiator": "human", "at": "2026-11-28T00:00:00Z",
               "manifest_sha256": sha(Path(out_manifest(w.out)).read_bytes())}
    state["human_release"] = release
    state_path.write_text(json.dumps(state), encoding="utf-8")
    (w.package / "review_manifest.json").write_text('{"seal": 2}', encoding="utf-8")
    w.ctx.unattended = True
    w.ctx.continue_released = True
    before = len(w.host.calls)
    stopped = w.run()
    assert stopped.reason == "UPLOAD_RELEASE_STALE"
    assert "s10-upload" not in w.host.names[before:]
    assert json.loads(state_path.read_text(encoding="utf-8"))["human_release"] == release


def test_released_continuation_in_account_quota_wait_preserves_release_and_makes_no_platform_request(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first")
    clock = [1000.0]
    _quota_preflight_remote(w, until=1500.0, clock=clock)
    assert w.run().reason == "UPLOAD_WAITING_QUOTA"
    state_path = w.out / "upload_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    release = state["human_release"]
    w.ctx.unattended = True
    w.ctx.continue_released = True
    before = len(w.host.calls)
    assert w.run().reason == "UPLOAD_WAITING_QUOTA"
    assert w.host.names[before:] == ["s10-quota"]
    assert json.loads(state_path.read_text(encoding="utf-8"))["human_release"] == release
    assert state["human_release"]["manifest_sha256"] == sha(Path(out_manifest(w.out)).read_bytes())
    assert w.ctx.continue_released and w.ctx.unattended


def test_auto_cli_passes_continuation_authority_to_the_actual_step10(tmp_path, monkeypatch, capsys):
    import argparse
    from src.autoslice.manual_lane import auto_run, cli, cover_guests, discover, song_day

    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[8, 0])
    clock = [1000.0]
    monkeypatch.setattr(step10_run, "_epoch", lambda: clock[0])
    assert w.run().reason == "UPLOAD_WAITING_QUOTA"
    state_path = w.out / "upload_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["human_release"] = {"initiator": "human", "at": "2026-11-28T00:00:00Z",
                              "manifest_sha256": sha(Path(out_manifest(w.out)).read_bytes())}
    state_path.write_text(json.dumps(state), encoding="utf-8")
    w.ctx.state.record("upload", ok=False, reason="UPLOAD_WAITING_QUOTA", products={}, cpa=[], note="quota")
    Path(out_manifest(w.out)).write_text('{"changed": true}', encoding="utf-8")
    clock[0] = 10_000_000_000.0

    monkeypatch.setattr(auto_run, "publication_paused", lambda remote, base: True)
    monkeypatch.setattr(cli, "_adapters_for", lambda on_host: lambda path: argparse.Namespace(remote=None))
    monkeypatch.setattr(discover, "discover", lambda **kw: argparse.Namespace(days=[], deferred=[], failures=[]))
    monkeypatch.setattr(song_day, "enabled", lambda: False)
    monkeypatch.setattr(cover_guests, "wanted", lambda task: [])
    monkeypatch.setattr(cli, "_ctx", lambda task, cid, **kw: w.ctx)
    monkeypatch.setattr(cli, "_refresh_guests", lambda *args: None)
    monkeypatch.setattr(cli, "_steps", lambda ctx, progress, **kw: run_clip(ctx, _runner_steps(w), deps={9: (), 10: (9,)}, **kw))
    monkeypatch.setattr(cli, "_finish_run", lambda cid, ctx, report, **kw: int(report.stopped_at is not None))
    monkeypatch.setattr(cli, "_run_with_trim", lambda args, task, ctx, progress: cli._finish_run(
        args.cid, ctx, cli._steps(ctx, progress, upload=args.upload, quote=args.quote)))
    monkeypatch.setattr(cli, "run_many", lambda cids, run_one, **kw: max((run_one(cid, None) for cid in cids), default=0))
    before = len(w.host.calls)
    assert cli.cmd_auto(argparse.Namespace(task_dir=str(tmp_path), on_media_host=True, upload=True)) == 0
    report = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert report["continued_released"] == ["clip"] and report["release_stale"] == ["clip"]
    assert w.ctx.state.step("upload")["reason"] == "UPLOAD_RELEASE_STALE"
    assert "s10-upload" not in w.host.names[before:]


def test_released_continuation_checks_manifest_again_after_duplicate_check(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first")
    clock = [1000.0]
    _quota_preflight_remote(w, until=1500.0, clock=clock)
    assert w.run().reason == "UPLOAD_WAITING_QUOTA"
    state_path = w.out / "upload_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["human_release"] = {"initiator": "human", "at": "2026-11-28T00:00:00Z",
                              "manifest_sha256": sha(Path(out_manifest(w.out)).read_bytes())}
    state_path.write_text(json.dumps(state), encoding="utf-8")
    original = w.host.remote.on_script

    def change_during_recheck(name, body, remote):
        result = original(name, body, remote)
        if name == "s10-recheck":
            Path(out_manifest(w.out)).write_text('{"changed_during_recheck": true}', encoding="utf-8")
        return result

    w.host.remote.on_script = change_during_recheck
    w.ctx.unattended = True
    w.ctx.continue_released = True
    clock[0] = 1500.0
    before = len(w.host.calls)
    stopped = w.run()
    assert stopped.reason == "UPLOAD_RELEASE_STALE"
    assert "s10-recheck" in w.host.names[before:] and "s10-upload" not in w.host.names[before:]


def test_automatic_open_run_preserves_existing_release_when_sealed_package_changes(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[8])
    assert w.run().reason == "UPLOAD_WAITING_QUOTA"
    state_path = w.out / "upload_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    release = {"initiator": "human", "at": "2026-11-28T00:00:00Z",
               "manifest_sha256": sha(Path(out_manifest(w.out)).read_bytes())}
    state["human_release"] = release
    state_path.write_text(json.dumps(state), encoding="utf-8")
    (w.package / "review_manifest.json").write_text('{"seal": 2}', encoding="utf-8")
    w.ctx.unattended = True
    w.run()
    assert json.loads(state_path.read_text(encoding="utf-8"))["human_release"] == release


def test_missing_released_manifest_stops_continuation_and_human_rerun_rebuilds_it(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[8, 0])
    clock = [1000.0]
    monkeypatch.setattr(step10_run, "_epoch", lambda: clock[0])
    assert w.run().reason == "UPLOAD_WAITING_QUOTA"
    state_path = w.out / "upload_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["human_release"] = {"initiator": "human", "at": "2026-11-28T00:00:00Z",
                              "manifest_sha256": sha(Path(out_manifest(w.out)).read_bytes())}
    state_path.write_text(json.dumps(state), encoding="utf-8")
    Path(out_manifest(w.out)).unlink()
    w.ctx.unattended = True
    w.ctx.continue_released = True
    clock[0] = 10_000_000_000.0
    before = len(w.host.calls)
    assert w.run().reason == "UPLOAD_RELEASE_STALE"
    assert "s10-upload" not in w.host.names[before:]
    w.ctx.unattended = False
    w.ctx.continue_released = False
    before = len(w.host.calls)
    assert w.run().ok
    assert "s10-mk" in w.host.names[before:] and "s10-verify" in w.host.names[before:]
    assert json.loads(state_path.read_text(encoding="utf-8"))["human_release"]["manifest_sha256"] == sha(
        Path(out_manifest(w.out)).read_bytes())


def test_paused_auto_retries_real_step10_after_quota_and_keeps_human_release(tmp_path, monkeypatch, capsys):
    import argparse
    from src.autoslice.manual_lane import auto_run, cli, cover_guests, discover, song_day

    w = World(tmp_path, monkeypatch, route="first")
    clock = [1000.0]
    _quota_preflight_remote(w, until=1500.0, clock=clock)
    assert w.run().reason == "UPLOAD_WAITING_QUOTA"
    state_path = w.out / "upload_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    release = {"initiator": "human", "at": "2026-11-28T00:00:00Z",
               "manifest_sha256": sha(Path(out_manifest(w.out)).read_bytes())}
    state["human_release"] = release
    state_path.write_text(json.dumps(state), encoding="utf-8")
    w.ctx.state.record("upload", ok=False, reason="UPLOAD_WAITING_QUOTA", products={}, cpa=[], note="quota")
    clock[0] = 1500.0
    monkeypatch.setattr(auto_run, "publication_paused", lambda remote, base: True)
    monkeypatch.setattr(cli, "_adapters_for", lambda on_host: lambda path: argparse.Namespace(remote=None))
    monkeypatch.setattr(discover, "discover", lambda **kw: argparse.Namespace(days=[], deferred=[], failures=[]))
    monkeypatch.setattr(song_day, "enabled", lambda: False)
    monkeypatch.setattr(cover_guests, "wanted", lambda task: [])
    monkeypatch.setattr(cli, "_ctx", lambda task, cid, **kw: w.ctx)
    monkeypatch.setattr(cli, "_refresh_guests", lambda *args: None)
    monkeypatch.setattr(cli, "_steps", lambda ctx, progress, **kw: run_clip(ctx, _runner_steps(w), deps={9: (), 10: (9,)}, **kw))
    monkeypatch.setattr(cli, "_finish_run", lambda cid, ctx, report, **kw: int(report.stopped_at is not None))
    monkeypatch.setattr(cli, "_run_with_trim", lambda args, task, ctx, progress: cli._finish_run(
        args.cid, ctx, cli._steps(ctx, progress, upload=args.upload, quote=args.quote)))
    monkeypatch.setattr(cli, "run_many", lambda cids, run_one, **kw: max((run_one(cid, None) for cid in cids), default=0))
    before = len(w.host.calls)
    assert cli.cmd_auto(argparse.Namespace(task_dir=str(tmp_path), on_media_host=True, upload=True)) == 0
    report = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert report["continued_released"] == ["clip"] and report["finished"] == ["clip"]
    assert w.host.names[before:] == ["s10-quota", "s10-recheck", "s10-upload"]
    assert json.loads(state_path.read_text(encoding="utf-8"))["human_release"] == release


def test_quota_guard_step10_only_asks_lane_publish_not_other_upload_tools(tmp_path, monkeypatch):
    lane = World(tmp_path / "lane", monkeypatch, route="first")
    clock = [1000.0]
    _quota_preflight_remote(lane, until=1500.0, clock=clock)
    assert lane.run().reason == "UPLOAD_WAITING_QUOTA"
    assert "s10-quota" in lane.host.names
    other = World(tmp_path / "other", monkeypatch, route="first")
    rules_with(tmp_path / "other", monkeypatch, upload={**RULES, "tools": {"upload": ["other_upload.py"], "audit": ["audit.py"]}})
    assert other.run().ok
    assert "s10-quota" not in other.host.names and "s10-recheck" in other.host.names and "s10-upload" in other.host.names


def test_quota_guard_step10_does_not_guess_when_preflight_omits_the_deadline(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first")
    original = w.host.remote.on_script

    def no_deadline(name, body, remote):
        if name == "s10-quota":
            w.host.calls.append((name, "quota", []))
            return RemoteResult(8, "", "account blocked, no retry time")
        return original(name, body, remote)

    w.host.remote.on_script = no_deadline
    outcome = w.run()
    assert outcome.reason == "UPLOAD_COMMAND_FAILED" and "until" in outcome.note
    assert "s10-recheck" not in w.host.names and "s10-upload" not in w.host.names


def test_quota_guard_step10_allows_posted_resume_despite_an_old_clip_wait(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[7, 0])
    clock = [1000.0]
    monkeypatch.setattr(step10_run, "_epoch", lambda: clock[0])
    _quota_preflight_remote(w, until=0.0, clock=clock)
    assert w.run().reason == "UPLOAD_WAITING_LIVE"
    path = w.out / "upload_state.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    state["quota_retry_epoch"] = 9000.0  # stale clip-local wait; the tool knows this BV was already posted
    path.write_text(json.dumps(state), encoding="utf-8")
    assert w.run().ok
    assert w.host.names.count("s10-quota") == 2 and w.host.names.count("s10-upload") == 2


def test_a_manifest_made_under_the_earlier_archive_policy_is_made_again_by_the_next_run(tmp_path, monkeypatch):
    # new BVs went from repost (2) to no declared type (3); a manifest made before that and not yet sent is refused
    # by the tool (nothing sent), and the next run makes it under the rule as it is now
    from src.autoslice.lane_publish import first as lane_first

    assert step10_run.STALE_POLICY == lane_first.STALE_POLICY
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[3, 0])
    stale = w.run()
    assert not stale.ok and stale.reason == "UPLOAD_MANIFEST_STALE" and "重做清单" in stale.note
    done = w.run()
    assert done.ok, done.note
    assert w.host.names == ["s10-audit", "s10-mk", "s10-verify", "s10-quota", "s10-recheck", "s10-upload",
                            "s10-mk", "s10-verify", "s10-quota", "s10-upload"]


def test_a_quota_refusal_without_a_time_retries_after_the_rule_interval(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[8, 0])
    w.host.quota_words = "REFUSE: rolling 24h upload estimate is 10/10"
    monkeypatch.setattr(step10_run, "_epoch", lambda: 5_000.0)
    assert w.run().reason == "UPLOAD_WAITING_QUOTA"
    assert json.loads((w.out / "upload_state.json").read_text(encoding="utf-8"))["quota_retry_epoch"] == 5_000.0 + 3600


def test_an_upload_refused_because_another_one_holds_the_tools_lock_waits_and_goes_through(tmp_path, monkeypatch):
    # three clips of the first unattended batch were uploaded side by side; one went through, one was refused
    # for the lock and failed for good ("不重试"), and its next run would have stopped at UPLOAD_ATTEMPT_UNRESOLVED
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[4, 4, 0])
    slept = []
    monkeypatch.setattr(step10_run, "_sleep", slept.append)
    done = w.run()
    assert done.ok, done.note
    assert w.host.names.count("s10-upload") == 3 and slept == [7, 7]


def test_a_lock_that_stays_busy_stops_as_a_wait_and_the_next_run_sends_again(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[4, 4, 4, 0])
    monkeypatch.setattr(step10_run, "_sleep", lambda _s: None)
    first = w.run()
    assert not first.ok and first.reason == "UPLOAD_WAITING_LOCK"
    assert json.loads((w.out / "upload_state.json").read_text(encoding="utf-8"))["upload_started_at"] is None
    assert w.run().ok and w.host.names.count("s10-upload") == 4


def test_a_refusal_for_the_lock_recorded_by_an_older_run_is_not_an_unresolved_attempt(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[6, 0])
    assert "upload 返回码 6" in w.run().note                      # an attempt that left no receipt ...
    (w.out / "upload.log").write_text(w.host.busy_words, encoding="utf-8")       # ... unless the tool's own log says it never started
    assert w.run().ok


def test_any_other_return_4_fails_with_the_tools_words(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[4])
    w.host.busy_words = "REFUSE: cookie file has an unknown schema"
    first = w.run()
    assert first.reason == "UPLOAD_COMMAND_FAILED" and "cookie" in first.note and w.host.names.count("s10-upload") == 1


def test_an_upload_that_left_no_receipt_is_never_sent_twice_by_a_tool_that_does_not_resume(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[6])
    rules_with(tmp_path, monkeypatch, upload={**RULES, "tools": {"upload": ["other_upload.py"], "audit": ["audit.py"]}})
    first = w.run()
    assert not first.ok and "upload 返回码 6" in first.note
    second = w.run()
    assert second.reason == "UPLOAD_ATTEMPT_UNRESOLVED" and w.host.names.count("s10-upload") == 1


def test_a_posted_upload_not_yet_public_waits_and_the_next_run_sends_it_again_for_lane_publish_to_resume(tmp_path, monkeypatch):
    """BV1ZvWf6dEGZ : posted, still under review; the step stopped as an unresolved attempt and waited for a person."""
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[7, 0])
    first = w.run()
    assert first.reason == "UPLOAD_WAITING_LIVE", first.note
    second = w.run()
    assert second.ok, second.note
    assert w.host.names.count("s10-upload") == 2 and w.online()["bvid"] == "BV1new"



@pytest.mark.parametrize("cid", ["clip", "clip_trim"])
def test_the_run_after_an_upload_the_tool_finished_on_its_own_completes_from_the_receipt(tmp_path, monkeypatch, cid):
    """BV1ZvWf6dEGZ : the upload tool finished the interrupted upload from its ledger; the next run took the clip,
    now published, for a successor of itself (UPLOAD_REVISION_MISSING; UPLOAD_ALREADY_PUBLISHED for an untrimmed one)."""
    w = World(tmp_path, monkeypatch, route="first", cid=cid, upload_rcs=[6])
    assert not w.run().ok
    (w.out / "authorized-upload-manifest.json.uploaded.json").write_text(json.dumps({"status": "VERIFIED_PUBLIC", "bvid": "BV1new", "aid": 5, "cid": 333}))
    w.published = True
    out = w.run()
    assert out.ok, out.note
    assert w.host.names.count("s10-upload") == 1 and w.online()["route"] == "first_publication" and w.online()["bvid"] == "BV1new"


# ----- what must hold before anything is sent ---------------------------------------------------------------------------
def test_a_clip_someone_kept_back_sends_nothing_until_the_hold_is_removed(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first")
    (w.out / "HOLD").parent.mkdir(parents=True, exist_ok=True)
    (w.out / "HOLD").write_text("Fable 2026-11-12：片里大半是别人视频的原声，留给频道主定\n", encoding="utf-8")
    first = w.run()
    assert not first.ok and first.reason == "UPLOAD_HELD" and "留给频道主定" in first.note and w.host.calls == []
    (w.out / "HOLD").unlink()
    assert w.run().ok


def test_a_package_that_step_9_did_not_seal_sends_nothing(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="video")
    (w.package / "review_manifest.json").unlink()
    out = w.run()
    assert out.reason == "UPLOAD_NOT_SEALED" and w.host.calls == [] and w.fetched == []


def test_a_cover_with_the_vetoed_material_flag_sends_nothing(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="video")
    (w.ctx.clip_dir / "cover/cand/choose.json").write_text(json.dumps({"material_flag": {"vetoed": ["identity"]}}), encoding="utf-8")
    out = w.run()
    assert out.reason == "UPLOAD_COVER_MATERIAL_VETOED" and "identity" in out.note and w.host.calls == []


def test_a_package_sealed_on_a_controller_that_is_not_the_media_host_says_so(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first")
    w.host.remote.on_script = lambda name, body, remote: RemoteResult(2, f"NOT_SEALED {w.package}\n", "")
    out = w.run()
    assert out.reason == "UPLOAD_PACKAGE_NOT_ON_MEDIA_HOST" and "--on-media-host" in out.note


def test_a_package_audit_that_does_not_pass_stops_before_the_manifest(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first", audit_passed=False)
    out = w.run()
    assert out.reason == "UPLOAD_AUDIT_FAILED" and "字幕有问题" in out.note and w.host.names == ["s10-audit"]


def test_authorization_words_missing_from_the_rules_stop_the_step_before_any_command(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first")
    unset = json.loads(json.dumps(RULES))
    unset["authorization"]["first_publication"]["quote"] = ""                            # a rules file with the words not filled in
    rules_with(tmp_path, monkeypatch, upload=unset)
    out = w.run()
    assert out.reason == "UPLOAD_RULES_UNSET" and "upload.authorization" in out.note and w.host.calls == []


def test_a_plan_that_is_not_the_packages_is_not_made_for_real(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="video", plan_title="别的标题")
    out = w.run()
    assert out.reason == "UPLOAD_PLAN_MISMATCH" and "别的标题" in out.note
    assert w.host.names == ["s10-audit", "s10-mk", "s10-verify", "s10-plan-dry"]


def test_a_published_original_and_a_successor_without_revision_json_are_refused(tmp_path, monkeypatch):
    original = World(tmp_path / "a", monkeypatch, route="video", cid="clip")
    assert original.run().reason == "UPLOAD_ALREADY_PUBLISHED" and original.host.calls == []
    missing = World(tmp_path / "b", monkeypatch, route="video")
    (missing.ctx.clip_dir / "revision.json").unlink()
    assert missing.run().reason == "UPLOAD_REVISION_MISSING" and missing.host.calls == []


# ----- the read back ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("what, change, words", [
    ("part name", lambda w: w.part.update(part="别的名字"), "分 P 名与标题不一致"),
    ("two parts", lambda w: w.parts.append(dict(w.part, page=2)), "分 P 数是 2"),
    ("length", lambda w: w.part.update(duration=90), "时长不符"),
    ("cid", lambda w: w.part.update(cid=111), "cid"),
    ("package not protected", lambda w: setattr(w, "protected", False), "线上用过的包"),
])
def test_a_read_back_that_differs_fails_the_step_and_records_what_was_read(tmp_path, monkeypatch, what, change, words):
    w = World(tmp_path, monkeypatch, route="video")
    change(w)
    out = w.run()
    assert not out.ok and out.reason == "UPLOAD_READBACK_MISMATCH" and words in out.note
    assert words in " ".join(w.online()["problems"]) and w.online()["readback"]["parts"]       # online.json keeps the read
    assert "s10-verify-live" in w.host.names


# ----- the runner switch and the finished-package protection --------------------------------------------------------------
def _runner_steps(w: World) -> list[Step]:
    return [Step(9, "review", "review", lambda ctx: StepOutcome(True, note="sealed")), STEPS[-1]]


def test_without_the_upload_switch_step_10_does_not_run_and_with_it_the_real_step_does(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="cover")
    steps = _runner_steps(w)
    report = run_clip(w.ctx, steps, deps={9: (), 10: (9,)})
    assert report.halted_before_upload and w.host.calls == [] and w.ctx.state.step("upload") == {}
    w.ctx.upload_quote = None                                                           # what run --upload --quote sets, below
    report = run_clip(w.ctx, steps, upload=True, quote="q", deps={9: (), 10: (9,)})
    assert report.stopped_at is None and report.reused == [9] and report.passed == [10] and w.host.names[0] == "s10-audit"
    assert arg(w.host.args("s10-mk"), "--quote") == "q" and w.online()["authorization"]["quote"] == "q"
    assert w.ctx.state.step("upload")["status"] == "DONE" and (w.out / "online.json").is_file()
    with pytest.raises(StateError, match="has been uploaded"):                         # a finished upload is not redone
        redo.redo_clip(task=w.tmp_path, cid="clip", start="upload", adapters_for=lambda _d: w.ctx.adapters)


def test_the_registry_row_projection_is_the_published_row_only(monkeypatch):
    rows = [{"candidate_id": "fm-20261024-clip", "status": "hold_pending_review", "bvid": ""},
            {"candidate_id": "fm-20261024-clip", "status": "published", "bvid": "BV1", "recording_date": "2026-10-24",
             "publication_reconciliation": {"status": "VERIFIED_PUBLIC", "title": "【李豆沙】首发标题"}}]
    monkeypatch.setattr(title_history, "load_publication_registry", lambda: {"entries": rows})
    assert title_history.serve({"candidate_id": "clip_r2", "registry_row": True}) == {"row": {
        "status": "published", "bvid": "BV1", "recording_date": "2026-10-24", "reconciliation_status": "VERIFIED_PUBLIC",
        "reconciliation_title": "【李豆沙】首发标题"}}      # the title the row is bound to (an in-place edit rebinds it)
    assert title_history.serve({"candidate_id": "other", "registry_row": True}) == {"row": None}
    rows.append(dict(rows[1], recording_date="2026-10-25"))
    with pytest.raises(ValueError, match="2 published rows"):
        title_history.serve({"candidate_id": "clip", "registry_row": True})


# ----- the media host's own conditions: same directory, the registry and the receipts really unreadable ----------------------
def test_a_cover_replacement_runs_through_when_the_registry_and_receipts_are_only_readable_in_the_root_boundary(
        tmp_path, monkeypatch, real_media_host, first_publication_registries):  # noqa: F811
    fixture = _closure(tmp_path, monkeypatch)                    # "clip" is published; the tool's cover repair binds the package below
    w = World(tmp_path / "w", monkeypatch, route="cover", real=real_media_host, bvid=fixture["bvid"])
    repairs = Repairs(tmp_path, fixture, after_video=False, attest={"cover": _attestation(w.package, "full")})
    _bind(fixture, repairs.cover, "VERIFIED_SAME_BV_COVER")
    boundary = real_media_host.root_only_registry(unreadable=[fixture["base"], fixture["registry_path"], repairs.dir])
    with pytest.raises(OSError):
        fixture["registry_path"].read_bytes()
    out = w.run()
    assert out.ok, out.note
    assert [name for name, _request in boundary.calls] == ["s8-published-status", "s10-registry-row", "s8-published-status", "s8-used-packages"]
    online = w.online()
    assert online["readback"]["registry_row"]["reconciliation_status"] == "VERIFIED_SAME_BV_COVER" and online["readback"]["package_protected"] is True
    assert w.host.names[-1] == "s10-verify-live" and (w.out / "same-bv-cover-repair-completed.json").is_file()


def test_a_first_publication_runs_through_when_the_registry_is_only_readable_in_the_root_boundary(
        tmp_path, monkeypatch, real_media_host, first_publication_registries):  # noqa: F811
    fixture = _closure(tmp_path, monkeypatch)                    # another manuscript is published; "other" is not, until the tool reconciles it
    w = World(tmp_path / "w", monkeypatch, route="first", cid="other", real=real_media_host)
    w.host.after_upload = lambda: _reconcile_new(_new_bv_fixture(tmp_path / "second", candidate="fm-20261024-other", date="2026-10-24", bvid="BV1new"))
    boundary = real_media_host.root_only_registry(unreadable=[fixture["base"], fixture["registry_path"]])
    out = w.run()
    assert out.ok, out.note
    assert w.host.names == ["s10-audit", "s10-mk", "s10-verify", "s10-quota", "s10-recheck", "s10-upload"]
    assert [name for name, _request in boundary.calls] == ["s8-published-status", "s10-registry-row", "s8-published-status"]
    assert w.online()["readback"]["registry_row"]["bvid"] == "BV1new" and w.online()["readback"]["package_protected"] is True


def test_a_first_publication_checks_other_peoples_clips_again_on_the_final_subtitles_before_sending(tmp_path, monkeypatch):
    """90-publish 发布准入 (U432): the duplicate check runs once more right before the upload, final stage, our account as own."""
    w = World(tmp_path, monkeypatch, route="first")
    w.host.recheck = {"decision": "UNKNOWN", "block_upload": False,
                      "videos": [{"bvid": "BV1other", "title": "别人的切片", "decision": "UNKNOWN"}]}
    out = w.run()
    assert out.ok, out.note
    names = w.host.names
    assert names.index("s10-recheck") < names.index("s10-upload")
    args = w.host.args("s10-recheck")
    assert args[args.index("--upload-account") + 1] == "required"
    sent = json.loads(Path(args[args.index("--package") + 1]).read_text(encoding="utf-8"))
    assert sent["subtitle_stage"] == "final" and sent["srt"] == "final.srt" and sent["candidate_id"] == "clip"
    state = json.loads((w.out / "upload_state.json").read_text(encoding="utf-8"))
    assert state["recheck"]["videos"] == [{"bvid": "BV1other", "title": "别人的切片", "decision": "UNKNOWN"}]


def test_a_complete_duplicate_found_just_before_the_upload_sends_nothing(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first")
    w.host.recheck = {"decision": "FULL_DUPLICATE", "block_upload": True,
                      "videos": [{"bvid": "BV1other", "title": "别人的切片", "decision": "FULL_DUPLICATE"}]}
    out = w.run()
    assert not out.ok and out.reason == "UPLOAD_EXTERNAL_FULL_DUPLICATE" and "BV1other" in out.note
    assert "s10-upload" not in w.host.names


# ----- the title that goes out is judged by the skill as it is when it goes out (owner, U471) --------------
def _judged_by_older_skill(w) -> None:
    from fakes import ACCEPTED_JUDGE

    from src.autoslice.manual_lane import title_acceptance
    c = w.ctx.clip_dir
    (c / "subs").mkdir(parents=True, exist_ok=True)
    (c / "subs/final.srt").write_text("1\n00:00:00,000 --> 00:00:02,000\n一句\n", encoding="utf-8")
    (c / "title/title.txt").parent.mkdir(parents=True, exist_ok=True)
    (c / "title/title.txt").write_text(TITLE + "\n", encoding="utf-8")
    title_acceptance.write(c, TITLE, "step6", {**ACCEPTED_JUDGE, "authorities": [
        {"name": "lidousha-title-cover/SKILL.md", "path": "SKILL.md", "sha256": "0" * 64}]})


def test_a_title_judged_by_an_older_skill_that_the_current_one_fails_is_never_sent(tmp_path, monkeypatch):
    """The skill changed after step 8 sealed the package: the older verdict does not let the title out."""
    from fakes import quality_fail
    w = World(tmp_path, monkeypatch, route="first")
    _judged_by_older_skill(w)
    w.ctx.adapters.cpa.quality = [quality_fail("流水账")]
    out = w.run()
    assert not out.ok and out.reason == "TITLE_NOT_ACCEPTED" and "从第 6 步重做" in out.note
    assert w.host.names == []                                   # no audit, no manifest, nothing uploaded


def test_a_revision_keeping_the_published_title_against_the_judges_carries_their_reasons_to_the_record(tmp_path, monkeypatch):
    """60-title: the published title stays, and what the judges have against it reaches the owner: step 10's process and
    upload/online.json say it (and the clip's status, title_acceptance.objections)."""
    from src.autoslice.manual_lane import title_acceptance

    w = World(tmp_path, monkeypatch, route="video")
    (w.ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)     # the clip's subtitles: the title's frame recheck reads them
    (w.ctx.clip_dir / "subs/final.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\n句\n", encoding="utf-8")
    title_acceptance.write(w.ctx.clip_dir, TITLE, "online_kept", None, objections=["线上标题不合 skill 第四节：流水账"])
    out = w.run()
    assert out.ok, out.note
    assert any("【注意·不拦】沿用的线上标题有异议" in line and "流水账" in line for line in out.process)
    assert w.online()["title_objections"] == ["线上标题不合 skill 第四节：流水账"] and "1 条异议" in out.note


def test_a_title_judged_by_an_older_skill_that_the_current_one_passes_goes_out_with_its_new_verdict(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first")
    _judged_by_older_skill(w)
    out = w.run()
    assert out.ok, out.note
    assert w.host.names == ["s10-audit", "s10-mk", "s10-verify", "s10-quota", "s10-recheck", "s10-upload"]
    assert any("按现行技能重判" in line for line in out.process) and len(out.cpa) == 3


def test_a_clip_named_before_the_days_list_of_guests_grew_sends_nothing(tmp_path, monkeypatch):
    """six reviewed clips of the day were named 【李豆沙×礼墨Sumi】 before 安晚awa joined the day's list; a
    person sending one by hand would have put it online without her."""
    from src.autoslice.manual_lane import collab_guests

    w = World(tmp_path, monkeypatch, route="video")
    w.ctx.session["participants"] = [["主播"], ["礼墨Sumi"]]
    w.ctx.session["guest_evidence"] = {"record": "r", "guests": ["礼墨Sumi"]}
    cache = w.ctx.clip_dir.parent.parent / collab_guests.CACHE.format(date=w.ctx.session["recording_date"])
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({
        "chat_guests": ["礼墨Sumi"],
        "guests": ["礼墨Sumi", "安晚awa"],
        "dynamics": {"linked": {"礼墨Sumi": ["矿工"]}},
        "clips": {
            "a": {"voice": {"礼墨Sumi": 0, "安晚awa": 6}, "subtitles": {}, "peers": {"BV0": {"title": "t", "names": ["安晚awa"]}}, "paths": []},
            "b": {"voice": {"礼墨Sumi": 0, "安晚awa": 5}, "subtitles": {}, "peers": {}, "paths": []},
        },
    }, ensure_ascii=False), encoding="utf-8")
    out = w.run()
    assert out.reason == "UPLOAD_GUESTS_BEHIND" and "安晚awa" in out.note and "--refresh-guests" in out.note
    assert w.host.calls == []
    cache.write_text(json.dumps({"chat_guests": ["礼墨Sumi"], "guests": ["礼墨Sumi"],
                                 "dynamics": {"linked": {"礼墨Sumi": ["矿工"]}}}, ensure_ascii=False),
                     encoding="utf-8")
    assert w.run().ok


def test_a_clip_holding_guests_dropped_from_the_days_record_sends_nothing(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import collab_guests

    w = World(tmp_path, monkeypatch, route="video")
    w.ctx.session["participants"] = [["主播"], ["礼墨Sumi"]]
    w.ctx.session["guest_evidence"] = {"record": "r", "guests": ["礼墨Sumi"]}
    cache = w.ctx.clip_dir.parent.parent / collab_guests.CACHE.format(date=w.ctx.session["recording_date"])
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({
        "date": w.ctx.session["recording_date"],
        "chat_guests": ["礼墨Sumi"],
        "guests": ["礼墨Sumi"],
        "dynamics": {"linked": {}},
        "clips": {},
    }, ensure_ascii=False), encoding="utf-8")
    out = w.run()
    assert out.reason == "UPLOAD_GUESTS_BEHIND" and "礼墨Sumi" in out.note and "--refresh-guests" in out.note
    assert w.host.calls == []


def test_incomplete_recheck_never_uploads_or_sets_completion_time_and_can_resume(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first")
    normal = w.host.on_script

    def incomplete(name, body, remote):
        if name == "s10-recheck":
            args = shlex.split(root_commands(body)[0])
            output = Path(args[args.index("--output") + 1])
            output.write_text(json.dumps({"complete": False, "decision": "INCOMPLETE", "block_upload": True,
                                          "completed_count": 2, "remaining_count": 3, "videos": []}))
            return RemoteResult(9, "", "")
        return normal(name, body, remote)

    w.host.remote.on_script = incomplete
    out = w.run()
    assert out.reason == "UPLOAD_RECHECK_INCOMPLETE" and "2" in out.note and "3" in out.note
    state = json.loads((w.out / "upload_state.json").read_text())
    assert "recheck" not in state["done"] and "completed_epoch" not in state["recheck"]
    assert "s10-upload" not in w.host.names

    def no_completion_receipt(name, body, remote):
        if name == "s10-recheck":
            args = shlex.split(root_commands(body)[0])
            Path(args[args.index("--output") + 1]).write_text(json.dumps({"decision": "UNKNOWN", "block_upload": False}))
            return RemoteResult(0, "", "")
        return normal(name, body, remote)

    w.host.remote.on_script = no_completion_receipt
    out = w.run()
    assert out.reason == "UPLOAD_RECHECK_UNREADY" and "s10-upload" not in w.host.names
    state = json.loads((w.out / "upload_state.json").read_text())
    assert "completed_epoch" not in state["recheck"]
    w.host.remote.on_script = normal
    out = w.run()
    assert out.ok and "s10-upload" in w.host.names
    state = json.loads((w.out / "upload_state.json").read_text())
    assert state["recheck"]["completed_epoch"] > 0
    args = w.host.args("s10-recheck")
    assert args[args.index("--max-seconds") + 1] == "900"
    assert args[args.index("--manifest-sha256") + 1] == state["human_release"]["manifest_sha256"]

    unsafe = World(tmp_path / "unsafe-budget", monkeypatch, route="first")
    rules_with(tmp_path / "unsafe-budget", monkeypatch, upload={**RULES, "recheck_max_seconds": 1800})
    rejected = unsafe.run()
    assert rejected.reason == "UPLOAD_RULES_UNSET" and unsafe.host.calls == []


def _recheck_answer(w, normal, rc, doc):
    seen = []

    def answer(name, body, remote):
        if name == "s10-recheck":
            args = shlex.split(root_commands(body)[0])
            seen.append(args)
            Path(args[args.index("--output") + 1]).write_text(json.dumps(doc))
            return RemoteResult(rc, "", "")
        return normal(name, body, remote)
    w.host.remote.on_script = answer
    return seen


def test_a_full_duplicate_proven_before_the_time_limit_stops_the_upload_as_a_duplicate_not_as_incomplete(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first")
    _recheck_answer(w, w.host.on_script, 9, {
        "complete": False, "decision": "FULL_DUPLICATE", "block_upload": True, "completed_count": 1, "remaining_count": 2,
        "videos": [{"bvid": "BV1000000001", "title": "别人的切片", "decision": "FULL_DUPLICATE"}]})
    out = w.run()
    assert out.reason == "UPLOAD_EXTERNAL_FULL_DUPLICATE" and "BV1000000001" in out.note
    assert "s10-upload" not in w.host.names
    state = json.loads((w.out / "upload_state.json").read_text())
    assert "completed_epoch" not in state["recheck"] and "recheck" not in state["done"]


def test_the_stalled_part_is_named_and_the_comparison_progress_is_kept_for_the_stuck_count(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first")
    _recheck_answer(w, w.host.on_script, 9, {
        "complete": False, "decision": "INCOMPLETE", "block_upload": True, "completed_count": 2, "completed_parts": 5,
        "remaining_count": 1, "stalled_part": {"bvid": "BV1000000009", "cid": 77, "part": 2}, "videos": []})
    out = w.run()
    assert out.reason == "UPLOAD_RECHECK_INCOMPLETE" and "BV1000000009" in out.note and "第 2 段" in out.note
    state = json.loads((w.out / "upload_state.json").read_text())
    assert (state["recheck"]["completed_count"], state["recheck"]["completed_parts"]) == (2, 5)


def test_the_completion_time_is_the_oldest_comparison_and_a_receipt_without_it_is_refused(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first")
    normal = w.host.on_script
    old = step10_run._epoch() - 1000
    _recheck_answer(w, normal, 0, {"complete": True, "decision": "NONE_FOUND", "block_upload": False, "videos": []})
    assert w.run().reason == "UPLOAD_RECHECK_UNREADY"
    seen = _recheck_answer(w, normal, 0, {"complete": True, "oldest_compared_epoch": old, "decision": "NONE_FOUND",
                                          "block_upload": False, "videos": []})
    assert w.run().ok
    assert json.loads((w.out / "upload_state.json").read_text())["recheck"]["completed_epoch"] == old
    assert seen[-1][seen[-1].index("--max-age-seconds") + 1] == "21600"


# ----- the authorization an upload records is the one it was made under  ----------------------------------------------
def _standing(kind: str) -> dict:
    return {"by": "维护者", "quote": {"first_publication": QUOTE_FIRST, "revision": QUOTE_REVISION}[kind], "rule_date": "2026-11-11",
            "source": f"lane_rules.json upload.authorization.{kind}"}


@pytest.mark.parametrize("route, kind", [("first", "first_publication"), ("video", "revision"), ("cover", "revision")])
def test_an_unattended_upload_sends_and_records_the_standing_rule_with_its_source(tmp_path, monkeypatch, route, kind):
    w = World(tmp_path, monkeypatch, route=route)
    w.ctx.unattended = True
    w.ctx.upload_quote = None
    assert w.run().ok
    assert arg(w.host.args("s10-mk"), "--quote") == _standing(kind)["quote"]
    assert w.online()["authorization"] == _standing(kind)
    assert json.loads((w.out / "upload_state.json").read_text(encoding="utf-8"))["authorization"] == _standing(kind)


@pytest.mark.parametrize("route", ["first", "video", "cover"])
def test_a_hand_upload_ignores_the_standing_rule_and_records_the_quote_it_was_given(tmp_path, monkeypatch, route):
    w = World(tmp_path, monkeypatch, route=route)
    w.ctx.upload_quote = f"  {HAND_QUOTE}；复核备注 '含引号'  "
    assert w.run().ok
    said = f"{HAND_QUOTE}；复核备注 '含引号'"
    assert arg(w.host.args("s10-mk"), "--quote") == said
    assert w.online()["authorization"] == {"by": "维护者", "quote": said, "rule_date": None, "source": "run --upload --quote"}


def test_a_resumed_hand_upload_records_the_quote_its_manifest_was_made_with(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first", upload_rcs=[8, 0])
    clock = [1_000.0]
    monkeypatch.setattr(step10_run, "_epoch", lambda: clock[0])
    out = w.run()
    assert not out.ok and out.reason == "UPLOAD_WAITING_QUOTA"
    w.ctx.upload_quote = "另一句话"        # the second call is typed with other words: the manifest already made keeps the first
    clock[0] = 9_999_999_999.5
    assert w.run().ok
    assert w.online()["authorization"]["quote"] == HAND_QUOTE


def test_a_hand_upload_without_a_quote_stops_before_any_command_and_the_standing_rule_does_not_stand_in(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, route="first")
    w.ctx.upload_quote = None
    out = w.run()
    assert not out.ok and out.reason == "UPLOAD_QUOTE_MISSING" and w.host.calls == []
    assert not (w.out / "online.json").exists()
