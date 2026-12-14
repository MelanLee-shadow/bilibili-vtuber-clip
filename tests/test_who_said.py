"""who_said: the voice bootstrap, the context reading's answer and the combining rules, on synthetic inputs."""

from __future__ import annotations

import json

import numpy as np
import pytest

from src.autoslice import who_said
from src.autoslice.who_said import combine, context, voice

RNG = np.random.default_rng(7)
DIM = 32
VOICES = {name: RNG.normal(size=DIM) for name in ("A", "B", "C")}
SHARED = RNG.normal(size=DIM) * 3          # what every window of the recording shares (room, channel)


def _windows(turns: list[tuple[str, int, int]], shared: float = 1.0) -> list[who_said.Window]:
    """1 s windows every 250 ms over the turns [(speaker, start_ms, end_ms)]."""
    out = []
    for name, a, b in turns:
        for s in range(a, b - 999, 250):
            out.append({"start_ms": s, "end_ms": s + 1000,
                        "vector": list(SHARED * shared + VOICES[name] + RNG.normal(size=DIM) * 0.6)})
    return out


def _script(shared: float = 1.0) -> tuple[list[who_said.Line], list[str], list[who_said.Window]]:
    order = ["A", "B", "C", "A", "B", "C", "A", "B", "C", "A"]
    lines, who, turns, t = [], [], [], 0
    for name in order:
        lines.append({"start_ms": t, "end_ms": t + 3000, "text": name})
        who.append(name)
        turns.append((name, t, t + 3000))
        t += 3000
    return lines, who, _windows(turns, shared)


def test_the_voices_are_learnt_from_the_recording_and_a_voice_nobody_names_stays_anonymous():
    lines, who, windows = _script()
    people = [{"name": n} for n in "ABC"]
    got = voice.bootstrap(lines, people, windows, seeds={0: "A", 1: "B"})
    named = [g["person"] or g["cluster"] for g in got]
    assert named == [w if w != "C" else "?1" for w in who]     # C has no seed: the voice left is not named hers
    got = voice.bootstrap(lines, people, windows, seeds={0: "A"})
    named = [g["person"] or g["cluster"] for g in got]
    assert [n for n, w in zip(named, who) if w == "A"] == ["A"] * 4
    anon = {n for n, w in zip(named, who) if w != "A"}
    assert anon == {"?1", "?2"} and len({n for n, w in zip(named, who) if w == "B"}) == 1


def test_a_short_line_and_a_line_where_the_voice_changes_carry_no_weight():
    lines, who, windows = _script()
    lines = [*lines, {"start_ms": 30000, "end_ms": 30600, "text": "嗯"}]
    windows = [*windows, *_windows([("B", 30000, 31000)])]
    both = [{"start_ms": 31000, "end_ms": 37000, "text": "两人"}]
    windows += _windows([("A", 31000, 34000), ("C", 34000, 37000)])
    got = voice.bootstrap(lines + both, [{"name": n} for n in "ABC"], windows, seeds={0: "A", 1: "B", 2: "C"})
    assert got[10]["short"] and got[10]["weight"] == 0
    assert got[11]["change"] and got[11]["weight"] == 0 and {r[0] for r in got[11]["runs"]} >= {"A", "C"}
    (k1, a1, b1), (k2, a2, b2) = got[11]["turns"]           # cut where the voice changes, end to end over the line
    assert (k1, k2, a1, b2, b1 == a2) == ("A", "C", 31000, 37000, True) and abs(b1 - 34000) <= 500
    assert got[0]["turns"] == []
    said = combine.decide(lines + both, list("ABC"), got, None)[11]
    assert said["person"] is None and [(p["person"], p["start_ms"], p["end_ms"]) for p in said["parts"]] == \
        [("A", a1, b1), ("C", a2, b2)]


