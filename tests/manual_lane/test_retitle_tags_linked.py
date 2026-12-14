"""A title that goes out brings its tags with it: tags are made from the new title, the final subtitles and the title chain's reading
of the clip, in the same step (U699).  A revision that keeps the title keeps the tags online (successor tests)."""

from __future__ import annotations

import ast
import inspect
import json
import re
from dataclasses import replace
from pathlib import Path

import pytest
from test_lane_publish import _first, host as fake_bili_host  # noqa: F401 - pytest fixture of `live`
from test_published_retitle import NEW, _run, live  # noqa: F401 - `live` is a pytest fixture
from test_title_frame_retitle import _ready, _retitle

from src.autoslice.manual_lane import cli, redo, stage_package, step10_commands, step7_tags
from src.autoslice.manual_lane.input_guard import InputUnreadable
from src.autoslice.manual_lane.runner import run_clip
from src.autoslice.manual_lane.stages import STEPS
from src.autoslice.manual_lane.state import ClipState

MANUAL_LANE = Path(step7_tags.__file__).parent


def _read(ctx) -> dict:
    return json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))["understanding"]["merged"]


def _tag_prompt_files(remote) -> dict:
    return {k.rsplit("/tags/", 1)[1]: v for k, v in remote.files.items() if "/tags/" in k}


