"""Scoped evidence survives authority -> generated JSON -> ordinary CPA prompt."""
from __future__ import annotations

import json
from pathlib import Path

from src.autoslice.manual_lane import step3_adjudicate as adjudicate

ROOT = Path(__file__).resolve().parents[2]


def _render(tmp_path, monkeypatch, rows):
    path = tmp_path / "pairs.json"
    # The old reader accepts a list; keep that representation for the old-code
    # guard, so failure is its unsafe rendering, not a missing import/schema.
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    names = tmp_path / "names.json"
    names.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(adjudicate, "MISHEARING_PAIRS", path)
    monkeypatch.setattr(adjudicate, "PROPER_NOUNS", names)
    return adjudicate._confusion_lines()


def _row(kind="recording_interval"):
    return {"misheard": "甲词", "standard": "乙词", "conflicts": [], "evidence": [{
        "scope": {"kind": kind, "description": "虚构作品语境", "recording_basename": "synthetic.wav",
                  "source_start_ms": 100, "source_end_ms": 200, "truth_id": "synthetic-1"},
        "authority": "合成裁定",
    }]}


def test_single_sentence_scope_is_not_an_unconditional_replacement(tmp_path, monkeypatch):
    text = _render(tmp_path, monkeypatch, [_row()])
    assert "甲词 → 乙词" not in text
    assert "synthetic.wav" in text and "100–200 ms" in text
    assert "『乙词』被误听/误写为『甲词』" in text
    assert "不是替换规则，按本句音频和语境判断" in text


def test_alias_collision_is_confusable_not_arrow(tmp_path, monkeypatch):
    row = _row()
    row["conflicts"] = [{"entity": "丙实体"}]
    text = _render(tmp_path, monkeypatch, [row])
    assert "→" not in text
    assert "两个实体易混" in text and "丙实体" in text


def test_global_hint_is_unchanged(tmp_path, monkeypatch):
    assert _render(tmp_path, monkeypatch, [_row("global")]) == "- 甲词 → 乙词"


def test_generated_json_cannot_drift():
    from src.autoslice.manual_lane import mishearing

    assert json.loads(mishearing.OUTPUT.read_text(encoding="utf-8")) == mishearing.generated_document()


def test_new_authority_member_enters_both_consumers_without_registration(tmp_path, monkeypatch):
    from src.autoslice.manual_lane import mishearing, suspicion

    sources = {
        "entities": {"groups": [{"reason": "虚构作品语境", "entities": [
            {"canonical": "乙词", "surfaces": ["甲词"]}]}]},
        "ledger": {"entries": [{"truth_id": "new-1", "recording_basename": "synthetic.wav",
            "source_start_ms": 100, "source_end_ms": 200, "authority": "合成裁定",
            "replacements": [{"surface": "甲词", "canonical": "乙词"}]}]},
        "memory": {"entries": []},
        "roster": {"member_overrides": {"丙": {"canonical": "丙实体", "aliases": ["甲词"]}}},
        "names": [],
    }
    for key, relative in mishearing.SOURCES.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(sources[key], ensure_ascii=False), encoding="utf-8")
    rows = mishearing.derive_pairs(tmp_path)
    assert len(rows) == 1 and len(rows[0]["evidence"]) == 2
    assert rows[0]["evidence"][0]["scope"]["kind"] == "context"
    assert rows[0]["evidence"][1]["scope"]["source_start_ms"] == 100
    assert suspicion.lexicon_hits("今天说甲词", rows) == ["甲词"]
    assert "两个实体易混" in _render(tmp_path, monkeypatch, rows)