def test_the_reading_is_read_by_name_or_alias_and_anything_else_says_nothing():
    lines = [{"start_ms": 0, "end_ms": 1000, "text": "x"} for _ in range(4)]
    people = [{"name": "林一", "aliases": ["小林"]}, {"name": "Bob"}]
    answer = "说明\n" + json.dumps([
        {"n": 1, "speaker": "小林", "sure": "高", "cue": "自称", "not": [], "reason": "小林来了"},
        {"n": 2, "speaker": "不确定", "sure": "低", "cue": "无", "not": ["Bob"], "reason": ""},
        {"n": 3, "speaker": "路人", "sure": "高", "cue": "自称", "reason": ""}], ensure_ascii=False)
    got = context.read(answer, lines, people)
    assert got[0]["person"] == "林一" and got[0]["weight"] == context.SURE["高"] and got[0]["kind"] == "自称"
    assert got[1]["person"] is None and got[1]["not_people"] == ["Bob"]
    assert got[2]["person"] is None and got[3]["person"] is None
    with pytest.raises(ValueError):
        context.read("no array here", lines, people)


def _v(person, margin, **kw):
    row = {"person": person, "cluster": person or "?1", "scores": {"A": 0.5, "B": 0.4, "C": 0.3}, "margin": margin, "own": 6,
           "short": False, "change": False, "runs": [], "turns": [], "weight": margin, "kind": "自举", "why": "v"}
    row.update(kw)
    return row


def _c(person, sure, cue="问答", **kw):
    row = {"person": person, "weight": context.SURE[sure] if person else 0.0, "kind": cue, "why": "c"}
    row.update(kw)
    return row


@pytest.mark.parametrize("v,c,plug,want", [
    (_v("A", 0.2), _c("A", "中"), None, ("A", "高")),                       # agree
    (_v("A", 0.2), None, None, ("A", "高")),                                # strong voice alone
    (_v("A", 0.05), None, None, ("A", "中")),                               # trusted voice alone
    (_v("A", 0.05, scores={"A": 0.5, "B": 0.45, "C": 0.3}), _c("B", "高", "自称"), None, ("B", "中")),  # a prior where
    (_v("A", 0.05, scores={"A": 0.5, "B": 0.2, "C": 0.3}), _c("B", "高", "自称"), None, (None, "不确定")),  # the voice
    (_v("A", 0.05, scores={"A": 0.5, "B": 0.45, "C": 0.3}), _c("B", "中"), None, (None, "不确定")),  # cannot tell them
    (_v("A", 0.2), _c("B", "中"), None, ("A", "中")),                       # strong voice over a trusted context
    (_v("A", 0.2), _c("B", "高", "自称"), None, ("A", "中")),                # a strong voice stands even so
    (_v("A", 0.2), _c(None, "低", not_people=["A"]), None, ("A", "中")),    # ... and when the context rules A out
    (_v("A", 0.05, scores={"A": 0.5, "B": 0.2, "C": 0.3}), _c(None, "低", not_people=["A"]), None, (None, "不确定")),
    (_v(None, 0.0, short=True, weight=0.0), _c("C", "高", "被叫"), None, ("C", "中")),   # short line: the context
    (_v(None, 0.0, short=True, weight=0.0), _c(None, "低"), None, (None, "不确定")),
    (_v("A", 0.2), _c("A", "高"), {"person": "B", "weight": 0.95, "kind": "p", "why": "p"}, ("B", "高")),  # deciding plug
    (_v("C", 0.2), None, {"person": None, "weight": 0.95, "kind": "p", "why": "p", "not_people": ["A"]}, ("C", "中")),
    (_v("A", 0.2), None, {"person": None, "weight": 0.95, "kind": "p", "why": "p", "not_people": ["A"]}, (None, "不确定")),
    (_v("A", 0.05), _c("B", "中"), {"person": "B", "weight": 0.8, "kind": "p", "why": "p"}, ("B", "中")),  # weak plug + context
])
def test_each_source_counts_where_it_can_be_trusted(v, c, plug, want):
    line = [{"start_ms": 0, "end_ms": 3000, "text": "x"}]
    said = combine.decide(line, ["A", "B", "C"], [v], [c] if c else None, {"p": [plug]} if plug else None)[0]
    assert (said["person"], said["sure"]) == want
    if plug and plug["person"] is None and said["person"] is None:
        assert said["among"] == ["B", "C"]


def test_an_anonymous_voice_takes_the_name_the_context_gives_its_lines():
    lines = [{"start_ms": i * 3000, "end_ms": i * 3000 + 3000, "text": "x"} for i in range(4)]
    vs = [_v(None, 0.1, cluster="?1"), _v(None, 0.1, cluster="?1"), _v(None, 0.1, cluster="?1"), _v("A", 0.1)]
    cs = [_c("B", "中"), _c("B", "中"), _c(None, "低"), _c("A", "中")]
    got = combine.decide(lines, ["A", "B", "C"], vs, cs)
    assert [g["person"] for g in got] == ["B", "B", "B", "A"]


