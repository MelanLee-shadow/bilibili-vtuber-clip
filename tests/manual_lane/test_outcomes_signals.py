"""Every import the owner decides leaves usable rows in calibration/outcomes.jsonl, whichever way it comes in (outcomes.py).

All of them go through the ordinary import entry (`import-subtitles`, cli.cmd_import_subtitles).  What the pipeline knew
while writing a sentence is read from the step-3 run that wrote it (outcomes.step3_run), not from the import's own doubt
table, which an import rewrites.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest
from fakes import FakeRemote, make_ctx

from src.autoslice.manual_lane import cli, outcomes, step_import
from src.autoslice.manual_lane.runner import Adapters, Ctx
from src.autoslice.manual_lane.state import ClipState

WRITTEN = ["谢谢你喜欢熊老哥", "今天吃了火锅", "明天去爬山"]
OWNER = ["谢谢你喜欢熊猫", "今天吃了火锅", "明天去爬山"]
STEP3_TABLE = [
    {"id": "d001", "final_text": WRITTEN[0], "state": "ADOPT", "confidence": "低", "runs_same": 1, "affects_meaning": True},
    {"id": "d002", "final_text": WRITTEN[1], "state": "KEEP", "confidence": "高", "runs_same": 3, "affects_meaning": False},
    {"id": "d003", "final_text": WRITTEN[2], "state": "KEEP", "confidence": "高", "runs_same": 2, "affects_meaning": False}]


def _srt(lines):
    return "\n\n".join(f"{i}\n00:00:0{i},000 --> 00:00:0{i + 1},000\n{t}" for i, t in enumerate(lines, 1)) + "\n"


def _push(root: Path, final, baseline=None, speaker=False) -> Path:
    (root / "subs").mkdir(parents=True)
    (root / "subs/final.srt").write_text(_srt(final), encoding="utf-8")
    if baseline is not None:
        (root / "subs/baseline.srt").write_text(_srt(baseline), encoding="utf-8")
    if speaker:
        (root / "speaker").mkdir()
        (root / "speaker/speaker.srt").write_text(_srt([f"[李豆沙] {t}" for t in final]), encoding="utf-8")
        (root / "speaker/speakers.json").write_text(json.dumps(
            [{"start_s": i, "end_s": i + 1, "text": t, "speaker": "李豆沙"} for i, t in enumerate(final, 1)],
            ensure_ascii=False), encoding="utf-8")
    return root


def _step3_wrote(ctx, table=STEP3_TABLE, text=WRITTEN) -> None:
    """What step 3 leaves on a clip nothing was imported into: its subtitles and its doubt table."""
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(_srt(text), encoding="utf-8")
    (ctx.clip_dir / "subs/doubts.json").write_text(json.dumps(table, ensure_ascii=False), encoding="utf-8")


def _import(task: Path, cid: str, push: Path, decided_by: str | None = "owner") -> None:
    """`import-subtitles` and then step 3 of the clip, which is what writes the import's own subs/ files (and its doubt table)."""
    assert cli.cmd_import_subtitles(argparse.Namespace(
        task_dir=str(task), cid=cid, source_dir=str(push), source="push", authority="a", decided_by=decided_by)) == 0
    state = ClipState.load(task / "state" / f"{cid}.json")
    ctx = Ctx(state=state, session=state.data["session"], clip_dir=task / "clips" / cid, remote_dir="/r/clip",
              adapters=Adapters(remote=FakeRemote(), cpa=None, danmaku=None))
    assert step_import._step3_import(ctx, state.data["imported"]).ok


def _successor(task: Path, root_ctx, cid: str) -> None:
    """A clip made from the root one (trim / revise): born with no step-3 files of its own, its doubt table empty."""
    clip = {**root_ctx.state.data["clip"], "cid": cid}
    state = ClipState.create(task / "state" / f"{cid}.json", clip=clip, session=root_ctx.state.data["session"])
    state.data["imported"] = {"source": "revise", "from": "x", "authority": "a", "files": {}, "at": "t"}      # born from its predecessor's import
    state.save()
    (task / "clips" / cid / "subs").mkdir(parents=True)
    (task / "clips" / cid / "subs/doubts.json").write_text("[]", encoding="utf-8")


