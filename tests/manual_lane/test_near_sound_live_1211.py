"""The near-sound gate stands on the path step 3 runs (h1211-near-sound-live).

维护者 12-11 (45-entity-settle 第10条): a graph name is written over a recogniser's word only where the line's ordinary
recognisers wrote a near sound.  The gate was built in `noun_settle`, which nothing has called since `e3f5535f8`; the step-3
tail writes names in `name_consistency.resolve`, so the gate is there now, one definition in `name_sound`.

The first group runs the live tail on near-sound cases and fails on the code before this change (the table's name was written over
a word nothing near it had been heard as).  The last group keeps every gate the docs 40-45 name on a code path step 3 reaches.
Synthetic texts only.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from fakes import FakeRemote, InFlight, make_ctx

from src.autoslice.manual_lane import name_consistency, name_match, name_sound

ROOT = Path(__file__).resolve().parents[2]
LANE = ROOT / "src/autoslice/manual_lane"
CALL = "name-consistency"


@pytest.fixture
def table(tmp_path, monkeypatch):
    path = tmp_path / "proper_nouns.test.json"
    keys = {"canonical": "", "variants": [], "condition": "", "source": "test"}
    path.write_text(json.dumps([
        {"name": "李豆沙", "aliases": ["小李"], "role": "测试用主播", **keys},
        {"name": "雾深Girimi", "aliases": ["雾深"], "role": "测试用嘉宾", **keys},
    ], ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(name_match, "PROPER_NOUNS", path)
    for fn in ("table_rows", "sound_key"):
        getattr(name_match, fn).cache_clear()
    yield path
    for fn in ("table_rows", "sound_key"):
        getattr(name_match, fn).cache_clear()


class Cpa:
    """The name pass's answer by script: every group is the name, at the places `places` names."""

    def __init__(self, places):
        self.places, self.calls = places, 0
        self.meter = InFlight()

    def ask(self, *, call_id, prompt_text, model, effort, remote_dir, tries=None, max_output_tokens=None):
        self.calls += 1
        rows = [{"group": "g01", "is_name": True, "spelling": "李豆沙", "places": self.places, "reason": "主播的名字"}]
        return {"call_id": call_id, "model": model, "effort": effort, "rc": 0, "elapsed_s": 0.1,
                "response_text": json.dumps(rows, ensure_ascii=False), "stderr_tail": ""}


def _doubts(readings_of_second: dict[str, str]):
    """Two sentences the agent decided: the table's spelling in one, a spelling of the same sound in the other."""
    texts = ["李豆沙今天来了", "李斗沙说等一下"]
    return [{"id": f"d{i:03d}", "cue_id": i, "state": "KEEP", "current": t, "final_text": t,
             "readings": {"bcut": t} if i == 1 else readings_of_second} for i, t in enumerate(texts, 1)]


def _resolve(tmp_path, doubts):
    cpa = Cpa(["p001", "p002"])
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa, bcut_text="1\n00:00:00,000 --> 00:00:02,000\nx\n")

    def ask(_ctx, call_id, prompt):
        return ctx.adapters.cpa.ask(call_id=call_id, prompt_text=prompt, model="fake", effort="fake", remote_dir="/r/clip")

    record = name_consistency.resolve(ctx, doubts, [d["cue_id"] for d in doubts], ask=ask)
    return record, [d["final_text"] for d in doubts], ctx


def test_a_table_name_goes_over_a_word_the_ordinary_recognisers_wrote_near_it(tmp_path, table):
    record, texts, _ctx = _resolve(tmp_path, _doubts({"bcut": "李斗沙说等一下", "jianying": "你都说啥等一下"}))
    assert texts == ["李豆沙今天来了", "李豆沙说等一下"]
    assert [c["to"] for c in record["changes"]] == ["李豆沙"] and record["refused"] == []


