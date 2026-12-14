"""The published-title entry (unprivileged side), driving the root upload tool through the media host's scripts.

The remote below plays the host: each `retitle-*` script is the root command line the lane sent, run here as
`lane_publish.cli.main` against the fake Bilibili (so the root side is the real code), and what was sent is kept for the
assertions.  Whatever the lane process itself does with the publishing side is caught by `root.active`."""

from __future__ import annotations

import ast
import contextlib
import datetime as dt
import hashlib
import io
import itertools
import json
import re
import shlex
import traceback
from dataclasses import replace
from pathlib import Path

import pytest

from fakes import FakeCpa, judge_fail, quality_fail, root_commands
from test_lane_publish import _first, host as fake_bili_host  # noqa: F401 - pytest fixture
from test_title_approved import _asset
from test_title_frame_retitle import _ready, _snapshot as _raw_snapshot

from src.autoslice.lane_publish import cli as tool_cli
from src.autoslice.lane_publish import first, metadata, registry, repair
from src.autoslice.lane_publish.common import Config, Refused
from src.autoslice.manual_lane import cli, published_retitle, state as state_module, title_acceptance, title_history
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.state import ClipState, clip_run_lock

NEW = "她半分钟后真的破防了"


def _snapshot(root):
    """Lock files are operational metadata (created or their owner line rewritten by any locked run), not product state."""
    return {k: v for k, v in _raw_snapshot(root).items() if not k.endswith(".lock")}


@pytest.fixture
def ticking_clock(monkeypatch):
    """Every clock reading the state file takes is one second after the last: two saves of the same state can never agree on
    `updated_at` by falling in the same wall-clock second, so a test of "the file is byte-identical" cannot pass by luck."""
    ticks = itertools.count()

    def now():
        return (dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc) + dt.timedelta(seconds=next(ticks))).strftime("%Y-%m-%dT%H:%M:%SZ")

    monkeypatch.setattr(state_module, "utc_now", now)
    monkeypatch.setattr(published_retitle, "utc_now", now)


def _state_bytes(task):
    return (task / "state/clip.json").read_bytes()


def _without_updated_at(snapshot):
    """The snapshot with the state file's `updated_at` (the clock reading of its last save) left out."""
    state = json.loads(snapshot["state/clip.json"])
    state.pop("updated_at")
    return {**snapshot, "state/clip.json": state}


class Root:
    """The media host's root: answers each `retitle-*` script by running the tool's command line in this process."""

    def __init__(self, remote):
        self.calls: list[tuple[str, list[str], str]] = []     # (script name, tool arguments, script body)
        self.active = 0
        self.before_run = None
        self.after_run = None
        self.tags_calls: list[dict] = []                       # what the tag tool was given: the title, the subtitles, the reading
        self.tags_answer = lambda call: {"status": "OK", "final_tags": ["李豆沙", "虚拟主播", "直播切片", "破防"]}
        self.previous = remote.on_script
        remote.on_script = self

    @property
    def names(self) -> list[str]:
        return [n for n, _a, _b in self.calls]

    def args(self, name: str) -> list[str]:
        return [a for n, a, _b in self.calls if n == name][-1]

    def tags_tool(self, body, remote):
        """The tag tool on the media host (tags_remote.py): reads what the lane put there, answers with `tags_answer`."""
        found = re.search(r"tags_remote\.py ([^\s']+) ([^\s']+) ([^\s']+)(?: ([^\s']+))?", body)
        title, srt, out, reading = found.groups()
        call = {"title": remote.files[title].decode().strip(), "srt": remote.files[srt].decode(),
                "reading": json.loads(remote.files[reading]) if reading else None}
        self.tags_calls.append(call)
        remote.files[out] = json.dumps(self.tags_answer(call), ensure_ascii=False).encode()
        return RemoteResult(0, "", "")

    def __call__(self, name, body, remote):
        if name == "s7-tags-retitle":
            return self.tags_tool(body, remote)
        if not name.startswith("retitle-"):
            return self.previous(name, body, remote) if self.previous else RemoteResult(0, "", "")
        tokens = shlex.split(root_commands(body)[0])
        k = next(i for i, t in enumerate(tokens) if t == "scripts/lane_publish.py")
        args = tokens[k + 1:]
        self.calls.append((name, args, body))
        if name == "retitle-run" and self.before_run:
            self.before_run()
        out, err = io.StringIO(), io.StringIO()
        self.active += 1
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    rc = tool_cli.main(args)
                except Exception:                    # an uncaught exception of the tool: a traceback and return code 1
                    traceback.print_exc()
                    rc = 1
        finally:
            self.active -= 1
        if name == "retitle-run" and self.after_run:
            self.after_run()
        return RemoteResult(rc, out.getvalue(), err.getvalue())


