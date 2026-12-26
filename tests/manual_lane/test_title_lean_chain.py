"""The single reading determines which landing gets judged first."""

from src.autoslice.manual_lane import title_writer


def test_judges_are_tried_layer_first():
    candidates = [{"landing": 1}, {"landing": 2}, {"landing": 2}, {"landing": None}]
    coverage = {"picked": [1], "layers": [2, 1]}
    assert title_writer.on_layer_first([0, 3, 2, 1], candidates, coverage) == [2, 1, 0, 3]
    assert title_writer.on_layer_first([3, 1, 0], candidates, dict(coverage, layers=[2, None])) == [0, 3, 1]
