"""The sajiao draw is aimed at someone present (12-05 22:08, semantictalk_842750_937220: she acted out begging a vending-machine
photo for a drink, was labelled sajiao, and the draw's must-cut seat pushed four better candidates of the day out; the channel's request).  The relation is on the draw's one definition in assets/<profile>/core_draws.json, the text
both labelling paths put in front of the model (discover_select via `core_draws.label`, clip_performance via `core_draws.prompt`):
a coaxing, cute or clingy main line counts only when its object is a person who is there (a viewer, a colleague, the person
she is connected with); begging a thing, a photo, a role she plays or an imagined scene does not.  the channel's request
(must_cut, takes_seat) is untouched: it decides what a sajiao candidate is owed, this decides what a sajiao candidate is."""
import pytest

from src.autoslice.manual_lane import core_draws as cd

from test_core_draws import CUES, candidate


RETIRED = "她撒娇、卖萌、求哄、黏着观众或求上舰是主线"      # the wording through .3: no object


def _sajiao_line(prompt: str) -> str:
    return next(line for line in prompt.splitlines() if line.startswith("- sajiao（"))


def _holds_the_object_condition(prompt: str) -> None:
    """What the labelling prompt must tell the model about the sajiao draw: the object is someone present, and the named
    non-objects (a thing, a photo, a role she plays, an imagined scene) do not count."""
    line = _sajiao_line(prompt)
    assert "在场的人" in line, line
    assert all(non_object in line for non_object in ("物件", "照片", "自演角色", "想象场景")), line
    assert "不算" in line, line


def _with_sajiao(asset: dict, definition: str) -> dict:
    return dict(asset, draws=[dict(d, definition=definition) if d["key"] == "sajiao" else d for d in asset["draws"]])


def test_the_labelling_prompt_gives_the_sajiao_draw_its_object():
    asset = cd.load()
    pool = [candidate("a")]
    _holds_the_object_condition(cd.prompt(pool, asset, cues=CUES))                       # discover_select: the lane's labelling call
    _holds_the_object_condition(cd.prompt(pool, asset))                                   # clip_performance: published clips, no cues
    _holds_the_object_condition(cd.prompt(pool, asset, cues=CUES, vote=2))               # a further independent asking of it


def test_the_label_call_the_lane_makes_carries_it(monkeypatch):
    seen: list[str] = []

    def ask(prompt, accepts=None):
        seen.append(prompt)
        return '{"labels": [{"id": "a", "draws": [], "why": "x", "story": "self", "role": "party", "pin": 2, "her_line": "", ' \
               '"understood": true, "missing": "", "peaks": []}]}'

    assert cd.label([candidate("a")], ask, CUES) is True and len(seen) == 1
    _holds_the_object_condition(seen[0])


def test_the_guard_goes_red_on_the_retired_wording():
    """The check above fails when the definition is put back to the one that named no object (the old generator)."""
    old = _with_sajiao(cd.load(), RETIRED)
    with pytest.raises(AssertionError):
        _holds_the_object_condition(cd.prompt([candidate("a")], old, cues=CUES))
    with pytest.raises(AssertionError):
        _holds_the_object_condition(cd.prompt([candidate("a")], old))


def test_what_a_sajiao_candidate_is_owed_is_untouched():
    """维护者 (under 3-clip daily cap): sajiao temporarily drops must_cut/takes_seat floor and competes fairly on
    its points and Title-First packaging; its compiles theme flag and fitted points (1.8) remain intact."""
    asset = cd.load()
    sajiao = next(d for d in asset["draws"] if d["key"] == "sajiao")
    assert not sajiao.get("must_cut", False) and not sajiao.get("takes_seat", False)
    assert sajiao["compiles"] is True and sajiao["points"] == 1.8
    drawn = {"core_draws": {"draws": ["sajiao"], "story": "self", "role": "party"}}
    assert cd.must_cut(drawn) == [] and cd.takes_seat(drawn) is False and cd.points(drawn) == 1.8