# ---------- a published title edit: title and tags in one metadata edit -------------------------------------------------------
def test_published_retitle_sends_new_title_and_tags_made_from_it_in_one_plan(live):
    task, ctx, root, _, host, bvid, old = live
    root.tags_answer = lambda call: {"status": "OK", "final_tags": ["李豆沙", "虚拟主播", "直播切片", "破防"]}
    assert _run(task) == 0
    title = (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip()
    assert title.endswith(NEW)
    [call] = root.tags_calls                               # the tool was asked once, for the new title (not the old one)
    assert call["title"] == title != old
    assert call["srt"] == (ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8")
    merged = _read(ctx)
    assert call["reading"]["main_line"] == merged["main_line"].strip()
    assert [r["why"] for r in call["reading"]["landings"]] == [r["why"] for r in merged["landings"]]   # the landings' reasons arrive
    plan, dry = root.args("retitle-plan"), root.args("retitle-plan-dry")
    for args in (plan, dry):                               # one edit: the same plan carries the title and the tags
        assert args[args.index("--title") + 1] == title
        assert args[args.index("--tags") + 1] == "李豆沙,虚拟主播,直播切片,破防"
    assert [n for n in root.names if n != "retitle-pending"].index("retitle-plan") >= 0
    assert host.archives[bvid]["title"] == title and host.archives[bvid]["tag"] == "李豆沙,虚拟主播,直播切片,破防"
    assert len(host.edits) == 1                            # not a title edit followed by a tags edit
    attempt = ClipState.load(ctx.state.path).data["retitle_attempts"][-1]
    assert attempt["tags"] == ["李豆沙", "虚拟主播", "直播切片", "破防"]


def test_a_hand_made_metadata_plan_with_a_new_title_and_no_tags_is_not_refused_it_keeps_the_live_tags(fake_bili_host, tmp_path, capsys):
    """The publishing tool does not tie a title edit to tags (reported, not changed here: the lane's own entry always sends both).
    Without `--tags` the plan's tags are the live ones, so a title changed by hand that way goes out with the old tags."""
    from src.autoslice.lane_publish.cli import main

    _first(fake_bili_host, tmp_path, capsys, title="【主播】旧标题")
    capsys.readouterr()
    bvid = next(iter(fake_bili_host.archives))
    plan = tmp_path / "p.json"
    assert main(["metadata-plan", "--bvid", bvid, "--title", "【主播】新标题", "--authorized-by", "维护者", "--quote", "改",
                 "--out", str(plan), "--journal", str(tmp_path / "j.jsonl")]) == 0
    target = json.loads(plan.read_text(encoding="utf-8"))["target"]
    assert target["title"] == "【主播】新标题"
    assert target["tags"] == ["虚拟主播", "切片"] == [t for t in fake_bili_host.archives[bvid]["tag"].split(",")]


def test_a_revision_gets_a_given_title_through_the_same_entry_with_its_tags_in_the_same_plan(live):
    """A revision of a published clip (`revised_from`, which keeps the online title in step 6) changes title only by this entry: it
    takes a title it is given (`--title`, with the reviewer's name and reason), and the plan it sends carries tags made from it."""
    task, ctx, root, _, host, bvid, _old = live
    state = ClipState.load(ctx.state.path)
    state.data["revised_from"] = {"cid": "clip0", "reason": "封面与字幕修订", "at": "2026-12-06T18:09:46Z"}
    state.save()
    root.tags_answer = lambda call: {"status": "OK", "final_tags": ["李豆沙", "虚拟主播", "直播切片", "破防"]}
    assert _run(task) == 0
    plan = root.args("retitle-plan")
    assert plan[plan.index("--title") + 1].endswith(NEW) and plan[plan.index("--tags") + 1] == "李豆沙,虚拟主播,直播切片,破防"
    assert host.archives[bvid]["title"].endswith(NEW) and len(host.edits) == 1


@pytest.mark.parametrize("answer", [{"status": "OK_NO_LLM", "final_tags": ["李豆沙"]},
                                    {"status": "OK", "final_tags": ["李豆沙", "李豆沙"]},
                                    {"status": "FAILED", "final_tags": []}])
def test_published_retitle_sends_nothing_when_the_tags_are_not_made(live, capsys, answer):
    task, ctx, root, _, host, bvid, old = live
    root.tags_answer = lambda call: answer
    assert _run(task) == 2
    assert "标签没有生成" in capsys.readouterr().out
    assert not host.edits and host.archives[bvid]["title"] == old
    assert "retitle-plan" not in root.names and not list((ctx.clip_dir / "upload").glob("retitle-*"))


def test_published_retitle_without_a_reading_record_still_makes_tags_from_title_and_subtitles(live):
    task, ctx, root, _, host, _, _ = live
    path = ctx.clip_dir / "title/candidates.json"       # a clip whose title did not come from the chain: no reading in its record
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["understanding"]
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert _run(task) == 0 and root.tags_calls[0]["reading"] is None


def test_a_reading_record_that_is_there_but_broken_stops_the_edit(live, capsys):
    task, ctx, root, _, host, _, old = live
    path = ctx.clip_dir / "title/candidates.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["understanding"]["merged"]["landings"]
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert _run(task) == 2
    assert "读片结果" in capsys.readouterr().out and not host.edits and not root.tags_calls


# ---------- step 7 gets the reading ------------------------------------------------------------------------------------------
def test_step7_hands_the_reading_to_the_tag_tool(live):
    _task, ctx, _root, _, _host, _, _ = live
    remote = ctx.adapters.remote
    first = next(body for name, body in remote.scripts if name == "s7-tags")
    assert "/tags/tags.json /r/clip/tags/reading.json'" in first.replace(ctx.remote_dir, "/r/clip")
    reading = json.loads(_tag_prompt_files(remote)["reading.json"])
    merged = _read(ctx)
    assert [r["why"] for r in reading["landings"]] == [r["why"] for r in merged["landings"]]
    assert reading["who_is_who"] == [{"term": r["term"], "means": r["means"]} for r in merged["who_is_who"]]
    assert (ctx.clip_dir / "tags/reading.json").is_file()      # kept beside tags.json


def test_reading_of_reads_only_the_record_and_names_a_broken_one(tmp_path):
    clip = tmp_path / "clip"
    (clip / "title").mkdir(parents=True)
    assert step7_tags.reading_of(clip) is None                              # no title-chain record: no reading
    (clip / "title/candidates.json").write_text(json.dumps({"chosen": 0}), encoding="utf-8")
    assert step7_tags.reading_of(clip) is None                              # a record without a reading
    (clip / "title/candidates.json").write_text(json.dumps({"understanding": {"merged": {"main_line": "x"}}}), encoding="utf-8")
    with pytest.raises(InputUnreadable):
        step7_tags.reading_of(clip)


# ---------- members: every road that changes a title -------------------------------------------------------------------------
def test_unpublished_retitle_rebuilds_tags_from_the_new_title_and_the_reading(tmp_path, monkeypatch):
    """An unpublished clip's retitle (cli retitle, the review's title fix) forgets step 7; the rerun makes the tags from the new title."""
    ctx, remote, _cpa = _ready(tmp_path, monkeypatch)
    assert _retitle(tmp_path) == 0
    before = len(remote.scripts)
    report = run_clip(replace(ctx, state=ClipState.load(ctx.state.path)), STEPS)
    assert report.stopped_at is None, report.reason
    assert [n for n, _ in remote.scripts[before:]].count("s7-tags") == 1
    files = _tag_prompt_files(remote)
    assert files["title.txt"].decode().strip() == (ctx.clip_dir / "title/title.txt").read_text(encoding="utf-8").strip()
    assert "半分钟后真的破防了" in files["title.txt"].decode() and json.loads(files["reading.json"])["landings"]


def test_every_road_that_changes_a_title_forgets_step_7():
    """The unpublished roads (cli retitle, review title fix, redo from step 6) reach step 7 through these two tables."""
    assert "tags" in stage_package.REWIND_TITLE
    assert "tags" in {s.key for s in redo.closure(redo.resolve_step("title_cover"))}


# ---------- a road added later --------------------------------------------------------------------------------------------------
def test_a_title_edit_command_cannot_be_built_without_tags():
    """lane_publish `metadata-plan --title` with no tags is the failure (BV1JNCVzbEsP: title changed, tags left)."""
    assert inspect.signature(step10_commands.retitle_plan).parameters["tags"].default is inspect.Parameter.empty
    for path in MANUAL_LANE.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) == "retitle_plan":
                assert any(k.arg == "tags" or k.arg is None for k in node.keywords), f"{path.name}:{node.lineno} sends a title with no tags"


TITLE_WRITERS = {   # every module that writes title/title.txt, and how its titles reach the tags
    "published_retitle.py": "tags made in the same run and sent in the same metadata edit (run_tag_tool)",
    "review_cover.py": "the review's title: stage_package._review_rewind forgets step 7 (REWIND_TITLE)",
    "stage_package.py": "_title_fix: callers rewind step 7 (REWIND_TITLE) or, on a published clip, make the tags (published_retitle)",
    "title_batch_lock.py": "step 6's claim of its title (step6_title._title_goes_out): step 7 depends on step 6 (redo.closure)",
}


def _writes_title_file(tree: ast.AST) -> bool:
    """Whether the module writes title/title.txt: a write call on that literal's path, or on a name assigned from it."""
    holds = lambda node: any(isinstance(n, ast.Constant) and n.value == "title/title.txt" for n in ast.walk(node))
    names = {t.id for n in ast.walk(tree) if isinstance(n, ast.Assign) and holds(n.value) for t in n.targets if isinstance(t, ast.Name)}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in {"write_text", "write_bytes"}:
            if holds(func.value) or (isinstance(func.value, ast.Name) and func.value.id in names):
                return True
        if getattr(func, "id", getattr(func, "attr", "")) == "_write_atomic" and node.args:
            if holds(node.args[0]) or (isinstance(node.args[0], ast.Name) and node.args[0].id in names):
                return True
    return False


def test_a_new_writer_of_the_title_file_must_say_how_its_titles_get_tags():
    """Red when a module that writes title/title.txt is not in TITLE_WRITERS: add it with the way its title reaches the tags
    (rewind step 7, or tags made by run_tag_tool and sent with the title), and a test of that way."""
    writers = {p.name for p in MANUAL_LANE.glob("*.py") if _writes_title_file(ast.parse(p.read_text(encoding="utf-8")))}
    assert writers <= set(TITLE_WRITERS), f"unclassified writers of the title file: {sorted(writers - set(TITLE_WRITERS))}"
    assert {"title_batch_lock.py"} <= writers      # the scan still sees the known ones


# ---------- the knowledge graph's lines reach the tag tool through the reading interface the title chain uses -----------------------
def _with_subtitles(ctx, *lines):
    from src.autoslice.manual_lane import subtitle_track

    cues = [{"start_s": float(i), "end_s": i + 0.9, "text": text, "speaker": None} for i, text in enumerate(lines)]
    (ctx.clip_dir / "subs").mkdir(exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(subtitle_track.format_blocks(cues, labels=False), encoding="utf-8")
    (ctx.clip_dir / "speaker/speaker.srt").unlink(missing_ok=True)


def test_the_graph_lines_of_the_words_a_clip_names_go_to_the_tag_tool(live):
    _task, ctx, _root, *_ = live
    _with_subtitles(ctx, "按0键开始", "哪个是0键啊", "哦，按O键")
    reading = step7_tags.reading_for_tags(ctx)
    assert "0/1" in reading["graph"] or "0＝受" in reading["graph"]               # the graph's accepted line for the circle's 0
    assert reading["landings"]                                                    # beside the title chain's own reading


def test_a_graph_line_carries_the_circles_way_of_writing_its_tags_only_when_the_policy_has_one(live):
    """The node the circle file gives a tag form (0/1) has its own graph line end with it; a node with no form (嗦面) has none."""
    from src.autoslice.upload_tag_policy import load_selected_upload_tag_policy

    _task, ctx, _root, *_ = live
    [form] = load_selected_upload_tag_policy().node_tag_forms
    _with_subtitles(ctx, "按0键开始", "哪个是0键啊", "哦，按O键")
    rows = step7_tags.reading_for_tags(ctx)["graph"].splitlines()
    [zero] = [r for r in rows if r.startswith("- 0/1（词条）")]
    assert zero.endswith("标签写法：" + "、".join(form.tags))
    assert sum("标签写法" in r for r in rows) == 1                              # no other line is given one
    _with_subtitles(ctx, "我开嗦了", "长嗦一口")
    rows = step7_tags.reading_for_tags(ctx)["graph"].splitlines()
    assert any(r.startswith("- 嗦面（词条）") for r in rows) and not any("标签写法" in r for r in rows)


def test_a_digit_that_is_not_the_circles_word_brings_no_graph_line(live):
    """Counting, times and numbers are no 0 of the circle: 受 is not offered to a clip that only has the digit in a number."""
    _task, ctx, _root, *_ = live
    _with_subtitles(ctx, "第10名，2020年", "一共0.4秒", "等一下，数到100")
    assert "graph" not in (step7_tags.reading_for_tags(ctx) or {})


def test_a_clip_with_no_circle_word_gets_tags_remade_for_the_new_title_and_the_base_tags_stay(live):
    """A retitle of a clip with no circle word: tags are made again from the new title, the four base tags stay, nothing circle-made is added."""
    from src.autoslice.upload_tag_policy import load_selected_upload_tag_policy

    task, ctx, root, _, host, bvid, _old = live
    _with_subtitles(ctx, "今天吃什么", "吃面吧")
    base = list(load_selected_upload_tag_policy().base_tags)
    root.tags_answer = lambda call: {"status": "OK", "final_tags": [*base, "吃播"]}
    assert _run(task) == 0
    [call] = root.tags_calls
    assert "graph" not in (call["reading"] or {})
    assert host.archives[bvid]["tag"] == ",".join([*base, "吃播"])