@pytest.mark.parametrize("readings", [
    {"asr:mai": "李斗沙说等一下", "audio:38m@P0": "李斗沙说等一下"},          # only the hot-word recogniser and a listening model
    {"bcut": "你都说啥等一下", "asr:mai": "李斗沙说等一下"},                  # the ordinary one wrote something far
    {},                                                                     # no reading at all is no evidence
], ids=["hot-and-model-only", "ordinary-far", "no-reading"])
def test_the_word_stays_where_no_ordinary_recogniser_wrote_a_near_sound(tmp_path, table, readings):
    record, texts, ctx = _resolve(tmp_path, _doubts(readings))
    assert texts == ["李豆沙今天来了", "李斗沙说等一下"]                      # the word keeps its place
    assert record["changes"] == []
    assert [(r["from"], r["to"], r["why"]) for r in record["refused"]] == [("李斗沙", "李豆沙", "sound_mismatch")]
    saved = json.loads((ctx.clip_dir / "subs/name_consistency.json").read_text(encoding="utf-8"))
    assert saved["refused"][0]["why"] == "sound_mismatch" and "sound_mismatch" in name_consistency.summary_line(record)


def test_two_spellings_of_one_table_row_are_a_writing_not_a_sound(tmp_path, table):
    doubts = [{"id": "d001", "cue_id": 1, "state": "KEEP", "current": "小李说等一下", "final_text": "小李说等一下", "readings": {}},
              {"id": "d002", "cue_id": 2, "state": "KEEP", "current": "李豆沙来了", "final_text": "李豆沙来了", "readings": {}}]
    fixes = {1: [{"from": "小李", "to": "李豆沙", "place": "p001", "spelling_source": "table"}]}
    kept, refused = name_sound.gate_table_changes(fixes, {1: {}})
    assert kept == fixes and refused == []
    assert doubts[0]["final_text"] == "小李说等一下"


def test_a_spelling_another_source_chose_is_not_judged_by_the_table_gate():
    fixes = {1: [{"from": "甲乙", "to": "甲丙", "place": "p001", "spelling_source": "cpa"}]}
    assert name_sound.gate_table_changes(fixes, {}) == (fixes, [])


class _Jy:
    """The second free recogniser's reading of each cue (what playbook_step3 attaches as `jianying`)."""

    def __init__(self, texts):
        self._texts = texts

    def text(self, cue_id):
        return self._texts[cue_id]

    def notes(self, _cue_id):
        return []


def _playbook_agent(ctx, readings, finals):
    """The playbook agent production runs for a single-speaker clip, its own `decisions` building the doubts (readings = what the
    two free recognisers wrote: bcut and jianying), with only the layout checks of `finish` replaced.  `finals`: what the agent
    decided for each cue."""
    from src.autoslice.manual_lane import playbook_step3 as ps

    class Agent(ps._Agent):
        def partition(self, rows):
            return rows

        def unreleasable(self, rows):
            return []

        def unreadable(self, rows):
            return []

    agent = object.__new__(Agent)
    agent.ctx, agent.calls, agent.clip = ctx, [], {"start_ms": 0}
    agent.bcut = [{"id": i, "start_s": 2.0 * i, "end_s": 2.0 * i + 2.0, "text": r} for i, r in enumerate(readings, 1)]
    agent.jy = _Jy({i: r for i, r in enumerate(readings, 1)})
    agent.trace = {"events": [{"event": "cpa_result", "call_id": "c1"}]}
    rows = [{"id": f"d{i:03d}", "state": "ADOPT", "final_text": f, "confidence": "高", "affects_meaning": False}
            for i, f in enumerate(finals, 1)]
    return agent, rows


@pytest.mark.parametrize(("second_reading", "rewritten"), [
    ("李斗沙说等一下", True),          # the free recognisers wrote the near sound: the agent's word is turned into the table's name
    ("你都说啥等一下", False),         # they wrote something far (the agent's word came from elsewhere): the word stays
], ids=["recognisers-near", "recognisers-far"])
def test_the_playbook_finish_gives_the_same_answer(tmp_path, table, monkeypatch, second_reading, rewritten):
    from src.autoslice.manual_lane import step_io

    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=Cpa(["p001", "p002"]), bcut_text="1\n00:00:00,000 --> 00:00:02,000\nx\n")
    monkeypatch.setattr(step_io, "_ask_cpa", lambda _ctx, call_id, prompt, **kw: ctx.adapters.cpa.ask(
        call_id=call_id, prompt_text=prompt, model="m", effort="e", remote_dir="/r/clip"))
    agent, rows = _playbook_agent(ctx, ["李豆沙今天来了", second_reading], ["李豆沙今天来了", "李斗沙说等一下"])
    _rows_map, doubts = agent.decisions(rows)
    assert set(doubts[1]["readings"]) == {"bcut", "jianying"}          # what the real doubts carry: both ordinary recognisers
    out_rows, note = name_consistency.settle_playbook_rows(agent, rows)
    assert [r["final_text"] for r in out_rows] == ["李豆沙今天来了", "李豆沙说等一下" if rewritten else "李斗沙说等一下"]
    assert ("sound_mismatch" in note) is (not rewritten)