def test_derivation_preserves_each_interval_and_explicit_global_authority(tmp_path):
    from src.autoslice.manual_lane import mishearing

    for key, relative in mishearing.SOURCES.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        empty = [] if key == "names" else {"groups": []} if key == "entities" else {"entries": []}
        path.write_text(json.dumps(empty), encoding="utf-8")
    entities = {"groups": [{"reason": "合成全局授权", "scope": {"kind": "global"}, "entities": [
        {"canonical": "乙词", "surfaces": ["甲词"]}]}]}
    ledger = {"entries": [{"truth_id": f"span-{i}", "recording_basename": "synthetic.wav",
        "source_start_ms": i * 100, "source_end_ms": i * 100 + 50, "authority": "合成局部授权",
        "replacements": [{"surface": "丁词", "canonical": "戊词"}]} for i in (1, 2)]}
    (tmp_path / mishearing.SOURCES["entities"]).write_text(json.dumps(entities), encoding="utf-8")
    (tmp_path / mishearing.SOURCES["ledger"]).write_text(json.dumps(ledger), encoding="utf-8")
    rows = mishearing.derive_pairs(tmp_path)
    text = mishearing.render_lines(rows)
    assert "- 甲词 → 乙词" in text
    assert "丁词 → 戊词" not in text
    assert "span-1" in text and "span-2" in text
    assert text.count("『戊词』被误听/误写为『丁词』") == 2


def test_context_patterns_gate_ordinary_word_mishearing_surface():
    from src.autoslice.manual_lane import mishearing, name_match, suspicion

    pairs = mishearing.load_pairs()
    hit_rows = mishearing.relevant_pairs(pairs, ["我就发了一个内向的表情"])
    assert any(r["misheard"] == "内向" and r["standard"] == "奈叶香" for r in hit_rows)
    plain_rows = mishearing.relevant_pairs(pairs, ["我性格比较内向"])
    assert not any(r["standard"] == "奈叶香" for r in plain_rows)
    assert "内向" in suspicion.lexicon_hits("我就发了一个内向的表情", pairs)
    assert "内向" not in suspicion.lexicon_hits("我性格比较内向", pairs)
    assert any(r["standard"] == "奈叶香" for r in mishearing.relevant_pairs(pairs, ["我发了一个奈香的表情"]))
    assert "内香" in suspicion.lexicon_hits("发了内香的表情", pairs)
    assert "黑部奈叶香" not in name_match.near_names("我性格比较内向", name_match.entries([]))


def test_neixiang_context_patterns_reviewer_table():
    from src.autoslice.manual_lane import mishearing

    pairs = mishearing.load_pairs()
    neixiang_row = next(r for r in pairs if r["misheard"] == "内向" and r["standard"] == "奈叶香")
    ordinary_cases = [
        ("我性格比较内向", False),
        ("他小时候很内向", False),
        ("内向的人也喜欢热闹", False),
        ("我一上台就有点内向", False),
        ("外向和内向都不妨碍交朋友", False),
        ("这台机器往内向转九十度", False),
        ("他后来变得越来越内向了", False),
        ("我比较内向，他也比较内向", False),
        ("我认识一个内向又认真负责的学生", False),
        ("他们都说她性格很内向", False),
        ("我个性内向，但很喜欢发自己的头像", False),
        ("她很内向，表情总是不自然", False),
        ("我看见她内向的表情，还有些紧张", False),
        ("我群里发了一个内向的人才懂的笑话", False),
        ("这个角色有一点内向", False),
        ("我给工厂发了一个内向型旋钮的尺寸", False),
        ("他个性一直很内向\n角色也是自己慢慢写的", False),
        ("我很内向\n头像却用得很张扬", False),
        ("她的角色设定是\n特别内向", False),
    ]
    positive_cases = [
        ("我就发了一个内向的表情", True),
        ("我存了好多内向表情包", True),
        ("给她发了一个内向", False),
        ("我发了张内向", False),
        ("这是角色内向", False),
        ("魔女审判里的内向也好看", False),
        ("你看到黑部内向了吗", False),
        ("把内向那张大图设成头像", True),
        ("我今天把内向做成贴纸", True),
        ("内向这套新立绘好漂亮", False),
        ("我喜欢内向这个角色", False),
        ("内向\n那张表情包你看到了吗", False),
        ("我刚发了一张\n内向的头像", True),
        ("发了一张「内向」", False),
        ("我刚给大家发了两张内向", False),
        ("这个表情包叫内向", True),
        ("我想把内向的这张截图保存下来", True),
        ("这个表情包就是我上次说的内向", True),
        ("我发了一张\n内向", False),
        ("内向吧，那个表情包", False),
        ("内向的表情", True),
        ("一张内向的图", True),
    ]
    for sentence, expected in [*ordinary_cases, *positive_cases]:
        assert mishearing.surface_matches(neixiang_row, sentence) is expected, sentence
    synthetic = {"misheard": "内向", "evidence": [{"scope": {"kind": "context", "context_patterns": ["内向.*表情"]}}]}
    assert mishearing.surface_matches(synthetic, "内向\n表情") is False