def _rows(task: Path) -> list[dict]:
    path = task / outcomes.FILE
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.is_file() else []


def _ctx(tmp_path):
    return make_ctx(tmp_path, remote=FakeRemote(), cpa=None)


def test_a_plain_owner_import_reads_the_signals_of_the_step_3_run(tmp_path):
    ctx = _ctx(tmp_path)
    _step3_wrote(ctx)
    _import(tmp_path, "clip", _push(tmp_path / "push", OWNER, baseline=WRITTEN))
    rows = _rows(tmp_path)
    assert [(r["pipeline"], r["owner"], r["text_changed"], r["signals"]) for r in rows] == [
        (WRITTEN[0], OWNER[0], True, "step3"), (WRITTEN[1], OWNER[1], False, "step3"), (WRITTEN[2], OWNER[2], False, "step3")]
    assert [(r["state"], r["confidence"], r["runs_same"], r["affects_meaning"]) for r in rows] == [
        ("ADOPT", "低", 1, True), ("KEEP", "高", 3, False), ("KEEP", "高", 2, False)]


def test_a_later_import_into_the_same_clip_still_reads_the_step_3_run_not_the_earlier_import_s_table(tmp_path):
    ctx = _ctx(tmp_path)
    _step3_wrote(ctx)
    _import(tmp_path, "clip", _push(tmp_path / "hand", WRITTEN), decided_by=None)      # an agent's hand push: rewrites subs/doubts.json
    assert json.loads((ctx.clip_dir / "subs/doubts.json").read_text(encoding="utf-8")) == []      # step 3's table is gone
    _import(tmp_path, "clip", _push(tmp_path / "owner", OWNER, baseline=WRITTEN))
    rows = _rows(tmp_path)
    assert [r["signals"] for r in rows] == ["step3"] * 3
    assert [r["runs_same"] for r in rows] == [1, 3, 2]


@pytest.mark.parametrize("ending", ["_r2", "_trim", "_trim_r3"])
def test_a_successor_the_owner_imports_into_reads_the_signals_of_the_run_it_descends_from(tmp_path, ending):
    ctx = _ctx(tmp_path)
    _step3_wrote(ctx)
    _import(tmp_path, "clip", _push(tmp_path / "first", OWNER, baseline=WRITTEN))      # the root's own import rewrites its table
    successor = f"clip{ending}"
    _successor(tmp_path, ctx, successor)
    _import(tmp_path, successor, _push(tmp_path / "second", ["谢谢你喜欢熊猫", "今天吃火锅", "明天去爬山"], baseline=OWNER))
    rows = [r for r in _rows(tmp_path) if r["cid"] == successor]
    assert [r["pipeline"] for r in rows] == OWNER
    # the first sentence is no longer the one the writer wrote (the owner changed it in the first import): no signals to give
    assert [r["signals"] for r in rows] == ["no-match", "step3", "step3"]
    assert (rows[1]["confidence"], rows[1]["runs_same"]) == ("高", 3) and rows[0]["confidence"] is None


def test_a_linked_session_import_without_a_baseline_is_read_against_the_text_step_3_wrote(tmp_path):
    ctx = _ctx(tmp_path)
    _step3_wrote(ctx)
    _import(tmp_path, "clip", _push(tmp_path / "push", OWNER, speaker=True))
    rows = _rows(tmp_path)
    assert [(r["pipeline"], r["owner"], r["signals"]) for r in rows] == [
        (WRITTEN[0], OWNER[0], "step3"), (WRITTEN[1], OWNER[1], "step3"), (WRITTEN[2], OWNER[2], "step3")]
    assert rows[0]["confidence"] == "低" and rows[1]["runs_same"] == 3


