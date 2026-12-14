"""Entity settlement part one: every pronoun is found by code, masked from the model, and written back only at its span.

The counter-proof of the default-reading half is the old behaviour: before this change the channel's pronoun section
had no markers and `step_io.PRONOUN_RULE` was its text as written, so the writers' text must stay byte-identical now
that the markers exist (test_writers_text_is_unchanged_by_markers fails if `strip_markers` is not applied).

Synthetic texts only.
"""

from __future__ import annotations

import pytest

from src.autoslice.principles_markers import markers, strip_markers
from src.autoslice.manual_lane import entity_pronoun as ep
from src.autoslice.manual_lane import step_io

CUES = ["他说他们来了", "其他人都在，她也在", "TA们和TA在一起，它在叫", "没有代词"]


def test_every_pronoun_is_listed_in_reading_order_with_its_span():
    found = ep.enumerate_pronouns(CUES)
    assert [(o.id, o.cue, o.token) for o in found] == [
        ("p001", 0, "他"), ("p002", 0, "他们"), ("p003", 1, "她"),
        ("p004", 2, "TA们"), ("p005", 2, "TA"), ("p006", 2, "它")]
    for o in found:
        assert CUES[o.cue][o.start:o.end] == o.token
    assert [o.plural for o in found] == [False, True, False, True, False, False]


def test_masked_text_has_no_pronoun_glyph_left_to_repeat():
    found = ep.enumerate_pronouns(CUES)
    masked = ep.mask(CUES, found)
    assert masked[0] == "〔p001〕说〔p002〕来了"
    assert masked[3] == "没有代词"
    assert not any(ep.PRONOUN_RE.search(t) for t in masked)   # nothing the model sees can be copied back as a glyph
    with pytest.raises(ValueError):
        ep.enumerate_pronouns(masked)   # a masked text is never mistaken for a fresh one


def test_rewrite_changes_only_the_listed_spans_and_handles_length_change():
    found = ep.enumerate_pronouns(CUES)
    out = ep.rewrite(CUES, found, {"p001": "她", "p002": "她们", "p005": "他", "p006": "TA"})
    assert out == ["她说她们来了", "其他人都在，她也在", "TA们和他在一起，TA在叫", "没有代词"]
    again = ep.enumerate_pronouns(out)
    assert ep.mask(out, again) == ["〔p001〕说〔p002〕来了", "其他人都在，〔p003〕也在", "〔p004〕和〔p005〕在一起，〔p006〕在叫", "没有代词"]


def test_rewrite_with_nothing_to_change_is_identity():
    assert ep.rewrite(CUES, ep.enumerate_pronouns(CUES), {}) == CUES


def test_rewrite_refuses_a_stale_or_unknown_span():
    found = ep.enumerate_pronouns(CUES)
    with pytest.raises(ValueError, match="not occurrences"):
        ep.rewrite(CUES, found, {"p099": "她"})
    with pytest.raises(ValueError, match="no longer has"):
        ep.rewrite(["我说她来了", *CUES[1:]], found, {"p001": "她"})


def test_a_text_that_already_has_a_mark_is_refused():
    with pytest.raises(ValueError, match="already contains"):
        ep.enumerate_pronouns(["他说〔p001〕"])


def test_glyph_and_gender_are_one_table():
    assert [ep.glyph(g, plural=False) for g in "FMOU"] == ["她", "他", "它", "TA"]
    assert [ep.glyph(g, plural=True) for g in "FMOU"] == ["她们", "他们", "它们", "TA们"]
    assert [ep.gender_of(t) for t in ("她", "他们", "它们", "TA", "TA们")] == ["F", "M", "O", "U", "U"]
    with pytest.raises(ValueError):
        ep.glyph("X", plural=False)
    with pytest.raises(ValueError):
        ep.gender_of("我")


def test_defaults_are_read_from_the_channel_section_not_from_code():
    assert ep.load_class_defaults(step_io.PKG_ROOT) == {
        "THING": "O", "HOST": "F", "COLLAB": "F", "NAMED": ep.LOOKUP,
        "VIEWERS": "M", "FRIEND": "F", "ANON": "U", "FICTIVE": "U", "MIXED": "M", "UNKNOWN": "F"}
    section = "\n- a〔THING=他 HOST=她 COLLAB=她 MIXED=她〕\n- b〔NAMED=查证 VIEWERS=它 FRIEND=TA ANON=她 FICTIVE=他 UNKNOWN=TA〕\n"
    assert ep.class_defaults(section)["THING"] == "M"   # another channel decides otherwise, and code follows
    assert ep.class_defaults(section)["ANON"] == "F"
    assert (ep.class_defaults(section)["MIXED"], ep.class_defaults(section)["UNKNOWN"]) == ("F", "U")


def test_every_marker_name_the_code_knows_is_settled_by_the_section_and_none_other():
    """The guard: a class (or group kind) §六 gives no default is an error, and so is one it gives that the code never asks."""
    from src.autoslice.principles_markers import markers

    given = [pair.partition("=")[0] for body in markers(ep._section(step_io.PKG_ROOT)) for pair in body.split()]
    assert sorted(given) == sorted([*ep.MARKERS, ep.KINDS]) and len(set(given)) == len(given)


