"""A hot word sent to a recogniser is a written form the pipeline verified, never the draft's own spelling of a
reference (h1213-hotword-status-fix).  Old code: `status != "UNFOUND"` (the statuses are FOUND / NOT_FOUND / FAILED)
was always true, so every reference's `term` (the draft's misheard spelling) became a hot word and MAI wrote it back
(986580: 聂妈妈滴 for 捏麻麻滴, three of three).  And the scan of every status comparison: a lookup status written as a
string literal (and so mistyped without anyone noticing) instead of the module's constant."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest
from fakes import FakeRemote, make_ctx

from src.autoslice.manual_lane import circle_context, context_hotwords, work_lookup

SRC = Path(__file__).resolve().parents[2] / "src" / "autoslice"


def _ref(term, status, wording=""):
    return {"term": term, "cues": [1], "why": "", "queries": [], "status": status, "note": "", "sources": [], "reason": "",
            "wording": wording, "stage": "subtitles"}


def _ctx(tmp_path, monkeypatch, refs):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=None)
    monkeypatch.setattr(context_hotwords, "_channel_hotword_sets", lambda _root: ({"基础词汇"}, frozenset()))
    (ctx.clip_dir / "context").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "context/references.json").write_text(json.dumps({"references": refs}, ensure_ascii=False), encoding="utf-8")
    (ctx.clip_dir / "danmaku").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "danmaku/lines.json").write_text("[]", encoding="utf-8")
    return ctx


def test_only_the_looked_up_wording_of_a_found_reference_is_a_hot_word(tmp_path, monkeypatch):
    refs = [_ref("提莫熊", circle_context.FOUND, "kimo熊"),            # found: the wording, not the draft's 提莫熊
            _ref("一年单季", circle_context.FOUND, "翼·年代记"),
            _ref("聂妈妈滴", circle_context.NOT_FOUND),                # not found: the draft's spelling is no verified form
            _ref("某误听词", circle_context.FAILED),                   # the lookup itself failed: nothing is shown either
            _ref("某未配置词", circle_context.UNCONFIGURED)]
    got = context_hotwords.dynamic_mai_hotwords(_ctx(tmp_path, monkeypatch, refs))
    assert "kimo熊" in got and "翼·年代记" in got
    assert not {"提莫熊", "一年单季", "聂妈妈滴", "某误听词", "某未配置词"} & set(got)


def test_a_found_reference_without_a_wording_adds_nothing(tmp_path, monkeypatch):
    got = context_hotwords.dynamic_mai_hotwords(_ctx(tmp_path, monkeypatch, [_ref("年轮", circle_context.FOUND, "")]))
    assert "年轮" not in got


def test_a_wording_written_with_title_marks_is_sent_as_spoken(tmp_path, monkeypatch):
    got = context_hotwords.dynamic_mai_hotwords(_ctx(tmp_path, monkeypatch, [_ref("年轮", circle_context.FOUND, "《年轮》")]))
    assert "年轮" in got and "《年轮》" not in got


# ----- the scan: a lookup status is compared through its constant, never written out ---------------------------------------
LOOKUP_STATUSES = frozenset({circle_context.FOUND, circle_context.NOT_FOUND, circle_context.UNCONFIGURED, circle_context.FAILED,
                             work_lookup.FOUND, work_lookup.NOT_FOUND, work_lookup.FAILED})
_SPELLINGS_OF_NOT_FOUND = {"unfound", "notfound"}      # `UNFOUND` was one: any case or separator of these is a mistyped NOT_FOUND


def _is_status(node: ast.AST) -> bool:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
        return bool(node.args) and isinstance(node.args[0], ast.Constant) and node.args[0].value == "status"
    if isinstance(node, ast.Subscript):
        return isinstance(node.slice, ast.Constant) and node.slice.value == "status"
    return (isinstance(node, ast.Attribute) and node.attr == "status") or (isinstance(node, ast.Name) and node.id == "status")


def _literals(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, (ast.Tuple, ast.Set, ast.List)):
        return [lit for element in node.elts for lit in _literals(element)]
    return []


def _written_out(lit: str) -> bool:
    return lit in LOOKUP_STATUSES or re.sub(r"[^a-z]", "", lit.lower()) in _SPELLINGS_OF_NOT_FOUND


def _dict_keys_written_out(node: ast.Dict) -> list[str]:
    return [key.value for key in node.keys if isinstance(key, ast.Constant) and isinstance(key.value, str) and _written_out(key.value)]


def status_literals(tree: ast.AST) -> list[tuple[int, str]]:
    """(line, literal) of every lookup status written out where a status is compared or looked up: `status == "X"`,
    `status in {...}`, `{"X": ...}[status]`, `{"X": ...}.get(status)`."""
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            sides = [node.left, *node.comparators]
            if any(_is_status(side) for side in sides):
                hits += [(node.lineno, lit) for side in sides for lit in _literals(side) if _written_out(lit)]
        elif isinstance(node, ast.Subscript) and isinstance(node.value, ast.Dict) and _is_status(node.slice):
            hits += [(node.lineno, key) for key in _dict_keys_written_out(node.value)]
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"
              and isinstance(node.func.value, ast.Dict) and node.args and _is_status(node.args[0])):
            hits += [(node.lineno, key) for key in _dict_keys_written_out(node.func.value)]
    return hits


@pytest.mark.parametrize("source", [
    'ref.get("status") != "UNFOUND"', 'ref["status"] == "NOT_FOUND"', 'result.status in ("FOUND", "x")',
    '{"FOUND": 1}[res["status"]]', '{"FAILED": 2}.get(result["status"], 0)', 'status == "not_found"'])
def test_the_scan_sees_each_way_a_status_is_written_out(source):
    assert status_literals(ast.parse(source))


@pytest.mark.parametrize("source", ['ref.get("status") == circle_context.FOUND', 'status == "TRIMMED"', 'other == "FOUND"',
                                    'x = "FOUND"'])
def test_the_scan_leaves_constants_and_other_vocabularies_alone(source):
    assert not status_literals(ast.parse(source))


def test_no_lookup_status_is_written_out_in_src_autoslice():
    found = [f"{path.relative_to(SRC.parent.parent)}:{line}: {lit}" for path in sorted(SRC.rglob("*.py"))
             for line, lit in status_literals(ast.parse(path.read_text(encoding="utf-8")))]
    assert not found, "compare through the constant (work_lookup / circle_context / the producer's own module):\n" + "\n".join(found)