@pytest.fixture
def live(tmp_path, monkeypatch, request, capsys):
    host = request.getfixturevalue("fake_bili_host")
    task = tmp_path / "task"
    ctx, remote, judge = _ready(task, monkeypatch)
    old = (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip()
    _, first_receipt = _first(host, tmp_path / "platform", capsys, title=old, name="clip")
    capsys.readouterr()
    root = Root(remote)
    return task, ctx, root, judge, host, first_receipt["bvid"], old


def _run(task, title=NEW):
    return cli.main(["retitle", "--published", "--task-dir", str(task), "--cid", "clip",
                     "--title", title, "--by", "审核甲", "--reason", "更清楚", "--on-media-host"])


def _ledger(event=None):
    rows = registry.ledger_rows()
    return [r for r in rows if event is None or r["event"] == event]


def _with_judge(monkeypatch, ctx, judge):
    monkeypatch.setattr(cli, "_ctx", lambda task, cid, **kwargs: replace(
        ctx, state=ClipState.load(task / "state" / f"{cid}.json"), adapters=replace(ctx.adapters, cpa=judge)))


@pytest.mark.parametrize("failure", ["fact", "writing"])
def test_published_retitle_rejected_judge_is_side_effect_free(live, monkeypatch, ticking_clock, failure):
    task, ctx, root, _, host, _, _ = live
    judge = FakeCpa([], judge=[judge_fail("事实不符")] if failure == "fact" else [],
                    quality=[quality_fail("写法不符")] if failure == "writing" else [])
    _with_judge(monkeypatch, ctx, judge)
    before, ledger = _snapshot(task), _snapshot(host.base)
    assert _run(task) == 2
    assert not host.edits and _snapshot(task) == before and _snapshot(host.base) == ledger
    assert root.names == ["retitle-pending"]             # only the read-only question; no plan, no run
    # A failure inside the tool while it builds the edit leaves no staged plan, journal or ledger row behind.
    if failure == "fact":
        _with_judge(monkeypatch, ctx, FakeCpa([]))
        monkeypatch.setattr(host, "build_edit_payload", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("prepare failed")))
        root.calls.clear()
        assert _run(task) == 2
        assert root.names == ["retitle-pending", "retitle-plan-dry", "retitle-plan", "retitle-run", "retitle-pending"]
        assert not host.edits and _snapshot(task) == before and _snapshot(host.base) == ledger
        assert not _ledger(registry.RETITLE_SENT)


def test_published_retitle_hold_is_checked_at_entry_and_just_before_sending(live, capsys, monkeypatch, ticking_clock):
    task, ctx, root, _, host, bvid, old = live
    hold = ctx.clip_dir / "upload/HOLD"
    hold.parent.mkdir(exist_ok=True)
    hold.write_text("held", encoding="utf-8")
    before = _snapshot(task)
    assert _run(task) == 2
    assert "HOLD" in capsys.readouterr().out
    assert not root.calls and not host.edits and _snapshot(task) == before
    hold.unlink()
    with clip_run_lock(ctx.state.path):                    # the clip's own run lock is held elsewhere
        before = _snapshot(task)
        assert _run(task) == 2 and _snapshot(task) == before and not host.edits
    # A HOLD put down after the plan was made stops the tool before it sends: nothing is recorded, nothing online changes.
    root.before_run = lambda: hold.write_text("held", encoding="utf-8")
    ledger, state_before = _snapshot(host.base), _state_bytes(task)
    assert _run(task) == 2
    assert not host.edits and not _ledger(registry.RETITLE_SENT) and _snapshot(host.base) == ledger
    assert "retitle-run" in root.names and _state_bytes(task) == state_before      # the marker was written, then taken back whole
    assert not list((ctx.clip_dir / "upload").glob("retitle-*"))


@pytest.mark.parametrize("source", ["receipt", "verdict"])
def test_published_retitle_rejects_owner_selected_title(live, tmp_path, monkeypatch, capsys, source):
    task, ctx, root, _, host, _, old = live
    if source == "receipt":
        title_acceptance.write(ctx.clip_dir, old, "owner", None)
    else:
        _asset(tmp_path, monkeypatch)
    before = _snapshot(task)
    assert _run(task) == 2
    assert "频道主已定标题" in capsys.readouterr().out
    assert not host.edits and _snapshot(task) == before and root.names == ["retitle-pending"]