def test_marking_an_import_already_made_as_his_decision_records_it(tmp_path):
    ctx = _ctx(tmp_path)
    _step3_wrote(ctx)
    push = _push(tmp_path / "push", OWNER, baseline=WRITTEN)
    _import(tmp_path, "clip", push, decided_by=None)
    assert _rows(tmp_path) == []
    _import(tmp_path, "clip", push, decided_by="owner")        # same files, only the mark is added: import_redo says review_only
    assert [(r["owner"], r["signals"]) for r in _rows(tmp_path)] == [(t, "step3") for t in OWNER]


def test_without_any_step_3_run_on_record_the_rows_say_so(tmp_path):
    _ctx(tmp_path)
    _import(tmp_path, "clip", _push(tmp_path / "push", OWNER, baseline=WRITTEN))
    rows = _rows(tmp_path)
    assert [r["pipeline"] for r in rows] == WRITTEN
    assert {r["signals"] for r in rows} == {"absent"} and all(r[k] is None for r in rows for k in outcomes.KNOWN)


def test_a_push_that_cannot_say_what_he_saw_records_nothing(tmp_path):
    ctx = _ctx(tmp_path)
    _import(tmp_path, "clip", _push(tmp_path / "a", OWNER))                      # no baseline, no step-3 text of this clip
    _successor(tmp_path, ctx, "clip_r2")
    _step3_wrote(ctx)
    _import(tmp_path, "clip", _push(tmp_path / "b", OWNER, baseline=WRITTEN), decided_by=None)
    _import(tmp_path, "clip_r2", _push(tmp_path / "c", OWNER))                    # a successor's push, no baseline: step 3's text is not what he saw
    assert _rows(tmp_path) == []


def test_the_same_decision_imported_again_is_not_counted_twice(tmp_path):
    ctx = _ctx(tmp_path)
    _step3_wrote(ctx)
    _import(tmp_path, "clip", _push(tmp_path / "one", OWNER, baseline=WRITTEN))
    _import(tmp_path, "clip", _push(tmp_path / "two", OWNER, baseline=WRITTEN))
    assert len(_rows(tmp_path)) == 3


def test_a_successor_of_a_root_no_import_ever_touched_reads_the_root_s_own_doubt_table(tmp_path):
    """The shape on the production lane: `revise` makes `<cid>_r2` from a clip that stays as step 3 left it."""
    ctx = _ctx(tmp_path)
    _step3_wrote(ctx)
    _successor(tmp_path, ctx, "clip_r2")
    _import(tmp_path, "clip_r2", _push(tmp_path / "push", WRITTEN, baseline=WRITTEN))
    rows = _rows(tmp_path)
    assert [(r["signals"], r["runs_same"]) for r in rows] == [("step3", 1), ("step3", 3), ("step3", 2)]
    assert not (ctx.clip_dir / outcomes.RUN_FILE).exists()      # nothing was replaced on the root, so nothing was kept


def test_a_linked_session_import_is_read_against_what_the_clip_held_when_he_labelled_it(tmp_path):
    ctx = _ctx(tmp_path)
    _step3_wrote(ctx)
    hand = ["谢谢你喜欢熊猫", "今天吃了火锅", "明天去爬山"]
    _import(tmp_path, "clip", _push(tmp_path / "hand", hand), decided_by=None)      # an agent's push changed the first sentence
    _import(tmp_path, "clip", _push(tmp_path / "names", ["谢谢你喜欢熊猫", "今天吃火锅", "明天去爬山"], speaker=True))
    rows = _rows(tmp_path)
    assert [(r["pipeline"], r["owner"]) for r in rows] == [(hand[0], hand[0]), (hand[1], "今天吃火锅"), (hand[2], hand[2])]
    assert [r["signals"] for r in rows] == ["no-match", "step3", "step3"]       # the writer's signals are still step 3's, for the sentences it wrote