@pytest.mark.parametrize("cls, group, want", [
    ("ANON", "mixed", ("M", "MIXED")), ("FRIEND", "mixed", ("M", "MIXED")), ("NAMED", "mixed", ("M", "MIXED")),
    ("ANON", "unknown", ("F", "UNKNOWN")), ("FICTIVE", "unknown", ("F", "UNKNOWN")), ("NAMED", "unknown", ("F", "UNKNOWN")),
    ("VIEWERS", "unknown", ("M", "VIEWERS")), ("FRIEND", "unknown", ("F", "FRIEND")), ("COLLAB", "unknown", ("F", "COLLAB")),
    ("THING", "mixed", ("O", "THING")), ("THING", "unknown", ("O", "THING")),
    ("ANON", "single", ("U", "ANON")), ("ANON", "same_gender", ("U", "ANON")), ("VIEWERS", "mixed", ("M", "MIXED")),
])
def test_a_group_takes_the_channels_group_default_where_its_class_gives_no_gender(cls, group, want):
    assert ep.default_for(ep.load_class_defaults(step_io.PKG_ROOT), cls, group) == want


def test_the_code_names_no_default_glyph_of_a_group():
    """What a mixed or unknown group is called is §六's to say.  Outside the glyph table and the pronoun pattern no string of
    entity_pronoun.py or entity_settle.py may be a plural pronoun, so a default cannot be written into the code."""
    import ast
    from pathlib import Path

    for name in ("entity_pronoun.py", "entity_settle.py"):
        path = Path(step_io.__file__).with_name(name)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        allowed = {id(n) for stmt in tree.body if isinstance(stmt, ast.Assign) and any(
            isinstance(tg, ast.Name) and tg.id in ("_PLURAL_OF", "PRONOUN_RE") for tg in stmt.targets) for n in ast.walk(stmt)}
        docs = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef))
                and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
        bad = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
               and id(n) not in allowed and id(n) not in docs and any(g in n.value for g in ("她们", "他们", "TA们", "它们"))]
        assert bad == [], f"{name}: a plural pronoun written in code: {bad}"


@pytest.mark.parametrize("section, why", [
    ("〔THING=它〕", "no default for"),
    ("〔THING=它 THING=他 HOST=她 COLLAB=她 NAMED=查证 VIEWERS=他 FRIEND=她 ANON=TA FICTIVE=TA MIXED=他 UNKNOWN=她〕", "given twice"),
    ("〔WIZARD=它 THING=它 HOST=她 COLLAB=她 NAMED=查证 VIEWERS=他 FRIEND=她 ANON=TA FICTIVE=TA MIXED=他 UNKNOWN=她〕", "unknown class"),
    ("〔THING=牠 HOST=她 COLLAB=她 NAMED=查证 VIEWERS=他 FRIEND=她 ANON=TA FICTIVE=TA MIXED=他 UNKNOWN=她〕", "no usable token"),
    ("〔THING=它 HOST=查证 COLLAB=她 NAMED=查证 VIEWERS=他 FRIEND=她 ANON=TA FICTIVE=TA MIXED=他 UNKNOWN=她〕", "only NAMED"),
    ("〔THING=它 HOST=她 COLLAB=她 NAMED=她 VIEWERS=他 FRIEND=她 ANON=TA FICTIVE=TA MIXED=他 UNKNOWN=她〕", "only NAMED"),
    ("〔THING=它 HOST=她 COLLAB=她 NAMED=查证 VIEWERS=他 FRIEND=她 ANON=TA FICTIVE=TA MIXED=他 UNKNOWN=查证〕", "only NAMED"),
    ("〔THING=它 HOST=她 COLLAB=她 NAMED=查证 VIEWERS=他 FRIEND=她 ANON=TA FICTIVE=TA MIXED=他〕", r"no default for \['UNKNOWN'\]"),
    ("〔THING=它 HOST=她 COLLAB=她 NAMED=查证 VIEWERS=他 FRIEND=她 ANON=TA FICTIVE=TA UNKNOWN=她〕", r"no default for \['MIXED'\]"),
    ("〔THING=它 HOST=她 COLLAB=她 NAMED=查证 VIEWERS=他 FRIEND=她 ANON=TA FICTIVE=TA〕", r"no default for \['MIXED', 'UNKNOWN'\]"),
    ("no markers at all", "no default for"),
])
def test_a_section_that_does_not_settle_every_class_is_an_error(section, why):
    with pytest.raises(ValueError, match=why):
        ep.class_defaults(section)


def test_writers_text_is_unchanged_by_markers():
    assert "〔" not in step_io.PRONOUN_RULE
    assert strip_markers("a。〔THING=它〕\nb。〔ANON=TA FICTIVE=TA〕\n") == "a。\nb。\n"
    # The writers' text is the same rule, from the current graph, as it would read with no markers in the section: the
    # rendering that keeps the markers, with exactly the markers taken out.  (Not a hash: the rule lists the graph's
    # people, so every fact the graph learns would move a pin.)
    with_markers = step_io._pronoun_rule(keep_markers=True)
    assert "〔" in with_markers                                       # the control has the markers the writers must not see
    assert step_io.PRONOUN_RULE == strip_markers(with_markers)
    bare = with_markers
    for body in markers(with_markers):                                # taking them out one by one gives the same bytes
        bare = bare.replace(f"〔{body}〕", "", 1)
    assert step_io.PRONOUN_RULE == bare
    assert "礼小虎（礼墨家的猫；" in step_io.PRONOUN_RULE                # a node with a summary and no alias: no empty slot