def test_published_retitle_finishes_plan_readback_receipts_history_and_cover_marker(live, capsys, monkeypatch):
    task, ctx, root, judge, host, bvid, old = live
    initial_posts = len(host.runs)
    monkeypatch.setattr(first, "_require_quota", lambda *a, **k: pytest.fail("same-BV edit checked first-post quota"))
    assert _run(task) == 0
    # The sequence the lane sent to the root tool, with its arguments: ask, plan (dry), plan, run, verify-live.
    assert root.names == ["retitle-pending", "retitle-plan-dry", "retitle-plan", "retitle-run", "retitle-verify"]
    title = (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip()
    assert title.endswith(NEW) and title != old
    dry, plan_args, run_args, verify_args = (root.args(n) for n in ("retitle-plan-dry", "retitle-plan", "retitle-run", "retitle-verify"))
    assert dry[0] == "metadata-plan" and "--dry-run" in dry and "--preserve-type" in dry
    assert plan_args == [a for a in dry if a != "--dry-run"]
    assert plan_args[plan_args.index("--cid") + 1] == "clip" and plan_args[plan_args.index("--title") + 1] == title
    plan_dir = Path(plan_args[plan_args.index("--out") + 1]).parent
    assert plan_dir.parent == ctx.clip_dir / "upload" and plan_dir.name.startswith("retitle-")
    plan_sha = hashlib.sha256((plan_dir / "plan.json").read_bytes()).hexdigest()
    assert run_args == ["metadata-run", "--plan", str(plan_dir / "plan.json"), "--journal", str(plan_dir / "journal.jsonl"),
                        "--retitle-intent", str(plan_dir / "intent.json"), "--expect-plan-sha256", plan_sha]
    intent = json.loads((plan_dir / "intent.json").read_text(encoding="utf-8"))
    assert (intent["old_title"], intent["target_title"], intent["reviewer"], intent["reason"]) == (old, title, "审核甲", "更清楚")
    plan_id = json.loads((plan_dir / "plan.json").read_text(encoding="utf-8"))["plan_id"]
    assert verify_args == ["metadata-verify-live", "--plan", str(plan_dir / "plan.json"), "--journal", str(plan_dir / "journal.jsonl"),
                           "--out", str(plan_dir / "completed.json"), "--retitle-plan-id", plan_id,
                           "--expect-plan-sha256", plan_sha]
    bodies = {n: b for n, _a, b in root.calls}                  # read-only questions name nothing to hand back; the writers do
    named = {n: any(line.startswith("sudo -n chown ") for line in b.splitlines()) for n, b in bodies.items()}
    assert not any(named[n] for n in ("retitle-pending", "retitle-plan-dry"))   # (every run still sweeps what root wrote)
    assert all(named[n] for n in ("retitle-plan", "retitle-run", "retitle-verify"))
    assert all("sudo -n" in b for b in bodies.values())
    # The root side wrote the ledger: sent before the edit, verified after the read-back.
    assert [r["event"] for r in _ledger() if r["event"].startswith("RETITLE")] == [registry.RETITLE_SENT, registry.RETITLE_VERIFIED]
    assert _ledger(registry.RETITLE_SENT)[0]["plan_id"] == plan_id and len(host.edits) == 1 and len(host.runs) == initial_posts
    # What this side owns: receipt, title, history, marker; its own unresolved field is gone.
    receipt = title_acceptance.accepted(ctx.clip_dir)
    assert receipt["title"] == title and receipt["by"] == "reviewer"
    assert len(receipt["judge"]["runs"]) >= 1 and len(receipt["judge"]["quality"]) >= 2
    row = registry.rows_for(registry.load()["entries"], bvid=bvid)[0]
    assert row["publication_reconciliation"]["status"] == metadata.ROW_STATUS
    assert row["publication_reconciliation"]["title"] == title
    completion = json.loads(Path(row["publication_reconciliation"]["authority"]["path"]).read_text())
    assert completion["live_snapshot"]["public"]["copyright"] == host.public[bvid]["copyright"]
    assert title_history.edited_title(ctx, "clip") == title
    assert any(c.startswith("retitle-") for c in judge.calls)
    state = ClipState.load(ctx.state.path)
    assert "retitle_sent_unverified" not in state.data
    marker = published_retitle.cover_recheck_pending(state)
    assert marker and marker["title"] == title and marker["at"]
    assert cli.main(["status", "--task-dir", str(task), "--cid", "clip"]) == 0
    assert "封面字待按新标题重判" in capsys.readouterr().out
    from src.autoslice.manual_lane import cover_guests, discover, song_day

    monkeypatch.setattr(cli, "_streak_line", lambda _task: "")
    monkeypatch.setattr(discover, "ledger_lines", lambda _task: [])
    monkeypatch.setattr(song_day, "ledger_lines", lambda _task: [])
    monkeypatch.setattr(cover_guests, "wanted_lines", lambda _task: [])
    assert cli.main(["status", "--task-dir", str(task)]) == 0
    assert "封面字待按新标题重判" in capsys.readouterr().out
    calls = state.data["retitle_attempts"][-1]["cpa"]
    assert all(Path(call["file"] + ".prompt.txt").is_file() for call in calls)


def test_published_retitle_never_runs_the_publishing_side_in_this_process(live, monkeypatch):
    task, ctx, root, _, host, _, _ = live
    tree = ast.parse(Path(published_retitle.__file__).read_text(encoding="utf-8"))
    imported = [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    assert not [m for m in imported if "lane_publish" in m] and not [m for m in imported if m.endswith("bilibili_member_api")]

    def only_in_root(owner, name):
        original = getattr(owner, name)

        def guard(*args, **kwargs):
            assert root.active, f"{owner.__name__ if hasattr(owner, '__name__') else owner}.{name} called outside the root tool"
            return original(*args, **kwargs)
        monkeypatch.setattr(owner, name, guard)

    for owner, name in ((registry, "ledger_add"), (registry, "locked"), (registry, "first_upload_locked"),
                        (registry, "ledger_rows"), (registry, "load"), (registry, "rebind"), (Config, "load"),
                        (metadata, "run"), (metadata, "plan"), (metadata, "verify_live")):
        only_in_root(owner, name)
    assert _run(task) == 0 and len(host.edits) == 1 and root.names.count("retitle-run") == 1


def test_published_retitle_readback_failure_resumes_read_only_then_finishes(live, monkeypatch, capsys):
    task, ctx, root, judge, host, bvid, old = live
    old_public = dict(host.public[bvid])
    edit = host.edit_archive
    original_fetch = metadata.bili.FETCH
    fail_readback = {"next": False}

    def delayed(payload):
        result = edit(payload)
        host.public[bvid] = old_public
        fail_readback["next"] = True
        return result

    def fetch(url):
        if fail_readback["next"] and "/web-interface/view" in url:
            fail_readback["next"] = False
            raise OSError("synthetic public readback failure")
        return original_fetch(url)

    monkeypatch.setattr(host, "edit_archive", delayed)
    monkeypatch.setattr(metadata.bili, "FETCH", fetch)
    receipt = (ctx.clip_dir / title_acceptance.RECEIPT).read_bytes()
    assert _run(task) != 0
    assert "RETITLE_SENT_UNVERIFIED" in capsys.readouterr().out
    assert root.names == ["retitle-pending", "retitle-plan-dry", "retitle-plan", "retitle-run", "retitle-pending", "retitle-verify"]
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == old
    assert (ctx.clip_dir / title_acceptance.RECEIPT).read_bytes() == receipt
    assert [r["event"] for r in _ledger() if r["event"].startswith("RETITLE")] == [registry.RETITLE_SENT]
    assert ClipState.load(ctx.state.path).data["retitle_sent_unverified"]["title"].endswith(NEW)
    assert cli.main(["status", "--task-dir", str(task), "--cid", "clip"]) == 0
    assert "RETITLE_SENT_UNVERIFIED" in capsys.readouterr().out
    calls, sent = len(judge.calls), len(root.calls)
    # Again: only the question and the read-back go to the tool, never a plan or a second edit.
    assert _run(task) != 0 and len(host.edits) == 1 and len(judge.calls) == calls
    assert root.names[sent:] == ["retitle-pending", "retitle-verify"]
    with monkeypatch.context() as patch:
        patch.setattr(metadata.Publish, "load", lambda: type("Wait", (), {"public_wait_s": 0})())
        assert _run(task) != 0
        assert "编辑未生效" in capsys.readouterr().out and len(host.edits) == 1
    host._publish(bvid)
    # The tool stops after writing the receipt and the registry row, before its ledger row: still unresolved, nothing local.
    original_add = registry.ledger_add

    def interrupt_terminal(event, **fields):
        if event == registry.RETITLE_VERIFIED:
            raise OSError("interrupted terminal ledger write")
        return original_add(event, **fields)

    monkeypatch.setattr(registry, "ledger_add", interrupt_terminal)
    assert _run(task) != 0 and len(host.edits) == 1 and registry.pending_retitle(bvid=bvid)
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == old
    monkeypatch.setattr(registry, "ledger_add", original_add)
    original_write = published_retitle._write_atomic
    monkeypatch.setattr(published_retitle, "_write_atomic", lambda *a, **k: (_ for _ in ()).throw(OSError("interrupted title write")))
    assert _run(task) != 0 and len(host.edits) == 1
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == old
    monkeypatch.setattr(published_retitle, "_write_atomic", original_write)
    # The tool closed its row on that read-back; the lane's own field still says unresolved, so the next run asks again.
    assert _ledger(registry.RETITLE_VERIFIED) and registry.pending_retitle(bvid=bvid) is None
    assert ClipState.load(ctx.state.path).data["retitle_sent_unverified"]
    assert _run(task) == 0 and len(host.edits) == 1 and len(judge.calls) == calls
    assert len(_ledger(registry.RETITLE_VERIFIED)) == 1
    assert title_acceptance.accepted(ctx.clip_dir)["title"].endswith(NEW)
    attempts = ClipState.load(ctx.state.path).data["retitle_attempts"]
    assert sum(a.get("new", "").endswith(NEW) for a in attempts) == 1
    # A lost edit response is also unresolved; the subsequent command only reads back.
    previous_public = dict(host.public[bvid])
    previous_title = (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8")

    def lost_response(payload):
        edit(payload)
        host.public[bvid] = previous_public
        raise OSError("synthetic lost edit response")

    monkeypatch.setattr(host, "edit_archive", lost_response)
    other_title = "她半分钟之后真的笑出了声"
    assert _run(task, other_title) != 0 and len(host.edits) == 2
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8") == previous_title
    assert [r["event"] for r in _ledger() if r["event"].startswith("RETITLE")][-1] == registry.RETITLE_SENT
    before_retry = len(judge.calls)
    host._publish(bvid)
    assert _run(task, other_title) == 0 and len(host.edits) == 2 and len(judge.calls) == before_retry


def test_published_retitle_pending_blocks_other_edits_at_the_lane_entries(live, monkeypatch, capsys):
    task, ctx, root, _, host, bvid, old = live
    old_public = dict(host.public[bvid])
    prior_plan, prior_journal = task / "prior-plan.json", task / "prior-journal.jsonl"
    metadata.plan(bvid=bvid, cid=None, title=old + "另一个", tags=None, desc_file=None, fix_source_line=False,
                  authorized_by="owner", quote="修订", out=prior_plan, journal=prior_journal, dry_run=False)
    edit = host.edit_archive

    def delayed(payload):
        result = edit(payload)
        host.public[bvid] = old_public
        return result

    monkeypatch.setattr(host, "edit_archive", delayed)
    assert _run(task) != 0
    sent = len(root.calls)
    assert _run(task, "她又说了一句别的话") == 2                  # another title: only the read-back of the first is allowed
    assert "RETITLE_SENT_UNVERIFIED" in capsys.readouterr().out and "retitle-plan" not in root.names[sent:]
    # The clip's other commands read only its own state field: no call to the tool.
    sent = len(root.calls)
    assert cli.main(["revise", "--task-dir", str(task), "--cid", "clip", "--reason", "修复", "--on-media-host"]) == 2
    assert "RETITLE_SENT_UNVERIFIED" in capsys.readouterr().out
    assert cli.main(["retitle", "--task-dir", str(task), "--cid", "clip", "--title", "别的标题",
                     "--by", "审核甲", "--reason", "更清楚", "--on-media-host"]) == 2
    assert "RETITLE_SENT_UNVERIFIED" in capsys.readouterr().out
    assert cli.main(["redo", "--task-dir", str(task), "--cid", "clip", "--from", "6", "--fresh-title", "--on-media-host"]) == 2
    assert "RETITLE_SENT_UNVERIFIED" in capsys.readouterr().out
    assert cli.main(["run", "--task-dir", str(task), "--cid", "clip", "--no-trim", "--on-media-host"]) == 2
    assert "RETITLE_SENT_UNVERIFIED" in capsys.readouterr().out
    assert cli.main(["record-title-receipt", "--task-dir", str(task), "--cid", "clip",
                     "--receipt", str(task / "absent"), "--on-media-host"]) == 2
    assert "RETITLE_SENT_UNVERIFIED" in capsys.readouterr().out
    assert len(root.calls) == sent
    # The lane's own entries on the publishing side (root): metadata and repair plan / run / verify-live.
    with pytest.raises(Refused, match="RETITLE_SENT_UNVERIFIED"):
        metadata.plan(bvid=bvid, cid=None, title=old, tags=None, desc_file=None, fix_source_line=False,
                      authorized_by="owner", quote="修订", out=task / "other-plan.json",
                      journal=task / "other-journal.jsonl", dry_run=True)
    with pytest.raises(Refused, match="RETITLE_SENT_UNVERIFIED"):
        metadata.run(plan_path=prior_plan, journal=prior_journal, dry_run=False)
    with pytest.raises(Refused, match="RETITLE_SENT_UNVERIFIED"):
        metadata.verify_live(plan_path=prior_plan, journal=prior_journal, out=task / "other-done.json")
    with pytest.raises(Refused, match="RETITLE_SENT_UNVERIFIED"):
        repair.plan(repair.VIDEO, manifest_path=task / "absent", bvid=bvid, out=task / "absent-plan",
                    journal=task / "absent-journal", preserve_tags=False, predecessor=None, dry_run=True)
    monkeypatch.setattr(repair, "_load_plan", lambda _path: (repair.VIDEO, {"plan_id": "p", "bvid": bvid}))
    with pytest.raises(Refused, match="RETITLE_SENT_UNVERIFIED"):
        repair.run(plan_path=task / "absent", journal=task / "absent-journal", dry_run=False)
    with pytest.raises(Refused, match="RETITLE_SENT_UNVERIFIED"):
        repair.verify_live(plan_path=task / "absent", journal=task / "absent-journal", out=task / "absent-done")
    _, other = _first(host, task.parent / "other-publication", capsys, title=old, name="other-clip")
    other_plan = metadata.plan(bvid=other["bvid"], cid=None, title=old + "另一个", tags=None, desc_file=None,
        fix_source_line=False, authorized_by="owner", quote="修订", out=task / "other-clip-plan.json",
        journal=task / "other-clip-journal.jsonl", dry_run=True)
    assert other_plan["bvid"] == other["bvid"]
    assert len(host.edits) == 1
    # The read-only question and a person's conclusion, both root subcommands.
    pending_id = registry.pending_retitle(bvid=bvid)["plan_id"]
    assert tool_cli.main(["retitle-not-applied", "--plan-id", "nope", "--by", "审核甲", "--reason", "查过"]) == 3
    assert tool_cli.main(["retitle-not-applied", "--plan-id", pending_id, "--by", " ", "--reason", "查过"]) == 2
    capsys.readouterr()
    assert tool_cli.main(["retitle-pending", "--bvid", bvid]) == 0
    assert capsys.readouterr().out.strip().splitlines()[-1] == f"pending {pending_id}"
    host.archives[bvid]["title"] = old
    host.archives[bvid]["videos"][0]["title"] = old
    host._publish(bvid)
    assert tool_cli.main(["retitle-not-applied", "--plan-id", pending_id, "--by", "审核甲", "--reason", "人工查明未生效并决定重发"]) == 0
    assert tool_cli.main(["retitle-pending", "--cid", "clip"]) == 0
    assert capsys.readouterr().out.strip().splitlines()[-1].endswith("none")
    # The lane's own field still says unresolved: the same command clears it (and does not send), then a person reruns it.
    assert _run(task) == 2 and "未结案状态已清除" in capsys.readouterr().out and len(host.edits) == 1
    assert "retitle_sent_unverified" not in ClipState.load(ctx.state.path).data
    assert _run(task) != 0 and len(host.edits) == 2


def test_published_retitle_changed_submission_type_stays_unverified(live, monkeypatch, capsys):
    task, ctx, root, _, host, bvid, old = live
    edit = host.edit_archive

    def changed_type(payload):
        result = edit(payload)
        host.public[bvid]["copyright"] = 1
        return result

    monkeypatch.setattr(host, "edit_archive", changed_type)
    before = (ctx.clip_dir / title_acceptance.RECEIPT).read_bytes()
    assert _run(task) != 0
    output = capsys.readouterr().out
    assert "RETITLE_SENT_UNVERIFIED" in output and "投稿类型" in output
    assert tool_cli.main(["retitle-pending", "--bvid", bvid]) == 0
    assert capsys.readouterr().out.strip().splitlines()[-1].startswith("pending ")
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == old
    assert (ctx.clip_dir / title_acceptance.RECEIPT).read_bytes() == before
    assert registry.rows_for(registry.load()["entries"], bvid=bvid)[0]["publication_reconciliation"]["title"] == old
    assert len(host.edits) == 1 and not _ledger(registry.RETITLE_VERIFIED)
    host.public[bvid]["copyright"] = host.archives[bvid]["copyright"]
    assert _run(task) == 0 and len(host.edits) == 1


def test_published_retitle_platform_refusal_is_a_conclusion_and_its_plan_directory_is_kept_as_evidence(live, monkeypatch, capsys, ticking_clock):
    task, ctx, root, _, host, bvid, old = live

    def refused(_payload):
        raise RuntimeError("edit failed: {'code': 21001, 'message': '标题不合规'}")

    monkeypatch.setattr(host, "edit_archive", refused)
    before = _snapshot(task)
    assert _run(task) == 2
    assert "创作中心明确拒绝" in capsys.readouterr().out
    assert [(r["event"], r.get("confirmed_by")) for r in _ledger() if r["event"].startswith("RETITLE")] == [
        (registry.RETITLE_SENT, None), (registry.RETITLE_NOT_APPLIED, "platform")]
    assert "21001" in _ledger(registry.RETITLE_NOT_APPLIED)[0]["reason"]
    assert registry.pending_retitle(bvid=bvid) is None and "retitle_sent_unverified" not in ClipState.load(ctx.state.path).data
    # a send row was written for this plan: its directory (plan, journal, intent, judge records) stays
    kept = list((ctx.clip_dir / "upload").glob("retitle-*"))
    assert len(kept) == 1 and (kept[0] / "plan.json").is_file() and (kept[0] / "record.json").is_file()
    # the marker came and went through saves of the state file: only its `updated_at` differs from before the command
    assert _without_updated_at({k: v for k, v in _snapshot(task).items() if "/upload/retitle-" not in k}) == _without_updated_at(before)


def _kill():
    raise KeyboardInterrupt("the lane process was killed")


def _unresolved(live, monkeypatch, capsys):
    """An edit sent whose read-back shows the old page: the plan, the ledger row and the clip's marker all stand."""
    task, ctx, root, _, host, bvid, old = live
    old_public, edit = dict(host.public[bvid]), host.edit_archive

    def delayed(payload):
        result = edit(payload)
        host.public[bvid] = old_public
        return result

    monkeypatch.setattr(host, "edit_archive", delayed)
    assert _run(task) != 0
    capsys.readouterr()


def test_the_marker_is_written_before_the_run_so_a_killed_lane_still_blocks_the_other_commands(live, capsys):
    task, ctx, root, _, host, bvid, old = live
    root.before_run = _kill                                   # killed after the plan, before the tool was asked to send
    with pytest.raises(KeyboardInterrupt):
        _run(task)
    marker = ClipState.load(ctx.state.path).data["retitle_sent_unverified"]
    assert marker["status"] == published_retitle.SENDING and marker["title"].endswith(NEW)
    assert cli.main(["revise", "--task-dir", str(task), "--cid", "clip", "--reason", "修复", "--on-media-host"]) == 2
    assert "RETITLE_SENT_UNVERIFIED" in capsys.readouterr().out and not host.edits
    # killed after the tool wrote its send row and sent, before the lane did any bookkeeping
    root.before_run, root.after_run = None, _kill
    with pytest.raises(KeyboardInterrupt):
        _run(task)
    assert registry.pending_retitle(bvid=bvid) and len(host.edits) == 1
    assert ClipState.load(ctx.state.path).data["retitle_sent_unverified"]["status"] == published_retitle.SENDING
    assert cli.main(["redo", "--task-dir", str(task), "--cid", "clip", "--from", "6", "--fresh-title", "--on-media-host"]) == 2
    assert "RETITLE_SENT_UNVERIFIED" in capsys.readouterr().out
    root.after_run = None
    assert _run(task) == 0 and len(host.edits) == 1                       # the same command only reads back


def test_a_marker_the_ledger_never_heard_of_is_cleared_and_the_request_goes_on(live, capsys):
    task, ctx, root, _, host, bvid, old = live
    root.before_run = _kill
    with pytest.raises(KeyboardInterrupt):
        _run(task)
    root.before_run = None
    (stale,) = (ctx.clip_dir / "upload").glob("retitle-*")
    assert not _ledger(registry.RETITLE_SENT)
    assert _run(task) == 0                                                # no send row, no conclusion: it never went out
    output = capsys.readouterr().out
    assert "按从未发出处理" in output and len(host.edits) == 1 and not stale.exists()
    assert "retitle_sent_unverified" not in ClipState.load(ctx.state.path).data
    assert [r["event"] for r in _ledger() if r["event"].startswith("RETITLE")] == [registry.RETITLE_SENT, registry.RETITLE_VERIFIED]


def test_a_title_that_is_already_live_is_not_sent_and_leaves_no_marker_or_directory(live, capsys, ticking_clock):
    task, ctx, root, _, host, bvid, old = live
    state_before = _state_bytes(task)

    def somebody_edited():
        args = root.calls[-1][1]
        planned = json.loads(Path(args[args.index("--plan") + 1]).read_text(encoding="utf-8"))["target"]
        host.archives[bvid]["title"], host.archives[bvid]["tag"] = planned["title"], ",".join(planned["tags"])   # title and tags: both live

    root.before_run = somebody_edited
    assert _run(task) == 2
    assert "没有发出任何编辑" in capsys.readouterr().out
    assert root.names[-1] == "retitle-run" and not host.edits and not _ledger(registry.RETITLE_SENT)
    assert "retitle_sent_unverified" not in ClipState.load(ctx.state.path).data
    assert not list((ctx.clip_dir / "upload").glob("retitle-*"))
    assert (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip() == old
    assert _state_bytes(task) == state_before                              # nothing was sent: the state file is as it was


def test_a_verified_title_is_finished_whatever_happened_locally_meanwhile(live, tmp_path, monkeypatch, capsys):
    task, ctx, root, _, host, bvid, old = live
    _unresolved(live, monkeypatch, capsys)
    _asset(tmp_path, monkeypatch)                                         # the owner decided a title while the edit was unconfirmed
    title_file = ctx.clip_dir / "title/title.txt"
    title_file.write_text("别人改的标题\n", encoding="utf-8")
    host._publish(bvid)
    original = published_retitle._write_atomic
    monkeypatch.setattr(published_retitle, "_write_atomic", lambda *a, **k: (_ for _ in ()).throw(OSError("crash while finishing")))
    assert _run(task) == 2 and len(host.edits) == 1
    assert "retitle_sent_unverified" in ClipState.load(ctx.state.path).data       # not finished: the next run completes it
    monkeypatch.setattr(published_retitle, "_write_atomic", original)
    capsys.readouterr()
    assert _run(task) == 0 and len(host.edits) == 1
    done = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert title_file.read_text(encoding="utf-8").strip() == done["title"] and done["title"].endswith(NEW)
    assert any("频道主" in n for n in done["notes"]) and any("本地标题" in n for n in done["notes"])
    state = ClipState.load(ctx.state.path)
    assert "retitle_sent_unverified" not in state.data and state.data["cover_text_recheck_pending"]["title"] == done["title"]
    attempt = state.data["retitle_attempts"][-1]
    assert attempt["new"] == done["title"] and attempt["notes"] == done["notes"]
    assert title_acceptance.accepted(ctx.clip_dir)["by"] == "reviewer" and len(_ledger(registry.RETITLE_VERIFIED)) == 1


def test_status_prints_a_malformed_marker_as_text_and_never_raises(live, capsys, monkeypatch):
    task, ctx, root, _, host, bvid, old = live
    state = ClipState.load(ctx.state.path)
    for bad in ("garbage", {"title": 3}):
        state.data["cover_text_recheck_pending"] = bad
        state.data["retitle_sent_unverified"] = "garbage"
        state.save()
        assert cli.main(["status", "--task-dir", str(task), "--cid", "clip"]) == 0
        single = capsys.readouterr().out
        assert "封面字待重判" in single or "不完整" in single
        assert "RETITLE_SENT_UNVERIFIED 标记不完整" in single
        from src.autoslice.manual_lane import cover_guests, discover, song_day

        monkeypatch.setattr(cli, "_streak_line", lambda _task: "")
        monkeypatch.setattr(discover, "ledger_lines", lambda _task: [])
        monkeypatch.setattr(song_day, "ledger_lines", lambda _task: [])
        monkeypatch.setattr(cover_guests, "wanted_lines", lambda _task: [])
        assert cli.main(["status", "--task-dir", str(task)]) == 0
        listed = capsys.readouterr().out
        assert "片 clip" in listed and "RETITLE_SENT_UNVERIFIED 标记不完整" in listed
    assert cli.main(["revise", "--task-dir", str(task), "--cid", "clip", "--reason", "修复", "--on-media-host"]) == 2


def test_the_run_is_bound_to_the_plan_bytes_the_lane_planned(live, capsys):
    task, ctx, root, _, host, bvid, old = live

    def tamper():
        plan = Path(root.calls[-1][1][root.calls[-1][1].index("--plan") + 1])
        value = json.loads(plan.read_text(encoding="utf-8"))
        value["note"] = "changed after the plan was made"
        plan.write_text(json.dumps(value), encoding="utf-8")

    root.before_run = tamper
    assert _run(task) == 2
    assert not host.edits and not _ledger(registry.RETITLE_SENT)
    assert "retitle_sent_unverified" not in ClipState.load(ctx.state.path).data
