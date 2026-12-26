"""Where a subtitle is cut into n pieces, and where a long line is folded in two, is balanced by display width
(subtitle_display_limits.display_width), the same measure that decides whether a line fits; characters are not counted.
Time shares and source-sentence offsets still count characters and are not asserted here."""
from __future__ import annotations

import pytest

from src.autoslice import subtitle_rendering
from src.autoslice.manual_lane import normalize
from src.autoslice.manual_lane.subtitle_shape import legal_breaks
from src.autoslice.subtitle_display_limits import display_width

# Pure Chinese has one width per character, so width and character count agree: its cuts are exactly the ones the
# character-count rule made (taken from the code before the change).
_PLAIN = "我们今天先玩到这里，然后明天再继续下一个游戏。"
_PLAIN2 = "没有那个，没有南町，而且你说得对，我们一起看看这个东西到底怎么样吧"
_PLAIN3 = "好的" * 12
_CHINESE_CUTS = [
    (_PLAIN, 2, ["我们今天先玩到这里，", "然后明天再继续下一个游戏。"]),
    (_PLAIN, 3, ["我们今天先玩到这里，", "然后明天再继续", "下一个游戏。"]),
    (_PLAIN, 4, ["我们今天先玩到这里，", "然后明天再", "继续下", "一个游戏。"]),
    (_PLAIN2, 2, ["没有那个，没有南町，而且你说得对，", "我们一起看看这个东西到底怎么样吧"]),
    (_PLAIN2, 3, ["没有那个，没有南町，", "而且你说得对，我们一起", "看看这个东西到底怎么样吧"]),
    (_PLAIN2, 4, ["没有那个，没有南町，", "而且你说得对，", "我们一起看看这个", "东西到底怎么样吧"]),
    (_PLAIN3, 2, ["好的" * 6, "好的" * 6]),
    (_PLAIN3, 3, ["好的" * 4] * 3),
]


@pytest.mark.parametrize(("text", "parts", "expected"), _CHINESE_CUTS)
def test_pure_chinese_is_cut_where_the_character_rule_cut_it(text, parts, expected):
    assert normalize._chunks(text, parts) == expected


def test_pure_chinese_fold_and_anchored_cut_are_unchanged():
    assert normalize._chunks(_PLAIN, 2, frozenset({9})) == ["我们今天先玩到这里，", "然后明天再继续下一个游戏。"]
    assert subtitle_rendering._wrap_ass_text(_PLAIN, max_chars=18) == "我们今天先玩到这里，" + r"\N" + "然后明天再继续下一个游戏。"


# Mixed Chinese and Latin, pure Latin, with and without pauses (spaces and punctuation).
_UNPAUSED = [   # no space or punctuation: the only cuts are inside the Chinese and at Chinese/Latin seams
    "我abc你def他ghi她jkl它mno你pqr他stu她vwx它yz我abc你def他ghi她jkl它mno你pqr他stu她vwx它yz" + "好" * 22,
    "好" * 20 + "我MVP你OK他nightin她hello" * 3,
    "ok了ok了ok了ok了ok了ok了好好好好好好好好好好好好好好好好好好好好好好好好",
]
_FOLDABLE = [   # 18 < width <= 36 and no pause: one cue of two lines
    "我abc你def他ghi她jkl它mno" + "好" * 16,
    "好" * 9 + "我MVP你OK他nightin她hello",
    "ok了ok了ok了ok了ok了ok了" + "好" * 12,
]
_PAUSED = [
    "而且没有那个，没有南町nightin。我们今天一起看这个 level boss, hello your MVP",
    "Ladies and gentlemen, your MVP is here today, 我们今天先玩到这里，然后明天再继续下一个游戏",
    "this is a long english sentence about the game level and the boss we saw yesterday, 好吧好吧好吧好吧好吧",
    "我又是MVP，gentlemen,your MVP.我又是MVP，我们玩到41了，要不我们今天，我们今天先玩到这。",
]


def _widest_gap(text: str, breaks: set[int]) -> float:
    """The widest stretch between two neighbouring places where `text` may be cut, edges included: the cut nearest to
    any point is at most half of it away."""
    marks = [0.0, *(display_width(text[:i]) for i in sorted(breaks)), display_width(text)]
    return max(b - a for a, b in zip(marks, marks[1:], strict=False))


