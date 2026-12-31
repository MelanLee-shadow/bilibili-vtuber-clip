"""Contract, property, and Haskell diff-oracle tests for Object 1 (speaker presence, collab gating, subsegment pills)."""

from __future__ import annotations

import math
import tempfile
from pathlib import Path
from typing import Any

import pytest

try:
    from hypothesis import given, settings, strategies as st
    _HAS_HYPOTHESIS = True
except ImportError:  # pragma: no cover
    _HAS_HYPOTHESIS = False

    def given(*_a: Any, **_k: Any):  # type: ignore[misc]
        def _dec(fn: Any) -> Any:
            return pytest.mark.skip(reason="hypothesis not installed")(fn)
        return _dec

    def settings(*_a: Any, **_k: Any):  # type: ignore[misc]
        def _dec(fn: Any) -> Any:
            return fn
        return _dec

    class _DummySt:
        def __getattr__(self, _name: str) -> Any:
            return lambda *_a, **_k: None

    st = _DummySt()  # type: ignore[assignment]

from src.autoslice.manual_lane import core_draws as cd
from src.autoslice.manual_lane import presence
from src.autoslice.manual_lane import speaker_v8 as sv
from src.autoslice.manual_lane import subtitle_visual_ass as sva

_ASS_HEAD = (
    "[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\n\n"
    "[V4+ Styles]\n"
    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
    "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
    "Alignment, MarginL, MarginR, MarginV, Encoding\n"
    "Style: LDS,Resource Han Rounded CN Heavy,84,&H00FFFFFF,&H000000FF,&H00BA520F,&H70000000,0,0,0,0,100,100,0,0,1,6,2,2,60,60,40,1\n"
    "Style: GUEST,Resource Han Rounded CN Heavy,84,&H00FFFFFF,&H000000FF,&H00203050,&H70000000,0,0,0,0,100,100,0,0,1,6,2,2,60,60,40,1\n\n"
    "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
)


@given(
    draws=st.lists(st.sampled_from(["collab", "relation", "yuri", "mishap", "sajiao"]), max_size=3, unique=True),
    story=st.sampled_from(["person", "self", "gag", "other"]),
    role=st.sampled_from(["party", "participant", "bystander"]),
    has_peer=st.booleans(),
)
@settings(max_examples=80, deadline=None)
def test_core_draws_must_cut_and_points_peer_gating(draws: list[str], story: str, role: str, has_peer: bool) -> None:
    asset = cd.load()
    assert asset is not None
    entry = {
        "hook": "和礼墨Sumi互动" if has_peer else "普通水友连麦",
        "text": "礼墨Sumi说你好" if has_peer else "水友猜词",
        "core_draws": {"version": asset["version"], "draws": draws, "story": story, "role": role, "why": ""},
    }
    peers: tuple[str, ...] = ("礼墨Sumi",) if has_peer else ()
    mc = cd.must_cut(entry, asset, peer_guests=peers)
    pts = cd.points(entry, asset, peer_guests=peers)
    assert math.isfinite(pts) and pts >= 0.0
    if not has_peer:
        assert "collab" not in mc


@given(
    is_collab=st.booleans(),
    has_nh=st.booleans(),
    owner_ext=st.booleans(),
    has_peer=st.booleans(),
    is_media=st.booleans(),
    all_bcast=st.booleans(),
    total_s=st.floats(min_value=0.0, max_value=30.0, allow_nan=False, allow_infinity=False),
    run_s=st.floats(min_value=0.0, max_value=15.0, allow_nan=False, allow_infinity=False),
    moss_kind=st.sampled_from(["none", "same_voice_split", "distinct_cluster"]),
    gap_bp=st.integers(min_value=0, max_value=1000),
    dur_ms=st.integers(min_value=0, max_value=20000),
    weak_conf=st.booleans(),
)
@settings(max_examples=120, deadline=None)
def test_settle_piece_regime_contract(
    is_collab: bool, has_nh: bool, owner_ext: bool, has_peer: bool, is_media: bool, all_bcast: bool,
    total_s: float, run_s: float, moss_kind: str, gap_bp: int, dur_ms: int, weak_conf: bool,
) -> None:
    reg = presence.settle_piece_regime(
        is_colleague_collab=is_collab, has_nonhost_cue=has_nh, owner_external=owner_ext,
        has_peer_known_or_voice=has_peer, is_played_media=is_media, all_aligned_broadcast=all_bcast,
        total_s=total_s, run_s=run_s, moss_kind=moss_kind,  # type: ignore[arg-type]
        moss_cos_gap_bp=gap_bp, moss_cluster_dur_ms=dur_ms, weak_confirmed=weak_conf,
    )
    assert reg in presence.VALID_REGIMES


