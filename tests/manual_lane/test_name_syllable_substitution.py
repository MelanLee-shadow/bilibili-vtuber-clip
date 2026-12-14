"""A name said with one syllable changed (刘翔 for 刘莎, itself the fused 李豆沙) is a near-name hint when the learned cost of
hearing that syllable for the name's is within the threshold.  The tests use small synthetic cost tables, so they do not
depend on the numbers of the exported asset; the asset only has to load and be complete."""

from __future__ import annotations

import pytest

from src.autoslice.manual_lane import name_match, syllable_confusion
from src.autoslice.manual_lane.syllable_confusion import Slots, SyllableConfusion, split_syllable

NAME = [("李豆沙", ())]
WEIGHTS = {"medial": 0.45, "rime_exact": 0.55, "nucleus": 0.27, "coda": 0.18}


def _model(max_cost: float, **pairs: dict[str, dict[str, float]]) -> SyllableConfusion:
    """Every slot pair costs 5 except the ones given: `initial={"sh": {"x": 0.2}}`."""
    tables = {slot: pairs.get(slot, {}) for slot in syllable_confusion.SLOTS}
    return SyllableConfusion(tables=tables, defaults=dict.fromkeys(syllable_confusion.SLOTS, 5.0), weights=WEIGHTS,
                             max_cost=max_cost)


def _near(monkeypatch, text: str, model: SyllableConfusion, names=NAME) -> list[str]:
    monkeypatch.setattr(syllable_confusion, "model", lambda: model)
    return name_match.near_names(text, names)


# sha -> xiang: initial sh->x 0.2, medial ""->i 0.2, rime a->ang 0.2, coda ""->ng 0.2; nucleus a stays
# cost = 0.2 + 0.45*0.2 + 0.55*0.2 + 0.18*0.2 = 0.436
XIANG = {"initial": {"sh": {"x": 0.2}}, "medial": {"": {"i": 0.2}}, "rime": {"a": {"ang": 0.2}}, "coda": {"": {"ng": 0.2}}}


def test_slot_split_restores_the_spelling_shortcuts():
    assert split_syllable("liu") == Slots("l", "i", "ou", "o", "u")
    assert split_syllable("dui") == Slots("d", "u", "ei", "e", "i")
    assert split_syllable("ju") == Slots("j", "v", "v", "v", "")       # ü after j/q/x
    assert split_syllable("yue") == Slots("", "v", "ve", "e", "")
    assert split_syllable("zhi") == Slots("zh", "", "ih", "ih", "")    # the apical vowel has no glide
    assert split_syllable("li") == Slots("l", "i", "i", "i", "")
    assert split_syllable("lü") == split_syllable("lv") == Slots("l", "v", "v", "v", "")
    assert split_syllable("123") is None


def test_cost_combines_the_slots_the_way_the_learned_model_does():
    model = _model(1.0, **XIANG)
    assert model.cost("sha", "sha") == 0.0
    assert model.cost("sha", "xiang") == pytest.approx(0.2 + 0.45 * 0.2 + 0.55 * 0.2 + 0.18 * 0.2)
    assert model.cost("sha", "xia") == pytest.approx(0.2 + 0.45 * 0.2)       # the same rime costs nothing
    assert model.cost("sha", "shan") == pytest.approx(0.55 * 5.0 + 0.18 * 5.0)    # unseen rime and coda pairs: the defaults
    assert model.cost("sha", "?") is None


def test_one_changed_syllable_within_the_threshold_is_a_near_name(monkeypatch):
    # 刘 + 翔: the fused li+dou (liu) kept, sha heard as xiang
    assert _near(monkeypatch, "刘翔", _model(0.5, **XIANG)) == ["李豆沙"]
    assert _near(monkeypatch, "他说刘翔来了", _model(0.5, **XIANG)) == ["李豆沙"]
    assert _near(monkeypatch, "刘翔", _model(0.4, **XIANG)) == []      # dearer than the threshold