def test_context_patterns_derivation_for_ordinary_word_collision(tmp_path):
    from src.autoslice.manual_lane import mishearing, suspicion

    for key, relative in mishearing.SOURCES.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        empty = [] if key == "names" else {"groups": []} if key == "entities" else {"entries": []}
        path.write_text(json.dumps(empty), encoding="utf-8")
    entities = {
        "groups": [{
            "reason": "非普通词近音面测试",
            "entities": [{"canonical": "角色名", "surfaces": ["近音面"]}],
        }],
    }
    names = [{
        "name": "角色全名",
        "aliases": ["角色名"],
        "canonical": "角色名",
        "variants": ["角色名"],
        "condition": "条件作用域测试",
        "source": "test",
        "context_mishearings": [{
            "misheard": "普通词",
            "description": "仅在表情包语境触发",
            "context_patterns": ["普通词的表情(?:包)?", "发了一个普通词"],
        }],
    }]
    (tmp_path / mishearing.SOURCES["entities"]).write_text(json.dumps(entities, ensure_ascii=False), encoding="utf-8")
    (tmp_path / mishearing.SOURCES["names"]).write_text(json.dumps(names, ensure_ascii=False), encoding="utf-8")
    rows = mishearing.derive_pairs(tmp_path)
    assert [r["standard"] for r in mishearing.relevant_pairs(rows, ["发了个普通词的表情包"])] == ["角色名"]
    assert mishearing.relevant_pairs(rows, ["他就是个普通词"]) == []
    assert suspicion.lexicon_hits("发了个普通词的表情包", rows) == ["普通词"]
    assert suspicion.lexicon_hits("他就是个普通词", rows) == []
    assert [r["standard"] for r in mishearing.relevant_pairs(rows, ["这是近音面"])] == ["角色名"]
    assert {r["standard"] for r in mishearing.relevant_pairs(rows, ["直接说角色名"])} == {"角色名"}
    assert [(r["misheard"], r["standard"]) for r in mishearing.relevant_pairs(rows, ["他性格是普通词，角色名很可爱"])] == [
        ("近音面", "角色名")
    ]
    assert [(r["misheard"], r["standard"]) for r in mishearing.relevant_pairs(rows, ["这是角色名"])] == [
        ("近音面", "角色名")
    ]


def test_context_scoped_pair_does_not_trigger_from_canonical_alone():
    from src.autoslice.manual_lane import mishearing

    pairs = mishearing.load_pairs()
    for text in ("我性格内向，奈叶香很可爱", "奈叶香很可爱", "我性格内向\n奈叶香很可爱"):
        relevant = mishearing.relevant_pairs(pairs, [text])
        assert not any(r["misheard"] == "内向" and r["standard"] == "奈叶香" for r in relevant), text
        assert "被误听/误写为『内向』" not in mishearing.render_lines(relevant), text
    witness_relevant = mishearing.relevant_pairs(pairs, ["我就发了一个内向的表情"])
    assert any(r["misheard"] == "内向" and r["standard"] == "奈叶香" for r in witness_relevant)
    assert "『奈叶香』被误听/误写为『内向』" in mishearing.render_lines(witness_relevant)
    plain_relevant = mishearing.relevant_pairs(pairs, ["奈叶香很可爱"])
    assert {r["misheard"] for r in plain_relevant if r["standard"] == "奈叶香"} == {"内香", "奈香"}