def _widest_unbreakable(text: str) -> float:
    return _widest_gap(text, legal_breaks(text, 0))


def _bound(text: str, parts: int) -> float:
    """How far apart two of the `parts` pieces may be in width (parts <= 3).

    Each cut aims at ceil(rest / left), which is less than 1 above the ideal share, and lands on the nearest legal cut,
    so at most g/2 from the aim (g: _widest_unbreakable), unless a pause lies within 4 of the aim and takes over: then
    at most 4.  So the first piece is within D = max(4, g/2) + 1 of its share W/parts.  The next cut re-aims at what is
    left, so piece 2 is within D of (W - w1)/(parts - 1), i.e. within 1.5 D of W/3 for three parts; for two parts the
    pieces are W/2 +- d and differ by 2 d.  Any two of three pieces thus differ by at most 2.5 D, two of two by 2 D."""
    d = max(4.0, _widest_unbreakable(text) / 2) + 1
    return (2.0 if parts == 2 else 2.5) * d


@pytest.mark.parametrize("parts", [2, 3])
@pytest.mark.parametrize("text", [*_UNPAUSED, *_PAUSED])
def test_cut_pieces_are_balanced_in_display_width(text, parts):
    pieces = normalize._chunks(text, parts)
    assert len(pieces) == parts
    assert "".join(pieces).replace(" ", "") == text.replace(" ", "")
    widths = [display_width(piece) for piece in pieces]
    assert max(widths) - min(widths) <= _bound(text, parts), (pieces, widths)


@pytest.mark.parametrize("text", _UNPAUSED)
def test_without_a_pause_two_pieces_differ_by_at_most_the_widest_unbreakable_stretch_and_two(text):
    """The sharp case: no pause to prefer, so each side of the cut is at most g/2 from an even split (g: the widest
    unbreakable stretch) and the aim is rounded up by less than 1: the pieces differ by at most g + 2."""
    left, right = normalize._chunks(text, 2)
    assert abs(display_width(left) - display_width(right)) <= _widest_unbreakable(text) + 2


@pytest.mark.parametrize("text", [*_UNPAUSED, *_FOLDABLE, *_PAUSED])
def test_every_line_the_shaper_makes_fits_the_limit(text):
    audit = normalize._audit()
    for duration in (3.0, 25.0):   # as few cues as the width allows, and the long-static-cue split
        shaped = normalize.split_cue(text, 0.0, duration, audit)
        lines = [line for cue in shaped for line in cue["text"].split("\n")]
        assert all(len(cue["text"].split("\n")) <= audit.DEFAULT_MAX_VISUAL_LINES for cue in shaped)
        assert all(display_width(line) <= audit.DEFAULT_MAX_VISUAL_LINE_CHARS for line in lines), lines
        assert "".join(lines).replace(" ", "") == text.replace(" ", "")


@pytest.mark.parametrize("text", _FOLDABLE)
def test_the_two_lines_of_one_cue_differ_by_at_most_the_widest_unbreakable_stretch_and_two(text):
    assert 18 < display_width(text) <= 36
    first, second = normalize.wrap_lines(text, 2, 18)
    assert max(display_width(first), display_width(second)) <= 18
    assert abs(display_width(first) - display_width(second)) <= _widest_unbreakable(text) + 2


@pytest.mark.parametrize("text", [_FOLDABLE[0], _FOLDABLE[1], _UNPAUSED[0][:46]])
def test_renderer_folds_a_long_line_at_the_middle_of_its_width(text):
    """No natural break in these lines, so the fold is the allowed cut nearest the middle of the width: the two halves
    differ by at most the widest unbreakable stretch (the cut is within half of it of the middle, each side)."""
    assert 24 < display_width(text) <= 48
    first, second = subtitle_rendering._wrap_ass_text(text, max_chars=24).split(r"\N")
    assert max(display_width(first), display_width(second)) <= 24
    breaks = subtitle_rendering._display_breaks(" ".join(text.split()), 24)
    assert abs(display_width(first) - display_width(second)) <= _widest_gap(text, breaks)