def test_a_changed_syllable_of_the_whole_name_is_a_near_name(monkeypatch):
    duo = {"rime": {"ou": {"uo": 0.1}}, "nucleus": {"o": {"u": 0.1}}, "coda": {"u": {"o": 0.1}}, "medial": {"": {"u": 0.1}}}
    # 李多沙: li dou sha with dou heard as duo
    assert _near(monkeypatch, "李多沙", _model(0.4, **duo)) == ["李豆沙"]
    assert _near(monkeypatch, "李多沙", _model(0.4)) == []             # every pair unseen: dear


def test_two_changed_syllables_are_not_a_near_name_however_cheap(monkeypatch):
    cheap = _model(4.0, **XIANG)       # every one-syllable change within 4.0 would pass; defaults 5.0 stop the rest
    assert _near(monkeypatch, "李多霞", cheap) == []
    anything = SyllableConfusion(tables={s: {} for s in syllable_confusion.SLOTS}, defaults=dict.fromkeys(syllable_confusion.SLOTS, 0.0),
                                 weights=WEIGHTS, max_cost=0.0)        # all costs 0: only the one-syllable rule is left
    assert _near(monkeypatch, "刘月", anything) == ["李豆沙"]          # liu + a changed sha
    assert _near(monkeypatch, "若月", anything) == []                  # both syllables changed


def test_the_substitution_stays_behind_the_existing_guards(monkeypatch):
    anything = SyllableConfusion(tables={s: {} for s in syllable_confusion.SLOTS}, defaults=dict.fromkeys(syllable_confusion.SLOTS, 0.0),
                                 weights=WEIGHTS, max_cost=0.0)
    assert "六月" in name_match.phrase_words()
    assert _near(monkeypatch, "六月", anything) == []                   # a lexical word
    assert _near(monkeypatch, "刘刘", anything) == []                   # a doubled character
    assert _near(monkeypatch, "刘月", anything) == ["李豆沙"]
    # the span is another name of the table written out: not a doubt about the first
    assert _near(monkeypatch, "刘月", anything, [*NAME, ("刘月", ())]) == []
    assert _near(monkeypatch, "刘月", anything, [("刘月", ()), *NAME]) == []


def test_a_weak_source_name_is_not_matched_by_substitution(monkeypatch):
    anything = SyllableConfusion(tables={s: {} for s in syllable_confusion.SLOTS}, defaults=dict.fromkeys(syllable_confusion.SLOTS, 0.0),
                                 weights=WEIGHTS, max_cost=0.0)
    weak = name_match.NameEntries(NAME, weak_spellings={("李豆沙", "李豆沙")})
    assert _near(monkeypatch, "刘月", anything, NAME) == ["李豆沙"]
    assert _near(monkeypatch, "刘月", anything, weak) == []             # a roster / shared name: only the exact short forms
    assert _near(monkeypatch, "刘莎", anything, weak) == ["李豆沙"]      # liu+sha is the fused li+dou


def test_names_shorter_than_three_syllables_get_no_substitution(monkeypatch):
    anything = SyllableConfusion(tables={s: {} for s in syllable_confusion.SLOTS}, defaults=dict.fromkeys(syllable_confusion.SLOTS, 0.0),
                                 weights=WEIGHTS, max_cost=0.0)
    assert _near(monkeypatch, "豆夏", anything, [("豆沙", ())]) == []


def test_the_exported_asset_loads_and_is_complete():
    model = syllable_confusion.model()
    assert set(model.tables) == set(syllable_confusion.SLOTS) and all(model.tables[s] for s in syllable_confusion.SLOTS)
    assert set(model.defaults) == set(syllable_confusion.SLOTS)
    assert set(model.weights) == {"medial", "rime_exact", "nucleus", "coda"}
    assert 0 < model.max_cost < 2
    assert model.cost("sha", "sha") == 0.0 and model.cost("sha", "shan") is not None
    # a learned, not flat, table: sh/s is a closer pair than sh/b
    assert model.tables["initial"]["sh"]["s"] < model.tables["initial"]["sh"]["b"]