# ----- a gate the docs name must be on a path step 3 runs ---------------------------------------------------------
ENTRY = "step3_subtitles"
DOCS = ("40-subtitle-text.md", "41-semantic-repair.md", "42-subtitle-regression-tests.md", "44-models.md", "45-entity-settle.md")
# Modules the docs name that step 3 does not reach, each with why.  A module that becomes reachable (or goes) must leave this list.
DORMANT = {
    "noun_settle": "名词定案：12-10 e3f5535f8 起第 3 步不再调用，45 步「退场说明」；写法统一由 name_consistency 接管，近音门已在 name_sound（本文件上半）",
    "noun_recheck": "第 4 步后复核名词，只被 noun_review 引用，随 noun_settle 退场；待行政决定删除",
    "noun_review": "第 9 步复核新写的名词，没有调用方（review_owner 只带 noun_questions）；待行政决定删除或接回",
}


def _runtime_uses(path: Path, modules: set[str]) -> set[str]:
    """The lane modules a file imports where the import runs (not under TYPE_CHECKING), by any of the import forms."""
    found: set[str] = set()

    def walk(node: ast.AST) -> None:
        if isinstance(node, ast.If) and "TYPE_CHECKING" in ast.unparse(node.test):
            for stmt in node.orelse:
                walk(stmt)
            return
        if isinstance(node, ast.ImportFrom):
            name = node.module or ""
            if node.level and not name:
                found.update(a.name for a in node.names)
            elif node.level:
                found.add(name.split(".")[0])
            elif name.endswith("manual_lane"):
                found.update(a.name for a in node.names)
            elif "manual_lane." in name:
                found.add(name.split("manual_lane.")[1].split(".")[0])
        elif isinstance(node, ast.Import):
            found.update(a.name.split("manual_lane.")[1].split(".")[0] for a in node.names if "manual_lane." in a.name)
        for child in ast.iter_child_nodes(node):
            walk(child)

    walk(ast.parse(path.read_text(encoding="utf-8")))
    return found & modules


def _reachable(entry: str) -> tuple[set[str], set[str]]:
    modules = {p.stem for p in LANE.glob("*.py")}
    graph = {m: _runtime_uses(LANE / f"{m}.py", modules) for m in modules}
    seen: set[str] = set()
    todo = [entry]
    while todo:
        if (m := todo.pop()) not in seen:
            seen.add(m)
            todo += graph[m]
    return seen, modules


def _named_in_docs(modules: set[str]) -> set[str]:
    text = "\n".join((ROOT / "docs/pipeline" / name).read_text(encoding="utf-8") for name in DOCS)
    return {m for m in re.findall(r"([a-z][a-z0-9_]*)\.py", text) if m in modules}


def test_every_module_the_step_docs_name_is_reached_from_step_3_or_listed_dormant():
    seen, modules = _reachable(ENTRY)
    named = _named_in_docs(modules)
    assert not (named - seen - DORMANT.keys()), f"named in docs 40-45, never reached from {ENTRY}: {sorted(named - seen - DORMANT.keys())}"
    assert not (DORMANT.keys() & seen), f"listed dormant but now reached: {sorted(DORMANT.keys() & seen)} (take them off DORMANT)"
    assert DORMANT.keys() <= named, f"listed dormant but no doc names them or the module is gone: {sorted(DORMANT.keys() - named)}"
    assert "name_sound" in seen          # the near-sound gate, by name: it was the module that went dormant


def test_the_gate_is_called_from_the_name_pass_not_only_from_the_retired_noun_settle():
    src = (LANE / "name_consistency.py").read_text(encoding="utf-8")
    assert "name_sound.gate_table_changes(" in src
