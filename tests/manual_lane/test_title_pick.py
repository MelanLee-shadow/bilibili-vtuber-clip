"""The paired writer supplies the order for trying candidate titles."""

import pytest

from src.autoslice.manual_lane import title_writer


def test_writer_order_uses_original_indices_and_appends_omissions():
    raw = {"candidates": [{"title_body": body} for body in ("甲", " ", "乙", "丙")],
           "order": [True, 2, 1, "0", -1, 2, 9, 3]}
    candidates = title_writer.read_answer(raw)
    assert [c["title_body"] for c in candidates] == [raw["candidates"][i]["title_body"] for i in (0, 2, 3)]
    assert title_writer.answer_order(raw, candidates) == [1, 2, 0]
    decided = title_writer.read_answer(raw, decided="频道主原话")
    assert title_writer.answer_order(raw, decided, decided="频道主原话") == [2, 1, 3, 0]
    del raw["order"]
    assert title_writer.answer_order(raw, candidates) == [0, 1, 2]
    with pytest.raises(ValueError, match="order"):
        title_writer.read_answer(dict(raw, order="012"))
