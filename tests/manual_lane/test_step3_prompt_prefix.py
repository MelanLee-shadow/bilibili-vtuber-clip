"""Property: the step-3 text prompt (`base_prompt ++ trajectory`) of the first k events is a byte prefix of the prompt of the
first k+1 events, apart from the closing `]` of the event list.  Prefix caching (one account, one cache key per clip) only
pays when each round's prompt starts with the previous round's.  Test only: production code is not changed here."""
import inspect
import random

import pytest

from src.autoslice.manual_lane import playbook_step3, prelisten_dispatch as plan

BASE = "基础提示：规则、字幕、材料\n"
HEADER = "\n此前代理和工具轨迹：\n"      # the literal playbook_step3._Agent.ask and .resume put between the two parts


def prompt(events):
    return BASE + HEADER + plan.prompt_events(events)


def broken_cuts(events, cuts=None):
    """The cuts (k, k') of successive prefixes whose prompts are not a prefix of one another (list terminator aside)."""
    cuts = list(range(len(events) + 1)) if cuts is None else cuts
    bad = []
    for before, after in zip(cuts, cuts[1:]):
        head, tail = prompt(events[:before]), prompt(events[:after])
        assert head.endswith("]")
        if not tail.startswith(head[:-1]):
            bad.append((before, after))
    return bad


def test_the_header_literal_is_the_one_step_3_sends():
    assert "'\\n此前代理和工具轨迹：\\n'" in inspect.getsource(playbook_step3)    # as written in the source


def _self_contained(rng, i):
    """An event no later event ever changes the rendering of (nothing carries it; hints depend on earlier events only)."""
    hints = {"note": "n", "hints": [{"cue": rng.randint(1, 3), "why": "近音"}], "checked_cues": [1]}
    return rng.choice([
        {"event": "cpa_dispatch", "call_id": f"agent-{i:03d}"},
        {"event": "cpa_result", "call_id": f"agent-{i:03d}", "rc": 0, "response": f"回答{i}"},
        {"event": "draft_recorded", "instruction": "自查", "hints": hints},
        {"event": "tool_result", "request": {"tool": "hints"}, "result": hints},
        {"event": "tool_result", "request": {"tool": "work", "query": f"词{i}"}, "result": {"hit": i}},
        {"event": "listen_dispatch", "window": {"win": f"W{i}", "audio": [0., 4.]}, "prelisten": {"sent_audio_s": 1.0}},
        {"event": "tool_result", "request": {"tool": "listen", "start": 0., "end": 4.},
         "result": {"window": {"win": f"X{i}"}, "record": {"lines": ["听到"]}, "prelisten": {"screen": [
             {"start": 0., "end": 1., "text": "字", "cue_ids": [1]}]}}},
    ])


@pytest.mark.parametrize("seed", range(40))
def test_prefix_holds_for_growing_sequences_of_events_nothing_carries(seed):
    rng = random.Random(seed)
    events = [_self_contained(rng, i) for i in range(rng.randint(1, 14))]
    assert broken_cuts(events) == []


def _listen_pair(win):
    window = {"win": win, "audio": [0., 4.], "core": [.1, 3.9], "cue_ids": [1]}
    result = {"window": window, "record": {"win": win, "status": "OK", "lines": ["听到"]}, "usage": {"totalTokenCount": 9},
              "receipt": None}
    dispatch = {"event": "listen_dispatch", "window": window, "model": "38m"}
    heard = {"event": "listen_result", "result": result}
    told = {"event": "tool_result", "request": {"tool": "listen", "start": 0., "end": 4.},
            "result": {**result, "listen_key": [win, "38m"]}}
    return dispatch, heard, told


def test_prefix_holds_between_rounds_when_every_request_is_answered_before_the_next_ask():
    """The real flow asks only when each tool request already has its result, so the carried events are dropped in the
    round that first sends them: the ask points (0, after each request/result pair) are prefix-ordered."""
    request = {"event": "tool_request", "request": {"tool": "work", "query": "长安"}}
    answer = {"event": "tool_result", "request": request["request"], "result": {"hit": 1}}
    dispatch, heard, told = _listen_pair("W1")
    events = [request, answer, dispatch, heard, told, *(_self_contained(random.Random(7), 9) for _ in range(2))]
    assert broken_cuts(events, [0, 2, 5, 6, 7]) == []


@pytest.mark.xfail(strict=True, reason="FINDING: a tool_request is sent while unanswered, then dropped from the prompt once its "
                   "tool_result arrives (_carried), so the earlier prompt is not a prefix of the later one")
def test_prefix_holds_when_a_request_is_cut_off_before_its_result():
    request = {"event": "tool_request", "request": {"tool": "work", "query": "长安"}}
    answer = {"event": "tool_result", "request": request["request"], "result": {"hit": 1}}
    assert broken_cuts([request, answer]) == []


@pytest.mark.xfail(strict=True, reason="FINDING: a listen dispatch/result is sent until the listen tool result arrives, then "
                   "dropped (_carried), so the earlier prompt is not a prefix of the later one")
def test_prefix_holds_when_a_listen_is_cut_off_before_its_tool_result():
    assert broken_cuts(list(_listen_pair("W1"))) == []


@pytest.mark.xfail(strict=True, reason="FINDING: a failed listen dispatch already sent is dropped later when the agent asks "
                   "the same window again and hears it (_carried), even between two ordinary asks")
def test_prefix_holds_when_a_failed_dispatch_is_later_carried_by_a_retry_of_the_same_window():
    failed, *_ = _listen_pair("W1")
    retry = _listen_pair("W1")
    events = [failed, *retry]                  # the failed dispatch, then the same window asked again and answered
    assert broken_cuts(events, [0, 1, 4]) == []
