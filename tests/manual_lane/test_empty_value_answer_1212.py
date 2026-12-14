"""A key whose value the model left out (`"topic_cues":,`) is an answer not given: it goes to the fallback model like a cut
answer (12-12: title-read-1 of 1449120 and 1587650 spent all ten requests on it and the clip stopped in seconds afterwards)."""
from src.autoslice.manual_lane.cpa_ask_support import _answer_problem


def test_a_value_left_out_is_an_incomplete_answer_with_or_without_a_parser():
    text = '{"pairing": "互相解释", "topic_cues":, "answer_cues":}'
    assert _answer_problem(text, None).startswith("CPA_ANSWER_INCOMPLETE")
    assert _answer_problem(text, None, answer_parser=__import__("json").loads).startswith("CPA_ANSWER_INCOMPLETE")


def test_whole_json_and_prose_keep_their_old_classes():
    assert _answer_problem('{"a": [1], "b": null}', None) == ""
    assert _answer_problem("没有 JSON", None) == ""
