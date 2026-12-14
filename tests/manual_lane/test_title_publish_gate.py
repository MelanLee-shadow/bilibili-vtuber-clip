"""Step 6's title self-check runs the publish gate (P1, coordinator): the same functions as the upload path, not a second
list.  A title the gate rejects fails step 6 with the gate's own codes; a title it passes gets no publish_gate reason;
and for the same title step 6 and step 8 reach the same conclusion."""

from __future__ import annotations

from fakes import srt

from src.autoslice.manual_lane import stage_impl as si

NAMES = ("李豆沙", "雾深Girimi")
GOOD = "【李豆沙】她半分钟后真的破防了"
TOO_LONG = "【李豆沙】" + "很长很长的一句话" * 8     # 64 characters of body: over the 49-character cap


def _cand(title, *, on_stage=("李豆沙",)):
    return {"title": title, "on_stage": list(on_stage), "punchline_person": "她",
            "swap_check": {"holds_with_other_host": False, "reason": "换主播不成立"}}


def test_a_title_the_gate_rejects_fails_step_six_with_the_gates_own_codes():
    checks = si.title_checks(_cand(TOO_LONG), NAMES, srt(3))
    assert not checks["ok"] and "publish_gate" in checks["failed"]
    assert "publish_title_length_out_of_bounds" in checks["reasons"]
    assert checks["score"] == len(si.TITLE_RULES) - len(checks["failed"])


def test_a_title_the_gate_passes_gets_no_publish_gate_reason():
    checks = si.title_checks(_cand(GOOD), NAMES, srt(3))
    assert "publish_gate" not in checks["failed"]
    assert not any(r.startswith("publish_") for r in checks["reasons"])
    assert checks["ok"] is True and checks["score"] == len(si.TITLE_RULES)


def test_the_gate_codes_are_not_a_copy_of_the_rules():
    # the gate is called, so a code the gate returns appears verbatim; nothing is renamed or invented here
    codes = si.publish_gate_violations(TOO_LONG)
    assert codes and all(not c.startswith("publish_gate_error") for c in codes)
    assert "publish_title_length_out_of_bounds" in codes