def test_a_reference_voice_from_elsewhere_names_its_person_and_rules_her_out_of_the_other_lines():
    lines, who, windows = _script(shared=0.1)    # the reference thresholds are on raw cosines: a quiet room here
    sample = [list(VOICES["A"] + RNG.normal(size=DIM) * 0.6) for _ in range(8)]   # recorded elsewhere
    people = [{"name": "A", "voice": sample}, {"name": "B"}, {"name": "C"}]
    got = voice.bootstrap(lines, people, windows)
    assert [g["person"] == "A" for g in got] == [w == "A" for w in who]
    assert all(g["cluster"].startswith("?") for g, w in zip(got, who) if w != "A")


def test_a_line_near_two_references_seeds_the_nearest_whatever_order_the_people_come_in():
    lines, who, windows = _script(shared=0.1)
    sample = [list(VOICES["A"] + RNG.normal(size=DIM) * 0.6) for _ in range(8)]
    near_a = [list(VOICES["A"] * 0.8 + VOICES["B"] * 0.6 + RNG.normal(size=DIM) * 0.6) for _ in range(8)]
    people = [{"name": "B", "voice": near_a}, {"name": "A", "voice": sample}, {"name": "C"}]
    got = voice.bootstrap(lines, people, windows, rounds=0)
    back = voice.bootstrap(lines, people[::-1], windows, rounds=0)
    a_lines = [g for g, w in zip(got, who) if w == "A"]
    assert all(g["scores"] for g in a_lines) and [g.get("seed") for g in got] == [g.get("seed") for g in back]
    assert [g.get("seed") for g in a_lines] == ["A"] * 4      # near B's reference too, nearer A's: A, B listed first


def test_references_from_a_settled_recording_name_every_voice_of_a_new_one():
    before, who_before, w_before = _script(shared=0.1)
    refs = voice.references(before, w_before, dict(enumerate(who_before)))
    assert sorted(refs) == ["A", "B", "C"]
    lines, who, windows = _script(shared=0.1)
    got = voice.bootstrap(lines, [{"name": n, "voice": refs[n]} for n in "ABC"], windows)
    assert [g["person"] for g in got] == who


def test_an_unnamed_voice_says_the_line_is_one_of_the_people_without_a_voice_of_their_own():
    line = [{"start_ms": 0, "end_ms": 3000, "text": "x"}]
    anon = _v(None, 0.2, cluster="?1", scores={"A": 0.1, "?1": 0.5, "?2": 0.3})
    said = combine.decide(line, ["A", "B", "C"], [anon], None)[0]
    assert (said["person"], said["sure"], said["among"]) == (None, "不确定", ["B", "C"])
    said = combine.decide(line, ["A", "B", "C"], [anon], [_c("C", "中")])[0]
    assert (said["person"], said["sure"]) == ("C", "中")
    said = combine.decide(line, ["A", "B", "C"], [anon], [_c("A", "中")])[0]      # strong voice: not A, the context is weak
    assert said["person"] is None and said["among"] == ["B", "C"]
    anon = _v(None, 0.2, cluster="?1", scores={"A": 0.1, "B": 0.2, "?1": 0.5})    # one person left without a centre
    said = combine.decide(line, ["A", "B", "C"], [anon], None)[0]
    assert (said["person"], said["sure"], said["among"]) == (None, "不确定", ["C"])    # not named by elimination


def _p(person, weight, why, not_people=None):
    row = {"person": person, "weight": weight, "kind": why, "why": why}
    if not_people:
        row["not_people"] = not_people
    return row


