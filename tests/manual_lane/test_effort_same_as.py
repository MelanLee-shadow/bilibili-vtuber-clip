"""A purpose that does the same job as another is written `same_as: <that purpose>` in lane_rules `effort.purposes`
and takes its model, tier and output cap from it: one definition per job, resolved once, where the section is read
(lane_rules.resolve_purposes).  No network, no ssh."""

from __future__ import annotations

import json

import pytest

from src.autoslice.manual_lane.lane_rules import RULES_FILE, resolve_purposes, rules
from src.autoslice.manual_lane.step_io import _cpa_settings_of

REGISTERED = json.loads(RULES_FILE.read_text(encoding="utf-8"))["effort"]["purposes"]
REFERENCES = {name: entry["same_as"] for name, entry in REGISTERED.items() if "same_as" in entry}


def _with_rules(tmp_path, monkeypatch, edit):
    doc = json.loads(RULES_FILE.read_text(encoding="utf-8"))
    edit(doc["effort"]["purposes"])
    path = tmp_path / f"rules-{len(list(tmp_path.iterdir()))}.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    monkeypatch.setenv("MANUAL_LANE_RULES", str(path))


def test_the_lane_registers_trim_and_the_compilation_selection_as_references():
    assert REFERENCES == {"trim": "boundary", "compilation-select": "discover-recall"}
    for name in REFERENCES:   # a reference carries no settings of its own, only why and from where
        assert not {"model", "effort", "max_output_tokens"} & set(REGISTERED[name])


@pytest.mark.parametrize("name", sorted(REFERENCES))
def test_a_referring_purpose_has_exactly_the_settings_of_the_one_it_names(name):
    assert _cpa_settings_of(name)[:3] == _cpa_settings_of(REFERENCES[name])[:3]


def test_the_values_the_references_replaced_did_not_change():
    # main before this change: trim and boundary "high", compilation-select and discover-recall "medium", no model, no cap
    default_model = _cpa_settings_of(None)[0]
    assert _cpa_settings_of("trim")[:3] == (default_model, "high", None)
    assert _cpa_settings_of("compilation-select")[:3] == (default_model, "medium", None)


@pytest.mark.parametrize("name", sorted(REFERENCES))
def test_changing_the_named_purpose_changes_the_referring_one(tmp_path, monkeypatch, name):
    target = REFERENCES[name]
    _with_rules(tmp_path, monkeypatch, lambda p: p[target].update(model="model-x", effort="low", max_output_tokens=4321))
    assert _cpa_settings_of(target)[:3] == ("model-x", "low", 4321)
    assert _cpa_settings_of(name)[:3] == ("model-x", "low", 4321)


def test_a_reference_to_a_reference_resolves_through_the_chain(tmp_path, monkeypatch):
    # a member nobody designed this for: a new purpose that follows trim, which follows boundary
    _with_rules(tmp_path, monkeypatch, lambda p: (p.update({"new-job": {"same_as": "trim", "reason": "r", "source": "s"}}),
                                                  p["boundary"].update(effort="low")))
    assert _cpa_settings_of("new-job")[:3] == _cpa_settings_of("boundary")[:3] == (_cpa_settings_of(None)[0], "low", None)
    assert rules("effort")["purposes"]["new-job"]["reason"] == "r"     # its own reason and source stay its own


@pytest.mark.parametrize("edit,message", [
    (lambda p: p["trim"].update(same_as="no-such-purpose"), "not a purpose"),
    (lambda p: (p["boundary"].update(same_as="trim"), p["boundary"].pop("effort")), "loops"),
    (lambda p: p["trim"].update(effort="low"), "its own"),
])
def test_a_reference_that_cannot_be_resolved_is_an_error_where_the_section_is_read(tmp_path, monkeypatch, edit, message):
    _with_rules(tmp_path, monkeypatch, edit)
    with pytest.raises(ValueError, match=message):
        _cpa_settings_of("trim")
    with pytest.raises(ValueError, match=message):
        rules("effort")


def test_a_resolved_section_written_back_resolves_to_itself():
    resolved = rules("effort")["purposes"]
    assert all("same_as" not in entry for entry in resolved.values())
    assert resolve_purposes(resolved) == resolved


def test_resolve_purposes_leaves_entries_without_a_reference_as_they_are():
    plain = {"a": {"effort": "low", "reason": "r"}, "b": {"model": "m", "effort": "high", "max_output_tokens": 9}}
    assert resolve_purposes(plain) == plain