def _trace(rows):
    return {"status": "COMPLETE", "final_rows": [{"id": f"d{i:03d}", "state": "ADOPT", "final_text": t, "drop": False,
                                                  "confidence": c, "affects_meaning": False} for i, (t, c) in enumerate(rows, 1)]}


def test_when_an_older_import_took_the_table_the_signals_are_rebuilt_from_the_runs_the_vote_counted(tmp_path):
    """Imported by code that kept no copy: the doubt table is the import's (empty), the traces and the vote are what is left."""
    from src.autoslice.manual_lane import playbook_vote

    ctx = _ctx(tmp_path)
    runs = {"": [(WRITTEN[0], "低"), (WRITTEN[1], "高"), (WRITTEN[2], "高")],
            "b": [(WRITTEN[0], "高"), (WRITTEN[1], "高"), (WRITTEN[2], "高")],
            "c": [("谢谢你喜欢熊猫", "高"), (WRITTEN[1], "高"), ("明天去爬大山", "高")]}
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/doubts.json").write_text("[]", encoding="utf-8")
    for tag, rows in runs.items():
        (ctx.clip_dir / f"subs/agent-trace{'.' + tag if tag else ''}.json").write_text(json.dumps(_trace(rows), ensure_ascii=False), encoding="utf-8")
    (ctx.clip_dir / "subs/agent-vote.json").write_text(json.dumps({"lead": "", "runs": [
        {"tag": "", "status": "COMPLETE"}, {"tag": "b", "status": "COMPLETE"}, {"tag": "c", "status": "RUNNING"}]}), encoding="utf-8")
    ctx.state.data["imported"] = {"source": "old", "from": "x", "authority": "a", "files": {}, "at": "t"}
    ctx.state.save()
    _import(tmp_path, "clip", _push(tmp_path / "push", OWNER, baseline=WRITTEN))
    rows = _rows(tmp_path)
    counted = playbook_vote.merge([_trace(runs[""])["final_rows"], _trace(runs["b"])["final_rows"]])[0]      # the RUNNING run is not counted
    assert [r["signals"] for r in rows] == ["trace"] * 3
    assert [r["runs_same"] for r in rows] == [k["runs_same"] for k in counted] == [2, 2, 2]
    assert [r["confidence"] for r in rows] == [k["confidence"] for k in counted]


def test_the_writer_s_traces_are_not_read_without_the_vote_that_says_which_runs_counted(tmp_path):
    ctx = _ctx(tmp_path)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/agent-trace.json").write_text(json.dumps(_trace([(t, "高") for t in WRITTEN])), encoding="utf-8")
    ctx.state.data["imported"] = {"source": "old", "from": "x", "authority": "a", "files": {}, "at": "t"}
    ctx.state.save()
    _import(tmp_path, "clip", _push(tmp_path / "push", OWNER, baseline=WRITTEN))
    assert {r["signals"] for r in _rows(tmp_path)} == {"absent"}


def test_a_short_sentence_takes_the_row_written_from_its_own_text_not_the_first_long_row_that_holds_it(tmp_path):
    ctx = _ctx(tmp_path)
    table = [{"id": "d001", "final_text": "今天吃了火锅和朋友", "state": "ADOPT", "confidence": "低", "runs_same": 1, "affects_meaning": True},
             {"id": "d002", "final_text": "今天吃了火锅", "state": "KEEP", "confidence": "高", "runs_same": 3, "affects_meaning": False}]
    _step3_wrote(ctx, table=table, text=["今天吃了火锅和朋友", "今天吃了火锅"])
    _import(tmp_path, "clip", _push(tmp_path / "push", ["今天吃了火锅和朋友", "今天吃了火锅"], baseline=["今天吃了火锅和朋友", "今天吃了火锅"]))
    assert [(r["confidence"], r["runs_same"]) for r in _rows(tmp_path)] == [("低", 1), ("高", 3)]