@pytest.mark.parametrize("plugs,want", [
    ([_p("A", 0.9, "v8"), _p("B", 0.98, "arrival")], ("B", "中")),         # the heavier decides, the doubt shows
    ([_p("B", 0.98, "arrival"), _p("A", 0.9, "v8")], ("B", "中")),         # whatever order they come in
    ([_p("B", 0.95, "x"), _p("A", 0.95, "y")], (None, "不确定")),          # the same weight disagreeing
    ([_p(None, 0.98, "path", ["A"]), _p("A", 0.9, "v8")], (None, "不确定")),   # ruling the lighter one's person out
    ([_p(None, 0.98, "path", ["A"]), _p("C", 0.9, "v8")], ("C", "高")),    # a lighter one agreeing names the person
    ([_p("B", 0.98, "arrival"), _p(None, 0.9, "v8", ["A"])], ("B", "高")),
])
def test_deciding_plugged_evidence_is_ranked_by_its_weight(plugs, want):
    line = [{"start_ms": 0, "end_ms": 3000, "text": "x"}]
    rows = {f"s{k}": [op] for k, op in enumerate(plugs)}
    said = combine.decide(line, ["A", "B", "C"], [_v("A", 0.2)], None, rows)[0]
    assert (said["person"], said["sure"]) == want
    seed = combine.seed_of(0, None, rows)
    assert seed == (want[0] if want[1] != "不确定" else None)


def test_references_from_the_same_session_are_compared_with_the_recordings_shared_part_taken_out():
    before, who_before, w_before = _script()      # the same room: every window shares a strong common part
    here = {n: [w["vector"] for w, k in zip(w_before, _owners(before, w_before, who_before)) if k == n] for n in "AB"}
    lines, who, windows = _script()
    people = [{"name": "A", "same_session_voice": here["A"]}, {"name": "B", "same_session_voice": here["B"]}, {"name": "C"}]
    got = voice.bootstrap(lines, people, windows)
    assert [g["person"] or "?" for g in got] == [w if w != "C" else "?" for w in who]


def _owners(lines, windows, who):
    """per window, the person of the line it lies in"""
    own = voice.own_windows(lines, windows)
    out = [None] * len(windows)
    for i, idx in enumerate(own):
        for k in idx:
            out[k] = who[i]
    return out


def test_a_short_seed_teaches_nobody_and_the_line_is_still_decided_by_what_settled_it():
    lines, who, windows = _script()
    lines[0] = {"start_ms": 0, "end_ms": 1900, "text": "A"}       # shorter than SEED_MIN_MS, still holds own windows
    got = voice.bootstrap(lines, [{"name": n} for n in "ABC"], windows, seeds={0: "A"})
    assert "seed" not in got[0] and all(g["person"] is None for g in got)
    said = combine.decide(lines, list("ABC"), got, None, {"x": [_p("A", 0.98, "arrival")] + [_p(None, 0, "")] * 9})
    assert said[0]["person"] == "A"


def _feats(level: float, hf: float) -> dict[str, float]:
    return {"hf12": hf, "hf8": hf, "hf4": hf, "bw_db40": 12000 + 100 * hf, "roll95": 5000 + 50 * hf, "level": level,
            "level_iqr": 6.0}


def _channel_case():
    """20 lines of 3 s: A loud and bright, B quiet and dull, all settled; then the lines to judge"""
    lines, said, feats, vo = [], [], [], []
    for k in range(20):
        a = k % 2 == 0
        lines.append({"start_ms": k * 3000, "end_ms": k * 3000 + 3000, "text": "x"})
        said.append({"person": "A" if a else "B", "sure": "高", "by": "voice", "why": "v"})
        feats.append(_feats(45 + RNG.normal() * 0.5, -28 + RNG.normal() * 0.5) if a else
                     _feats(38 + RNG.normal() * 0.5, -33 + RNG.normal() * 0.5))
        vo.append(_v("A" if a else "B", 0.2))
    return lines, said, feats, vo


def test_the_channel_only_sends_a_contradicted_conclusion_to_review():
    from src.autoslice.who_said import channel

    lines, said, feats, vo = _channel_case()
    t = 60000
    for person, sure, dur, change in (("A", "中", 3000, False), (None, "不确定", 3000, False), ("A", "中", 1000, False),
                                      ("A", "中", 3000, True), ("B", "中", 3000, False)):
        lines.append({"start_ms": t, "end_ms": t + dur, "text": "x"})
        said.append({"person": person, "sure": sure, "by": "voice", "why": "v"})
        feats.append(_feats(38, -33))                           # every one of them sounds like B
        vo.append({**_v(person, 0.2), "change": change})
        t += 3000
    got = channel.veto(lines, said, feats, vo)
    assert got[:20] == said[:20]                                # the settled lines stand
    assert (got[20]["person"], got[20]["sure"], got[20]["by"], got[20].get("review")) == (None, "不确定", "channel-veto", True)
    assert got[21] == said[21]                                  # an undecided line is never filled in
    assert got[22] == said[22] and got[23] == said[23]          # a short line, a line where the voice changes: not used
    assert got[24] == said[24]                                  # agreeing
    one = [dict(s, person="A") for s in said[:20]]              # one label only: nothing to tell apart
    assert channel.veto(lines[:20], one, feats[:20], vo[:20]) == one


