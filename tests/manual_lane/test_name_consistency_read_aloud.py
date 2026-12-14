"""Regression coverage for spoken short names and verbatim chat readings."""

import json
from types import SimpleNamespace

import pytest
from fakes import FakeRemote, make_ctx
from test_task36_name_consistency import _clear_table_caches, _groups_of

from src.autoslice.manual_lane import name_consistency as nc, name_match, step_io


@pytest.fixture
def nouns(tmp_path, monkeypatch):
    path = tmp_path / "proper_nouns.json"
    monkeypatch.setattr(name_match, "PROPER_NOUNS", path)
    _clear_table_caches()

    def set_rows(*rows):
        path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        _clear_table_caches()

    yield set_rows
    _clear_table_caches()


def _doubt(i, text, start):
    return {"id": f"d{i:03d}", "cue_id": i, "state": "ADOPT", "current": text, "final_text": text,
            "abs_start_ms": 10000 + start * 1000, "abs_end_ms": 12000 + start * 1000,
            "readings": {"bcut": text}}


def _chat(ctx, *rows):
    path = ctx.clip_dir / "danmaku/lines.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")


def _name_every_place(_ctx, _call_id, prompt, **_kwargs):
    answers = [{"group": g["group"], "is_name": True, "spelling": "枝堇Sumire",
                "places": [p["id"] for p in g["places"]]} for g in _groups_of(prompt)]
    return {"rc": 0, "response_text": json.dumps(answers, ensure_ascii=False)}


def test_mixed_table_name_cannot_supply_the_pure_chinese_short_form(tmp_path, nouns):
    nouns({"name": "枝堇Sumire"})
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=None)
    texts = ["枝堇今天有什么目标", "枝堇维修站"]
    doubts = [_doubt(i, text, 2 * i) for i, text in enumerate(texts, 1)]
    record = nc.resolve(ctx, doubts, [1, 2], ask=lambda *_: pytest.fail("no short-name variant to review"))
    assert record["groups"] == record["changes"] == []
    assert [nc.decided_text(d) for d in doubts] == texts

    # Even a row located via a genuine Chinese alias may only offer its Chinese spelling to this sound group.
    nouns({"name": "枝堇Sumire", "aliases": ["枝堇"]})
    doubt = _doubt(1, "枝谨今天来了", 2)
    record = nc.resolve(ctx, [doubt], [1], ask=_name_every_place)
    group = record["groups"][0]
    assert group.fixed == "枝堇"
    assert nc._table_spellings(group, group.table) == ["枝堇"]
    assert nc.decided_text(doubt) == "枝堇今天来了"


@pytest.mark.parametrize(("chat_text", "quoted", "kind"), [
    ("那么枝谨今天有什么目标呢 要送多少车进维修站", "那么枝谨今天有什么目标呢 要送多少车进维修站", None),
    ("那么枝谨Sumire今天有什么目标呢", "那么枝谨Sumire今天有什么目标呢", "sc"),
    ("那么枝谨今天有什么目标呢", "那么枝瑾今天有什么目标呢", "sc"),
    ("枝谨", "枝谨", None),
])
def test_read_aloud_stays_verbatim_and_ordinary_speech_is_corrected(tmp_path, nouns, chat_text, quoted, kind):
    nouns({"name": "枝堇"})
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=None)
    _chat(ctx, {"t_s": 1.0, "type": kind, "text": chat_text},
          {"t_s": 20.0, "text": "还是枝谨自己说了算"})
    doubts = [_doubt(1, quoted, 2), _doubt(2, "还是枝谨自己说了算", 7)]
    record = nc.resolve(ctx, doubts, [1, 2], ask=_name_every_place)
    assert nc.decided_text(doubts[0]) == quoted
    assert nc.decided_text(doubts[1]) == "还是枝堇自己说了算"
    assert {p.cue_id for group in record["groups"] for places in group.spellings.values() for p in places} == {2}
    assert [(c["cue_id"], c["from"], c["to"]) for c in record["changes"]] == [(2, "枝谨", "枝堇")]


def test_playbook_parts_protect_chat_and_allow_a_name_elsewhere_in_the_same_cue(tmp_path, monkeypatch, nouns):
    nouns({"name": "枝堇"})
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=None)
    quote = "那么枝谨Sumire今天有什么目标呢"
    response = "得问枝谨本人。"
    text = f"念一下，{quote}。 {response}"
    _chat(ctx, {"t_s": 1.0, "type": "sc", "text": quote})
    bcut = [{"id": 1, "start_s": 2.0, "end_s": 6.0, "text": text}]
    answers = [{"id": "d001", "state": "ADOPT", "final_text": text,
                "parts": [{"text": f"念一下，{quote}。"}, {"text": response}]}]
    agent = SimpleNamespace(ctx=ctx, bcut=bcut, calls=[], decisions=lambda _: ({}, [_doubt(1, text, 2)]),
                            unreleasable=lambda _: [])
    monkeypatch.setattr(step_io, "_ask_cpa", _name_every_place)

    rows, _ = nc.settle_playbook_rows(agent, answers)
    assert rows[0]["final_text"] == f"念一下，{quote}。 得问枝堇本人。"
    assert rows[0]["parts"] == [{"text": f"念一下，{quote}。"}, {"text": "得问枝堇本人。"}]
    record = json.loads((ctx.clip_dir / nc.RECORD).read_text(encoding="utf-8"))
    assert [(c["start"], c["end"]) for c in record["changes"]] == [(text.rindex("枝谨"), text.rindex("枝谨") + 2)]
    assert answers[0]["final_text"] == text