@given(raw=st.one_of(st.none(), st.text(min_size=0, max_size=24), st.sampled_from(sorted(presence.RESERVED_ROLE_WORDS))))
@settings(max_examples=100, deadline=None)
def test_sanitize_callin_nick_idempotent_and_safe(raw: str | None) -> None:
    once = presence.sanitize_callin_nick(raw, ("李豆沙",), ("礼墨Sumi",))
    twice = presence.sanitize_callin_nick(once, ("李豆沙",), ("礼墨Sumi",))
    assert once == twice
    assert once != "嘉宾" and len(once.strip()) > 0


@given(
    cur=st.sampled_from([sv.HOST, sv.GUEST_LABEL]),
    tgt=st.sampled_from([sv.HOST, sv.GUEST_LABEL]),
    start_s=st.floats(min_value=0.0, max_value=50.0, allow_nan=False, allow_infinity=False),
    dur_s=st.floats(min_value=0.0, max_value=20.0, allow_nan=False, allow_infinity=False),
)
@settings(max_examples=60, deadline=None)
def test_solo_speaker_refusal_identity_and_bounds(cur: str, tgt: str, start_s: float, dur_s: float) -> None:
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        why, need = presence.solo_speaker_refusal(p, False, cur, tgt, start_s, start_s + dur_s)
        if cur == tgt:
            assert (why, need) == ("", False)
        else:
            assert isinstance(why, str) and isinstance(need, bool)


@given(
    pill_badges=st.booleans(),
    active_p0=st.booleans(),
    active_p1=st.booleans(),
)
@settings(max_examples=40, deadline=None)
def test_build_visual_ass_contract(pill_badges: bool, active_p0: bool, active_p1: bool) -> None:
    ass = _ASS_HEAD + (
        "Dialogue: 0,0:00:01.00,0:00:04.00,LDS,,0,0,0,,前段主播\n"
        "Dialogue: 0,0:00:11.00,0:00:14.00,GUEST,,0,0,0,,后段连麦\n"
    )
    out = sva.build_visual_ass(
        ass,
        host_name="李豆沙",
        pill_badges=pill_badges,
        default_guest_name="连线",
        piece_spans=[
            {"start_ms": 0, "end_ms": 10_000, "regime": "HOST_ONLY", "pill_badges": active_p0, "default_guest_name": "连线"},
            {"start_ms": 10_000, "end_ms": 20_000, "regime": "LIVE_CALLIN", "pill_badges": active_p1, "default_guest_name": "连线"},
        ],
    )
    if not pill_badges or (not active_p0 and not active_p1):
        assert out is None


@given(
    rel=st.sampled_from(["SOLO_NO_CALLER", "VIEWER_CALLIN", "COLLEAGUE_COLLAB"]),
    raw_collab=st.booleans(),
    has_nh=st.booleans(),
    is_media=st.booleans(),
    raw_nick=st.one_of(st.none(), st.sampled_from(["", "嘉宾", "舰长", "青柠汽水"])),
)
@settings(max_examples=80, deadline=None)
def test_oracle_evaluate_contract(rel: str, raw_collab: bool, has_nh: bool, is_media: bool, raw_nick: str | None) -> None:
    res = presence.oracle_evaluate({
        "social_rel": rel, "raw_collab": raw_collab, "story": "person", "role": "party",
        "voice_evidence": {
            "has_nonhost_cue": has_nh, "owner_external": False, "has_peer_known_or_voice": False,
            "is_played_media": is_media, "all_aligned_broadcast": False, "nonhost_total_ms": 10000 if has_nh else 0,
            "nonhost_run_ms": 5000 if has_nh else 0,
            "moss_obs": {"kind": "distinct_cluster", "cos_gap_bp": 600, "cluster_dur_ms": 9000},
            "weak_confirmed": False,
        },
        "has_guest_cue": has_nh, "host_short": "李豆沙", "host_aliases": ["豆沙"], "peer_names": ["礼墨Sumi"],
        "raw_nick": raw_nick, "cue_style": {"kind": "guest_generic"},
        "rapid_push_up": {
            "prev_piece": 0, "prev_regime": "HOST_ONLY", "prev_has_guest": False,
            "prev_style": {"kind": "host"}, "cur_piece": 1, "gap_ms": 200,
        },
        "step9": {"cue_aligned_broadcast": False, "direction": "HOST_TO_GUEST", "has_content_evidence": True},
    })
    assert res["piece_regime"] in presence.VALID_REGIMES
    assert res["sanitized_nick"] != "嘉宾"
    assert res["allow_rapid_push_up"] is False