def test_the_channel_features_follow_level_and_high_frequencies_and_leave_out_what_the_rate_cannot_hold():
    from src.autoslice.who_said import channel

    sr = 48000
    rng = np.random.default_rng(1)
    loud = rng.normal(size=sr * 2) * 0.1
    quiet_dull = np.convolve(rng.normal(size=sr * 2) * 0.03, np.ones(8) / 8, mode="same")    # a low-pass, ~10 dB down
    pause = rng.normal(size=sr * 2) * 1e-4
    x = np.concatenate([loud, quiet_dull, pause])
    a, b = channel.features(x, sr, [{"start_ms": 0, "end_ms": 2000, "text": ""}, {"start_ms": 2000, "end_ms": 4000, "text": ""}])
    assert a and b and a["level"] - b["level"] > 8 and a["hf8"] > b["hf8"] + 10 and a["roll95"] > b["roll95"] + 3000
    (c,) = channel.features(np.concatenate([loud[: 16000 * 2], pause[: 16000 * 2]]), 16000, [{"start_ms": 0, "end_ms": 2000, "text": ""}])
    assert c is not None and "hf8" not in c and "hf12" not in c and "hf4" in c


def _turned(person, turns):
    return {**_v(person, 0.0, change=True, turns=turns)}


def test_the_main_speaker_holds_the_line_and_someone_elses_short_turn_inside_it_is_an_interjection_candidate():
    from src.autoslice.who_said import main

    lines = [{"start_ms": 0, "end_ms": 6000, "text": "我刚才说的那个东西其实是这样的哈哈你看"},
             {"start_ms": 6000, "end_ms": 12000, "text": "我们存档点大意了啊这下完了完了"}]
    vo = [_turned(None, [("A", 0, 2500), ("B", 2500, 3500), ("A", 3500, 6000)]),
          _turned(None, [("B", 6000, 9000), ("A", 9000, 12000)])]
    said = combine.decide(lines, list("AB"), vo, None)
    assert [s["person"] for s in said] == [None, None]
    got = main.main_speakers(lines, said, vo, None, list("AB"))
    assert (got[0]["person"], got[0]["sure"], got[0]["by"], got[0]["main"]) == ("A", "中", "voice-main", "A")
    assert [(p["person"], p["start_ms"]) for p in got[0]["interjections"]] == [("B", 2500)]
    assert [p["person"] for p in got[0]["main_speaker_spans"]] == ["A", "A"]
    assert got[1]["person"] is None and got[1]["main"] is None and got[1]["interjections"] == []   # two people's line
    assert [p["person"] for p in got[1]["main_speaker_spans"]] == ["B", "A"]


def test_a_short_whole_line_between_two_lines_of_someone_else_is_an_interjection_candidate():
    from src.autoslice.who_said import main

    lines = [{"start_ms": 0, "end_ms": 3000, "text": "这个关卡怎么过啊"}, {"start_ms": 3200, "end_ms": 3800, "text": "嗯嗯"},
             {"start_ms": 4000, "end_ms": 7000, "text": "我先去左边看看"}, {"start_ms": 7100, "end_ms": 7600, "text": "好"},
             {"start_ms": 9000, "end_ms": 12000, "text": "你呢你去哪边"}]
    said = [{"person": p, "sure": "高", "by": "voice", "why": ""} for p in "ABABA"]
    got = main.main_speakers(lines, said, [_v(p, 0.2) for p in "ABABA"], None, list("AB"))
    assert [bool(g["interjections"]) for g in got] == [False, True, False, False, False]   # line 4: 1.4 s gap after it
    assert got[1]["main_speaker_spans"] == [] and got[1]["person"] == "B"                  # only a candidate: still hers
    assert got[0]["main_speaker_spans"] == [{"person": "A", "cluster": "A", "start_ms": 0, "end_ms": 3000}]
