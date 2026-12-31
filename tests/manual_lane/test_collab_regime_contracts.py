"""Contract, property, and regime-lattice tests for `collab_regime_core` and dual-surface collab routing.

Covers P1..P9, J1..J8, H(1)..H(5), U-Ext-2 call-in CPA injection immunity, and longest-entity span masking.
Works seamlessly under both `.venv` and `miniconda3` (uses `@hypothesis.given` when available, plus
deterministic exhaustive lattice verification).
"""

from __future__ import annotations

import itertools
import json
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from src.autoslice.manual_lane import (
    collab_guests,
    core_draws,
    discover_guests,
    presence,
    step4_other_voices,
    step4_single_vod_wiring,
    step_io,
)
from src.autoslice.manual_lane.collab_regime_core import (
    AudioSupportState,
    SessionRegime,
    classify_audio_support,
    classify_session_regime,
    confirm_candidate,
    is_degraded_record,
    is_multi_state,
    is_played_media_frames,
    match_longest_entities,
    must_cut_keep_collab,
    normalize_regime_key,
    open_nonhost_min_chunks,
    oracle_evaluate,
    single_vod_allowed,
    voice_min_chunks_for_window,
)

try:
    from hypothesis import given, settings
    from hypothesis import strategies as st
except ImportError:  # pragma: no cover

    class _StStub:
        def __getattr__(self, _name: str) -> "_StStub":
            return self

        def __call__(self, *_a: object, **_k: object) -> "_StStub":
            return self

        def __or__(self, _other: object) -> "_StStub":
            return self

    st = _StStub()  # type: ignore[assignment]

    def given(*_a: object, **_k: object):  # type: ignore[misc]
        return pytest.mark.skip(reason="hypothesis not installed")

    def settings(*_a: object, **_k: object):  # type: ignore[misc]
        return lambda fn: fn


def test_p1_degraded_cache_predicate_and_idempotence() -> None:
    # Pre-XML blind shell with local XML present => degraded
    assert is_degraded_record(False, "", 0, 0, 0, True) is True
    # CE-1 / Stage 2 B3: stale polluted confirmed/guests on pre-XML empty shell => STILL degraded
    assert is_degraded_record(False, "", 0, 1, 0, True) is True
    assert is_degraded_record(False, "", 0, 1, 1, True) is True
    assert is_degraded_record(False, "", 0, 0, 1, True) is True
    # Valid untitled solo with xml_ingested=True => NOT degraded (two-step idempotence)
    assert is_degraded_record(True, "", 0, 0, 0, True) is False
    # Legacy valid caches (non-empty title or non-zero candidate hits) => NOT degraded
    assert is_degraded_record(False, "深空当铺初见", 0, 0, 0, True) is False
    assert is_degraded_record(False, "", 5, 0, 0, True) is False
    assert is_degraded_record(False, "联动标题", 0, 1, 1, True) is False
    # No local XML available => NOT degraded
    assert is_degraded_record(False, "", 0, 0, 0, False) is False


def test_p2_regime_lattice_j1_through_j8() -> None:
    # J1: Named colleague collab
    r1 = classify_session_regime(
        named_guest_count=2, title_collab_cue=True, title_callin_cue=False,
        chat_callin_hits=0, chat_group_peer_hits=6, nonmedia_live_multi_clips=2, callin_clips=0,
    )
    assert r1 is SessionRegime.COLLEAGUE_COLLAB_NAMED
    assert is_multi_state(r1) is True

    # J2: Pure open-set colleague collab (guests=0, is_multi_state=True)
    r2 = classify_session_regime(
        named_guest_count=0, title_collab_cue=True, title_callin_cue=False,
        chat_callin_hits=0, chat_group_peer_hits=4, nonmedia_live_multi_clips=1, callin_clips=0,
    )
    assert r2 is SessionRegime.COLLEAGUE_COLLAB_OPEN
    assert is_multi_state(r2) is True

    # J3: Viewer call-in (chat_callin_hits=8, not title_collab_cue)
    r3 = classify_session_regime(
        named_guest_count=0, title_collab_cue=False, title_callin_cue=False,
        chat_callin_hits=8, chat_group_peer_hits=2, nonmedia_live_multi_clips=0, callin_clips=1,
    )
    assert r3 is SessionRegime.VIEWER_CALLIN
    assert is_multi_state(r3) is False

    # J4/J5/J7/J8: Solo regimes
    r4 = classify_session_regime(
        named_guest_count=0, title_collab_cue=False, title_callin_cue=False,
        chat_callin_hits=0, chat_group_peer_hits=4, nonmedia_live_multi_clips=0, callin_clips=0,
    )
    assert r4 is SessionRegime.SOLO
    assert is_multi_state(r4) is False


def test_p3_p4_non_voice_hard_veto_u_ext_2_and_local_independence() -> None:
    # OB-2: pure voiceprint without any non-voice evidence is always vetoed
    for vc in (0, 1, 2, 13, 15, 57, 10000):
        conf, rc, vused = confirm_candidate(
            in_prior_confirmed=False, is_chat=False, has_linked=False,
            voice_clips_passed=vc, subtitles_passed=False, peers_passed=False,
            callin_regime_veto=False,
        )
        assert (conf, rc, vused) == (False, 0, False)

    # U-Ext-2: call-in CPA injection with voiceprint still blocked
    for vc in (0, 1, 15, 500):
        conf, rc, vused = confirm_candidate(
            in_prior_confirmed=False, is_chat=True, has_linked=False,
            voice_clips_passed=vc, subtitles_passed=False, peers_passed=False,
            callin_regime_veto=True,
        )
        assert (conf, rc, vused) == (False, 0, False)

    # S2-1 local independence: voiceless peer + voiced peer in same decide() call
    clips = {
        "c1": {
            "voice": {"礼墨Sumi": 5, "安晚awa": 13},
            "voice_total_chunks": 60,
            "subtitles": {"奈奈莉娅": 4},
            "peers": {"BV1test": {"title": "【礼物交换】李豆沙和奈奈莉娅", "names": ["奈奈莉娅"]}},
            "paths": [],
        },
        "c2": {
            "voice": {"礼墨Sumi": 4, "安晚awa": 10},
            "voice_total_chunks": 60,
            "subtitles": {"奈奈莉娅": 3},
            "peers": {},
            "paths": [],
        },
    }
    routes, guests, _ = collab_guests.decide(clips, chat=["礼墨Sumi"], links={})
    assert "奈奈莉娅" in guests
    assert "礼墨Sumi" in guests
    assert "安晚awa" not in guests
    assert "voice" in routes["礼墨Sumi"]["routes"]


def test_p5_voice_scale_homogeneity() -> None:
    assert voice_min_chunks_for_window(0, True, 4) == 25
    assert voice_min_chunks_for_window(20, True, 4) == 4
    assert voice_min_chunks_for_window(35, True, 4) == 4
    assert voice_min_chunks_for_window(38, True, 4) == 4
    assert voice_min_chunks_for_window(700, True, 4) == 25
    assert voice_min_chunks_for_window(800, True, 4) == 28
    assert voice_min_chunks_for_window(1000, True, 4) == 35
    assert voice_min_chunks_for_window(0, False, 4) == 4
    assert voice_min_chunks_for_window(25, False, 4) == 3
    assert voice_min_chunks_for_window(74, False, 4) == 3
    assert voice_min_chunks_for_window(75, False, 4) == 4
    assert voice_min_chunks_for_window(120, False, 4) == 5


def test_p6_longest_entity_masking_blocks_short_alias_collision() -> None:
    known = {"奈奈莉娅": ["奈奈莉娅", "奈奈"], "綾奈奈奈": ["綾奈奈奈", "绫奈奈奈"]}
    assert match_longest_entities("今天去看了綾奈奈奈的直播", known) == ["綾奈奈奈"]
    assert match_longest_entities("绫奈奈奈太可爱了", known) == ["綾奈奈奈"]
    assert match_longest_entities("我好无奈啊真是奈何不了", known) == []
    assert match_longest_entities("奈奈今天来一起交换礼物啦", known) == ["奈奈莉娅"]


def test_p7_played_media_single_frame_immunity() -> None:
    assert is_played_media_frames(1, 0, 1) is False
    assert is_played_media_frames(2, 0, 1) is True
    assert is_played_media_frames(1, 1, 1) is True
    frames_1_of_6: list[dict[str, Any]] = [
        {"ok": True, "video_playing": True, "video_subtitle": "", "synced_lyrics": False},
        *[{"ok": True, "video_playing": False, "video_subtitle": "", "synced_lyrics": False} for _ in range(5)],
    ]
    assert step4_other_voices.video_playing(frames_1_of_6) is False  # type: ignore[arg-type]
    frames_2_of_6 = [
        {"ok": True, "video_playing": True, "video_subtitle": "", "synced_lyrics": False},
        {"ok": True, "video_playing": True, "video_subtitle": "", "synced_lyrics": False},
        *[{"ok": True, "video_playing": False, "video_subtitle": "", "synced_lyrics": False} for _ in range(4)],
    ]
    assert step4_other_voices.video_playing(frames_2_of_6) is True  # type: ignore[arg-type]


def test_p8_p9_dual_contract_surfaces_and_core_draws() -> None:
    # Contract Surface A: linked_session true on open-set collab with 1 participant
    open_session = {"participants": [["李豆沙"]], "collab_multi_state": True}
    assert step_io.linked_session(open_session) is True  # type: ignore[arg-type]
    solo_session = {"participants": [["李豆沙"]], "collab_multi_state": False}
    assert step_io.linked_session(solo_session) is False  # type: ignore[arg-type]

    # P9: core_draws must_cut retains collab on open-set multi-state, drops on solo/callin
    asset = {
        "max_points": 5.0,
        "draws": [{"key": "collab", "points": 3.0, "must_cut": True, "takes_seat": False}],
    }
    entry = {"core_draws": {"draws": ["collab"]}}
    assert core_draws.must_cut(entry, asset, peer_guests=(), is_multi_state=True) == ["collab"]
    assert core_draws.must_cut(entry, asset, peer_guests=(), is_multi_state=False) == []
    assert must_cut_keep_collab(SessionRegime.COLLEAGUE_COLLAB_OPEN, True) is True
    assert must_cut_keep_collab(SessionRegime.VIEWER_CALLIN, True) is False
    assert single_vod_allowed(SessionRegime.VIEWER_CALLIN, False, True) is False
    assert single_vod_allowed(SessionRegime.COLLEAGUE_COLLAB_OPEN, True, True) is False
    assert single_vod_allowed(SessionRegime.COLLEAGUE_COLLAB_OPEN, False, True, audio_verified=False) is False
    assert single_vod_allowed(SessionRegime.COLLEAGUE_COLLAB_OPEN, False, True, audio_verified=True) is True
    assert single_vod_allowed(SessionRegime.COLLEAGUE_COLLAB_NAMED, False, True, audio_verified=False) is True


def test_open_nonhost_min_chunks_and_classify_audio_support_contracts() -> None:
    assert open_nonhost_min_chunks(0, 4) == 16
    assert open_nonhost_min_chunks(20, 4) == 4
    assert open_nonhost_min_chunks(200, 4) == 4
    assert open_nonhost_min_chunks(800, 4) == 16
    assert open_nonhost_min_chunks(1000, 4) == 20
    for n in (0, 1, 4, 20, 50, 200, 700, 800, 1000, 1500):
        assert open_nonhost_min_chunks(n, 4) <= voice_min_chunks_for_window(n, True, 4)
    assert classify_audio_support(
        has_seg_vp=True, seg_total_chunks=800, seg_open_nonhost_chunks=1,
        seg_open_multi_segs=0, observed_clips=0, nonmedia_live_multi_clips=0,
    ) is AudioSupportState.AUDIO_SOLO_OBSERVED
    assert classify_audio_support(
        has_seg_vp=True, seg_total_chunks=800, seg_open_nonhost_chunks=15,
        seg_open_multi_segs=0, observed_clips=0, nonmedia_live_multi_clips=0,
    ) is AudioSupportState.AUDIO_SOLO_OBSERVED
    assert classify_audio_support(
        has_seg_vp=True, seg_total_chunks=800, seg_open_nonhost_chunks=16,
        seg_open_multi_segs=0, observed_clips=0, nonmedia_live_multi_clips=0,
    ) is AudioSupportState.AUDIO_MULTI_OBSERVED
    assert classify_audio_support(
        has_seg_vp=True, seg_total_chunks=800, seg_open_nonhost_chunks=200,
        seg_open_multi_segs=1, observed_clips=0, nonmedia_live_multi_clips=1,
    ) is AudioSupportState.AUDIO_MULTI_OBSERVED
    assert classify_audio_support(
        has_seg_vp=False, seg_total_chunks=0, seg_open_nonhost_chunks=0,
        seg_open_multi_segs=0, observed_clips=1, nonmedia_live_multi_clips=0,
    ) is AudioSupportState.AUDIO_SOLO_OBSERVED
    assert classify_audio_support(
        has_seg_vp=False, seg_total_chunks=0, seg_open_nonhost_chunks=0,
        seg_open_multi_segs=0, observed_clips=0, nonmedia_live_multi_clips=0,
    ) is AudioSupportState.AUDIO_UNOBSERVED


def test_normalize_regime_key_idempotent() -> None:
    for raw in ("solo", " VIEWER-CALLIN ", "colleague_collab_open", "COLLEAGUE_COLLAB_NAMED", "", "unknown"):
        once = normalize_regime_key(raw)
        assert normalize_regime_key(once) == once


def test_oracle_evaluate_contract_and_lattice_monotonicity() -> None:
    for prior, ch, lk, sub, pr, veto in itertools.product((False, True), repeat=6):
        c0, r0, _ = confirm_candidate(
            in_prior_confirmed=prior, is_chat=ch, has_linked=lk,
            voice_clips_passed=0, subtitles_passed=sub, peers_passed=pr, callin_regime_veto=veto,
        )
        c5, r5, _ = confirm_candidate(
            in_prior_confirmed=prior, is_chat=ch, has_linked=lk,
            voice_clips_passed=5, subtitles_passed=sub, peers_passed=pr, callin_regime_veto=veto,
        )
        assert (not c0) or c5
        assert r0 <= r5

    sample = {
        "cache_exists": True, "xml_ingested": False, "room_title_nonempty": False,
        "total_candidate_hits": 0, "confirmed_count": 0, "guest_count": 0, "local_xml_nonempty": True,
        "voice_total_chunks": 1000, "voice_is_segment": True, "voice_base_min_chunks": 4,
        "audio_has_seg_vp": True, "audio_seg_total_chunks": 1000,
        "audio_seg_open_nonhost_chunks": 89, "audio_seg_open_multi_segs": 1, "audio_observed_clips": 2,
        "cand_prior_confirmed": False, "cand_is_chat": False, "cand_has_linked": False,
        "cand_voice_clips_passed": 13, "cand_subtitles_passed": False, "cand_peers_passed": False,
        "cand_callin_veto": False, "cand_routes_needed": 2, "cand_voice_min_clips": 2,
        "regime_named_guests": 2, "regime_title_collab": True, "regime_title_callin": False,
        "regime_chat_callin_hits": 0, "regime_chat_group_hits": 6, "regime_live_multi_clips": 2,
        "regime_callin_clips": 0, "raw_has_collab": True, "media_vp_hits": 1, "media_vp_text_hits": 0,
        "media_min_hits": 1, "is_callin_clip": False, "single_vod_enabled": True,
    }
    res = oracle_evaluate(sample)
    assert res == {
        "cache_degraded": True,
        "voice_threshold": 35,
        "open_nonhost_threshold": 20,
        "audio_support": "AUDIO_MULTI_OBSERVED",
        "candidate_confirmed": False,
        "route_count": 0,
        "regime": "COLLEAGUE_COLLAB_NAMED",
        "is_multi_state": True,
        "must_cut_keep_collab": True,
        "played_media": False,
        "single_vod_allowed": True,
    }


@given(
    xml_ingested=st.booleans(),
    room_title=st.sampled_from(["", "   ", "跨年礼物交换！", "杂谈"]),
    total_candidate_hits=st.integers(min_value=0, max_value=20),
    confirmed_count=st.integers(min_value=0, max_value=5),
    guest_count=st.integers(min_value=0, max_value=5),
    local_xml_nonempty=st.booleans(),
)
@settings(max_examples=80, deadline=None)
def test_hypothesis_is_degraded_record_invariants(
    xml_ingested: bool,
    room_title: str,
    total_candidate_hits: int,
    confirmed_count: int,
    guest_count: int,
    local_xml_nonempty: bool,
) -> None:
    deg = is_degraded_record(
        xml_ingested=xml_ingested,
        room_title=room_title,
        total_candidate_hits=total_candidate_hits,
        confirmed_count=confirmed_count,
        guest_count=guest_count,
        local_xml_nonempty=local_xml_nonempty,
    )
    expected = (
        (not xml_ingested)
        and local_xml_nonempty
        and (not room_title.strip())
        and total_candidate_hits == 0
    )
    assert deg is expected


@given(
    total_chunks=st.integers(min_value=1, max_value=5000),
    is_segment=st.booleans(),
    base_min_chunks=st.integers(min_value=1, max_value=20),
)
@settings(max_examples=80, deadline=None)
def test_hypothesis_voice_min_chunks_scale_homogeneous(
    total_chunks: int, is_segment: bool, base_min_chunks: int,
) -> None:
    thr = voice_min_chunks_for_window(total_chunks, is_segment=is_segment, base_min_chunks=base_min_chunks)
    assert thr >= (base_min_chunks if is_segment else 3)
    if is_segment and total_chunks >= base_min_chunks:
        assert thr <= total_chunks
    thr_bigger = voice_min_chunks_for_window(total_chunks + 100, is_segment=is_segment, base_min_chunks=base_min_chunks)
    assert thr_bigger >= thr
    if is_segment and total_chunks >= 700:
        assert thr >= 25
    if is_segment and total_chunks >= 800:
        assert thr >= 28


@given(
    vc=st.integers(min_value=0, max_value=10000),
    veto=st.booleans(),
    r_need=st.integers(min_value=1, max_value=4),
    v_min=st.integers(min_value=1, max_value=4),
)
@settings(max_examples=100, deadline=None)
def test_hypothesis_pure_voice_never_confirms(vc: int, veto: bool, r_need: int, v_min: int) -> None:
    conf, rc, vused = confirm_candidate(
        in_prior_confirmed=False, is_chat=False, has_linked=False,
        voice_clips_passed=vc, subtitles_passed=False, peers_passed=False,
        callin_regime_veto=veto, routes_needed=r_need, voice_min_clips=v_min,
    )
    assert conf is False and rc == 0 and vused is False


@given(
    total_chunks=st.integers(min_value=0, max_value=5000),
    base_min_chunks=st.integers(min_value=1, max_value=20),
)
@settings(max_examples=80, deadline=None)
def test_hypothesis_open_nonhost_min_chunks_scale_homogeneous(
    total_chunks: int, base_min_chunks: int,
) -> None:
    thr = open_nonhost_min_chunks(total_chunks, base_min_chunks=base_min_chunks)
    assert thr >= base_min_chunks
    assert thr <= voice_min_chunks_for_window(total_chunks, is_segment=True, base_min_chunks=base_min_chunks)
    if total_chunks == 0:
        assert thr >= max(16, base_min_chunks)
    else:
        if total_chunks >= base_min_chunks:
            assert thr <= total_chunks
        assert open_nonhost_min_chunks(total_chunks + 100, base_min_chunks=base_min_chunks) >= thr


@given(
    has_seg_vp=st.booleans(),
    seg_total_chunks=st.integers(min_value=0, max_value=2000),
    seg_open_nonhost_chunks=st.integers(min_value=0, max_value=400),
    seg_open_multi_segs=st.integers(min_value=0, max_value=3),
    observed_clips=st.integers(min_value=0, max_value=5),
    nonmedia_live_multi_clips=st.integers(min_value=0, max_value=3),
    base_min_chunks=st.integers(min_value=1, max_value=10),
)
@settings(max_examples=100, deadline=None)
def test_hypothesis_classify_audio_support_invariants(
    has_seg_vp: bool,
    seg_total_chunks: int,
    seg_open_nonhost_chunks: int,
    seg_open_multi_segs: int,
    observed_clips: int,
    nonmedia_live_multi_clips: int,
    base_min_chunks: int,
) -> None:
    aud = classify_audio_support(
        has_seg_vp=has_seg_vp,
        seg_total_chunks=seg_total_chunks,
        seg_open_nonhost_chunks=seg_open_nonhost_chunks,
        seg_open_multi_segs=seg_open_multi_segs,
        observed_clips=observed_clips,
        nonmedia_live_multi_clips=nonmedia_live_multi_clips,
        base_min_chunks=base_min_chunks,
    )
    if nonmedia_live_multi_clips >= 1 or seg_open_multi_segs >= 1:
        assert aud is AudioSupportState.AUDIO_MULTI_OBSERVED
    elif has_seg_vp and seg_total_chunks >= 20:
        thr = open_nonhost_min_chunks(seg_total_chunks, base_min_chunks)
        assert aud is (
            AudioSupportState.AUDIO_MULTI_OBSERVED
            if seg_open_nonhost_chunks >= thr
            else AudioSupportState.AUDIO_SOLO_OBSERVED
        )
    elif observed_clips >= 1:
        assert aud is AudioSupportState.AUDIO_SOLO_OBSERVED
    else:
        assert aud is AudioSupportState.AUDIO_UNOBSERVED


@given(
    named_guest_count=st.integers(min_value=0, max_value=5),
    title_collab_cue=st.booleans(),
    title_callin_cue=st.booleans(),
    chat_callin_hits=st.integers(min_value=0, max_value=15),
    chat_group_peer_hits=st.integers(min_value=0, max_value=15),
    nonmedia_live_multi_clips=st.integers(min_value=0, max_value=5),
    callin_clips=st.integers(min_value=0, max_value=5),
    audio_support=st.sampled_from(list(AudioSupportState)),
    raw_has_collab=st.booleans(),
    is_callin_clip=st.booleans(),
    config_enabled=st.booleans(),
)
@settings(max_examples=100, deadline=None)
def test_hypothesis_regime_classification_and_downstream_gates(
    named_guest_count: int,
    title_collab_cue: bool,
    title_callin_cue: bool,
    chat_callin_hits: int,
    chat_group_peer_hits: int,
    nonmedia_live_multi_clips: int,
    callin_clips: int,
    audio_support: AudioSupportState,
    raw_has_collab: bool,
    is_callin_clip: bool,
    config_enabled: bool,
) -> None:
    regime = classify_session_regime(
        named_guest_count=named_guest_count,
        title_collab_cue=title_collab_cue,
        title_callin_cue=title_callin_cue,
        chat_callin_hits=chat_callin_hits,
        chat_group_peer_hits=chat_group_peer_hits,
        nonmedia_live_multi_clips=nonmedia_live_multi_clips,
        callin_clips=callin_clips,
        audio_support=audio_support,
    )
    multi = is_multi_state(regime)
    keep_collab = must_cut_keep_collab(regime, raw_has_collab)
    aud_ver = audio_support is AudioSupportState.AUDIO_MULTI_OBSERVED
    svod = single_vod_allowed(regime, is_callin_clip, config_enabled, audio_verified=aud_ver)
    if named_guest_count > 0:
        assert regime == SessionRegime.COLLEAGUE_COLLAB_NAMED
        assert multi is True
        assert keep_collab is raw_has_collab
    elif regime in (SessionRegime.VIEWER_CALLIN, SessionRegime.SOLO):
        assert multi is False
        assert keep_collab is False
        assert svod is False
    else:
        assert regime == SessionRegime.COLLEAGUE_COLLAB_OPEN
        assert audio_support is not AudioSupportState.AUDIO_SOLO_OBSERVED
        assert multi is True
        assert keep_collab is raw_has_collab
        if not aud_ver:
            assert svod is False
    if not config_enabled or is_callin_clip:
        assert svod is False


@given(
    vp_hits=st.integers(min_value=0, max_value=10),
    vp_text_hits=st.integers(min_value=0, max_value=10),
    min_hits=st.integers(min_value=1, max_value=4),
)
@settings(max_examples=80, deadline=None)
def test_hypothesis_is_played_media_frames_invariants(
    vp_hits: int, vp_text_hits: int, min_hits: int,
) -> None:
    effective_text = min(vp_text_hits, vp_hits)
    played = is_played_media_frames(vp_hits, effective_text, min_hits=min_hits)
    if vp_hits == 0:
        assert played is False
    if vp_hits == 1 and effective_text == 0:
        assert played is False
    if vp_hits >= max(2, min_hits):
        assert played is True


@given(raw=st.sampled_from(["", "SOLO", "solo", "COLLEAGUE_COLLAB_OPEN", "COLLEAGUE_COLLAB_NAMED", "VIEWER_CALLIN", "LINKED_COLLAB", "LIVE_CALLIN", "PLAYED_MEDIA", "UNKNOWN_X"]))
@settings(max_examples=40, deadline=None)
def test_hypothesis_normalize_regime_key_idempotent(raw: str) -> None:
    norm = normalize_regime_key(raw)
    assert isinstance(norm, str)
    assert normalize_regime_key(norm) == norm


@given(
    prefix=st.text(alphabet="今天看了直播好可爱", max_size=8),
    suffix=st.text(alphabet="太棒了哈哈哈", max_size=8),
    mask=st.sampled_from(["綾奈奈奈", "绫奈奈奈", "无奈", "奈何", "奈斯"]),
)
@settings(max_examples=100, deadline=None)
def test_hypothesis_short_alias_never_matches_inside_masked_strings(
    prefix: str, suffix: str, mask: str,
) -> None:
    known = {"奈奈莉娅": ["奈奈莉娅", "奈奈"], "綾奈奈奈": ["綾奈奈奈", "绫奈奈奈"]}
    hits = match_longest_entities(f"{prefix}{mask}{suffix}", known)
    assert "奈奈莉娅" not in hits


@given(
    cache_exists=st.booleans(),
    xml_ingested=st.booleans(),
    room_title_nonempty=st.booleans(),
    total_candidate_hits=st.integers(min_value=0, max_value=5),
    confirmed_count=st.integers(min_value=0, max_value=3),
    guest_count=st.integers(min_value=0, max_value=3),
    local_xml_nonempty=st.booleans(),
    voice_total_chunks=st.integers(min_value=1, max_value=1200),
    voice_is_segment=st.booleans(),
    voice_base_min_chunks=st.integers(min_value=1, max_value=10),
    audio_has_seg_vp=st.booleans(),
    audio_seg_total_chunks=st.integers(min_value=0, max_value=1200),
    audio_seg_open_nonhost_chunks=st.integers(min_value=0, max_value=300),
    audio_seg_open_multi_segs=st.integers(min_value=0, max_value=2),
    audio_observed_clips=st.integers(min_value=0, max_value=3),
    cand_prior_confirmed=st.booleans(),
    cand_is_chat=st.booleans(),
    cand_has_linked=st.booleans(),
    cand_voice_clips_passed=st.integers(min_value=0, max_value=5),
    cand_subtitles_passed=st.booleans(),
    cand_peers_passed=st.booleans(),
    cand_callin_veto=st.booleans(),
    regime_named_guests=st.integers(min_value=0, max_value=3),
    regime_title_collab=st.booleans(),
    regime_title_callin=st.booleans(),
    regime_chat_callin_hits=st.integers(min_value=0, max_value=10),
    regime_chat_group_hits=st.integers(min_value=0, max_value=10),
    regime_live_multi_clips=st.integers(min_value=0, max_value=4),
    regime_callin_clips=st.integers(min_value=0, max_value=3),
    raw_has_collab=st.booleans(),
    media_vp_hits=st.integers(min_value=0, max_value=5),
    media_vp_text_hits=st.integers(min_value=0, max_value=5),
    is_callin_clip=st.booleans(),
    single_vod_enabled=st.booleans(),
)
@settings(max_examples=25, deadline=None)
def test_hypothesis_oracle_evaluate_contract_consistency(
    cache_exists: bool,
    xml_ingested: bool,
    room_title_nonempty: bool,
    total_candidate_hits: int,
    confirmed_count: int,
    guest_count: int,
    local_xml_nonempty: bool,
    voice_total_chunks: int,
    voice_is_segment: bool,
    voice_base_min_chunks: int,
    audio_has_seg_vp: bool,
    audio_seg_total_chunks: int,
    audio_seg_open_nonhost_chunks: int,
    audio_seg_open_multi_segs: int,
    audio_observed_clips: int,
    cand_prior_confirmed: bool,
    cand_is_chat: bool,
    cand_has_linked: bool,
    cand_voice_clips_passed: int,
    cand_subtitles_passed: bool,
    cand_peers_passed: bool,
    cand_callin_veto: bool,
    regime_named_guests: int,
    regime_title_collab: bool,
    regime_title_callin: bool,
    regime_chat_callin_hits: int,
    regime_chat_group_hits: int,
    regime_live_multi_clips: int,
    regime_callin_clips: int,
    raw_has_collab: bool,
    media_vp_hits: int,
    media_vp_text_hits: int,
    is_callin_clip: bool,
    single_vod_enabled: bool,
) -> None:
    eff_text = min(media_vp_text_hits, media_vp_hits)
    case = {
        "cache_exists": cache_exists,
        "xml_ingested": xml_ingested,
        "room_title_nonempty": room_title_nonempty,
        "total_candidate_hits": total_candidate_hits,
        "confirmed_count": confirmed_count,
        "guest_count": guest_count,
        "local_xml_nonempty": local_xml_nonempty,
        "voice_total_chunks": voice_total_chunks,
        "voice_is_segment": voice_is_segment,
        "voice_base_min_chunks": voice_base_min_chunks,
        "audio_has_seg_vp": audio_has_seg_vp,
        "audio_seg_total_chunks": audio_seg_total_chunks,
        "audio_seg_open_nonhost_chunks": audio_seg_open_nonhost_chunks,
        "audio_seg_open_multi_segs": audio_seg_open_multi_segs,
        "audio_observed_clips": audio_observed_clips,
        "cand_prior_confirmed": cand_prior_confirmed,
        "cand_is_chat": cand_is_chat,
        "cand_has_linked": cand_has_linked,
        "cand_voice_clips_passed": cand_voice_clips_passed,
        "cand_subtitles_passed": cand_subtitles_passed,
        "cand_peers_passed": cand_peers_passed,
        "cand_callin_veto": cand_callin_veto,
        "cand_routes_needed": 2,
        "cand_voice_min_clips": 2,
        "regime_named_guests": regime_named_guests,
        "regime_title_collab": regime_title_collab,
        "regime_title_callin": regime_title_callin,
        "regime_chat_callin_hits": regime_chat_callin_hits,
        "regime_chat_group_hits": regime_chat_group_hits,
        "regime_live_multi_clips": regime_live_multi_clips,
        "regime_callin_clips": regime_callin_clips,
        "raw_has_collab": raw_has_collab,
        "media_vp_hits": media_vp_hits,
        "media_vp_text_hits": eff_text,
        "media_min_hits": 2,
        "is_callin_clip": is_callin_clip,
        "single_vod_enabled": single_vod_enabled,
    }
    res = oracle_evaluate(case)
    assert set(res.keys()) == {
        "cache_degraded",
        "voice_threshold",
        "open_nonhost_threshold",
        "audio_support",
        "candidate_confirmed",
        "route_count",
        "regime",
        "is_multi_state",
        "must_cut_keep_collab",
        "played_media",
        "single_vod_allowed",
    }
    if not cache_exists:
        assert res["cache_degraded"] is False
    if voice_is_segment:
        assert res["voice_threshold"] >= voice_base_min_chunks
        if voice_total_chunks >= voice_base_min_chunks:
            assert res["voice_threshold"] <= voice_total_chunks
        if voice_total_chunks >= 700:
            assert res["voice_threshold"] >= 25
    else:
        assert res["voice_threshold"] >= 3
    assert res["open_nonhost_threshold"] >= voice_base_min_chunks
    assert 0 <= res["route_count"] <= 4
    assert res["is_multi_state"] == (
        res["regime"] in {SessionRegime.COLLEAGUE_COLLAB_OPEN.value, SessionRegime.COLLEAGUE_COLLAB_NAMED.value}
    )
    assert res["must_cut_keep_collab"] == (raw_has_collab and res["is_multi_state"])
    if media_vp_hits == 0 or (media_vp_hits == 1 and eff_text == 0):
        assert res["played_media"] is False
    if (
        (not single_vod_enabled)
        or is_callin_clip
        or res["regime"] == SessionRegime.VIEWER_CALLIN.value
        or (res["regime"] == SessionRegime.COLLEAGUE_COLLAB_OPEN.value and res["audio_support"] != AudioSupportState.AUDIO_MULTI_OBSERVED.value)
    ):
        assert res["single_vod_allowed"] is False


# ---------------------------------------------------------------------------
# Permanent Regressions for Stage 6b Confirmed Counterexamples (CE-1..CE-5) & BC-7
# ---------------------------------------------------------------------------


def test_ce1_stale_confirmed_in_pre_xml_degraded_cache_purged_on_self_heal(tmp_path: Path) -> None:
    """CE-1 / Stage 2 B3: pre-XML degraded cache with stale voice-only `confirmed` must self-heal and purge."""
    task_dir = tmp_path / "task"
    seg_dir = tmp_path / "seg01"
    task_dir.mkdir()
    seg_dir.mkdir()
    date = "2026-12-20"
    stale_rec: dict[str, Any] = {
        "date": date,
        "xml_ingested": False,
        "candidates": {"安晚awa": 0},
        "dynamics": {"room_title": "", "host": [], "accounts": {}, "linked": {}, "unread": []},
        "chat_guests": [],
        "discover_voices": {},
        "discover_voice_totals": {},
        "clips": {},
        "confirmed": {"安晚awa": {"by": ["voice"], "voice_chunks": 12}},
        "routes": {},
        "guests": ["安晚awa"],
        "shared_path": [],
        "interaction_regime": "SOLO",
        "is_multi_state": False,
    }
    assert collab_guests._record_is_degraded(stale_rec, local_xml_nonempty=True) is True
    cache_path = task_dir / collab_guests.CACHE.format(date=date)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(stale_rec, ensure_ascii=False), encoding="utf-8")

    (seg_dir / f"{date}_solo.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?><i>'
        '<BililiveRecorderRecordInfo title="【杂谈】晚上好随便聊聊" />'
        '<d p="10.0,1,25,16777215,1700000000,0,abc,1">晚上好</d>'
        '<d p="20.0,1,25,16777215,1700000000,0,def,2">今天玩什么游戏</d>'
        "</i>",
        encoding="utf-8",
    )

    dummy_adapters: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    with patch.object(discover_guests, "scan_discover_voiceprints_with_totals", return_value=(False, {}, {})):
        session_cfg, _notes = discover_guests.estimate_day_session(
            task_dir,
            date,
            [seg_dir],
            dummy_adapters,
            dynamics_reader=lambda _mids: ({}, []),
            judge_asker=lambda _p: json.dumps({"in_call": [], "not_in_call": []}),
        )

    after = json.loads(cache_path.read_text(encoding="utf-8"))
    assert after["xml_ingested"] is True
    assert after["confirmed"] == {}
    assert after["guests"] == []
    assert after["interaction_regime"] == "SOLO"
    assert session_cfg.collab_multi_state is False
    assert [g[0] for g in session_cfg.participants] == ["李豆沙"]


def test_ce2_j2_open_set_collab_presence_and_single_vod_not_misclassified_as_callin(tmp_path: Path) -> None:
    """CE-2 / Stage 1b J2: open-set collab (`collab_multi_state=True, guests=[]`) settles as LINKED_COLLAB."""
    j2_session: dict[str, Any] = {
        "participants": [["李豆沙"]],
        "guest_evidence": {
            "guests": [],
            "interaction_regime": "COLLEAGUE_COLLAB_OPEN",
            "is_multi_state": True,
        },
        "collab_multi_state": True,
    }
    sess_ev = presence.session_evidence(j2_session)  # type: ignore[arg-type]
    assert len(sess_ev) == 1 and sess_ev[0]["kind"] == presence.GUEST_KNOWN
    assert step_io.linked_session(j2_session) is True  # type: ignore[arg-type]

    clip_dir = tmp_path / "clip_j2"
    (clip_dir / "speaker").mkdir(parents=True)
    lines: list[presence.Line] = [
        {"index": 1, "start_s": 0.0, "end_s": 5.0, "speaker": presence.HOST, "text": "大家好我们开始吧"},
        {"index": 2, "start_s": 5.0, "end_s": 45.0, "speaker": "guest", "text": "哈哈哈哈今天联动太好玩了"},
        {"index": 3, "start_s": 45.0, "end_s": 60.0, "speaker": presence.HOST, "text": "走走走下一局"},
    ]
    extra_ev: list[presence.Evidence] = [
        {
            "kind": presence.VOICE_CLUSTER,
            "start_s": 5.0,
            "end_s": 45.0,
            "source": "moss",
            "detail": "40.0s secondary live speaker cluster",
        }
    ]
    settled = presence.settle(clip_dir, j2_session, lines, extra=extra_ev)  # type: ignore[arg-type]
    assert settled.regime == "LINKED_COLLAB"
    assert presence.regime_at(clip_dir, 0.0, 1e9) == "LINKED_COLLAB"

    reached = {"called": False}

    def _probe_feat_paths(_ctx: Any) -> None:
        reached["called"] = True
        return None

    ctx: Any = SimpleNamespace(clip_dir=clip_dir, session=j2_session)
    step4_single_vod_wiring._try_single_vod_infer(
        ctx, decided=[], final_cues=[], cl=object(), feat_paths_fn=_probe_feat_paths,
    )
    assert reached["called"] is True


def test_ce3_solo_ubiquitous_danmaku_and_crosstalk_sum_never_promotes_to_open_collab(tmp_path: Path) -> None:
    """CE-3 / R2 & I2 & I3: '大家'/bare '老师' danmaku + sub-threshold multi-class crosstalk sum stays SOLO."""
    task_dir = tmp_path / "task"
    seg_dir = tmp_path / "seg01"
    task_dir.mkdir()
    seg_dir.mkdir()
    date = "2026-12-21"
    cache_path = task_dir / collab_guests.CACHE.format(date=date)

    chat_lines = [
        "大家晚上好",
        "今天大家吃晚饭了吗",
        "祝大家开心",
        "谢谢大家的礼物",
        "老师好辛苦呀",
        "声乐老师教得真好",
        "我老师明天要开会",
        "大家晚安",
    ]
    scan_mock = {"titles": ["【杂谈】周日晚上随便聊聊天"], "chat_lines": chat_lines}
    seg_voices = {"seg01": {"安晚awa": 13, "礼墨Sumi": 12}}
    seg_totals = {"seg01": 700}

    dummy_adapters: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    with (
        patch.object(discover_guests, "scan_day_xmls", return_value=scan_mock),
        patch.object(discover_guests, "scan_discover_voiceprints_with_totals", return_value=(True, seg_voices, seg_totals)),
        patch.object(collab_guests, "streamers", return_value={"安晚awa": ["安晚awa", "安晚"], "礼墨Sumi": ["礼墨Sumi", "礼墨"]}),
        patch.object(collab_guests, "all_person_surfaces", return_value=[]),
    ):
        session_cfg, _ = discover_guests.estimate_day_session(
            task_dir,
            date,
            [seg_dir],
            dummy_adapters,
            dynamics_reader=lambda _mids: ({}, []),
            judge_asker=lambda _p: json.dumps({"in_call": [], "not_in_call": []}),
        )

    rec = json.loads(cache_path.read_text(encoding="utf-8"))
    assert rec["interaction_regime"] == "SOLO"
    assert rec["is_multi_state"] is False
    assert rec["regime_signals"]["chat_group_peer_hits"] == 0
    assert rec["regime_signals"]["nonmedia_live_multi_clips"] == 0
    assert session_cfg.collab_multi_state is False


def test_ce4_voiceless_registered_peer_not_dropped_when_has_vp_true_and_links_empty(tmp_path: Path) -> None:
    """CE-4 / R3 & R4 & U-Ext-1: voiceless registered peer on collab day with has_vp=True & links={} asks CPA."""
    task_dir = tmp_path / "task"
    seg_dir = tmp_path / "seg01"
    task_dir.mkdir()
    seg_dir.mkdir()
    date = "2026-12-22"
    cache_path = task_dir / collab_guests.CACHE.format(date=date)

    peer = "奈奈莉娅"
    chat_lines = [f"{peer}来了！好耶联动！" for _ in range(25)]
    scan_mock = {"titles": [f"【联动】今天和{peer}一起玩双人成行"], "chat_lines": chat_lines}
    cpa_calls = {"count": 0}

    def _fake_cpa(_prompt: str) -> str:
        cpa_calls["count"] += 1
        return json.dumps(
            {"in_call": [{"name": peer, "quotes": [chat_lines[0]]}], "not_in_call": []},
            ensure_ascii=False,
        )

    dummy_adapters: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    with (
        patch.object(discover_guests, "scan_day_xmls", return_value=scan_mock),
        patch.object(discover_guests, "scan_discover_voiceprints_with_totals", return_value=(True, {"seg01": {}}, {"seg01": 2000})),
        patch.object(collab_guests, "streamers", return_value={peer: [peer], "安晚awa": ["安晚awa", "安晚"]}),
        patch.object(collab_guests, "all_person_surfaces", return_value=[]),
    ):
        session_cfg, _ = discover_guests.estimate_day_session(
            task_dir,
            date,
            [seg_dir],
            dummy_adapters,
            dynamics_reader=lambda _mids: ({}, []),
            judge_asker=_fake_cpa,
        )

    rec = json.loads(cache_path.read_text(encoding="utf-8"))
    assert cpa_calls["count"] == 1
    assert peer in rec["chat_guests"]
    assert peer in rec["guests"]
    assert rec["interaction_regime"] == "COLLEAGUE_COLLAB_NAMED"
    assert session_cfg.collab_multi_state is True


def test_ce5_peer_titles_blocks_watch_and_gossip_non_host_brackets_while_keeping_event_collab(tmp_path: Path) -> None:
    """CE-5 / R3 & P6: non-host bracket watch/gossip titles return {} while co-presence event brackets still extract."""
    known = {"安晚awa": ["安晚awa", "安晚"], "奈奈莉娅": ["奈奈莉娅", "奈奈"]}
    fake_videos = [
        {"bvid": "BV1WATCH01", "title": "【杂谈切片】李豆沙看安晚awa的切片笑麻了", "same_session_confirmed": True},
        {"bvid": "BV1CHAT02", "title": "【日常回】李豆沙和粉丝聊安晚awa的新歌", "same_session_confirmed": True},
        {"bvid": "BV1NOVEL03", "title": "【日常切片】李豆沙念安晚awa的私信", "same_session_confirmed": True},
        {
            "bvid": "BV1EVENT04",
            "title": "【PSP圣诞礼物回】礼豆沙当众旁若无人地拌嘴，二叔北老师奈奈现场磕爽了",
            "same_session_confirmed": True,
        },
    ]
    with patch.object(collab_guests.peer_clips, "videos", return_value=fake_videos):
        extracted = collab_guests.peer_titles(tmp_path, known)
    assert "BV1WATCH01" not in extracted
    assert "BV1CHAT02" not in extracted
    assert "BV1NOVEL03" not in extracted
    assert extracted == {
        "BV1EVENT04": {
            "title": "【PSP圣诞礼物回】礼豆沙当众旁若无人地拌嘴，二叔北老师奈奈现场磕爽了",
            "names": ["奈奈莉娅"],
        }
    }


def test_bc7_video_playing_filters_vlm_placeholders_and_non_bool_whitespace_lyrics() -> None:
    """BC-7 hardening: single-frame placeholder subtitles ('无'/'none'/'null') and blank synced_lyrics return False."""
    for sub in ("", " ", "无", "无字幕", "none", "None", "null", "N/A"):
        frames = [
            {"id": f"s{i}", "t": float(i), "ok": True, "video_playing": (i == 0), "video_subtitle": (sub if i == 0 else ""), "synced_lyrics": False}
            for i in range(6)
        ]
        assert step4_other_voices.video_playing(frames) is False  # type: ignore[arg-type]

    # Whitespace out-of-schema synced_lyrics must not count as true lyrics
    frames_ws_lyrics = [
        {"id": f"s{i}", "t": float(i), "ok": True, "video_playing": (i == 4), "video_subtitle": ("无" if i == 4 else ""), "synced_lyrics": " "}
        for i in range(6)
    ]
    assert step4_other_voices.video_playing(frames_ws_lyrics) is False  # type: ignore[arg-type]

    # Genuine burned subtitle or boolean synced_lyrics=True on 1/6 frame still returns True
    frames_real_sub = [
        {"id": f"s{i}", "t": float(i), "ok": True, "video_playing": (i == 2), "video_subtitle": ("主角打开了礼盒" if i == 2 else ""), "synced_lyrics": False}
        for i in range(6)
    ]
    assert step4_other_voices.video_playing(frames_real_sub) is True  # type: ignore[arg-type]
    frames_real_lyrics = [
        {"id": f"s{i}", "t": float(i), "ok": True, "video_playing": (i == 2), "video_subtitle": "", "synced_lyrics": (i == 2)}
        for i in range(6)
    ]
    assert step4_other_voices.video_playing(frames_real_lyrics) is True  # type: ignore[arg-type]


def test_bc8_concurrent_name_guests_on_shared_degraded_cache_calls_cpa_once(tmp_path: Path) -> None:
    """H4 / BC-8 Part 2: two threads healing the same degraded day cache serialize via `_day_lock` (CPA <= 1, no lost clip)."""
    from src.autoslice.manual_lane import runner, state

    date = "2026-12-28"
    cache = tmp_path / collab_guests.CACHE.format(date=date)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(
        json.dumps({"date": date, "candidates": {"礼墨Sumi": 0}, "dynamics": {"room_title": ""}, "guests": []}, ensure_ascii=False),
        encoding="utf-8",
    )
    seg_dir = tmp_path / "discover" / date / "seg01"
    seg_dir.mkdir(parents=True, exist_ok=True)
    (seg_dir / "source.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?><i>'
        '<BililiveRecorderRecordInfo title="跨年礼物交换！" />'
        + "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">礼墨太好笑了</d>' for i in range(8))
        + "</i>",
        encoding="utf-8",
    )

    def _mk_ctx(cid: str) -> runner.Ctx:
        st_path = tmp_path / "state" / f"{cid}.json"
        st_path.parent.mkdir(parents=True, exist_ok=True)
        sess: dict[str, Any] = {
            "recording_date": date,
            "speaker_mode": "uniform_host",
            "participants": [["李豆沙"]],
            "guest_evidence": None,
            "enablement_evidence": None,
            "speaker_rule": "",
            "own_uploader_mids": [],
        }
        st_path.write_text(
            json.dumps({"schema": state.SCHEMA, "clip": {"cid": cid, "status": "ACTIVE"}, "session": sess, "steps": {}}, ensure_ascii=False),
            encoding="utf-8",
        )
        cdir = tmp_path / "clips" / cid
        (cdir / "danmaku").mkdir(parents=True, exist_ok=True)
        (cdir / "danmaku" / "session.json").write_text(
            json.dumps({"rows": [{"text": "礼墨太好笑了"}] * 8}, ensure_ascii=False), encoding="utf-8",
        )
        (cdir / "speaker").mkdir(parents=True, exist_ok=True)
        (cdir / "speaker" / "decision.json").write_text(json.dumps({"mode": "guests_heard_v8"}), encoding="utf-8")
        preds = [
            {"id": f"u{i}", "ok": True, "probs": {"李豆沙": 0.05, "礼墨Sumi": 0.93, "安晚awa": 0.02}}
            for i in range(5)
        ] + [
            {"id": f"u{i}", "ok": True, "probs": {"李豆沙": 0.95, "礼墨Sumi": 0.03, "安晚awa": 0.02}}
            for i in range(5, 50)
        ]
        (cdir / "speaker" / "chunks-pred.json").write_text(json.dumps({"predictions": preds}, ensure_ascii=False), encoding="utf-8")
        (cdir / "subs").mkdir(parents=True, exist_ok=True)
        (cdir / "subs" / "final.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\n[李豆沙] 礼墨好棒\n", encoding="utf-8")
        st_obj = state.ClipState.load(st_path)
        return runner.Ctx(
            state=st_obj, session=st_obj.data["session"], clip_dir=cdir,
            remote_dir=f"test/{date}/{cid}", adapters=SimpleNamespace(lookup=None),  # type: ignore[arg-type]
        )

    ctxs = [_mk_ctx("c_t1"), _mk_ctx("c_t2")]
    cpa_calls = {"n": 0}
    call_lock = threading.Lock()
    errs: list[Exception] = []

    def _ask(_call_id: str, _prompt: str) -> dict[str, Any]:
        with call_lock:
            cpa_calls["n"] += 1
        time.sleep(0.05)
        return {"in_call": [{"name": "礼墨Sumi", "quotes": ["礼墨太好笑了"]}], "not_in_call": []}

    with (
        patch.object(collab_guests, "read_dynamics", return_value=({}, [])),
        patch.object(collab_guests, "accounts", return_value={"礼墨Sumi": 1}),
        patch.object(collab_guests, "streamers", return_value={"礼墨Sumi": ["礼墨Sumi", "礼墨"]}),
        patch.object(collab_guests, "all_person_surfaces", return_value=["礼墨Sumi", "礼墨"]),
    ):
        def _run(c: runner.Ctx) -> None:
            try:
                collab_guests.name_guests(c, _ask, heard=True)
            except Exception as exc:  # noqa: BLE001
                errs.append(exc)

        threads = [threading.Thread(target=_run, args=(c,)) for c in ctxs]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    assert not errs
    assert cpa_calls["n"] == 1
    saved = json.loads(cache.read_text(encoding="utf-8"))
    assert saved["xml_ingested"] is True
    assert set(saved["clips"]) == {"c_t1", "c_t2"}
    assert saved["guests"] == ["礼墨Sumi"]


# ---------------------------------------------------------------------------
# Permanent Regressions for Stage 6b R2 Confirmed Counterexamples (CE-6..CE-11) & R2-ATK-7
# ---------------------------------------------------------------------------


def test_ce6_segment_threshold_scale_homogeneous_and_short_segments() -> None:
    """CE-6 / P5 & J6: segment threshold scales homogeneously with N (never exceeds N for N >= base)."""
    for n in (20, 35, 38, 100, 500, 700, 800, 1000, 1200):
        thr = voice_min_chunks_for_window(n, True, 4)
        assert 4 <= thr <= n
    # J6 Cell 2/3 short segments pass true partner voiceprints (10/38, 12/38, 10/35)
    assert 10 >= voice_min_chunks_for_window(38, True, 4)
    assert 12 >= voice_min_chunks_for_window(38, True, 4)
    assert 10 >= voice_min_chunks_for_window(35, True, 4)
    # Long segments block 12-25 (15/1000), BC-4 (6/1200), ATK-4 (13/700)
    assert 15 < voice_min_chunks_for_window(1000, True, 4)
    assert 6 < voice_min_chunks_for_window(1200, True, 4)
    assert 13 < voice_min_chunks_for_window(700, True, 4)


def test_ce7_discover_not_should_ask_allows_step4_deferred_cpa_once(tmp_path: Path) -> None:
    """CE-7 / R1 & J6 & B1: discover `not should_ask` never permanently locks out Step 4 `heard=True` CPA."""
    from src.autoslice.manual_lane import runner, state

    date = "2026-11-24"
    task = tmp_path / "task"
    seg_dir = task / "discover" / date / "seg1"
    seg_dir.mkdir(parents=True)
    lines = ["礼墨声音好大"] * 12
    (seg_dir / "source.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?><i>'
        '<BililiveRecorderRecordInfo title="一个人的电影吗那很好了" />'
        + "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">{t}</d>' for i, t in enumerate(lines))
        + "</i>",
        encoding="utf-8",
    )

    disc_cpa = {"n": 0}
    dummy_adapters: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    with (
        patch.object(discover_guests, "scan_discover_voiceprints_with_totals", return_value=(True, {"seg1": {"礼墨Sumi": 20}}, {"seg1": 800})),
        patch.object(collab_guests, "streamers", return_value={"礼墨Sumi": ["礼墨Sumi", "礼墨"]}),
        patch.object(collab_guests, "all_person_surfaces", return_value=["礼墨Sumi", "礼墨"]),
    ):
        sess, note = discover_guests.estimate_day_session(
            task, date, [seg_dir], dummy_adapters,
            dynamics_reader=lambda _m: ({}, []),
            judge_asker=lambda _p: (disc_cpa.__setitem__("n", disc_cpa["n"] + 1) or '{"in_call":[]}'),
        )
    assert disc_cpa["n"] == 0
    assert note["source"] == "channel_default"
    assert [g[0] for g in sess.participants] == ["李豆沙"]
    cache = task / collab_guests.CACHE.format(date=date)
    rec_after_disc = json.loads(cache.read_text(encoding="utf-8"))
    assert rec_after_disc["xml_ingested"] is True
    assert rec_after_disc["cpa_asked"] is False

    # Now Step 4 hears 礼墨Sumi on clip c1 -> must trigger deferred CPA ONCE and confirm 礼墨Sumi
    def _mk_clip(cid: str) -> runner.Ctx:
        st_path = task / "state" / f"{cid}.json"
        st_path.parent.mkdir(parents=True, exist_ok=True)
        sess_block = sess.as_session_block()
        st_path.write_text(
            json.dumps({"schema": state.SCHEMA, "clip": {"cid": cid, "status": "ACTIVE"}, "session": sess_block, "steps": {}}, ensure_ascii=False),
            encoding="utf-8",
        )
        cdir = task / "clips" / cid
        (cdir / "danmaku").mkdir(parents=True, exist_ok=True)
        (cdir / "danmaku" / "session.json").write_text(
            json.dumps({"rows": [{"text": t} for t in lines]}, ensure_ascii=False), encoding="utf-8",
        )
        (cdir / "speaker").mkdir(parents=True, exist_ok=True)
        (cdir / "speaker" / "decision.json").write_text(json.dumps({"mode": "guests_heard_v8"}), encoding="utf-8")
        preds = [
            {"id": f"u{i}", "ok": True, "probs": {"李豆沙": 0.05, "礼墨Sumi": 0.93}} for i in range(10)
        ] + [
            {"id": f"u{i}", "ok": True, "probs": {"李豆沙": 0.95, "礼墨Sumi": 0.05}} for i in range(10, 50)
        ]
        (cdir / "speaker" / "chunks-pred.json").write_text(json.dumps({"predictions": preds}, ensure_ascii=False), encoding="utf-8")
        (cdir / "subs").mkdir(parents=True, exist_ok=True)
        (cdir / "subs" / "final.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\n[李豆沙] 礼墨好棒\n", encoding="utf-8")
        st_obj = state.ClipState.load(st_path)
        return runner.Ctx(
            state=st_obj, session=st_obj.data["session"], clip_dir=cdir,
            remote_dir=f"test/{date}/{cid}", adapters=SimpleNamespace(lookup=None),  # type: ignore[arg-type]
        )

    step4_cpa = {"n": 0}

    def _ask(_call_id: str, _prompt: str) -> dict[str, Any]:
        step4_cpa["n"] += 1
        return {"in_call": [{"name": "礼墨Sumi", "quotes": ["礼墨声音好大"]}], "not_in_call": []}

    c1 = _mk_clip("c1")
    c2 = _mk_clip("c2")
    with (
        patch.object(collab_guests, "read_dynamics", return_value=({}, [])),
        patch.object(collab_guests, "accounts", return_value={"礼墨Sumi": 1}),
        patch.object(collab_guests, "streamers", return_value={"礼墨Sumi": ["礼墨Sumi", "礼墨"]}),
        patch.object(collab_guests, "all_person_surfaces", return_value=["礼墨Sumi", "礼墨"]),
    ):
        collab_guests.name_guests(c1, _ask, heard=True)
        collab_guests.name_guests(c2, _ask, heard=True)
        # behind() strict 0-CPA contract (B2)
        collab_guests.behind(c1)

    assert step4_cpa["n"] == 1
    rec_after_s4 = json.loads(cache.read_text(encoding="utf-8"))
    assert rec_after_s4["cpa_asked"] is True
    assert rec_after_s4["guests"] == ["礼墨Sumi"]


def test_ce8_pre_xml_degraded_cache_with_dynamics_linked_still_self_heals(tmp_path: Path) -> None:
    """CE-8 / P1 & B3 & P10: dynamics.linked in pre-XML empty shell must not suppress self-healing."""
    date = "2026-12-28"
    pre_xml_linked: dict[str, Any] = {
        "date": date,
        "candidates": {"安晚awa": 0, "礼墨Sumi": 0},
        "dynamics": {"room_title": "", "host": [], "accounts": {}, "linked": {"安晚awa": ["来玩"]}, "unread": []},
        "chat_guests": [],
        "clips": {},
        "confirmed": {},
        "routes": {},
        "guests": [],
    }
    assert is_degraded_record(False, "", 0, 0, 0, True) is True
    assert collab_guests._record_is_degraded(pre_xml_linked, local_xml_nonempty=True) is True

    task = tmp_path / "task"
    seg_dir = task / "discover" / date / "seg1"
    seg_dir.mkdir(parents=True)
    cache = task / collab_guests.CACHE.format(date=date)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(pre_xml_linked, ensure_ascii=False), encoding="utf-8")
    (seg_dir / "source.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?><i>'
        '<BililiveRecorderRecordInfo title="跨年礼物交换！" />'
        + "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">礼墨好可爱</d>' for i in range(10))
        + "</i>",
        encoding="utf-8",
    )

    dummy_adapters: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    with (
        patch.object(discover_guests, "scan_discover_voiceprints_with_totals", return_value=(False, {}, {})),
        patch.object(collab_guests, "streamers", return_value={"安晚awa": ["安晚awa", "安晚"], "礼墨Sumi": ["礼墨Sumi", "礼墨"]}),
        patch.object(collab_guests, "all_person_surfaces", return_value=["安晚awa", "礼墨Sumi"]),
    ):
        discover_guests.estimate_day_session(
            task, date, [seg_dir], dummy_adapters,
            dynamics_reader=lambda _m: ({}, []),
            judge_asker=lambda _p: json.dumps({"in_call": [], "not_in_call": []}),
        )
    after = json.loads(cache.read_text(encoding="utf-8"))
    assert after["xml_ingested"] is True
    assert after["dynamics"]["room_title"] == "跨年礼物交换！"
    assert after["candidates"].get("礼墨Sumi", 0) == 10


def test_ce9_zero_nonhost_audio_solo_never_promotes_open_collab_or_calls_paid_audio_ai(tmp_path: Path) -> None:
    """CE-9 / Gate 2 & R2 & P8: 0-non-host-audio solo streams stay SOLO and never invoke paid audio AI."""
    known = {"安晚awa": ["安晚awa", "安晚"], "礼墨Sumi": ["礼墨Sumi", "礼墨"]}
    cases = [
        ("solo_qa", "【Q&A】周日杂谈随便聊", ["李老师辛苦了", "豆老师今天好美", "李老师晚安"], [], (False, {}, {})),
        ("solo_rb", "【R&B】晚上单人歌回", ["安晚awa唱过这首"] * 3, [], (False, {}, {})),
        (
            "solo_d1_dyn",
            "不可以骂李小妹的呀",
            ["安晚awa昨天好搞笑"] * 3,
            [{"published_at": "2026-12-27T10:00:00+08:00", "text": "下周末要去线下漫展啦"}],
            (False, {}, {}),
        ),
        (
            "solo_zero_vp",
            "【线下漫展感想】单人杂谈",
            ["线下漫展好玩吗"] * 5,
            [],
            (True, {"seg1": {"安晚awa": 0, "礼墨Sumi": 0}}, {"seg1": 800}),
        ),
    ]
    dummy_adapters: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    for tag, title, chat_lines, host_dyn, vp_tuple in cases:
        task = tmp_path / tag
        seg_dir = task / "discover" / "2026-12-28" / "seg1"
        seg_dir.mkdir(parents=True)
        scan_mock = {"titles": [title], "chat_lines": chat_lines}
        with (
            patch.object(discover_guests, "scan_day_xmls", return_value=scan_mock),
            patch.object(discover_guests, "scan_discover_voiceprints_with_totals", return_value=vp_tuple),
            patch.object(collab_guests, "streamers", return_value=known),
            patch.object(collab_guests, "all_person_surfaces", return_value=[]),
        ):
            sess, _ = discover_guests.estimate_day_session(
                task, "2026-12-28", [seg_dir], dummy_adapters,
                dynamics_reader=lambda _m, hd=host_dyn: ({"李豆沙": hd}, []),
                judge_asker=lambda _p: json.dumps({"in_call": [], "not_in_call": []}),
            )
        block = sess.as_session_block()
        assert sess.collab_multi_state is False, f"{tag} promoted to multi-state"
        assert step_io.linked_session(block) is False, f"{tag} linked_session leaked True"

        # Verify paid Single-VOD audio AI barrier holds even when single_vod_review.enabled=True
        cdir = task / "clips" / "c_solo"
        (cdir / "speaker").mkdir(parents=True)
        paid_called = {"n": 0}

        def _spy_feat(_ctx: Any) -> None:
            paid_called["n"] += 1
            return None

        ctx: Any = SimpleNamespace(clip_dir=cdir, session=block)
        step4_single_vod_wiring._try_single_vod_infer(
            ctx, decided=[], final_cues=[], cl=object(), feat_paths_fn=_spy_feat,
        )
        assert paid_called["n"] == 0, f"{tag} leaked paid Single-VOD audio AI call"


def test_ce10_gossip_title_cues_allow_real_collab_watch_chat_and_block_inside_bracket_gossip(tmp_path: Path) -> None:
    """CE-10 / R3 & R4 & J1: genuine collab titles with 看/聊 extract while inside-bracket gossip is blocked."""
    known = {"安晚awa": ["安晚awa", "安晚"], "奈奈莉娅": ["奈奈莉娅", "奈奈"], "礼墨Sumi": ["礼墨Sumi", "礼墨"]}
    genuine_videos = [
        {"bvid": "BV1GEN1", "title": "【PSP圣诞礼物回】李豆沙拆奈奈礼物看呆了现场笑死", "same_session_confirmed": True},
        {"bvid": "BV1GEN2", "title": "【线下茶话会】李豆沙和奈奈聊天合体整活", "same_session_confirmed": True},
        {"bvid": "BV1GEN3", "title": "【跨年聚会】李豆沙和礼墨一起看烟花同框", "same_session_confirmed": True},
    ]
    gossip_videos = [
        {"bvid": "BV1BYP1", "title": "【看切片】李豆沙与安晚同框名场面回顾", "same_session_confirmed": True},
        {"bvid": "BV1BYP2", "title": "【聊八卦】李豆沙跟安晚合体旧事", "same_session_confirmed": True},
        {"bvid": "BV1BYP3", "title": "【听新歌】李豆沙与安晚一起的旧曲", "same_session_confirmed": True},
    ]
    with patch.object(collab_guests.peer_clips, "videos", return_value=genuine_videos):
        got_gen = collab_guests.peer_titles(tmp_path, known)
    assert set(got_gen.keys()) == {"BV1GEN1", "BV1GEN2", "BV1GEN3"}
    assert got_gen["BV1GEN1"]["names"] == ["奈奈莉娅"]
    assert got_gen["BV1GEN2"]["names"] == ["奈奈莉娅"]
    assert got_gen["BV1GEN3"]["names"] == ["礼墨Sumi"]

    with patch.object(collab_guests.peer_clips, "videos", return_value=gossip_videos):
        got_gossip = collab_guests.peer_titles(tmp_path, known)
    assert got_gossip == {}

    assert "奈奈莉娅" in collab_guests._room_title_links(
        "【双人联动】今天和奈奈莉娅一起看电影", known, title_collab_cue=True, title_callin_cue=False,
    )
    assert "奈奈莉娅" in collab_guests._room_title_links(
        "【茶话会】和奈奈莉娅聊天", known, title_collab_cue=True, title_callin_cue=False,
    )


def test_ce11_multithreaded_concurrent_sync_name_guests_and_estimate_day_session(tmp_path: Path) -> None:
    """CE-11 / H(4): zero crashes and cpa_max=1 across concurrent sync_day_session_file, name_guests, estimate_day_session."""
    from src.autoslice.manual_lane import runner, state

    date = "2026-12-28"

    # Part A: 3 rounds x 2-thread direct sync_day_session_file (full 50x stress in test_collab_regime_concurrency.py)
    for r in range(3):
        task = tmp_path / f"sync_{r}"
        (task / "discover" / date).mkdir(parents=True)
        cache = task / collab_guests.CACHE.format(date=date)
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(
            json.dumps({"date": date, "xml_ingested": True, "guests": ["礼墨Sumi"], "confirmed": {"礼墨Sumi": {"by": ["chat"]}}, "clips": {}}),
            encoding="utf-8",
        )
        barrier = threading.Barrier(2)
        errs: list[Exception] = []

        def _sync(t: Path = task, b: threading.Barrier = barrier, e: list[Exception] = errs) -> None:
            try:
                b.wait()
                discover_guests.sync_day_session_file(t, date)
            except Exception as exc:  # noqa: BLE001
                e.append(exc)

        ts = [threading.Thread(target=_sync) for _ in range(2)]
        for th in ts:
            th.start()
        for th in ts:
            th.join()
        assert not errs, f"sync_day_session_file round {r} crashed: {errs}"

    # Part B: 3 rounds x 2-thread estimate_day_session on degraded cache with unstarted clip state
    cpa_max = 0
    for r in range(3):
        task = tmp_path / f"est_{r}"
        seg_dir = task / "discover" / date / "seg1"
        seg_dir.mkdir(parents=True)
        (seg_dir / "source.xml").write_text(
            '<?xml version="1.0" encoding="utf-8"?><i>'
            '<BililiveRecorderRecordInfo title="跨年礼物交换！" />'
            + "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">礼墨好棒</d>' for i in range(8))
            + "</i>",
            encoding="utf-8",
        )
        cache = task / collab_guests.CACHE.format(date=date)
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(
            json.dumps({"date": date, "candidates": {"礼墨Sumi": 0}, "dynamics": {"room_title": ""}, "guests": []}),
            encoding="utf-8",
        )
        st_path = task / "state" / "c_t1.json"
        st_path.parent.mkdir(parents=True, exist_ok=True)
        st_path.write_text(
            json.dumps({
                "schema": state.SCHEMA,
                "clip": {"cid": "c_t1", "status": "ACTIVE"},
                "session": {"recording_date": date, "participants": [["李豆沙"]], "speaker_mode": "uniform_host", "guest_evidence": None},
                "steps": {},
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        cpa_cnt = {"n": 0}
        cnt_lock = threading.Lock()
        barrier = threading.Barrier(2)
        errs_b: list[Exception] = []

        def _judge(_p: str, c: dict[str, int] = cpa_cnt, lk: threading.Lock = cnt_lock) -> str:
            with lk:
                c["n"] += 1
            time.sleep(0.01)
            return json.dumps({"in_call": [{"name": "礼墨Sumi", "quotes": ["礼墨好棒"]}], "not_in_call": []}, ensure_ascii=False)

        dummy_adapters: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
        with (
            patch.object(discover_guests, "scan_discover_voiceprints_with_totals", return_value=(False, {}, {})),
            patch.object(collab_guests, "streamers", return_value={"礼墨Sumi": ["礼墨Sumi", "礼墨"]}),
            patch.object(collab_guests, "all_person_surfaces", return_value=["礼墨Sumi", "礼墨"]),
        ):
            def _est(t: Path = task, s: Path = seg_dir, b: threading.Barrier = barrier, e: list[Exception] = errs_b) -> None:
                try:
                    b.wait()
                    discover_guests.estimate_day_session(
                        t, date, [s], dummy_adapters,
                        dynamics_reader=lambda _m: ({}, []),
                        judge_asker=_judge,
                    )
                except Exception as exc:  # noqa: BLE001
                    e.append(exc)

            ts = [threading.Thread(target=_est) for _ in range(2)]
            for th in ts:
                th.start()
            for th in ts:
                th.join()
        assert not errs_b, f"estimate_day_session round {r} crashed: {errs_b}"
        cpa_max = max(cpa_max, cpa_cnt["n"])
    assert cpa_max == 1

    # Part C: 3 rounds x 2-thread name_guests on valid cache WITH discover/<date>
    for r in range(3):
        task = tmp_path / f"ng_{r}"
        (task / "discover" / date).mkdir(parents=True)
        cache = task / collab_guests.CACHE.format(date=date)
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(
            json.dumps({
                "date": date, "xml_ingested": True, "cpa_asked": True,
                "candidates": {"礼墨Sumi": 8}, "dynamics": {"room_title": "联动"},
                "chat_guests": ["礼墨Sumi"], "confirmed": {"礼墨Sumi": {"by": ["chat"]}},
                "guests": ["礼墨Sumi"], "clips": {},
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        ctxs = []
        for cid in ("c_t1", "c_t2"):
            st_path = task / "state" / f"{cid}.json"
            st_path.parent.mkdir(parents=True, exist_ok=True)
            sess_d: dict[str, Any] = {
                "recording_date": date, "speaker_mode": "uniform_host", "participants": [["李豆沙"]],
                "guest_evidence": None, "enablement_evidence": None, "speaker_rule": "", "own_uploader_mids": [],
            }
            st_path.write_text(
                json.dumps({"schema": state.SCHEMA, "clip": {"cid": cid, "status": "ACTIVE"}, "session": sess_d, "steps": {}}, ensure_ascii=False),
                encoding="utf-8",
            )
            cdir = task / "clips" / cid
            (cdir / "speaker").mkdir(parents=True)
            (cdir / "speaker" / "decision.json").write_text(json.dumps({"mode": "guests_heard_v8"}), encoding="utf-8")
            (cdir / "subs").mkdir(parents=True)
            (cdir / "subs" / "final.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\n[李豆沙] 嗨\n", encoding="utf-8")
            st_obj = state.ClipState.load(st_path)
            ctxs.append(runner.Ctx(
                state=st_obj, session=st_obj.data["session"], clip_dir=cdir,
                remote_dir=f"test/{date}/{cid}", adapters=SimpleNamespace(lookup=None),  # type: ignore[arg-type]
            ))
        barrier = threading.Barrier(2)
        errs_c: list[Exception] = []
        with (
            patch.object(collab_guests, "streamers", return_value={"礼墨Sumi": ["礼墨Sumi", "礼墨"]}),
            patch.object(collab_guests, "all_person_surfaces", return_value=["礼墨Sumi", "礼墨"]),
        ):
            def _ng(c: runner.Ctx, b: threading.Barrier = barrier, e: list[Exception] = errs_c) -> None:
                try:
                    b.wait()
                    collab_guests.name_guests(c, lambda _cid, _p: {}, heard=True)
                except Exception as exc:  # noqa: BLE001
                    e.append(exc)

            ts = [threading.Thread(target=_ng, args=(c,)) for c in ctxs]
            for th in ts:
                th.start()
            for th in ts:
                th.join()
        assert not errs_c, f"name_guests round {r} crashed: {errs_c}"


def test_r2_atk7_placeholders_and_empty_xml_fallback(tmp_path: Path) -> None:
    """R2-ATK-7 hardening: '暂无'/'无。'/'false' placeholders return False; empty 00_meta.xml does not shadow real XML."""
    for sub, lyr in (("暂无", False), ("无。", False), ("", "false")):
        frames = [
            {"id": f"s{i}", "t": float(i), "ok": True, "video_playing": (i == 0), "video_subtitle": (sub if i == 0 else ""), "synced_lyrics": (lyr if i == 0 else False)}
            for i in range(6)
        ]
        assert step4_other_voices.video_playing(frames) is False  # type: ignore[arg-type]

    seg = tmp_path / "seg_fallback"
    seg.mkdir()
    (seg / "00_meta.xml").write_text("<meta><info>empty</info></meta>", encoding="utf-8")
    (seg / "2026-12-28_real.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?><i>'
        '<BililiveRecorderRecordInfo title="跨年礼物交换！" />'
        '<d p="1.0,1,25,16777215,0,0,0,0">真实弹幕</d></i>',
        encoding="utf-8",
    )
    scan = discover_guests.scan_day_xmls([seg])
    assert scan["titles"] == ["跨年礼物交换！"]
    assert scan["chat_lines"] == ["真实弹幕"]


# ---------------------------------------------------------------------------
# Permanent Regressions for Stage 6b R3 Confirmed Counterexamples (CE-12..CE-14)
# ---------------------------------------------------------------------------


def _assert_solo_and_paid_blocked(task: Path, cid: str, session_block: dict[str, Any]) -> None:
    from src.autoslice.manual_lane import lane_rules

    entry = {"core_draws": {"draws": ["collab"], "story": "person", "role": "party"}}
    asset = {
        "max_points": 5.0,
        "draws": [{"key": "collab", "points": 3.0, "must_cut": True, "takes_seat": False}],
    }
    assert step_io.linked_session(session_block) is False
    assert core_draws.must_cut(entry, asset, peer_guests=(), is_multi_state=bool(session_block.get("collab_multi_state"))) == []

    cdir = task / "clips" / cid
    (cdir / "speaker").mkdir(parents=True, exist_ok=True)
    pres = presence.settle(
        cdir,
        session_block,
        [
            {"index": 0, "start_s": 0.0, "end_s": 5.0, "text": "大家好", "speaker": "李豆沙"},
            {"index": 1, "start_s": 6.0, "end_s": 18.0, "text": "背景人物台词", "speaker": "嘉宾"},
        ],
    )
    presence.write(cdir, pres)
    assert pres.regime != "LINKED_COLLAB"

    bypass = {"n": 0}
    orig_rules = lane_rules.rules
    with patch.object(
        lane_rules,
        "rules",
        side_effect=lambda s: {**orig_rules(s), "enabled": True} if s == "single_vod_review" else orig_rules(s),
    ):
        step4_single_vod_wiring._try_single_vod_infer(
            SimpleNamespace(clip_dir=cdir, session=session_block),  # type: ignore[arg-type]
            [],
            [],
            {},
            feat_paths_fn=lambda _c: (bypass.__setitem__("n", bypass["n"] + 1) or None),
        )
    assert bypass["n"] == 0


def test_ce12_solo_low_noise_no_vp_step4_media_and_unverified_open_paid_barrier(tmp_path: Path) -> None:
    """CE-12 / Stage 4 Gate 2 & R2 & P5 & P8:
    Subcase A: solo + 1/800 (and 15/800) noise chunks stays SOLO and blocks paid Single-VOD AI;
    Subcase B: solo + has_vp=False (recap/solo/party-game titles) stays SOLO;
    Subcase C: Step-4 direct played_media entry (even on collab-like title) settles to SOLO;
    Subcase D: text-only AudioUnobserved open collab never bypasses paid Single-VOD gate without clip audio evidence.
    """
    from src.autoslice.manual_lane import lane_rules, runner, state

    known = {"安晚awa": ["安晚awa", "安晚"], "礼墨Sumi": ["礼墨Sumi", "礼墨"]}
    dummy: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)

    # Subcase A1 & A2: 1/800 noise on recap/solo title, and 15/800 noise even on a collab-cued title!
    for tag, title, chat_lines, noise_cnt, tot in (
        ("a1_1of800", "【线下漫展感想】单人杂谈", ["线下漫展好玩吗"] * 5, 1, 800),
        ("a2_1of1000_party", "【动物派对】晚上单排打两把", ["陈老师画得真好", "陈老师今天画封面了吗", "期待下次线下漫展"], 1, 1000),
        ("a3_15of800_collab_title", "【线下聚会】晚上随便聊聊", ["线下同框好玩吗"] * 6, 15, 800),
    ):
        tdir = tmp_path / tag
        seg = tdir / "discover" / "2026-12-28" / "seg1"
        seg.mkdir(parents=True)
        with (
            patch.object(discover_guests, "scan_day_xmls", return_value={"titles": [title], "chat_lines": chat_lines}),
            patch.object(discover_guests, "scan_discover_voiceprints_with_totals", return_value=(True, {"seg1": {"安晚awa": noise_cnt, "礼墨Sumi": 0}}, {"seg1": tot})),
            patch.object(collab_guests, "streamers", return_value=known),
            patch.object(collab_guests, "all_person_surfaces", return_value=[]),
        ):
            sess, _ = discover_guests.estimate_day_session(
                tdir, "2026-12-28", [seg], dummy,
                dynamics_reader=lambda _m: ({}, []),
                judge_asker=lambda _p: json.dumps({"in_call": [], "not_in_call": []}),
            )
        rec = json.loads((tdir / collab_guests.CACHE.format(date="2026-12-28")).read_text(encoding="utf-8"))
        assert rec["interaction_regime"] == "SOLO", f"{tag} promoted: {rec}"
        assert rec["is_multi_state"] is False
        assert rec["regime_signals"]["audio_support"] == AudioSupportState.AUDIO_SOLO_OBSERVED.value
        _assert_solo_and_paid_blocked(tdir, "c1", sess.as_session_block())

    # Subcase B: has_vp=False on solo/recap/game-party titles
    for tag, title, chat_lines in (
        ("b1_solo_recap", "【线下漫展感想】单人杂谈", ["线下漫展好玩吗"] * 5),
        ("b2_game_party", "【蛋仔派对】晚上单人休闲局", ["下次什么时候联动呀", "线下漫展去不去", "王老师混音真强"]),
        ("b3_comic_expo", "【线下漫展】晚上随便聊聊", ["线下漫展好玩吗"] * 6),
    ):
        tdir = tmp_path / tag
        seg = tdir / "discover" / "2026-12-28" / "seg1"
        seg.mkdir(parents=True)
        with (
            patch.object(discover_guests, "scan_day_xmls", return_value={"titles": [title], "chat_lines": chat_lines}),
            patch.object(discover_guests, "scan_discover_voiceprints_with_totals", return_value=(False, {}, {})),
            patch.object(collab_guests, "streamers", return_value=known),
            patch.object(collab_guests, "all_person_surfaces", return_value=[]),
        ):
            sess, _ = discover_guests.estimate_day_session(
                tdir, "2026-12-28", [seg], dummy,
                dynamics_reader=lambda _m: ({}, []),
                judge_asker=lambda _p: json.dumps({"in_call": [], "not_in_call": []}),
            )
        rec = json.loads((tdir / collab_guests.CACHE.format(date="2026-12-28")).read_text(encoding="utf-8"))
        assert rec["interaction_regime"] == "SOLO", f"{tag} promoted: {rec}"
        assert rec["is_multi_state"] is False
        _assert_solo_and_paid_blocked(tdir, "c1", sess.as_session_block())

    # Subcase C: Step-4 direct entry on played_media clip (tested both with solo title AND clean collab title)
    for tag, title in (
        ("c1_step4_solo_title", "【线下漫展感想】单人杂谈"),
        ("c2_step4_collab_title_played_media", "【线下茶话会】年末聚会"),
    ):
        tdir = tmp_path / tag
        date = "2026-12-28"
        st_path = tdir / "state" / "c1.json"
        st_path.parent.mkdir(parents=True)
        sess_d: dict[str, Any] = {
            "recording_date": date, "speaker_mode": "uniform_host", "participants": [["李豆沙"]],
            "guest_evidence": None, "enablement_evidence": None, "speaker_rule": "", "own_uploader_mids": [],
        }
        st_path.write_text(json.dumps({"schema": state.SCHEMA, "clip": {"cid": "c1", "status": "ACTIVE"}, "session": sess_d, "steps": {}}), encoding="utf-8")
        cdir = tdir / "clips" / "c1"
        (cdir / "speaker").mkdir(parents=True)
        (cdir / "speaker" / "decision.json").write_text(json.dumps({"mode": "other_voices_video", "other_voice_kind": "played_media"}), encoding="utf-8")
        (cdir / "subs").mkdir(parents=True)
        (cdir / "subs" / "final.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\n[李豆沙] 看看视频\n", encoding="utf-8")
        seg = tdir / "discover" / date / "seg1"
        seg.mkdir(parents=True)
        (seg / "source.xml").write_text(
            f'<?xml version="1.0" encoding="utf-8"?><i>'
            f'<BililiveRecorderRecordInfo title="{title}" />'
            + "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">线下同框好玩吗</d>' for i in range(6))
            + "</i>",
            encoding="utf-8",
        )
        st_obj = state.ClipState.load(st_path)
        ctx = runner.Ctx(state=st_obj, session=st_obj.data["session"], clip_dir=cdir, remote_dir="r", adapters=dummy)
        with (
            patch.object(collab_guests, "streamers", return_value=known),
            patch.object(collab_guests, "all_person_surfaces", return_value=[]),
            patch.object(collab_guests, "accounts", return_value={}),
            patch.object(collab_guests, "read_dynamics", return_value=({}, [])),
        ):
            collab_guests.name_guests(ctx, lambda _cid, _p: {"in_call": [], "not_in_call": []}, heard=True)
        rec = json.loads((tdir / collab_guests.CACHE.format(date=date)).read_text(encoding="utf-8"))
        assert rec["interaction_regime"] == "SOLO", f"{tag} promoted: {rec}"
        assert rec["is_multi_state"] is False
        assert rec["regime_signals"]["audio_support"] == AudioSupportState.AUDIO_SOLO_OBSERVED.value
        _assert_solo_and_paid_blocked(tdir, "c2", ctx.session)

    # Subcase D: Pure text-only AudioUnobserved open collab blocks paid Single-VOD AI when clip has no acoustic evidence
    t_unver = tmp_path / "d_unverified_open"
    c_unver = t_unver / "clips" / "c1"
    (c_unver / "speaker").mkdir(parents=True)
    unver_session: dict[str, Any] = {
        "participants": [["李豆沙"]],
        "collab_multi_state": True,
        "guest_evidence": {
            "source": "collab_guests",
            "guests": [],
            "interaction_regime": "COLLEAGUE_COLLAB_OPEN",
            "is_multi_state": True,
            "audio_support": AudioSupportState.AUDIO_UNOBSERVED.value,
        },
    }
    bypass_d = {"n": 0}
    orig_rules = lane_rules.rules
    with patch.object(
        lane_rules,
        "rules",
        side_effect=lambda s: {**orig_rules(s), "enabled": True} if s == "single_vod_review" else orig_rules(s),
    ):
        step4_single_vod_wiring._try_single_vod_infer(
            SimpleNamespace(clip_dir=c_unver, session=unver_session),  # type: ignore[arg-type]
            [], [], {},
            feat_paths_fn=lambda _c: (bypass_d.__setitem__("n", bypass_d["n"] + 1) or None),
        )
    assert bypass_d["n"] == 0
    sv_doc = json.loads((c_unver / "speaker" / "single_vod_result.json").read_text(encoding="utf-8"))
    assert sv_doc["skipped_reason"] == "open_collab_unverified_audio"


def test_ce13_j2_ood_open_set_nonhost_speech_preserved_as_open_collab(tmp_path: Path) -> None:
    """CE-13 / R1 & J2 & P2 & P3: OOD non-host speakers (probs[HOST] <= 0.40, all closed-set classes < 0.80)
    are detected via open-set non-host audio counts and classified as COLLEAGUE_COLLAB_OPEN."""
    known = {"安晚awa": ["安晚awa", "安晚"], "礼墨Sumi": ["礼墨Sumi", "礼墨"]}
    dummy: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    entry = {"core_draws": {"draws": ["collab"], "story": "person", "role": "party"}}
    asset = {
        "max_points": 5.0,
        "draws": [{"key": "collab", "points": 3.0, "must_cut": True, "takes_seat": False}],
    }

    for tag, ood_chunks in (("ce13_200_of_800", 200), ("ce13_boundary_20_of_800", 20)):
        tdir = tmp_path / tag
        date = "2026-12-29"
        seg = tdir / "discover" / date / "seg1"
        (seg / "voiceprint").mkdir(parents=True)
        preds = [
            *[{"id": f"h{i}", "ok": True, "probs": {"李豆沙": 0.94, "安晚awa": 0.03, "礼墨Sumi": 0.03}} for i in range(800 - ood_chunks)],
            *[{"id": f"o{i}", "ok": True, "probs": {"李豆沙": 0.30, "安晚awa": 0.38, "礼墨Sumi": 0.32}} for i in range(ood_chunks)],
        ]
        (seg / "voiceprint" / "pred.json").write_text(json.dumps({"predictions": preds}), encoding="utf-8")
        with (
            patch.object(
                discover_guests,
                "scan_day_xmls",
                return_value={
                    "titles": ["【线下茶话会】年末聚会！"],
                    "chat_lines": ["二叔太搞笑了"] * 10 + ["北老师笑死"] * 10 + ["线下同框"] * 10,
                },
            ),
            patch.object(collab_guests, "streamers", return_value=known),
            patch.object(collab_guests, "all_person_surfaces", return_value=[]),
        ):
            sess, _ = discover_guests.estimate_day_session(
                tdir, date, [seg], dummy,
                dynamics_reader=lambda _m: ({}, []),
                judge_asker=lambda _p: json.dumps({"in_call": [], "not_in_call": []}),
            )
        rec = json.loads((tdir / collab_guests.CACHE.format(date=date)).read_text(encoding="utf-8"))
        assert rec["interaction_regime"] == "COLLEAGUE_COLLAB_OPEN"
        assert rec["is_multi_state"] is True
        assert rec["guests"] == []
        assert rec["discover_nonhost_counts"] == {"seg1": ood_chunks}
        assert rec["regime_signals"]["audio_support"] == AudioSupportState.AUDIO_MULTI_OBSERVED.value
        block = sess.as_session_block()
        assert step_io.linked_session(block) is True
        assert core_draws.must_cut(entry, asset, peer_guests=(), is_multi_state=sess.collab_multi_state) == ["collab"]


def test_ce14_clip_lines_json_never_shadows_full_day_discover_xml_on_deferred_cpa(tmp_path: Path) -> None:
    """CE-14 / R1 & Stage 2 B4 & CE-7: clip-only `danmaku/lines.json` (no `danmaku/session.json`)
    never shadows full-day `discover/<date>/seg*/source.xml`, preserving discover candidates and deferred CPA."""
    from src.autoslice.manual_lane import runner, state

    date = "2026-11-24"
    seg = tmp_path / "discover" / date / "seg1"
    seg.mkdir(parents=True)
    (seg / "source.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?><i>'
        '<BililiveRecorderRecordInfo title="一个人的电影吗那很好了" />'
        + "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">礼墨声音哈哈</d>' for i in range(12))
        + "</i>",
        encoding="utf-8",
    )
    (seg / "voiceprint").mkdir(parents=True)
    (seg / "voiceprint" / "pred.json").write_text(
        json.dumps({
            "predictions": [
                *[{"id": f"h{i}", "ok": True, "probs": {"李豆沙": 0.95, "礼墨Sumi": 0.05}} for i in range(780)],
                *[{"id": f"l{i}", "ok": True, "probs": {"李豆沙": 0.05, "礼墨Sumi": 0.95}} for i in range(20)],
            ]
        }),
        encoding="utf-8",
    )
    dummy: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    cpa_calls = {"n": 0}
    with (
        patch.object(collab_guests, "streamers", return_value={"礼墨Sumi": ["礼墨Sumi", "礼墨"]}),
        patch.object(collab_guests, "all_person_surfaces", return_value=["礼墨Sumi", "礼墨"]),
        patch.object(collab_guests, "accounts", return_value={}),
        patch.object(collab_guests, "read_dynamics", return_value=({}, [])),
    ):
        scfg, _ = discover_guests.estimate_day_session(
            tmp_path, date, [seg], dummy,
            dynamics_reader=lambda _m: ({}, []),
            judge_asker=lambda _p: "{}",
        )
        cache = tmp_path / collab_guests.CACHE.format(date=date)
        before_rec = json.loads(cache.read_text(encoding="utf-8"))
        assert before_rec["candidates"] == {"礼墨Sumi": 12}
        assert before_rec["cpa_asked"] is False

        st_path = tmp_path / "state" / "c1.json"
        st_path.parent.mkdir(parents=True)
        st_path.write_text(
            json.dumps({"schema": state.SCHEMA, "clip": {"cid": "c1", "status": "ACTIVE"}, "session": scfg.as_session_block(), "steps": {}}),
            encoding="utf-8",
        )
        cdir = tmp_path / "clips" / "c1"
        (cdir / "danmaku").mkdir(parents=True)
        (cdir / "danmaku" / "lines.json").write_text(
            json.dumps([{"t_s": 1.0, "text": "礼墨笑死"}, {"t_s": 2.0, "text": "礼墨好可爱"}], ensure_ascii=False),
            encoding="utf-8",
        )
        (cdir / "speaker").mkdir(parents=True)
        (cdir / "speaker" / "decision.json").write_text(json.dumps({"mode": "guests_heard_v8"}), encoding="utf-8")
        (cdir / "speaker" / "chunks-pred.json").write_text(
            json.dumps({
                "predictions": [
                    *[{"id": f"ch{i}", "ok": True, "probs": {"李豆沙": 0.95, "礼墨Sumi": 0.05}} for i in range(40)],
                    *[{"id": f"cl{i}", "ok": True, "probs": {"李豆沙": 0.05, "礼墨Sumi": 0.95}} for i in range(10)],
                ]
            }),
            encoding="utf-8",
        )
        (cdir / "subs").mkdir(parents=True)
        (cdir / "subs" / "final.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\n[嘉宾] 嗨\n", encoding="utf-8")
        st_obj = state.ClipState.load(st_path)
        ctx = runner.Ctx(state=st_obj, session=st_obj.data["session"], clip_dir=cdir, remote_dir="r", adapters=dummy)

        def _ask(_cid: str, _p: str) -> dict[str, Any]:
            cpa_calls["n"] += 1
            return {"in_call": [{"name": "礼墨Sumi", "quotes": ["礼墨声音哈哈"]}], "not_in_call": []}

        collab_guests.name_guests(ctx, _ask, heard=True)
        collab_guests.behind(ctx)
        after_rec = json.loads(cache.read_text(encoding="utf-8"))

    assert cpa_calls["n"] == 1
    assert after_rec["cpa_asked"] is True
    assert after_rec["candidates"] == {"礼墨Sumi": 12}
    assert after_rec["guests"] == ["礼墨Sumi"]
    assert after_rec["interaction_regime"] == "COLLEAGUE_COLLAB_NAMED"
    assert after_rec["discover_nonhost_counts"] == {"seg1": 20}


def test_ce_b1_short_segment_tail_and_tiny_segment_never_bypass_scale_homogeneity(tmp_path: Path) -> None:
    """CE-B1 / P5 & R2 & P8: a 4-chunk noise tail on an 800-chunk solo stream (0.50%) or a single
    tiny <20-chunk segment must never trigger AUDIO_MULTI_OBSERVED or bypass the paid audio AI gate."""
    from src.autoslice.manual_lane import lane_rules, presence, step4_single_vod_wiring, step_io

    known = {"安晚awa": ["安晚awa", "安晚"], "礼墨Sumi": ["礼墨Sumi", "礼墨"]}
    entry: dict[str, Any] = {"core_draws": {"draws": ["collab"], "story": "person", "role": "party"}}
    dummy: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    date = "2026-12-29"

    def _preds(host_n: int, ood_n: int) -> dict[str, Any]:
        return {
            "predictions": [
                *[{"id": f"h{i}", "ok": True, "probs": {"李豆沙": 0.94, "安晚awa": 0.03, "礼墨Sumi": 0.03}} for i in range(host_n)],
                *[{"id": f"o{i}", "ok": True, "probs": {"李豆沙": 0.30, "安晚awa": 0.38, "礼墨Sumi": 0.32}} for i in range(ood_n)],
            ]
        }

    # Subcase 1a: 800-chunk pure-host seg1 + 4-chunk noise seg2 (4/804 = 0.50% << 2%)
    t1 = tmp_path / "tail_noise"
    s1 = t1 / "discover" / date / "seg1"
    s2 = t1 / "discover" / date / "seg2"
    for seg, lines in ((s1, ["线下好玩吗"] * 3), (s2, [])):
        seg.mkdir(parents=True)
        body = "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">{t}</d>' for i, t in enumerate(lines))
        (seg / "source.xml").write_text(
            f'<?xml version="1.0" encoding="utf-8"?><i><BililiveRecorderRecordInfo title="【线下逛街】今天去买东西" />{body}</i>',
            encoding="utf-8",
        )
    (s1 / "voiceprint").mkdir()
    (s2 / "voiceprint").mkdir()
    (s1 / "voiceprint" / "pred.json").write_text(json.dumps(_preds(800, 0)), encoding="utf-8")
    (s2 / "voiceprint" / "pred.json").write_text(json.dumps(_preds(0, 4)), encoding="utf-8")

    # Subcase 1b: single tiny segment tot=4 (< 20)
    t2 = tmp_path / "tiny_seg"
    s3 = t2 / "discover" / date / "seg1"
    s3.mkdir(parents=True)
    body3 = "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">线下好玩吗</d>' for i in range(3))
    (s3 / "source.xml").write_text(
        f'<?xml version="1.0" encoding="utf-8"?><i><BililiveRecorderRecordInfo title="【线下逛街】今天去买东西" />{body3}</i>',
        encoding="utf-8",
    )
    (s3 / "voiceprint").mkdir()
    (s3 / "voiceprint" / "pred.json").write_text(json.dumps(_preds(0, 4)), encoding="utf-8")

    for tdir, segs, expect_aud in (
        (t1, [s1, s2], AudioSupportState.AUDIO_SOLO_OBSERVED.value),
        (t2, [s3], AudioSupportState.AUDIO_UNOBSERVED.value),
    ):
        with (
            patch.object(collab_guests, "streamers", return_value=known),
            patch.object(collab_guests, "all_person_surfaces", return_value=[]),
        ):
            sess, _ = discover_guests.estimate_day_session(
                tdir, date, segs, dummy,
                dynamics_reader=lambda _m: ({}, []),
                judge_asker=lambda _p: json.dumps({"in_call": [], "not_in_call": []}),
            )
        cache = tdir / collab_guests.CACHE.format(date=date)
        rec = json.loads(cache.read_text(encoding="utf-8"))
        assert rec["interaction_regime"] == "SOLO"
        assert rec["is_multi_state"] is False
        assert rec["regime_signals"]["audio_support"] == expect_aud
        assert rec["regime_signals"]["nonmedia_live_multi_clips"] == 0
        # Verify _recompute parity on reload
        reloaded = collab_guests._read_record(tdir, cache)
        assert reloaded["interaction_regime"] == "SOLO"
        assert reloaded["regime_signals"]["audio_support"] == expect_aud

        block = sess.as_session_block()
        assert step_io.linked_session(block) is False
        assert core_draws.must_cut(entry, peer_guests=(), is_multi_state=sess.collab_multi_state) == []

        cdir = tdir / "clips" / "c1"
        (cdir / "speaker").mkdir(parents=True)
        pres = presence.settle(
            cdir, block,
            [
                {"index": 0, "start_s": 0.0, "end_s": 5.0, "text": "大家好", "speaker": "李豆沙"},
                {"index": 1, "start_s": 6.0, "end_s": 18.0, "text": "噪声", "speaker": "嘉宾"},
            ],
        )
        presence.write(cdir, pres)
        bypass = {"n": 0}
        orig_rules = lane_rules.rules
        with patch.object(
            lane_rules, "rules",
            side_effect=lambda s: {**orig_rules(s), "enabled": True} if s == "single_vod_review" else orig_rules(s),
        ):
            step4_single_vod_wiring._try_single_vod_infer(
                SimpleNamespace(clip_dir=cdir, session=block),  # type: ignore[arg-type]
                [], [], {},
                feat_paths_fn=lambda _c: (bypass.__setitem__("n", bypass["n"] + 1) or None),
            )
        assert bypass["n"] == 0
        sv_doc = json.loads((cdir / "speaker" / "single_vod_result.json").read_text(encoding="utf-8"))
        assert sv_doc["skipped_reason"] == "solo_or_callin_regime"


def test_ce_b2_real_j2_ood_open_collab_with_recap_or_neutral_title_stays_open_collab(tmp_path: Path) -> None:
    """CE-B2 / R1 & I2 & J2 & P2 & P9: real 25%-OOD open-set collab with >=5 group peer chat cues
    must classify as COLLEAGUE_COLLAB_OPEN even when title contains a recap word or is neutral,
    while explicit solo titles remain protected."""
    known = {"安晚awa": ["安晚awa", "安晚"], "礼墨Sumi": ["礼墨Sumi", "礼墨"]}
    entry: dict[str, Any] = {"core_draws": {"draws": ["collab"], "story": "person", "role": "party"}}
    dummy: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    date = "2026-12-29"
    preds = {
        "predictions": [
            *[{"id": f"h{i}", "ok": True, "probs": {"李豆沙": 0.94, "安晚awa": 0.03, "礼墨Sumi": 0.03}} for i in range(600)],
            *[{"id": f"o{i}", "ok": True, "probs": {"李豆沙": 0.30, "安晚awa": 0.38, "礼墨Sumi": 0.32}} for i in range(200)],
        ]
    }
    chat = ["二叔太搞笑了"] * 10 + ["北老师笑死"] * 10 + ["线下同框"] * 10

    for label, title, expect_regime, expect_cut in (
        ("recap_word_in_collab_title", "【线下圆桌】2026年终总结茶话会！", "COLLEAGUE_COLLAB_OPEN", ["collab"]),
        ("neutral_title_25pct_ood", "圣诞节快乐！", "COLLEAGUE_COLLAB_OPEN", ["collab"]),
        ("explicit_solo_singing_title", "【R&B】晚上单人歌回", "SOLO", []),
    ):
        tdir = tmp_path / label
        seg = tdir / "discover" / date / "seg1"
        seg.mkdir(parents=True)
        body = "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">{t}</d>' for i, t in enumerate(chat))
        (seg / "source.xml").write_text(
            f'<?xml version="1.0" encoding="utf-8"?><i><BililiveRecorderRecordInfo title="{title}" />{body}</i>',
            encoding="utf-8",
        )
        (seg / "voiceprint").mkdir()
        (seg / "voiceprint" / "pred.json").write_text(json.dumps(preds), encoding="utf-8")
        with (
            patch.object(collab_guests, "streamers", return_value=known),
            patch.object(collab_guests, "all_person_surfaces", return_value=[]),
        ):
            sess, _ = discover_guests.estimate_day_session(
                tdir, date, [seg], dummy,
                dynamics_reader=lambda _m: ({}, []),
                judge_asker=lambda _p: json.dumps({"in_call": [], "not_in_call": []}),
            )
        cache = tdir / collab_guests.CACHE.format(date=date)
        rec = json.loads(cache.read_text(encoding="utf-8"))
        assert rec["interaction_regime"] == expect_regime
        assert rec["is_multi_state"] is (expect_regime == "COLLEAGUE_COLLAB_OPEN")
        assert rec["regime_signals"]["audio_support"] == AudioSupportState.AUDIO_MULTI_OBSERVED.value
        assert core_draws.must_cut(entry, peer_guests=(), is_multi_state=sess.collab_multi_state) == expect_cut
        # Verify _recompute parity on reload
        reloaded = collab_guests._read_record(tdir, cache)
        assert reloaded["interaction_regime"] == expect_regime


def test_ce_b3_played_media_clip_never_bypasses_step4_paid_audio_ai_gate(tmp_path: Path) -> None:
    """CE-B3 / R2 & P8: confirmed played_media clip must never bypass Step-4 paid audio AI gate
    even when presence.json carries VOICE_CLUSTER_WEAK or session carries AUDIO_MULTI_OBSERVED."""
    from src.autoslice.manual_lane import lane_rules, presence, step4_single_vod_wiring

    for aud_state in (AudioSupportState.AUDIO_UNOBSERVED.value, AudioSupportState.AUDIO_MULTI_OBSERVED.value):
        cdir = tmp_path / aud_state / "clips" / "c_pm"
        (cdir / "speaker").mkdir(parents=True)
        (cdir / "speaker" / "decision.json").write_text(
            json.dumps({"mode": "other_voices_video", "other_voice_kind": "played_media"}), encoding="utf-8",
        )
        session_block: dict[str, Any] = {
            "recording_date": "2026-12-29",
            "participants": [["李豆沙"]],
            "speaker_mode": "uniform_host",
            "collab_multi_state": True,
            "guest_evidence": {
                "source": "collab_guests",
                "guests": [],
                "interaction_regime": "COLLEAGUE_COLLAB_OPEN",
                "is_multi_state": True,
                "audio_support": aud_state,
            },
        }
        pres = presence.settle(
            cdir, session_block,
            [
                {"index": 0, "start_s": 0.0, "end_s": 5.0, "text": "大家好", "speaker": "李豆沙"},
                {"index": 1, "start_s": 6.0, "end_s": 18.0, "text": "视频台词", "speaker": "嘉宾"},
            ],
        )
        presence.write(cdir, pres)
        pdoc = json.loads((cdir / "speaker" / "presence.json").read_text(encoding="utf-8"))
        pdoc["evidence"] = [{"kind": presence.VOICE_CLUSTER_WEAK, "start_s": 6.0, "end_s": 18.0, "source": "moss", "detail": "video"}]
        (cdir / "speaker" / "presence.json").write_text(json.dumps(pdoc, ensure_ascii=False), encoding="utf-8")

        bypass = {"n": 0}
        orig_rules = lane_rules.rules
        with patch.object(
            lane_rules, "rules",
            side_effect=lambda s: {**orig_rules(s), "enabled": True} if s == "single_vod_review" else orig_rules(s),
        ):
            step4_single_vod_wiring._try_single_vod_infer(
                SimpleNamespace(clip_dir=cdir, session=session_block),  # type: ignore[arg-type]
                [], [], {},
                feat_paths_fn=lambda _c: (bypass.__setitem__("n", bypass["n"] + 1) or None),
            )
        assert bypass["n"] == 0
        sv_doc = json.loads((cdir / "speaker" / "single_vod_result.json").read_text(encoding="utf-8"))
        assert sv_doc["skipped_reason"] == "open_collab_unverified_audio"


def test_atk_b5_5d_corrupt_session_json_falls_back_to_seg_xml(tmp_path: Path) -> None:
    """ATK-B5.5d hardening: malformed/truncated danmaku/session.json gracefully falls back to valid discover seg XML."""
    from src.autoslice.manual_lane import runner, state

    date = "2026-12-29"
    seg = tmp_path / "discover" / date / "seg1"
    seg.mkdir(parents=True)
    (seg / "source.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?><i><BililiveRecorderRecordInfo title="标题A" />'
        '<d p="1.0,1,25,16777215,0,0,0,0">弹幕1</d><d p="2.0,1,25,16777215,0,0,0,0">弹幕2</d></i>',
        encoding="utf-8",
    )
    cdir = tmp_path / "clips" / "c1"
    (cdir / "danmaku").mkdir(parents=True)
    (cdir / "danmaku" / "session.json").write_text("{corrupt", encoding="utf-8")
    st_path = tmp_path / "state" / "c1.json"
    st_path.parent.mkdir(parents=True)
    st_path.write_text(
        json.dumps({"schema": state.SCHEMA, "clip": {"cid": "c1"}, "session": {"recording_date": date, "participants": [["李豆沙"]], "speaker_mode": "uniform_host"}, "steps": {}}),
        encoding="utf-8",
    )
    st = state.ClipState.load(st_path)
    ctx = runner.Ctx(state=st, session=st.data["session"], clip_dir=cdir, remote_dir="r", adapters=SimpleNamespace(cpa=None, remote=None, lookup=None))  # type: ignore[arg-type]
    title, chat, nonempty = collab_guests.day_xml_context(ctx, date)
    assert title == "标题A"
    assert chat == ["弹幕1", "弹幕2"]
    assert nonempty is True


def test_r2_p0_1_discover_label_segment_draws_preserves_open_collab_and_strips_solo(tmp_path: Path) -> None:
    """R2 P0-1 / I2 & R5 & P9 & J2: real discover_select.label_segment_draws -> core_draws.label -> seat_day
    chain must propagate is_multi_state so open-set collabs (peer_guests=(), is_multi_state=True) neither
    receive the solo ban prompt nor get collab wiped from recall.json, while solo/callin still strips collab."""
    from src.autoslice.manual_lane import discover_select as ds

    seg_name = "room_20261229-20-00-00"
    seg_dir = tmp_path / "discover" / "2026-12-29" / seg_name
    seg_dir.mkdir(parents=True)
    (seg_dir / "bcut.srt").write_text(
        "1\n00:00:01,000 --> 00:00:05,000\n大家好今天一起交换礼物\n\n"
        "2\n00:00:06,000 --> 00:00:10,000\n哈哈这个礼物太离谱了\n",
        encoding="utf-8",
    )
    prepared: Any = {
        "date": "2026-12-29",
        "segment": seg_name,
        "path": f"/remote/{seg_name}.flv",
        "size": 1000,
        "mtime": 100,
        "directory": str(seg_dir),
        "source_fp": "fp1",
        "srt_sha256": "srt1",
        "xml": {"exists": True, "sha256": "xml1"},
    }
    entry_raw: dict[str, Any] = {
        "cid": "c_open",
        "candidate_id": "c_open",
        "source": {
            "date": "2026-12-29",
            "name": seg_name,
            "path": f"/remote/{seg_name}.flv",
            "size": 1000,
            "mtime": 100,
            "directory": str(seg_dir),
        },
        "kind": "talk",
        "start_ms": 1000,
        "end_ms": 65000,
        "confidence": 0.95,
        "hook": "交换礼物翻车",
        "selection_scorecard": {
            "schema_version": "lidousha-selection-scorecard.v1",
            "status": "VALID",
            "tier": 1,
            "requested_tier": 1,
            "tier_basis": "generic_event",
            "tier_reason": "窗内完整交代起因与笑点。",
            "tier_evidence_cues": [1, 2],
            "dimensions": {
                "lidousha_centrality": 3,
                "stance_intensity": 2,
                "audience_salience": 2,
                "relationship_interaction": 3,
                "persona_reversal": 3,
                "comedic_payoff": 3,
                "self_contained": 4,
            },
            "weights": {
                "lidousha_centrality": 25,
                "stance_intensity": 20,
                "audience_salience": 15,
                "relationship_interaction": 15,
                "persona_reversal": 10,
                "comedic_payoff": 10,
                "self_contained": 5,
            },
            "raw_score": 67.5,
            "uncertainty_penalty": 0.0,
            "fatigue_penalty": 0.0,
            "effective_score": 67.5,
            "reason_codes": [],
            "candidate_quality": {
                "schema_version": "candidate-selection-quality.v1",
                "watchability": "STRONG",
                "differentiation": "DISTINCTIVE",
                "production_disposition": "PRODUCTION",
                "reason": "完整事件成立。",
                "evidence_cues": [1, 2],
            },
            "admission_policy": "selection-scorecard-admission.v4",
            "start_cue": 1,
            "end_cue": 2,
        },
        "cue_ids": ["1", "2"],
        "text": "大家好今天一起交换礼物\n哈哈这个礼物太离谱了",
    }
    recall_doc = {
        "schema": ds.RECALL_SCHEMA,
        "inputs": {"source_fp": "fp1", "xml_sha256": "xml1", "srt_sha256": "srt1"},
        "source": entry_raw["source"],
        "input_pool": [entry_raw],
        "base_candidate_ids": ["c_open"],
        "diagnostics": {},
    }
    (seg_dir / "recall.json").write_text(json.dumps(recall_doc, ensure_ascii=False), encoding="utf-8")

    prompts_seen: list[str] = []

    def fake_ask(prompt_text: str, accepts: Any = None) -> str:
        prompts_seen.append(prompt_text)
        ans = {
            "labels": [
                {
                    "id": "c_open",
                    "draws": ["collab"],
                    "why": "同场交换礼物互动",
                    "story": "person",
                    "role": "party",
                    "pin": 1,
                    "her_line": "大家好今天一起交换礼物",
                    "understood": True,
                    "missing": "",
                    "peaks": [{"cue": 2, "quote": "哈哈这个礼物太离谱了", "who": "李豆沙", "why": "笑点"}],
                }
            ]
        }
        if accepts is not None:
            assert accepts(ans) == ""
        return json.dumps(ans, ensure_ascii=False)

    # 1. Open-set collab: peer_guests=(), is_multi_state=True
    entries = ds.label_segment_draws(prepared, seg_dir, fake_ask, peer_guests=(), is_multi_state=True)
    assert prompts_seen, "expected initial labelling call"
    assert all("严禁标 collab" not in p for p in prompts_seen)
    assert entries[0]["core_draws"]["draws"] == ["collab"]
    assert entries[0]["core_draws"]["is_multi_state"] is True
    persisted = json.loads((seg_dir / "recall.json").read_text(encoding="utf-8"))
    assert persisted["input_pool"][0]["core_draws"]["draws"] == ["collab"]

    # Idempotent re-entry with same open-set flags makes 0 extra calls
    calls_before = len(prompts_seen)
    entries2 = ds.label_segment_draws(prepared, seg_dir, fake_ask, peer_guests=(), is_multi_state=True)
    assert len(prompts_seen) == calls_before
    assert entries2[0]["core_draws"]["draws"] == ["collab"]

    # seat_day seats the open-set collab entry as MUST_CUT
    seating = ds.seat_day("2026-12-29", entries2, [], peer_guests=(), is_multi_state=True)
    assert [e["candidate_id"] for e in seating.seated] == ["c_open"]
    assert seating.seated[0].get("seat_reason") == ds.MUST_CUT

    # 2. Switching to solo/callin (peer_guests=(), is_multi_state=False) triggers re-label & strips collab
    solo_entries = ds.label_segment_draws(prepared, seg_dir, fake_ask, peer_guests=(), is_multi_state=False)
    assert len(prompts_seen) > calls_before
    assert "严禁标 collab" in prompts_seen[-1]
    assert "collab" not in solo_entries[0]["core_draws"]["draws"]
    assert solo_entries[0]["core_draws"]["is_multi_state"] is False
    seating_solo = ds.seat_day("2026-12-29", solo_entries, [], peer_guests=(), is_multi_state=False)
    assert seating_solo.seated == []
    assert seating_solo.rejected[0]["reason"] == ds.BELOW_MIN_CONTENT


def test_r2_p0_2_dual_entry_degraded_heal_step4_vp_and_open_state_rewind(tmp_path: Path) -> None:
    """R2 P0-2 / P1 & H^(2) & H^(4) & cross-stage consistency:
    (a) estimate_day_session self-healing degraded cache with stale clips matches cold start (AUDIO_UNOBSERVED -> OPEN);
    (b) Step 4 _day_record/_chat_record scans discover segment voiceprints and does not count pre-speaker.srt clip
        as AUDIO_SOLO_OBSERVED;
    (c) late flip of open-set collab_multi_state is caught by lacking(), step10_check.guests_current(), and step6 rewind.
    """
    from src.autoslice.manual_lane import runner, state, step10_check, step6_title

    known = {"安晚awa": ["安晚awa", "安晚"], "礼墨Sumi": ["礼墨Sumi", "礼墨"]}
    dummy: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    date = "2026-12-29"
    chat = ["二叔太搞笑了"] * 8 + ["北老师笑死"] * 8 + ["线下同框"] * 4

    # (a) Cold start vs degraded cache containing legacy & degraded-era clips (no segment VP)
    results_a: list[tuple[str, bool, str]] = []
    for mode in ("cold", "degraded_with_clips"):
        tdir = tmp_path / f"a_{mode}"
        seg = tdir / "discover" / date / "seg1"
        seg.mkdir(parents=True)
        body = "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">{t}</d>' for i, t in enumerate(chat))
        (seg / "source.xml").write_text(
            f'<?xml version="1.0" encoding="utf-8"?><i><BililiveRecorderRecordInfo title="跨年礼物交换！" />{body}</i>',
            encoding="utf-8",
        )
        if mode == "degraded_with_clips":
            cache = tdir / collab_guests.CACHE.format(date=date)
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(
                json.dumps({
                    "date": date,
                    "candidates": {"安晚awa": 0},
                    "dynamics": {"room_title": "", "linked": {}},
                    "guests": [],
                    "clips": {
                        "old_legacy": {"voice": {}, "subtitles": {}, "peers": {}, "paths": []},
                        "old_deg_solo": {"voice": {}, "subtitles": {}, "peers": {}, "paths": [], "live_multi_speech": False},
                    },
                }, ensure_ascii=False),
                encoding="utf-8",
            )
        with (
            patch.object(collab_guests, "streamers", return_value=known),
            patch.object(collab_guests, "all_person_surfaces", return_value=[]),
        ):
            discover_guests.estimate_day_session(
                tdir, date, [seg], dummy,
                dynamics_reader=lambda _m: ({}, []),
                judge_asker=lambda _p: json.dumps({"in_call": [], "not_in_call": []}),
            )
        rec = json.loads((tdir / collab_guests.CACHE.format(date=date)).read_text(encoding="utf-8"))
        reloaded = collab_guests._read_record(tdir, tdir / collab_guests.CACHE.format(date=date))
        assert reloaded["interaction_regime"] == rec["interaction_regime"]
        results_a.append((rec["interaction_regime"], bool(rec["is_multi_state"]), rec["regime_signals"]["audio_support"]))
    assert results_a[0] == results_a[1] == ("COLLEAGUE_COLLAB_OPEN", True, AudioSupportState.AUDIO_UNOBSERVED.value)

    # (b) Step 4 direct entry (H^(4) discover CPA fallback) scans segment voiceprints & ignores pre-speaker.srt clip
    tdir_b = tmp_path / "b_step4_vp"
    seg_b = tdir_b / "discover" / date / "seg1"
    (seg_b / "voiceprint").mkdir(parents=True)
    body_b = "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">{t}</d>' for i, t in enumerate(["礼墨哈哈"] * 8))
    (seg_b / "source.xml").write_text(
        f'<?xml version="1.0" encoding="utf-8"?><i><BililiveRecorderRecordInfo title="跨年礼物交换！" />{body_b}</i>',
        encoding="utf-8",
    )
    preds_b = {
        "predictions": [
            *[{"id": f"h{i}", "ok": True, "probs": {"李豆沙": 0.95, "礼墨Sumi": 0.03, "安晚awa": 0.02}} for i in range(760)],
            *[{"id": f"g{i}", "ok": True, "probs": {"李豆沙": 0.05, "礼墨Sumi": 0.92, "安晚awa": 0.03}} for i in range(40)],
        ]
    }
    (seg_b / "voiceprint" / "pred.json").write_text(json.dumps(preds_b), encoding="utf-8")
    cdir_b = tdir_b / "clips" / "c1"
    (cdir_b / "subs").mkdir(parents=True)
    (cdir_b / "subs" / "final.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\n你好\n", encoding="utf-8")
    st_path_b = tdir_b / "state" / "c1.json"
    st_path_b.parent.mkdir(parents=True)
    st_path_b.write_text(
        json.dumps({
            "schema": state.SCHEMA,
            "clip": {"cid": "c1", "status": "ACTIVE"},
            "session": {"recording_date": date, "participants": [["李豆沙"]], "speaker_mode": "uniform_host"},
            "steps": {},
        }),
        encoding="utf-8",
    )
    st_b = state.ClipState.load(st_path_b)
    ctx_b = runner.Ctx(state=st_b, session=st_b.data["session"], clip_dir=cdir_b, remote_dir="r", adapters=dummy)
    with (
        patch.object(collab_guests, "streamers", return_value=known),
        patch.object(collab_guests, "all_person_surfaces", return_value=[]),
        patch.object(collab_guests, "accounts", return_value={}),
        patch.object(collab_guests, "read_dynamics", return_value=({}, [])),
    ):
        changed_b = collab_guests.name_guests(
            ctx_b, lambda _cid, _p: {"in_call": [{"name": "礼墨Sumi", "quotes": ["礼墨哈哈"]}], "not_in_call": []}, heard=True,
        )
    assert changed_b == ["礼墨Sumi"]
    rec_b = json.loads((tdir_b / collab_guests.CACHE.format(date=date)).read_text(encoding="utf-8"))
    assert rec_b["guests"] == ["礼墨Sumi"]
    assert rec_b["clips"]["c1"]["speaker_observed"] is False

    # (c) Late open-set collab_multi_state flip is detected by lacking(), step10_check, and step6 rewind
    tdir_c = tmp_path / "c_open_flip"
    cache_c = tdir_c / collab_guests.CACHE.format(date=date)
    cache_c.parent.mkdir(parents=True, exist_ok=True)
    cache_c.write_text(
        json.dumps({
            "date": date,
            "xml_ingested": True,
            "candidates": {},
            "dynamics": {"room_title": "跨年礼物交换！", "linked": {}},
            "chat_guests": [],
            "confirmed": {},
            "guests": [],
            "clips": {"c1": {"voice": {}, "subtitles": {}, "peers": {}, "paths": [], "live_multi_speech": True, "speaker_observed": True}},
            "regime_signals": {"title_collab_cue": True, "title_callin_cue": False, "chat_callin_hits": 0, "chat_group_peer_hits": 10},
            "interaction_regime": "COLLEAGUE_COLLAB_OPEN",
            "is_multi_state": True,
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    cdir_c = tdir_c / "clips" / "c1"
    (cdir_c / "subs").mkdir(parents=True)
    (cdir_c / "subs" / "final.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\n你好\n", encoding="utf-8")
    (cdir_c / "speaker").mkdir(parents=True)
    (cdir_c / "speaker" / "decision.json").write_text(json.dumps({"mode": "guests_heard_v8"}), encoding="utf-8")
    st_path_c = tdir_c / "state" / "c1.json"
    st_path_c.parent.mkdir(parents=True)
    st_path_c.write_text(
        json.dumps({
            "schema": state.SCHEMA,
            "clip": {"cid": "c1", "status": "ACTIVE"},
            "session": {
                "recording_date": date,
                "participants": [["李豆沙"]],
                "speaker_mode": "uniform_host",
                "collab_multi_state": False,
                "guest_evidence": {"source": "collab_guests", "record": cache_c.name, "guests": [], "is_multi_state": False},
            },
            "steps": {},
        }),
        encoding="utf-8",
    )
    st_c = state.ClipState.load(st_path_c)
    ctx_c = runner.Ctx(state=st_c, session=st_c.data["session"], clip_dir=cdir_c, remote_dir="r", adapters=dummy)
    assert collab_guests.lacking(ctx_c) == [collab_guests.MULTI_STATE_CHANGED]
    with pytest.raises(step10_check.Stop) as exc_info:
        step10_check.guests_current(ctx_c)
    assert exc_info.value.reason == step10_check.GUESTS_BEHIND

    # step6_title_cover rewinds to speaker when _name_guests flips collab_multi_state False -> True
    def _flip_multi(ctx_arg: Any) -> tuple[list[str], list[Any]]:
        ctx_arg.session["collab_multi_state"] = True
        ctx_arg.session["guest_evidence"]["is_multi_state"] = True
        return [], []

    with patch.object(step6_title, "_name_guests", side_effect=_flip_multi):
        out_s6 = step6_title.step6_title_cover(ctx_c)
    assert out_s6.ok is True
    assert out_s6.rewind == step6_title.REWIND_SPEAKER


def test_r2_p0_3_solo_recap_and_masked_danmaku_exclusions_block_paid_audio_gate(tmp_path: Path) -> None:
    """R2 P0-3 / R2 & P8 & P9: solo comic-expo recap (without explicit '单人' word) + danmaku containing
    title_collab_exclusions ('线下漫展') + 2.5% non-host voiceprint chunks must remain SOLO and block paid audio AI,
    while preserving CE-B2 explicit co-present collab titles containing recap words."""
    known = {"安晚awa": ["安晚awa", "安晚"], "礼墨Sumi": ["礼墨Sumi", "礼墨"]}
    dummy: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    date = "2026-12-29"
    preds = {
        "predictions": [
            *[{"id": f"h{i}", "ok": True, "probs": {"李豆沙": 0.94, "安晚awa": 0.03, "礼墨Sumi": 0.03}} for i in range(780)],
            *[{"id": f"n{i}", "ok": True, "probs": {"李豆沙": 0.25, "安晚awa": 0.40, "礼墨Sumi": 0.35}} for i in range(20)],
        ]
    }
    entry: dict[str, Any] = {"core_draws": {"draws": ["collab"], "story": "person", "role": "party"}}

    assert collab_guests._title_blocks_open_live_audio("【线下漫展感想】今天去逛漫展啦") is True
    assert collab_guests._title_blocks_open_live_audio("【线下圆桌】2026年终总结茶话会！") is False

    for tag, title in (
        ("comic_expo_recap_no_solo_word", "【线下漫展感想】今天去逛漫展啦"),
        ("neutral_title_masked_danmaku", "今天逛完回来啦"),
    ):
        tdir = tmp_path / tag
        seg = tdir / "discover" / date / "seg1"
        (seg / "voiceprint").mkdir(parents=True)
        body = "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">线下漫展好玩吗</d>' for i in range(5))
        (seg / "source.xml").write_text(
            f'<?xml version="1.0" encoding="utf-8"?><i><BililiveRecorderRecordInfo title="{title}" />{body}</i>',
            encoding="utf-8",
        )
        (seg / "voiceprint" / "pred.json").write_text(json.dumps(preds), encoding="utf-8")
        with (
            patch.object(collab_guests, "streamers", return_value=known),
            patch.object(collab_guests, "all_person_surfaces", return_value=[]),
        ):
            sess, _ = discover_guests.estimate_day_session(
                tdir, date, [seg], dummy,
                dynamics_reader=lambda _m: ({}, []),
                judge_asker=lambda _p: json.dumps({"in_call": [], "not_in_call": []}),
            )
        rec = json.loads((tdir / collab_guests.CACHE.format(date=date)).read_text(encoding="utf-8"))
        assert rec["regime_signals"]["chat_group_peer_hits"] == 0
        assert rec["interaction_regime"] == "SOLO"
        assert rec["is_multi_state"] is False
        assert core_draws.must_cut(entry, peer_guests=(), is_multi_state=sess.collab_multi_state) == []
        _assert_solo_and_paid_blocked(tdir, "c1", sess.as_session_block())


def test_ce_r2_1_j2_open_collab_preserves_multi_state_across_step6_behind_and_step4_cleanup(tmp_path: Path) -> None:
    """CE-R2-1 / P1 & P2 & J2: J2 open-set collab (has_seg_vp=False) must stay COLLEAGUE_COLLAB_OPEN
    when a clip has 1-2 live [连线] lines or OOD chunks in Step 6, or 0 [连线] monologue in behind();
    and step4_speaker unlinks stale speaker/speaker.srt on entry."""
    from src.autoslice.manual_lane import runner, state, step4_speaker, step_io

    date = "2026-12-30"
    seg = tmp_path / "discover" / date / "seg1"
    seg.mkdir(parents=True)
    chat = ["二叔讲规则"] * 10 + ["北老师也在"] * 8
    body = "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">{t}</d>' for i, t in enumerate(chat))
    (seg / "source.xml").write_text(
        f'<?xml version="1.0" encoding="utf-8"?><i><BililiveRecorderRecordInfo title="线下跨年茶话会！" />{body}</i>',
        encoding="utf-8",
    )
    known = {"安晚awa": ["安晚awa", "安晚"], "礼墨Sumi": ["礼墨Sumi", "礼墨"]}
    dummy: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    with (
        patch.object(collab_guests, "streamers", return_value=known),
        patch.object(collab_guests, "all_person_surfaces", return_value=[]),
    ):
        scfg, _ = discover_guests.estimate_day_session(
            tmp_path, date, [seg], dummy,
            dynamics_reader=lambda _m: ({"李豆沙": []}, []),
            judge_asker=lambda _p: json.dumps({"in_call": [], "not_in_call": []}),
        )
    sess = scfg.as_session_block()
    assert step_io.linked_session(sess) is True

    # (a) Monologue clip in behind() must NOT downgrade the whole day to AUDIO_SOLO_OBSERVED / SOLO
    st_mono = tmp_path / "state" / "c_mono.json"
    st_mono.parent.mkdir(parents=True, exist_ok=True)
    st_mono.write_text(json.dumps({"schema": state.SCHEMA, "clip": {"cid": "c_mono", "status": "ACTIVE"}, "session": dict(sess), "steps": {}}), encoding="utf-8")
    c_mono = tmp_path / "clips" / "c_mono"
    (c_mono / "subs").mkdir(parents=True)
    (c_mono / "speaker").mkdir(parents=True)
    (c_mono / "subs" / "final.srt").write_text("1\n00:00:00,000 --> 00:00:05,000\n我先讲个段子\n", encoding="utf-8")
    (c_mono / "speaker" / "speaker.srt").write_text("1\n00:00:00,000 --> 00:00:05,000\n[李豆沙] 我先讲个段子\n", encoding="utf-8")
    ctx_mono = runner.Ctx(state=state.ClipState.load(st_mono), session=state.ClipState.load(st_mono).data["session"], clip_dir=c_mono, remote_dir="r", adapters=dummy)
    with (
        patch.object(collab_guests, "streamers", return_value=known),
        patch.object(collab_guests, "all_person_surfaces", return_value=[]),
    ):
        assert collab_guests.behind(ctx_mono) == []
    rec_after_mono = json.loads((tmp_path / collab_guests.CACHE.format(date=date)).read_text(encoding="utf-8"))
    assert rec_after_mono["interaction_regime"] == "COLLEAGUE_COLLAB_OPEN"
    assert rec_after_mono["clips"]["c_mono"]["speaker_observed"] is False

    # (b) Short 2-line [连线] exchange + OOD chunks upgrades to AUDIO_MULTI_OBSERVED and keeps linked_session=True
    st_short = tmp_path / "state" / "c_short.json"
    st_short.write_text(json.dumps({"schema": state.SCHEMA, "clip": {"cid": "c_short", "status": "ACTIVE"}, "session": dict(sess), "steps": {}}), encoding="utf-8")
    c_short = tmp_path / "clips" / "c_short"
    (c_short / "subs").mkdir(parents=True)
    (c_short / "speaker").mkdir(parents=True)
    (c_short / "subs" / "final.srt").write_text("1\n00:00:00,000 --> 00:00:04,000\n规则是什么\n\n2\n00:00:04,000 --> 00:00:09,000\n先抽签\n", encoding="utf-8")
    (c_short / "speaker" / "speaker.srt").write_text("1\n00:00:00,000 --> 00:00:04,000\n[李豆沙] 规则是什么\n\n2\n00:00:04,000 --> 00:00:09,000\n[连线] 先抽签\n", encoding="utf-8")
    st_s_obj = state.ClipState.load(st_short)
    ctx_short = runner.Ctx(state=st_s_obj, session=st_s_obj.data["session"], clip_dir=c_short, remote_dir="r", adapters=dummy)
    with (
        patch.object(collab_guests, "streamers", return_value=known),
        patch.object(collab_guests, "all_person_surfaces", return_value=[]),
        patch.object(collab_guests, "read_dynamics", return_value=({"李豆沙": []}, [])),
    ):
        collab_guests.name_guests(ctx_short, lambda _cid, _p: {"in_call": [], "not_in_call": []})
    assert step_io.linked_session(ctx_short.session) is True
    rec_after_short = json.loads((tmp_path / collab_guests.CACHE.format(date=date)).read_text(encoding="utf-8"))
    assert rec_after_short["regime_signals"]["audio_support"] == AudioSupportState.AUDIO_MULTI_OBSERVED.value

    # (c) step4_speaker unlinks stale speaker/speaker.srt before invoking _step4_labels
    stale_seen: dict[str, bool] = {}

    def _fake_labels(c: Any) -> Any:
        stale_seen["exists"] = (c.clip_dir / "speaker/speaker.srt").exists()
        return runner.StepOutcome(False, reason="STOP", note="probe")

    with patch.object(step4_speaker, "_step4_labels", side_effect=_fake_labels):
        step4_speaker.step4_speaker(ctx_mono)
    assert stale_seen["exists"] is False


def test_ce_r2_2_live_callin_presence_zeroes_voice_subtitles_and_blocks_paid_audio(tmp_path: Path) -> None:
    """CE-R2-2 & P0-R2-1 / R2 & P3 & P8:
    (a) Stage-conditioned `presence.json` LIVE_CALLIN (without explicit `decision.json` call-in tag) MUST NOT
        feed back upstream into `collab_guests._is_callin_clip` (breaks P0-R2-1 circular causality deadlock);
    (b) Explicit `decision.json` (`other_voice_kind="callin"` / `regime="VIEWER_CALLIN"`) still marks
        `is_callin=True`, zeroes voice/subtitles, yields `VIEWER_CALLIN`, and blocks paid audio AI;
    (c) On the non-collab low-callin chat scenario (`chat_callin=3` + `期待下次联动呀`), temporal-displacement
        filtering + P3 non-voice veto still keeps the day out of `COLLEAGUE_COLLAB_OPEN` (`linked_session=False`)
        and blocks paid Single-VOD audio AI."""
    from src.autoslice.manual_lane import runner, state, step_io

    # Negative controls on _is_callin_clip (presence.json alone is stage-conditioned, never upstream call-in truth)
    c_min = tmp_path / "c_minimal"
    (c_min / "speaker").mkdir(parents=True)
    (c_min / "speaker" / "presence.json").write_text(json.dumps({"verdict": "OTHERS_PRESENT"}), encoding="utf-8")
    assert collab_guests._is_callin_clip(c_min) is False

    c_linked = tmp_path / "c_linked"
    (c_linked / "speaker").mkdir(parents=True)
    (c_linked / "speaker" / "presence.json").write_text(
        json.dumps({"verdict": "OTHERS_PRESENT", "regime": "LINKED_COLLAB", "segments": [{"start_s": 0.0, "end_s": 10.0, "regime": "LIVE_CALLIN"}]}),
        encoding="utf-8",
    )
    assert collab_guests._is_callin_clip(c_linked) is False

    c_pres_only = tmp_path / "c_presence_only"
    (c_pres_only / "speaker").mkdir(parents=True)
    (c_pres_only / "speaker" / "presence.json").write_text(
        json.dumps({"verdict": "OTHERS_PRESENT", "regime": "LIVE_CALLIN", "segments": [{"start_s": 0.0, "end_s": 10.0, "regime": "LIVE_CALLIN"}]}),
        encoding="utf-8",
    )
    assert collab_guests._is_callin_clip(c_pres_only) is False

    c_explicit = tmp_path / "c_explicit_callin"
    (c_explicit / "speaker").mkdir(parents=True)
    (c_explicit / "speaker" / "decision.json").write_text(json.dumps({"mode": "guests_heard_v8", "other_voice_kind": "callin"}), encoding="utf-8")
    assert collab_guests._is_callin_clip(c_explicit) is True

    # End-to-end: low-callin chat with future wish ("期待下次联动呀") + bare LIVE_CALLIN presence stays non-collab and blocks paid audio
    tdir = tmp_path / "callin_day"
    date = "2026-12-26"
    seg = tdir / "discover" / date / "seg1"
    seg.mkdir(parents=True)
    chat = ["今天连麦麦炸了"] * 3 + ["陈老师画的新衣太好看了"] * 3 + ["期待下次联动呀"] * 2
    body = "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">{t}</d>' for i, t in enumerate(chat))
    (seg / "source.xml").write_text(
        f'<?xml version="1.0" encoding="utf-8"?><i><BililiveRecorderRecordInfo title="周六随机聊天" />{body}</i>',
        encoding="utf-8",
    )
    known = {"安晚awa": ["安晚awa", "安晚"], "礼墨Sumi": ["礼墨Sumi", "礼墨"]}
    dummy: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    with (
        patch.object(collab_guests, "streamers", return_value=known),
        patch.object(collab_guests, "all_person_surfaces", return_value=[]),
    ):
        scfg, _ = discover_guests.estimate_day_session(
            tdir, date, [seg], dummy,
            dynamics_reader=lambda _m: ({"李豆沙": []}, []),
            judge_asker=lambda _p: json.dumps({"in_call": [], "not_in_call": []}),
        )
    st_path = tdir / "state" / "c_callin.json"
    st_path.parent.mkdir(parents=True)
    st_path.write_text(json.dumps({"schema": state.SCHEMA, "clip": {"cid": "c_callin", "status": "ACTIVE"}, "session": scfg.as_session_block(), "steps": {}}), encoding="utf-8")
    cdir = tdir / "clips" / "c_callin"
    (cdir / "subs").mkdir(parents=True)
    (cdir / "speaker").mkdir(parents=True)
    (cdir / "subs" / "final.srt").write_text("1\n00:00:01,000 --> 00:00:03,000\n你好\n\n2\n00:00:03,000 --> 00:00:05,000\n主播好\n", encoding="utf-8")
    (cdir / "speaker" / "speaker.srt").write_text("1\n00:00:01,000 --> 00:00:03,000\n[李豆沙] 你好\n\n2\n00:00:03,000 --> 00:00:05,000\n[连线] 主播好\n", encoding="utf-8")
    (cdir / "speaker" / "decision.json").write_text(json.dumps({"mode": "guests_heard_v8"}), encoding="utf-8")
    (cdir / "speaker" / "presence.json").write_text(
        json.dumps({"verdict": "OTHERS_PRESENT", "regime": "LIVE_CALLIN", "segments": [{"start_s": 0.0, "end_s": 10.0, "regime": "LIVE_CALLIN"}]}),
        encoding="utf-8",
    )
    preds = [
        *[{"id": f"h{i}", "ok": True, "probs": {"李豆沙": 0.94, "礼墨Sumi": 0.03, "安晚awa": 0.03}} for i in range(20)],
        *[{"id": f"g{i}", "ok": True, "probs": {"李豆沙": 0.03, "礼墨Sumi": 0.94, "安晚awa": 0.03}} for i in range(10)],
    ]
    (cdir / "speaker" / "chunks-pred.json").write_text(json.dumps({"predictions": preds}), encoding="utf-8")
    st_obj = state.ClipState.load(st_path)
    ctx = runner.Ctx(state=st_obj, session=st_obj.data["session"], clip_dir=cdir, remote_dir="r", adapters=dummy)
    with (
        patch.object(collab_guests, "streamers", return_value=known),
        patch.object(collab_guests, "all_person_surfaces", return_value=[]),
        patch.object(collab_guests, "read_dynamics", return_value=({"李豆沙": []}, [])),
    ):
        collab_guests.name_guests(ctx, lambda _cid, _p: {"in_call": [], "not_in_call": []})
    rec = json.loads((tdir / collab_guests.CACHE.format(date=date)).read_text(encoding="utf-8"))
    assert rec["regime_signals"]["chat_group_peer_hits"] == 3
    assert rec["guests"] == []
    assert rec["is_multi_state"] is False
    assert rec["interaction_regime"] in ("SOLO", "VIEWER_CALLIN")
    assert step_io.linked_session(ctx.session) is False
    (cdir / "speaker" / "presence.json").unlink()
    _assert_solo_and_paid_blocked(tdir, "c_callin", ctx.session)

    # Explicit decision.json call-in tag zeroes voice/subtitles and forces VIEWER_CALLIN
    (cdir / "speaker" / "decision.json").write_text(json.dumps({"mode": "guests_heard_v8", "other_voice_kind": "callin"}), encoding="utf-8")
    with (
        patch.object(collab_guests, "streamers", return_value=known),
        patch.object(collab_guests, "all_person_surfaces", return_value=[]),
        patch.object(collab_guests, "read_dynamics", return_value=({"李豆沙": []}, [])),
    ):
        collab_guests.name_guests(ctx, lambda _cid, _p: {"in_call": [], "not_in_call": []})
    rec_exp = json.loads((tdir / collab_guests.CACHE.format(date=date)).read_text(encoding="utf-8"))
    assert rec_exp["clips"]["c_callin"]["is_callin"] is True
    assert rec_exp["clips"]["c_callin"]["voice"].get("礼墨Sumi", 0) == 0
    assert rec_exp["interaction_regime"] == "VIEWER_CALLIN"
    assert step_io.linked_session(ctx.session) is False


def test_ce_r2_3_step6_legacy_named_collab_does_not_spuriously_rewind(tmp_path: Path) -> None:
    """CE-R2-3 / R1 & J6: legacy named-collab clips without top-level collab_multi_state must not rewind Step 4."""
    from src.autoslice.manual_lane import runner, state, step6_title

    date = "2026-11-23"
    cache = tmp_path / collab_guests.CACHE.format(date=date)
    cache.parent.mkdir(parents=True)
    cache.write_text(
        json.dumps(
            {
                "date": date, "xml_ingested": True, "candidates": {"礼墨Sumi": 12},
                "dynamics": {"room_title": "？！女大矿工？！", "host": [], "accounts": {}, "linked": {"礼墨Sumi": ["矿工"]}, "unread": []},
                "chat_guests": ["礼墨Sumi"],
                "confirmed": {"礼墨Sumi": {"by": ["chat", "linked"], "at": "2026-11-23T12:00:00Z", "clip": "discover"}},
                "guests": ["礼墨Sumi"], "clips": {}, "routes": {"礼墨Sumi": {"chat": True, "linked": ["矿工"], "voice": 0, "subtitles": [0, 0], "peers": [], "routes": ["linked"]}},
                "shared_path": [], "interaction_regime": "COLLEAGUE_COLLAB_NAMED", "is_multi_state": True,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    legacy_sess = {
        "recording_date": date, "speaker_mode": "uniform_host", "participants": [["李豆沙"], ["礼墨Sumi"]],
        "own_uploader_mids": [], "guest_evidence": {"source": "collab_guests", "record": cache.name, "guests": ["礼墨Sumi"], "by": {"礼墨Sumi": ["chat", "linked"]}},
    }
    st_path = tmp_path / "state" / "c_legacy.json"
    st_path.parent.mkdir(parents=True)
    st_path.write_text(json.dumps({"schema": state.SCHEMA, "clip": {"cid": "c_legacy", "status": "ACTIVE"}, "session": legacy_sess, "steps": {}}), encoding="utf-8")
    cdir = tmp_path / "clips" / "c_legacy"
    (cdir / "subs").mkdir(parents=True)
    (cdir / "speaker").mkdir(parents=True)
    (cdir / "subs" / "final.srt").write_text("1\n00:00:01,000 --> 00:00:03,000\n快挖矿\n", encoding="utf-8")
    (cdir / "speaker" / "speaker.srt").write_text("1\n00:00:01,000 --> 00:00:03,000\n[连线] 快挖矿\n", encoding="utf-8")
    (cdir / "speaker" / "decision.json").write_text(json.dumps({"mode": "linked_v8"}), encoding="utf-8")
    st_obj = state.ClipState.load(st_path)
    ctx = runner.Ctx(state=st_obj, session=st_obj.data["session"], clip_dir=cdir, remote_dir="r", adapters=SimpleNamespace(cpa=None, remote=None, lookup=None))
    sentinel = runner.StepOutcome(True, note="OK")
    with (
        patch.object(collab_guests, "streamers", return_value={"礼墨Sumi": ["礼墨Sumi", "礼墨"]}),
        patch.object(collab_guests, "all_person_surfaces", return_value=[]),
        patch.object(step6_title, "_identify_guests", return_value=({}, [])),
        patch.object(step6_title.cover_import, "imported_cover", return_value=None),
        patch.object(step6_title, "cover_batch_lock"),
        patch.object(step6_title.cover_layout_feedback, "prepare", return_value={}),
        patch.object(step6_title.cover_claim, "claim_current"),
        patch.object(step6_title.cover_claim, "recent_styles", return_value=[]),
        patch.object(step6_title.cover_layout_feedback, "current", return_value=True),
        patch.object(step6_title, "pick_title", return_value=sentinel),
    ):
        out = step6_title.step6_title_cover(ctx)
    assert not out.rewind


def test_ce_r2_4_confirmed_solo_and_prelisten_screen_respect_linked_session_on_j2(tmp_path: Path) -> None:
    """CE-R2-4 / R2 & P2 & H5: confirmed_solo and prelisten_screen.prepare must treat J2 open-set collab as non-solo."""
    from typing import cast

    from src.autoslice.manual_lane import prelisten_screen, runner, state, step_io, watch_speaker_display

    j2_sess: dict[str, Any] = {
        "recording_date": "2026-12-30", "speaker_mode": "uniform_host", "participants": [["李豆沙"]],
        "own_uploader_mids": [], "collab_multi_state": True,
        "guest_evidence": {"source": "collab_guests", "record": "collab-guests-2026-12-30.json", "guests": [], "by": {}, "interaction_regime": "COLLEAGUE_COLLAB_OPEN", "is_multi_state": True},
    }
    assert step_io.linked_session(j2_sess) is True
    assert watch_speaker_display.confirmed_solo(cast(Any, j2_sess)) is False

    st_path = tmp_path / "state" / "c_j2.json"
    st_path.parent.mkdir(parents=True)
    st_path.write_text(json.dumps({"schema": state.SCHEMA, "clip": {"cid": "c_j2", "status": "ACTIVE"}, "session": j2_sess, "steps": {}}), encoding="utf-8")
    cdir = tmp_path / "clips" / "c_j2"
    (cdir / "subs").mkdir(parents=True)
    st_obj = state.ClipState.load(st_path)
    ctx = runner.Ctx(state=st_obj, session=st_obj.data["session"], clip_dir=cdir, remote_dir="r", adapters=SimpleNamespace(remote=None))
    cues = [{"id": 1, "start_s": 1.0, "end_s": 3.0, "text": "今天一起交换礼物吧"}]
    res = prelisten_screen.prepare(ctx, cast(Any, cues), cast(Any, cues), cast(Any, {"cid": "c_j2", "source_dir": "s", "source_name": "n", "start_ms": 0, "end_ms": 5000}), 5.0)
    assert res == []
    receipt = json.loads((cdir / prelisten_screen.RECEIPT).read_text(encoding="utf-8"))
    assert receipt["status"] == "not_confirmed_single_participant"


def test_ce_r2_5_discover_not_should_ask_preserves_existing_clip_confirmations_on_heal(tmp_path: Path) -> None:
    """CE-R2-5 / P1: healing a degraded cache via discover when should_ask=False must persist confirmed guests
    from pre-existing clip evidence to disk, eliminating split-brain between cache and session.json."""
    date = "2026-12-28"
    seg = tmp_path / "discover" / date / "seg1"
    seg.mkdir(parents=True)
    chat = ["奈奈收到了娃娃", "奈奈笑死"] + ["二叔讲规则"] * 8
    body = "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">{t}</d>' for i, t in enumerate(chat))
    (seg / "source.xml").write_text(
        f'<?xml version="1.0" encoding="utf-8"?><i><BililiveRecorderRecordInfo title="跨年礼物交换！" />{body}</i>',
        encoding="utf-8",
    )
    cache = tmp_path / collab_guests.CACHE.format(date=date)
    cache.parent.mkdir(parents=True)
    cache.write_text(
        json.dumps(
            {
                "date": date, "candidates": {"奈奈莉娅": 0},
                "dynamics": {"room_title": "", "host": [], "accounts": {}, "linked": {}, "unread": []},
                "chat_guests": [],
                "clips": {
                    "c1": {"voice": {}, "subtitles": {"奈奈莉娅": 2}, "peers": {"BV1jg2FzbEJy": {"title": "【PSP圣诞礼物回】礼豆沙 奈奈", "names": ["奈奈莉娅"]}}, "paths": [], "live_multi_speech": True},
                    "c2": {"voice": {}, "subtitles": {"奈奈莉娅": 2}, "peers": {}, "paths": [], "live_multi_speech": True},
                },
                "confirmed": {}, "routes": {}, "guests": [], "shared_path": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    with (
        patch.object(collab_guests, "streamers", return_value={"奈奈莉娅": ["奈奈莉娅", "奈奈"]}),
        patch.object(collab_guests, "all_person_surfaces", return_value=[]),
    ):
        scfg, _ = discover_guests.estimate_day_session(
            tmp_path, date, [seg], SimpleNamespace(cpa=None, remote=None, lookup=None),
            dynamics_reader=lambda _m: ({"李豆沙": []}, []),
            judge_asker=lambda _p: json.dumps({"in_call": [], "not_in_call": []}),
        )
    disk_rec = json.loads(cache.read_text(encoding="utf-8"))
    assert collab_guests._session_guests(scfg.as_session_block()) == ["奈奈莉娅"]
    assert disk_rec["guests"] == ["奈奈莉娅"] and "奈奈莉娅" in disk_rec["confirmed"]
    assert disk_rec["interaction_regime"] == "COLLEAGUE_COLLAB_NAMED"


def test_ce_r2_6_viewer_callin_suppresses_cpa_deferred_in_step4(tmp_path: Path) -> None:
    """CE-R2-6 / P1: settled VIEWER_CALLIN day with cpa_asked=False must not fire redundant CPA in Step 4."""
    from src.autoslice.manual_lane import runner, state

    date = "2026-12-25"
    seg = tmp_path / "discover" / date / "seg1"
    (seg / "voiceprint").mkdir(parents=True)
    chat = ["连麦麦炸了"] * 8 + ["lmsm"] * 5 + ["礼墨昨天玩过"] * 3
    body = "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">{t}</d>' for i, t in enumerate(chat))
    (seg / "source.xml").write_text(
        f'<?xml version="1.0" encoding="utf-8"?><i><BililiveRecorderRecordInfo title="熊…" />{body}</i>',
        encoding="utf-8",
    )
    preds = [
        *[{"id": f"h{i}", "ok": True, "probs": {"李豆沙": 0.94, "礼墨Sumi": 0.03, "安晚awa": 0.03}} for i in range(974)],
        *[{"id": f"l{i}", "ok": True, "probs": {"李豆沙": 0.03, "礼墨Sumi": 0.94, "安晚awa": 0.03}} for i in range(15)],
        *[{"id": f"a{i}", "ok": True, "probs": {"李豆沙": 0.03, "礼墨Sumi": 0.03, "安晚awa": 0.94}} for i in range(11)],
    ]
    (seg / "voiceprint" / "pred.json").write_text(json.dumps({"predictions": preds}), encoding="utf-8")
    known = {"安晚awa": ["安晚awa", "安晚"], "礼墨Sumi": ["礼墨Sumi", "礼墨", "lmsm"]}
    dummy: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    with (
        patch.object(collab_guests, "streamers", return_value=known),
        patch.object(collab_guests, "all_person_surfaces", return_value=[]),
    ):
        scfg, _ = discover_guests.estimate_day_session(
            tmp_path, date, [seg], dummy,
            dynamics_reader=lambda _m: ({"李豆沙": []}, []),
            judge_asker=lambda _p: json.dumps({"in_call": []}),
        )
    st_path = tmp_path / "state" / "c_1225.json"
    st_path.parent.mkdir(parents=True)
    st_path.write_text(json.dumps({"schema": state.SCHEMA, "clip": {"cid": "c_1225", "status": "ACTIVE"}, "session": scfg.as_session_block(), "steps": {}}), encoding="utf-8")
    cdir = tmp_path / "clips" / "c_1225"
    (cdir / "subs").mkdir(parents=True)
    (cdir / "subs" / "final.srt").write_text("1\n00:00:01,000 --> 00:00:03,000\n你好\n", encoding="utf-8")
    st_obj = state.ClipState.load(st_path)
    ctx = runner.Ctx(state=st_obj, session=st_obj.data["session"], clip_dir=cdir, remote_dir="r", adapters=dummy)
    cpa_calls = 0

    def _ask(_cid: str, _p: str) -> dict[str, Any]:
        nonlocal cpa_calls
        cpa_calls += 1
        return {"in_call": [], "not_in_call": ["礼墨Sumi"]}

    with (
        patch.object(collab_guests, "streamers", return_value=known),
        patch.object(collab_guests, "all_person_surfaces", return_value=[]),
        patch.object(collab_guests, "accounts", return_value={}),
        patch.object(collab_guests, "read_dynamics", return_value=({"李豆沙": []}, [])),
    ):
        collab_guests.name_guests(ctx, _ask, heard=True)
    assert cpa_calls == 0


def test_ce_r2_7_title_collab_exclusions_without_recap_block_open_live_audio_and_paid_gate(tmp_path: Path) -> None:
    """CE-R2-7 / R2 & P8 & P9: title_collab_exclusions solo titles without recap words (【线下漫展】/【动物派对】)
    plus ordinary chat and 2.5% non-host noise must stay SOLO and block paid audio AI, while explicit collab
    cues outside exclusions (【动物派对】四人联动！) remain unblocked."""
    assert collab_guests._title_blocks_open_live_audio("【线下漫展】今天逛完回来随便聊聊") is True
    assert collab_guests._title_blocks_open_live_audio("【动物派对】晚上打两把") is True
    assert collab_guests._title_blocks_open_live_audio("【动物派对】四人联动！") is False
    assert collab_guests._title_has_collab_cue("【动物派对】四人联动！") is True

    known = {"安晚awa": ["安晚awa", "安晚"], "礼墨Sumi": ["礼墨Sumi", "礼墨"]}
    dummy: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    date = "2026-12-29"
    preds = {
        "predictions": [
            *[{"id": f"h{i}", "ok": True, "probs": {"李豆沙": 0.94, "安晚awa": 0.03, "礼墨Sumi": 0.03}} for i in range(780)],
            *[{"id": f"n{i}", "ok": True, "probs": {"李豆沙": 0.25, "安晚awa": 0.40, "礼墨Sumi": 0.35}} for i in range(20)],
        ]
    }
    for tag, title, chat in (
        ("comic_expo", "【线下漫展】今天逛完回来随便聊聊", ["今天漫展线下人多吗"] * 5),
        ("party_game", "【动物派对】晚上打两把", ["陈老师画得真好"] * 3 + ["期待下次联动呀"] * 2),
    ):
        tdir = tmp_path / tag
        seg = tdir / "discover" / date / "seg1"
        (seg / "voiceprint").mkdir(parents=True)
        body = "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">{t}</d>' for i, t in enumerate(chat))
        (seg / "source.xml").write_text(
            f'<?xml version="1.0" encoding="utf-8"?><i><BililiveRecorderRecordInfo title="{title}" />{body}</i>',
            encoding="utf-8",
        )
        (seg / "voiceprint" / "pred.json").write_text(json.dumps(preds), encoding="utf-8")
        with (
            patch.object(collab_guests, "streamers", return_value=known),
            patch.object(collab_guests, "all_person_surfaces", return_value=[]),
        ):
            sess, _ = discover_guests.estimate_day_session(
                tdir, date, [seg], dummy,
                dynamics_reader=lambda _m: ({}, []),
                judge_asker=lambda _p: json.dumps({"in_call": [], "not_in_call": []}),
            )
        rec = json.loads((tdir / collab_guests.CACHE.format(date=date)).read_text(encoding="utf-8"))
        assert rec["interaction_regime"] == "SOLO"
        assert rec["is_multi_state"] is False
        _assert_solo_and_paid_blocked(tdir, "c1", sess.as_session_block())


def test_ce_r2_8_step4_causal_order_preserves_callin_and_solo_barking(tmp_path: Path) -> None:
    """CE-R2-8 (8a/8b/8c) / R2 & P2 & P8: Step 4 unlinks presence.json & speaker.srt before _name_guests();
    raw Step-3 chunks-pred.json must NEVER flip viewer call-ins (clip 1 or clip 2 on settled VIEWER_CALLIN)
    or solo host-barking clips into COLLEAGUE_COLLAB_OPEN + LINKED_COLLAB + paid Single-VOD."""
    import numpy as np
    from src.autoslice.manual_lane import (
        lane_rules,
        presence,
        runner,
        state,
        step4_other_voices as ov,
        step4_single_vod,
        step4_speaker,
        step_io,
    )

    known = {"安晚awa": ["安晚awa", "安晚"], "礼墨Sumi": ["礼墨Sumi", "礼墨"]}
    dummy: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)

    def _fmt_srt(rows: list[tuple[float, float, str]]) -> str:
        blocks = []
        for idx, (s, e, txt) in enumerate(rows, 1):
            sm, ss = divmod(s, 60)
            em, es = divmod(e, 60)
            s_str = f"00:{int(sm):02d}:{int(ss):02d},{int(round((ss - int(ss)) * 1000)):03d}"
            e_str = f"00:{int(em):02d}:{int(es):02d},{int(round((es - int(es)) * 1000)):03d}"
            blocks.append(f"{idx}\n{s_str} --> {e_str}\n{txt}")
        return "\n\n".join(blocks) + "\n"

    def _make_ctx(
        tdir: Path, cid: str, session: dict[str, Any], cues: list[tuple[float, float, str]], preds: list[dict[str, Any]],
        voices_json: dict[str, Any],
    ) -> tuple[runner.Ctx, Path]:
        st_path = tdir / "state" / f"{cid}.json"
        st_path.parent.mkdir(parents=True, exist_ok=True)
        end_ms = int(round(max(e for _, e, _ in cues) * 1000))
        st_path.write_text(
            json.dumps({"schema": state.SCHEMA, "clip": {"cid": cid, "status": "ACTIVE", "start_ms": 0, "end_ms": end_ms}, "session": session, "steps": {}}, ensure_ascii=False),
            encoding="utf-8",
        )
        cdir = tdir / "clips" / cid
        for sub in ("subs", "asr", "speaker", "danmaku"):
            (cdir / sub).mkdir(parents=True, exist_ok=True)
        srt_text = _fmt_srt(cues)
        (cdir / "subs" / "final.srt").write_text(srt_text, encoding="utf-8")
        (cdir / "asr" / "bcut.srt").write_text(srt_text, encoding="utf-8")
        (cdir / "asr" / "jianying.srt").write_text(srt_text, encoding="utf-8")
        (cdir / "subs" / "voices.json").write_text(json.dumps(voices_json, ensure_ascii=False), encoding="utf-8")
        units = [{"id": r["id"], "seg": cid, "s": int(r["_s_ms"]), "e": int(r["_e_ms"]), "lw": int(r["_e_ms"]), "cue": (i % len(cues)) + 1} for i, r in enumerate(preds)]
        (cdir / "speaker" / "chunks-units.json").write_text(json.dumps({"units": units}, ensure_ascii=False), encoding="utf-8")
        clean = [{k: v for k, v in r.items() if not k.startswith("_")} for r in preds]
        (cdir / "speaker" / "chunks-pred.json").write_text(json.dumps({"predictions": clean}, ensure_ascii=False), encoding="utf-8")
        n = len(preds)
        emb = np.array([[1.0, 0.0, 0.0, 0.0] if float(r["probs"].get("李豆沙", 0.0)) >= 0.5 else [0.0, 1.0, 0.0, 0.0] for r in preds], dtype=np.float64)
        np.savez(
            cdir / "speaker" / "chunks-raw_features.npz",
            emb=emb, voice=np.full(n, 0.9, dtype=np.float64), bre=np.full(n, 0.1, dtype=np.float64),
            ok=np.ones(n, dtype=bool), single_vod_json=np.array(json.dumps({"schema": "test"})),
        )
        st_obj = state.ClipState.load(st_path)
        return runner.Ctx(state=st_obj, session=st_obj.data["session"], clip_dir=cdir, remote_dir="r", adapters=dummy), cdir

    def _run_step4(ctx: runner.Ctx) -> tuple[runner.StepOutcome, int]:
        paid = 0

        def _fake_infer(*_a: Any, **kw: Any) -> dict[str, Any]:
            nonlocal paid
            paid += 1
            return {"tier": "T1", "rows": [], "s3": True}

        orig_rules = lane_rules.rules

        def _patched_rules(sec: str) -> Any:
            val = orig_rules(sec)
            if sec == "speaker" and isinstance(val, dict):
                val = dict(val)
                sv = dict(val.get("single_vod_review") or {})
                sv["enabled"] = True
                val["single_vod_review"] = sv
            return val

        fake_screen = ov.Readings(
            frames=[{"id": f"f{i}", "t": float(i), "ok": True, "video_playing": False, "video_subtitle": ""} for i in range(6)],  # type: ignore[list-item]
            calls=[], line="screen: no video",
        )
        with (
            patch.object(step4_speaker, "_v8_configured", return_value=True),
            patch.object(step4_speaker, "chunks_env", return_value="test-env"),
            patch.object(step4_speaker, "_chunks_env_key", return_value="test-env"),
            patch.object(step4_speaker, "_chunks_feat_stale", return_value=False),
            patch.object(step4_speaker.session_voices, "v8_env", return_value="test-env"),
            patch.object(step4_speaker.session_voices, "note", return_value="frozen v8"),
            patch.object(ov, "read_frames", return_value=fake_screen),
            patch.object(step4_speaker, "json_asker", return_value=lambda _cid, _p: {"in_call": [], "not_in_call": []}),
            patch.object(collab_guests, "streamers", return_value=known),
            patch.object(collab_guests, "all_person_surfaces", return_value=[]),
            patch.object(collab_guests, "accounts", return_value={}),
            patch.object(collab_guests, "read_dynamics", return_value=({"李豆沙": []}, [])),
            patch.object(step4_single_vod, "infer_clip", side_effect=_fake_infer),
            patch.object(lane_rules, "rules", side_effect=_patched_rules),
            patch.object(step4_speaker, "rules", side_effect=_patched_rules),
            patch.object(step4_speaker.curse_rule, "settle_ctx", return_value=SimpleNamespace(events=[])),
            patch.object(step4_speaker.curse_rule, "process_lines", return_value=[]),
        ):
            return step4_speaker.step4_speaker(ctx), paid

    # 8a & 8b: Viewer call-in clip 1 and clip 2 on settled VIEWER_CALLIN day
    t1 = tmp_path / "callin"
    date = "2026-12-26"
    seg = t1 / "discover" / date / "seg1"
    seg.mkdir(parents=True)
    chat = ["连麦来了"] * 3 + ["陈老师画得真好"] * 3 + ["期待下次联动"] * 2
    body = "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">{t}</d>' for i, t in enumerate(chat))
    (seg / "source.xml").write_text(f'<?xml version="1.0" encoding="utf-8"?><i><BililiveRecorderRecordInfo title="周六随机聊天" />{body}</i>', encoding="utf-8")
    with patch.object(collab_guests, "streamers", return_value=known), patch.object(collab_guests, "all_person_surfaces", return_value=[]):
        scfg, _ = discover_guests.estimate_day_session(
            t1, date, [seg], dummy,
            dynamics_reader=lambda _m: ({"李豆沙": []}, []),
            judge_asker=lambda _p: json.dumps({"in_call": [], "not_in_call": []}),
        )
    assert step_io.linked_session(scfg.as_session_block()) is False
    cues_c = [*[(float(i * 2), float(i * 2 + 1.8), f"主播说话第{i}句") for i in range(10)], *[(float(20 + i * 2), float(20 + i * 2 + 1.8), f"水友上麦第{i}句") for i in range(5)]]
    preds_c = [
        *[{"id": f"h{i}", "ok": True, "_s_ms": i * 1000, "_e_ms": (i + 1) * 1000, "probs": {"李豆沙": 0.94, "礼墨Sumi": 0.03, "安晚awa": 0.03}} for i in range(20)],
        *[{"id": f"g{i}", "ok": True, "_s_ms": 20000 + i * 1000, "_e_ms": 20000 + (i + 1) * 1000, "probs": {"李豆沙": 0.03, "礼墨Sumi": 0.94, "安晚awa": 0.03}} for i in range(10)],
    ]
    ctx1, cdir1 = _make_ctx(t1, "c_callin_1", scfg.as_session_block(), cues_c, preds_c, {"others": True, "basis": "step3", "share": 0.33, "longest_run": 10})
    out1, paid1 = _run_step4(ctx1)
    assert out1.ok and paid1 == 0
    assert json.loads((cdir1 / presence.PATH).read_text(encoding="utf-8"))["regime"] == "LIVE_CALLIN"
    rec1 = json.loads((t1 / collab_guests.CACHE.format(date=date)).read_text(encoding="utf-8"))
    assert rec1["interaction_regime"] != "COLLEAGUE_COLLAB_OPEN" and rec1["is_multi_state"] is False

    # Settle clip 1 as VIEWER_CALLIN in day record, then run clip 2 through Step 4
    rec1["clips"]["c_callin_1"]["is_callin"] = True
    rec1["clips"]["c_callin_1"]["live_multi_speech"] = False
    collab_guests._recompute(rec1, t1, clip="c_callin_1")
    (t1 / collab_guests.CACHE.format(date=date)).write_text(json.dumps(rec1, ensure_ascii=False, indent=1), encoding="utf-8")
    assert rec1["interaction_regime"] == "VIEWER_CALLIN"

    ctx2, cdir2 = _make_ctx(t1, "c_callin_2", scfg.as_session_block(), cues_c, preds_c, {"others": True, "basis": "step3", "share": 0.33, "longest_run": 10})
    out2, paid2 = _run_step4(ctx2)
    assert out2.ok and paid2 == 0
    assert json.loads((cdir2 / presence.PATH).read_text(encoding="utf-8"))["regime"] == "LIVE_CALLIN"
    rec2 = json.loads((t1 / collab_guests.CACHE.format(date=date)).read_text(encoding="utf-8"))
    assert rec2["interaction_regime"] == "VIEWER_CALLIN" and rec2["is_multi_state"] is False

    # 8c: Solo host-barking clip (1.4s non-host cue -> presence.settle reverts to HOST_ONLY)
    t2 = tmp_path / "bark"
    date2 = "2026-12-06"
    seg2 = t2 / "discover" / date2 / "seg1"
    seg2.mkdir(parents=True)
    chat2 = ["陈老师画得真好"] * 3 + ["期待下次联动"] * 2
    body2 = "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">{t}</d>' for i, t in enumerate(chat2))
    (seg2 / "source.xml").write_text(f'<?xml version="1.0" encoding="utf-8"?><i><BililiveRecorderRecordInfo title="今天随便聊聊" />{body2}</i>', encoding="utf-8")
    with patch.object(collab_guests, "streamers", return_value=known), patch.object(collab_guests, "all_person_surfaces", return_value=[]):
        scfg2, _ = discover_guests.estimate_day_session(
            t2, date2, [seg2], dummy,
            dynamics_reader=lambda _m: ({"李豆沙": []}, []),
            judge_asker=lambda _p: json.dumps({"in_call": [], "not_in_call": []}),
        )
    cues_b = [*[(float(i * 2), float(i * 2 + 1.8), f"主播说话第{i}句") for i in range(14)], (28.0, 29.4, "汪汪汪哈哈哈哈")]
    preds_b = [
        *[{"id": f"h{i}", "ok": True, "_s_ms": i * 900, "_e_ms": i * 900 + 800, "probs": {"李豆沙": 0.94, "礼墨Sumi": 0.03, "安晚awa": 0.03}} for i in range(30)],
        *[{"id": f"b{i}", "ok": True, "_s_ms": 28000 + i * 350, "_e_ms": 28000 + (i + 1) * 350, "probs": {"李豆沙": 0.15, "礼墨Sumi": 0.50, "安晚awa": 0.35}} for i in range(4)],
    ]
    ctx_b, cdir_b = _make_ctx(t2, "c_bark", scfg2.as_session_block(), cues_b, preds_b, {"others": True, "basis": "barking", "share": 0.25, "longest_run": 4})
    out_b, paid_b = _run_step4(ctx_b)
    assert out_b.ok and paid_b == 0
    assert json.loads((cdir_b / presence.PATH).read_text(encoding="utf-8"))["regime"] == "HOST_ONLY"
    rec_b = json.loads((t2 / collab_guests.CACHE.format(date=date2)).read_text(encoding="utf-8"))
    assert rec_b["interaction_regime"] == "SOLO" and rec_b["is_multi_state"] is False


def test_ce_r2_9_multipiece_callin_uses_clip_level_predicate(tmp_path: Path) -> None:
    """CE-R2-9 (9a/9b) & P0-R2-1 / R2 & P2 & P8: 2-piece compilation (0..60s HOST_ONLY, 60..90s LIVE_CALLIN)
    must be recognized as LIVE_CALLIN by downstream `presence.is_callin_clip` and
    `step4_single_vod_wiring._single_vod_skip_reason`, while NOT feeding back into upstream
    `collab_guests._is_callin_clip` without explicit `decision.json` call-in classification."""
    from typing import cast

    from src.autoslice.manual_lane import presence, runner, speaker_v8, state, step4_single_vod_wiring as sv_wiring

    cdir = tmp_path / "clips" / "c_2piece"
    (cdir / "speaker").mkdir(parents=True)
    p_lines: list[presence.Line] = [
        *[{"index": i + 1, "start_s": float(i * 6), "end_s": float(i * 6 + 5.0), "text": f"独白{i}", "speaker": speaker_v8.HOST} for i in range(10)],
        *[{"index": 11 + i, "start_s": float(60 + i * 3), "end_s": float(60 + i * 3 + 2.5), "text": f"上麦{i}", "speaker": speaker_v8.GUEST_LABEL} for i in range(10)],
    ]
    solo_sess: dict[str, Any] = {"recording_date": "2026-12-26", "speaker_mode": "uniform_host", "participants": [["李豆沙"]], "collab_multi_state": False}
    verdict = presence.settle(cdir, cast(Any, solo_sess), p_lines, pieces=[(0.0, 60.0), (60.0, 90.0)])
    assert verdict.regime == "LIVE_CALLIN"
    assert [s["regime"] for s in verdict.segments] == ["HOST_ONLY", "LIVE_CALLIN"]
    assert presence.is_callin_clip(cdir) is True
    assert collab_guests._is_callin_clip(cdir) is False

    st_p = tmp_path / "state" / "c_2piece.json"
    st_p.parent.mkdir(parents=True)
    multi_sess = dict(solo_sess, collab_multi_state=True)
    st_p.write_text(json.dumps({"schema": state.SCHEMA, "clip": {"cid": "c_2piece"}, "session": multi_sess, "steps": {}}), encoding="utf-8")
    st_obj = state.ClipState.load(st_p)
    ctx_sv = runner.Ctx(state=st_obj, session=multi_sess, clip_dir=cdir, remote_dir="r", adapters=SimpleNamespace(cpa=None, remote=None, lookup=None))
    assert sv_wiring._single_vod_skip_reason(ctx_sv) == "solo_or_callin_regime"

    (cdir / "speaker" / "decision.json").write_text(json.dumps({"mode": "guests_heard_v8", "regime": "VIEWER_CALLIN"}), encoding="utf-8")
    assert collab_guests._is_callin_clip(cdir) is True


def test_ce_r2_10_and_11_corrupted_json_files_fail_safely(tmp_path: Path) -> None:
    """CE-R2-10 & CE-R2-11: Corrupted presence.json / decision.json and non-dict JSON ('[]') in
    collab-guests-{date}.json must fail safely and self-heal without JSONDecodeError or AttributeError."""
    from src.autoslice.manual_lane import presence, step_io

    c_bad = tmp_path / "c_bad"
    (c_bad / "speaker").mkdir(parents=True)
    (c_bad / "speaker" / "presence.json").write_text("{bad json", encoding="utf-8")
    (c_bad / "speaker" / "decision.json").write_text("[]", encoding="utf-8")
    assert presence.is_callin_clip(c_bad) is False
    assert collab_guests._is_callin_clip(c_bad) is False
    assert collab_guests._watched_video(c_bad) is False

    date = "2026-12-28"
    seg = tmp_path / "discover" / date / "seg1"
    seg.mkdir(parents=True)
    body = "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">北老师快拆礼物</d>' for i in range(8))
    (seg / "source.xml").write_text(
        f'<?xml version="1.0" encoding="utf-8"?><i><BililiveRecorderRecordInfo title="跨年礼物交换！" />{body}</i>',
        encoding="utf-8",
    )
    cache = tmp_path / collab_guests.CACHE.format(date=date)
    cache.parent.mkdir(parents=True)
    cache.write_text("[]", encoding="utf-8")
    dummy: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    with patch.object(collab_guests, "streamers", return_value={"安晚awa": ["安晚awa", "安晚"]}), patch.object(collab_guests, "all_person_surfaces", return_value=[]):
        scfg, _ = discover_guests.estimate_day_session(
            tmp_path, date, [seg], dummy,
            dynamics_reader=lambda _m: ({"李豆沙": []}, []),
            judge_asker=lambda _p: json.dumps({"in_call": [], "not_in_call": []}),
        )
    assert step_io.linked_session(scfg.as_session_block()) is True

    cache2 = tmp_path / "knowledge" / "collab-guests-2026-12-29.json"
    cache2.write_text("[]", encoding="utf-8")
    rec_read = collab_guests._read_record(tmp_path, cache2)
    assert isinstance(rec_read, dict) and rec_read["interaction_regime"] == "SOLO"


# ---------------------------------------------------------------------------
# R3 Permanent Regressions: P0-R2-1 (CE 1A..1D + rewind termination) & P1-R2-1
# ---------------------------------------------------------------------------

def _r3_fmt_srt(rows: list[tuple[float, float, str]]) -> str:
    blocks = []
    for idx, (s, e, txt) in enumerate(rows, 1):
        sm, ss = divmod(s, 60)
        em, es = divmod(e, 60)
        s_str = f"00:{int(sm):02d}:{int(ss):02d},{int(round((ss - int(ss)) * 1000)):03d}"
        e_str = f"00:{int(em):02d}:{int(es):02d},{int(round((es - int(es)) * 1000)):03d}"
        blocks.append(f"{idx}\n{s_str} --> {e_str}\n{txt}")
    return "\n\n".join(blocks) + "\n"


def _r3_build_step4_clip(
    tdir: Path,
    cid: str,
    session: Mapping[str, Any],
    cues: list[tuple[float, float, str]],
    preds: list[dict[str, Any]],
    *,
    peers: Sequence[Mapping[str, Any]] = (),
    voices_json: Mapping[str, Any] | None = None,
) -> tuple[Any, Path]:
    from src.autoslice.manual_lane import runner, state

    st_path = tdir / "state" / f"{cid}.json"
    st_path.parent.mkdir(parents=True, exist_ok=True)
    end_ms = int(round(max(e for _, e, _ in cues) * 1000))
    st_path.write_text(
        json.dumps(
            {
                "schema": state.SCHEMA,
                "clip": {"cid": cid, "status": "ACTIVE", "start_ms": 0, "end_ms": end_ms},
                "session": dict(session),
                "steps": {},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    cdir = tdir / "clips" / cid
    for sub in ("subs", "asr", "speaker", "danmaku", "dedup"):
        (cdir / sub).mkdir(parents=True, exist_ok=True)
    srt_text = _r3_fmt_srt(cues)
    (cdir / "subs" / "final.srt").write_text(srt_text, encoding="utf-8")
    (cdir / "asr" / "bcut.srt").write_text(srt_text, encoding="utf-8")
    (cdir / "asr" / "jianying.srt").write_text(srt_text, encoding="utf-8")
    vj = dict(voices_json) if voices_json is not None else {"others": True, "basis": "step3", "share": 0.4, "longest_run": 6}
    (cdir / "subs" / "voices.json").write_text(json.dumps(vj, ensure_ascii=False), encoding="utf-8")
    units = [
        {"id": r["id"], "seg": cid, "s": int(r["_s_ms"]), "e": int(r["_e_ms"]), "lw": int(r["_e_ms"]), "cue": (i % len(cues)) + 1}
        for i, r in enumerate(preds)
    ]
    (cdir / "speaker" / "chunks-units.json").write_text(json.dumps({"units": units}, ensure_ascii=False), encoding="utf-8")
    clean = [{k: v for k, v in r.items() if not k.startswith("_")} for r in preds]
    (cdir / "speaker" / "chunks-pred.json").write_text(json.dumps({"predictions": clean}, ensure_ascii=False), encoding="utf-8")
    if peers:
        (cdir / "dedup" / "result.json").write_text(json.dumps({"videos": list(peers)}, ensure_ascii=False), encoding="utf-8")
    st_obj = state.ClipState.load(st_path)
    dummy: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    return runner.Ctx(state=st_obj, session=st_obj.data["session"], clip_dir=cdir, remote_dir="r", adapters=dummy), cdir


def _r3_run_step4_and_step6(
    ctx: Any,
    known: Mapping[str, Sequence[str]],
    *,
    cpa_answer: Mapping[str, Any] | None = None,
    screen_spy: list[int] | None = None,
    arrival_spy: list[list[list[str]]] | None = None,
) -> tuple[Any, Any]:
    from src.autoslice.manual_lane import arrival, runner, step4_other_voices as ov, step4_speaker, step6_title

    fake_screen = ov.Readings(
        frames=[{"id": f"f{i}", "t": float(i), "ok": True, "video_playing": False, "video_subtitle": ""} for i in range(6)],  # type: ignore[list-item]
        calls=[],
        line="screen: no video",
    )

    def _read_frames_wrap(*_a: Any, **_kw: Any) -> Any:
        if screen_spy is not None:
            screen_spy.append(1)
        return fake_screen

    def _arrival_wrap(c: Any, _decided: Any = ()) -> tuple[None, str]:
        if arrival_spy is not None:
            arrival_spy.append([list(g) for g in c.session.get("participants") or []])
        return None, ""

    import contextlib

    ans = dict(cpa_answer) if cpa_answer is not None else {"in_call": [], "not_in_call": []}
    title_sentinel = runner.StepOutcome(True, note="reached_title")
    patches = [
        patch.object(step4_speaker, "_v8_configured", return_value=True),
        patch.object(step4_speaker, "chunks_env", return_value="test-env"),
        patch.object(step4_speaker, "_chunks_env_key", return_value="test-env"),
        patch.object(step4_speaker, "_chunks_feat_stale", return_value=False),
        patch.object(step4_speaker.session_voices, "v8_env", return_value="test-env"),
        patch.object(step4_speaker.session_voices, "note", return_value="frozen v8"),
        patch.object(arrival, "for_clip", side_effect=_arrival_wrap),
        patch.object(ov, "read_frames", side_effect=_read_frames_wrap),
        patch.object(step4_speaker, "json_asker", return_value=lambda _cid, _p: ans),
        patch.object(step6_title, "json_asker", return_value=lambda _cid, _p: ans),
        patch.object(collab_guests, "streamers", return_value=dict(known)),
        patch.object(collab_guests, "all_person_surfaces", return_value=[]),
        patch.object(collab_guests, "accounts", return_value={}),
        patch.object(collab_guests, "read_dynamics", return_value=({"李豆沙": []}, [])),
        patch.object(step4_speaker.curse_rule, "settle_ctx", return_value=SimpleNamespace(events=[])),
        patch.object(step4_speaker.curse_rule, "process_lines", return_value=[]),
        patch.object(step6_title, "_identify_guests", return_value=({}, [])),
        patch.object(step6_title.cover_import, "imported_cover", return_value=None),
        patch.object(step6_title, "cover_batch_lock"),
        patch.object(step6_title.cover_layout_feedback, "prepare", return_value={}),
        patch.object(step6_title.cover_claim, "claim_current"),
        patch.object(step6_title.cover_claim, "recent_styles", return_value=[]),
        patch.object(step6_title.cover_layout_feedback, "current", return_value=True),
        patch.object(step6_title, "pick_title", return_value=title_sentinel),
    ]
    with contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        out4 = step4_speaker.step4_speaker(ctx)
        assert out4.ok, f"step4_speaker failed: {out4}"
        out6 = step6_title.step6_title_cover(ctx)
        assert out6.ok, f"step6_title_cover failed: {out6}"
        return out4, out6


def test_r3_p0_r2_1_counterexample_1a_voiceless_subtitles_step4_to_step6_and_behind(tmp_path: Path) -> None:
    """P0-R2-1 Counterexample 1A (I2/I3/I4, R2..R4, H^(1)/H^(3)):
    Voiceless closed-set colleague (奈奈莉娅) starting from linked_session=False must NOT have SUBTITLES/
    live_multi_speech wiped in Step 6 by Step 4's stage-conditioned `presence.json: LIVE_CALLIN`; 2 clips
    corroborate `subtitles + peers` -> COLLEAGUE_COLLAB_NAMED + Step 6 rewind + behind() catches clip 1."""
    from src.autoslice.manual_lane import presence, step6_title, step_io

    date = "2026-11-24"
    seg = tmp_path / "discover" / date / "seg1"
    seg.mkdir(parents=True)
    body = "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">奈奈好可爱</d>' for i in range(2))
    (seg / "source.xml").write_text(
        f'<?xml version="1.0" encoding="utf-8"?><i><BililiveRecorderRecordInfo title="一个人的电影吗那很好了" />{body}</i>',
        encoding="utf-8",
    )
    known = {"奈奈莉娅": ["奈奈莉娅", "奈奈"], "礼墨Sumi": ["礼墨Sumi", "礼墨"]}
    dummy: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    with patch.object(collab_guests, "streamers", return_value=known), patch.object(collab_guests, "all_person_surfaces", return_value=[]):
        scfg, _ = discover_guests.estimate_day_session(
            tmp_path, date, [seg], dummy,
            dynamics_reader=lambda _m: ({"李豆沙": []}, []),
            judge_asker=lambda _p: json.dumps({"in_call": [], "not_in_call": []}),
        )
    assert step_io.linked_session(scfg.as_session_block()) is False

    cues = [
        (0.0, 3.0, "奈奈你选哪一个礼物"),
        (3.0, 9.0, "我选这个粉色的盒子吧"),
        (9.0, 12.0, "奈奈快拆开看看里面是什么"),
        (12.0, 18.0, "哇居然是一只大玩偶太可爱了"),
    ]
    preds = [
        *[{"id": f"h1_{i}", "ok": True, "_s_ms": i * 1000, "_e_ms": (i + 1) * 1000, "probs": {"李豆沙": 0.94, "礼墨Sumi": 0.06}} for i in range(3)],
        *[{"id": f"g1_{i}", "ok": True, "_s_ms": 3000 + i * 1000, "_e_ms": 4000 + i * 1000, "probs": {"李豆沙": 0.05, "礼墨Sumi": 0.45, "安晚awa": 0.50}} for i in range(6)],
        *[{"id": f"h2_{i}", "ok": True, "_s_ms": 9000 + i * 1000, "_e_ms": 10000 + i * 1000, "probs": {"李豆沙": 0.94, "礼墨Sumi": 0.06}} for i in range(3)],
        *[{"id": f"g2_{i}", "ok": True, "_s_ms": 12000 + i * 1000, "_e_ms": 13000 + i * 1000, "probs": {"李豆沙": 0.05, "礼墨Sumi": 0.45, "安晚awa": 0.50}} for i in range(6)],
    ]
    peer_vid = [{"bvid": "BV1jg2FzbEJy", "title": "【PSP圣诞礼物回】礼豆沙当众旁若无人地拌嘴，二叔北老师奈奈现场磕爽了", "same_session_confirmed": True}]

    ctx1a, cdir1a = _r3_build_step4_clip(tmp_path, "c1a", scfg.as_session_block(), cues, preds, peers=peer_vid)
    _out4_1a, out6_1a = _r3_run_step4_and_step6(ctx1a, known)
    assert json.loads((cdir1a / presence.PATH).read_text(encoding="utf-8"))["regime"] == "LIVE_CALLIN"
    rec1a = json.loads((tmp_path / collab_guests.CACHE.format(date=date)).read_text(encoding="utf-8"))
    assert rec1a["clips"]["c1a"]["subtitles"] == {"奈奈莉娅": 2}
    assert rec1a["clips"]["c1a"]["is_callin"] is False
    assert rec1a["clips"]["c1a"]["live_multi_speech"] is True
    assert rec1a["interaction_regime"] != "VIEWER_CALLIN"
    assert out6_1a.rewind == ()

    # Clip 2 brings 2nd clip subtitles -> answered=4>=3, clips=2>=2 + peers=1 -> 奈奈莉娅 confirmed & rewind!
    ctx1b, _cdir1b = _r3_build_step4_clip(tmp_path, "c1b", scfg.as_session_block(), cues, preds, peers=peer_vid)
    _out4_1b, out6_1b = _r3_run_step4_and_step6(ctx1b, known)
    assert out6_1b.rewind == step6_title.REWIND_SPEAKER
    rec1b = json.loads((tmp_path / collab_guests.CACHE.format(date=date)).read_text(encoding="utf-8"))
    assert rec1b["guests"] == ["奈奈莉娅"]
    assert rec1b["interaction_regime"] == "COLLEAGUE_COLLAB_NAMED"
    assert rec1b["is_multi_state"] is True

    # Rewind Pass 2 on c1b terminates cleanly and flips presence to LINKED_COLLAB
    _out4_1b2, out6_1b2 = _r3_run_step4_and_step6(ctx1b, known)
    assert out6_1b2.rewind == ()
    assert json.loads((_cdir1b / presence.PATH).read_text(encoding="utf-8"))["regime"] == "LINKED_COLLAB"

    # behind() on earlier clip c1a catches missing 奈奈莉娅 with zero CPA
    with patch.object(collab_guests, "streamers", return_value=known), patch.object(collab_guests, "all_person_surfaces", return_value=[]):
        assert collab_guests.behind(ctx1a) == ["奈奈莉娅"]


def test_r3_p0_r2_1_counterexample_1b_voiced_judge_said_not_step4_to_step6(tmp_path: Path) -> None:
    """P0-R2-1 Counterexample 1B: Voiced peer (礼墨Sumi) with CPA `not_in_call` across 2 clips (`cb1`, `cb2`)
    must NOT have clip 1's VOICE zeroed or day locked into VIEWER_CALLIN/callin_regime_veto in Step 6."""
    from src.autoslice.manual_lane import presence, step_io

    date = "2026-11-24"
    seg = tmp_path / "discover" / date / "seg1"
    seg.mkdir(parents=True)
    body = "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">礼墨好好笑</d>' for i in range(6))
    (seg / "source.xml").write_text(
        f'<?xml version="1.0" encoding="utf-8"?><i><BililiveRecorderRecordInfo title="一个人的电影吗那很好了" />{body}</i>',
        encoding="utf-8",
    )
    known = {"礼墨Sumi": ["礼墨Sumi", "礼墨"], "安晚awa": ["安晚awa", "安晚"]}
    dummy: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    cpa_not = {"in_call": [], "not_in_call": ["礼墨Sumi"]}
    with patch.object(collab_guests, "streamers", return_value=known), patch.object(collab_guests, "all_person_surfaces", return_value=[]):
        scfg, _ = discover_guests.estimate_day_session(
            tmp_path, date, [seg], dummy,
            dynamics_reader=lambda _m: ({"李豆沙": []}, []),
            judge_asker=lambda _p: json.dumps(cpa_not),
        )
    assert step_io.linked_session(scfg.as_session_block()) is False

    cues = [(0.0, 4.0, "哈哈太搞笑了吧"), (4.0, 14.0, "真的笑死我了我们再来一局")]
    preds = [
        *[{"id": f"h{i}", "ok": True, "_s_ms": i * 1000, "_e_ms": (i + 1) * 1000, "probs": {"李豆沙": 0.94, "礼墨Sumi": 0.03, "安晚awa": 0.03}} for i in range(4)],
        *[{"id": f"g{i}", "ok": True, "_s_ms": 4000 + i * 1000, "_e_ms": 5000 + i * 1000, "probs": {"李豆沙": 0.03, "礼墨Sumi": 0.94, "安晚awa": 0.03}} for i in range(10)],
    ]
    peer_limo = [{"bvid": "BV1limo12345", "title": "【李豆沙×礼墨】今晚这段笑死", "same_session_confirmed": True}]

    ctx_b1, cdir_b1 = _r3_build_step4_clip(tmp_path, "cb1", scfg.as_session_block(), cues, preds, peers=peer_limo)
    _r3_run_step4_and_step6(ctx_b1, known, cpa_answer=cpa_not)
    assert json.loads((cdir_b1 / presence.PATH).read_text(encoding="utf-8"))["regime"] == "LIVE_CALLIN"
    rec1 = json.loads((tmp_path / collab_guests.CACHE.format(date=date)).read_text(encoding="utf-8"))
    assert rec1["clips"]["cb1"]["voice"]["礼墨Sumi"] == 10
    assert rec1["clips"]["cb1"]["is_callin"] is False
    assert rec1["interaction_regime"] != "VIEWER_CALLIN"

    ctx_b2, cdir_b2 = _r3_build_step4_clip(tmp_path, "cb2", scfg.as_session_block(), cues, preds)
    _r3_run_step4_and_step6(ctx_b2, known, cpa_answer=cpa_not)
    rec2 = json.loads((tmp_path / collab_guests.CACHE.format(date=date)).read_text(encoding="utf-8"))
    assert rec2["guests"] == ["礼墨Sumi"]
    assert rec2["interaction_regime"] == "COLLEAGUE_COLLAB_NAMED"
    assert json.loads((cdir_b2 / presence.PATH).read_text(encoding="utf-8"))["regime"] == "LINKED_COLLAB"


def test_r3_p0_r2_1_counterexample_1c_no_title_open_set_j2_step4_to_step6_and_rewind_terminates(tmp_path: Path) -> None:
    """P0-R2-1 Counterexample 1C (`CollabRegimeSpec.hs:255` `riLiveMultiClips>=1 && riChatGroupHits>=5`):
    No-collab-title open-set J2 must upgrade SOLO -> COLLEAGUE_COLLAB_OPEN in Step 6, rewind Step 4 once,
    preserve COLLEAGUE_COLLAB_OPEN across Step 4's speaker.srt unlink, and terminate cleanly on Pass 2."""
    from src.autoslice.manual_lane import presence, step6_title, step_io

    date = "2026-11-24"
    seg = tmp_path / "discover" / date / "seg1"
    seg.mkdir(parents=True)
    chat = ["北老师笑死"] * 5 + ["二叔也在现场同框"] * 4
    body = "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">{t}</d>' for i, t in enumerate(chat))
    (seg / "source.xml").write_text(
        f'<?xml version="1.0" encoding="utf-8"?><i><BililiveRecorderRecordInfo title="一个人的电影吗那很好了" />{body}</i>',
        encoding="utf-8",
    )
    known = {"礼墨Sumi": ["礼墨Sumi", "礼墨"], "安晚awa": ["安晚awa", "安晚"]}
    dummy: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    with patch.object(collab_guests, "streamers", return_value=known), patch.object(collab_guests, "all_person_surfaces", return_value=[]):
        scfg, _ = discover_guests.estimate_day_session(
            tmp_path, date, [seg], dummy,
            dynamics_reader=lambda _m: ({"李豆沙": []}, []),
            judge_asker=lambda _p: json.dumps({"in_call": [], "not_in_call": []}),
        )
    assert step_io.linked_session(scfg.as_session_block()) is False

    cues = [(0.0, 4.0, "大家快看看这个盒子里有什么"), (4.0, 16.0, "哇这个居然是限量版太离谱了吧哈哈哈哈")]
    preds = [
        *[{"id": f"h{i}", "ok": True, "_s_ms": i * 1000, "_e_ms": (i + 1) * 1000, "probs": {"李豆沙": 0.94, "礼墨Sumi": 0.03, "安晚awa": 0.03}} for i in range(4)],
        *[{"id": f"g{i}", "ok": True, "_s_ms": 4000 + i * 1000, "_e_ms": 5000 + i * 1000, "probs": {"李豆沙": 0.05, "礼墨Sumi": 0.48, "安晚awa": 0.47}} for i in range(12)],
    ]
    ctx_c1, cdir_c1 = _r3_build_step4_clip(tmp_path, "cc1", scfg.as_session_block(), cues, preds)
    _out4_p1, out6_p1 = _r3_run_step4_and_step6(ctx_c1, known)
    assert out6_p1.rewind == step6_title.REWIND_SPEAKER
    rec_p1 = json.loads((tmp_path / collab_guests.CACHE.format(date=date)).read_text(encoding="utf-8"))
    assert rec_p1["interaction_regime"] == "COLLEAGUE_COLLAB_OPEN"
    assert rec_p1["is_multi_state"] is True
    assert rec_p1["guests"] == []
    assert step_io.linked_session(ctx_c1.session) is True

    # Pass 2 rewind: must NOT oscillate back to SOLO when Step 4 unlinks speaker.srt; terminates with rewind=()
    screen_spy_p2: list[int] = []
    _out4_p2, out6_p2 = _r3_run_step4_and_step6(ctx_c1, known, screen_spy=screen_spy_p2)
    assert screen_spy_p2 == []  # linked_session=True skips 6-frame screen check
    assert json.loads((cdir_c1 / presence.PATH).read_text(encoding="utf-8"))["regime"] == "LINKED_COLLAB"
    assert out6_p2.rewind == ()
    rec_p2 = json.loads((tmp_path / collab_guests.CACHE.format(date=date)).read_text(encoding="utf-8"))
    assert rec_p2["interaction_regime"] == "COLLEAGUE_COLLAB_OPEN"
    assert rec_p2["is_multi_state"] is True


def test_r3_p0_r2_1_counterexample_1d_collab_title_no_seg_vp_step4_to_step6_and_named_upgrade(tmp_path: Path) -> None:
    """P0-R2-1 Counterexample 1D (`CollabRegimeSpec.hs:254` `riTitleCollab && riLiveMultiClips>=1`):
    Collab-titled day ('跨年礼物交换！') with no seg VP and chat_group_peer_hits=0 upgrades to
    COLLEAGUE_COLLAB_OPEN on clip 1 Step 6 (terminating cleanly on rewind) and to COLLEAGUE_COLLAB_NAMED
    with 奈奈莉娅 on clip 2 Step 6."""
    from src.autoslice.manual_lane import presence, step6_title, step_io

    date = "2026-12-28"
    seg = tmp_path / "discover" / date / "seg1"
    seg.mkdir(parents=True)
    chat = ["二叔快拆"] * 11 + ["阿白笑死"] * 9 + ["奈奈好可爱"] * 4
    body = "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">{t}</d>' for i, t in enumerate(chat))
    (seg / "source.xml").write_text(
        f'<?xml version="1.0" encoding="utf-8"?><i><BililiveRecorderRecordInfo title="跨年礼物交换！" />{body}</i>',
        encoding="utf-8",
    )
    known = {"奈奈莉娅": ["奈奈莉娅", "奈奈"], "礼墨Sumi": ["礼墨Sumi", "礼墨"]}
    dummy: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    with patch.object(collab_guests, "streamers", return_value=known), patch.object(collab_guests, "all_person_surfaces", return_value=[]):
        scfg, _ = discover_guests.estimate_day_session(
            tmp_path, date, [seg], dummy,
            dynamics_reader=lambda _m: ({"李豆沙": []}, []),
            judge_asker=lambda _p: json.dumps({"in_call": [], "not_in_call": []}),
        )
    assert step_io.linked_session(scfg.as_session_block()) is False

    cues = [
        (0.0, 3.0, "奈奈你快拆礼物"),
        (3.0, 9.0, "好的我来看看里面是什么"),
        (9.0, 12.0, "奈奈这个玩偶喜欢吗"),
        (12.0, 18.0, "太可爱了我超喜欢"),
    ]
    preds = [
        *[{"id": f"h1_{i}", "ok": True, "_s_ms": i * 1000, "_e_ms": (i + 1) * 1000, "probs": {"李豆沙": 0.94, "礼墨Sumi": 0.06}} for i in range(3)],
        *[{"id": f"g1_{i}", "ok": True, "_s_ms": 3000 + i * 1000, "_e_ms": 4000 + i * 1000, "probs": {"李豆沙": 0.05, "礼墨Sumi": 0.45, "安晚awa": 0.50}} for i in range(6)],
        *[{"id": f"h2_{i}", "ok": True, "_s_ms": 9000 + i * 1000, "_e_ms": 10000 + i * 1000, "probs": {"李豆沙": 0.94, "礼墨Sumi": 0.06}} for i in range(3)],
        *[{"id": f"g2_{i}", "ok": True, "_s_ms": 12000 + i * 1000, "_e_ms": 13000 + i * 1000, "probs": {"李豆沙": 0.05, "礼墨Sumi": 0.45, "安晚awa": 0.50}} for i in range(6)],
    ]
    peer_vid = [{"bvid": "BV1jg2FzbEJy", "title": "【PSP圣诞礼物回】礼豆沙当众旁若无人地拌嘴，二叔北老师奈奈现场磕爽了", "same_session_confirmed": True}]

    ctx_d1, cdir_d1 = _r3_build_step4_clip(tmp_path, "cd1", scfg.as_session_block(), cues, preds, peers=peer_vid)
    _o4_1, o6_1 = _r3_run_step4_and_step6(ctx_d1, known)
    assert o6_1.rewind == step6_title.REWIND_SPEAKER
    rec_d1 = json.loads((tmp_path / collab_guests.CACHE.format(date=date)).read_text(encoding="utf-8"))
    assert rec_d1["interaction_regime"] == "COLLEAGUE_COLLAB_OPEN"
    assert rec_d1["is_multi_state"] is True
    assert rec_d1["clips"]["cd1"]["subtitles"] == {"奈奈莉娅": 2}

    # Rewind Pass 2 on cd1 terminates cleanly
    _o4_1b, o6_1b = _r3_run_step4_and_step6(ctx_d1, known)
    assert o6_1b.rewind == ()
    assert json.loads((cdir_d1 / presence.PATH).read_text(encoding="utf-8"))["regime"] == "LINKED_COLLAB"

    # Clip 2 arrives under COLLEAGUE_COLLAB_OPEN -> Step 6 confirms 奈奈莉娅 (COLLEAGUE_COLLAB_NAMED)
    ctx_d2, _cdir_d2 = _r3_build_step4_clip(tmp_path, "cd2", ctx_d1.session, cues, preds, peers=peer_vid)
    _o4_2, o6_2 = _r3_run_step4_and_step6(ctx_d2, known)
    assert o6_2.rewind == step6_title.REWIND_SPEAKER
    rec_d2 = json.loads((tmp_path / collab_guests.CACHE.format(date=date)).read_text(encoding="utf-8"))
    assert rec_d2["guests"] == ["奈奈莉娅"]
    assert rec_d2["interaction_regime"] == "COLLEAGUE_COLLAB_NAMED"


def test_r3_p1_r2_1_open_collab_step4_confirms_named_guest_before_v8_arrival_and_persons(tmp_path: Path) -> None:
    """P1-R2-1 (`` clip `380840` shape):
    Under COLLEAGUE_COLLAB_OPEN (`linked_session=True, guests=[], chat_guests=['礼墨Sumi']`),
    `step4_speaker` MUST skip 6-frame `ov.read_frames`, sync `_name_guests` BEFORE `_speaker_v8`,
    confirm `礼墨Sumi` right in Step 4 (excluding `安晚awa`), invoke `arrival.for_clip` with
    `participants=[['李豆沙', ...], ['礼墨Sumi']]`, write `speaker/persons.json`, unlink stale
    `decision.json` (other_voices_video), and produce `rewind=()` in Step 6; meanwhile handwritten
    `participants.json` (`guest_evidence=None`) still skips `_name_guests`."""
    from src.autoslice.manual_lane import presence, step4_speaker, step_io

    date = "2026-12-28"
    seg = tmp_path / "discover" / date / "seg1"
    (seg / "voiceprint").mkdir(parents=True)
    chat = ["礼墨太可爱了"] * 6 + ["北老师笑死"] * 6 + ["二叔讲规则"] * 6
    body = "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">{t}</d>' for i, t in enumerate(chat))
    (seg / "source.xml").write_text(
        f'<?xml version="1.0" encoding="utf-8"?><i><BililiveRecorderRecordInfo title="跨年礼物交换！" />{body}</i>',
        encoding="utf-8",
    )
    # Segment VP: 安晚awa bleed (57/800) + weak 礼墨Sumi (10/800 < seg threshold 28) -> discover lands in COLLEAGUE_COLLAB_OPEN
    seg_preds = [
        *[{"id": f"sh{i}", "ok": True, "probs": {"李豆沙": 0.94, "礼墨Sumi": 0.03, "安晚awa": 0.03}} for i in range(733)],
        *[{"id": f"sa{i}", "ok": True, "probs": {"李豆沙": 0.03, "礼墨Sumi": 0.03, "安晚awa": 0.94}} for i in range(57)],
        *[{"id": f"sl{i}", "ok": True, "probs": {"李豆沙": 0.03, "礼墨Sumi": 0.94, "安晚awa": 0.03}} for i in range(10)],
    ]
    (seg / "voiceprint" / "pred.json").write_text(json.dumps({"predictions": seg_preds}), encoding="utf-8")
    known = {"礼墨Sumi": ["礼墨Sumi", "礼墨"], "安晚awa": ["安晚awa", "安晚"]}
    dummy: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    cpa_limo = {"in_call": [{"name": "礼墨Sumi", "quotes": ["礼墨太可爱了"]}], "not_in_call": []}
    with patch.object(collab_guests, "streamers", return_value=known), patch.object(collab_guests, "all_person_surfaces", return_value=[]):
        scfg, _ = discover_guests.estimate_day_session(
            tmp_path, date, [seg], dummy,
            dynamics_reader=lambda _m: ({"李豆沙": []}, []),
            judge_asker=lambda _p: json.dumps(cpa_limo, ensure_ascii=False),
        )
    sess_open = scfg.as_session_block()
    assert step_io.linked_session(sess_open) is True
    assert collab_guests._session_guests(sess_open) == []
    assert sess_open["guest_evidence"]["interaction_regime"] == "COLLEAGUE_COLLAB_OPEN"

    # Clip 380840 shape: 58 chunks with 3 confident 礼墨Sumi (>= clip threshold 3) + 13 安晚awa bleed
    cues = [(0.0, 40.0, "大家快拆礼物吧"), (40.0, 58.0, "好的我拆这个最大的盒子")]
    preds_380 = [
        *[{"id": f"h{i}", "ok": True, "_s_ms": i * 1000, "_e_ms": (i + 1) * 1000, "probs": {"李豆沙": 0.94, "礼墨Sumi": 0.03, "安晚awa": 0.03}} for i in range(42)],
        *[{"id": f"l{i}", "ok": True, "_s_ms": 42000 + i * 1000, "_e_ms": 43000 + i * 1000, "probs": {"李豆沙": 0.03, "礼墨Sumi": 0.94, "安晚awa": 0.03}} for i in range(3)],
        *[{"id": f"a{i}", "ok": True, "_s_ms": 45000 + i * 1000, "_e_ms": 46000 + i * 1000, "probs": {"李豆沙": 0.03, "礼墨Sumi": 0.03, "安晚awa": 0.94}} for i in range(13)],
    ]
    # Simulate linked session's voices.json (share=None, longest_run=None as written by voices.py:53)
    linked_voices = {"others": True, "basis": "联动场次（两位以上参与者）", "share": None, "longest_run": None}
    ctx380, cdir380 = _r3_build_step4_clip(tmp_path, "c380840", sess_open, cues, preds_380, voices_json=linked_voices)
    # Plant stale decision.json (other_voices_video) to verify Step 4 unlinks it before _name_guests!
    (cdir380 / "speaker" / "decision.json").write_text(
        json.dumps({"mode": "other_voices_video", "other_voice_kind": "played_media"}), encoding="utf-8",
    )

    screen_spy: list[int] = []
    arrival_spy: list[list[list[str]]] = []
    out4, out6 = _r3_run_step4_and_step6(
        ctx380, known, cpa_answer=cpa_limo, screen_spy=screen_spy, arrival_spy=arrival_spy,
    )
    assert screen_spy == []  # linked_session=True still skips 6-frame screen check
    assert any(len(parts) == 2 and parts[1] == ["礼墨Sumi"] for parts in arrival_spy), f"arrival did not receive 礼墨Sumi: {arrival_spy}"
    assert collab_guests._session_guests(ctx380.session) == ["礼墨Sumi"]
    assert "安晚awa" not in collab_guests._session_guests(ctx380.session)
    persons_path = cdir380 / step4_speaker.PERSONS
    assert persons_path.is_file()
    persons = json.loads(persons_path.read_text(encoding="utf-8"))
    assert any(r.get("person") == "礼墨Sumi" for r in persons)
    assert json.loads((cdir380 / presence.PATH).read_text(encoding="utf-8"))["regime"] == "LINKED_COLLAB"
    rec = json.loads((tmp_path / collab_guests.CACHE.format(date=date)).read_text(encoding="utf-8"))
    assert rec["guests"] == ["礼墨Sumi"]
    assert rec["interaction_regime"] == "COLLEAGUE_COLLAB_NAMED"
    assert "c380840" in rec["clips"]
    assert out6.rewind == ()  # ZERO wasted Step 5 burn & Step 6 rewind!

    # Handwritten participants.json (guest_evidence=None) must NOT call _name_guests in Step 4
    hand_sess = {
        "recording_date": date,
        "speaker_mode": "uniform_host",
        "participants": [["李豆沙"], ["礼墨Sumi"]],
        "own_uploader_mids": [],
        "guest_evidence": None,
    }
    ctx_hand, _ = _r3_build_step4_clip(tmp_path, "c_hand", hand_sess, cues, preds_380, voices_json=linked_voices)
    with patch.object(step4_speaker, "_name_guests", side_effect=AssertionError("handwritten must not call _name_guests")):
        _o4_h, _o6_h = _r3_run_step4_and_step6(ctx_hand, known)


def test_r3_viewer_callin_1225_full_step4_to_step6_and_broadcast_only_isolation(tmp_path: Path) -> None:
    """End-to-end R2 defense after removing circular presence->collab_guests feedback:
    (a) viewer call-in (`chat_callin_hits=8`) running FULL `step4_speaker -> step6_title_cover`
        stays VIEWER_CALLIN, vetoes voiceprints (`guests=[]`), triggers `rewind=()`, and blocks paid audio AI;
    (b) `BROADCAST_ONLY` presence zeroes clip VOICE/SUBTITLES and sets `live_multi_speech=False` without circularity."""
    from src.autoslice.manual_lane import presence, step_io

    date = "2026-12-25"
    seg = tmp_path / "discover" / date / "seg1"
    (seg / "voiceprint").mkdir(parents=True)
    chat = ["连麦麦炸了"] * 8 + ["lmsm"] * 5 + ["礼墨昨天玩过"] * 3
    body = "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">{t}</d>' for i, t in enumerate(chat))
    (seg / "source.xml").write_text(
        f'<?xml version="1.0" encoding="utf-8"?><i><BililiveRecorderRecordInfo title="熊…" />{body}</i>',
        encoding="utf-8",
    )
    seg_preds = [
        *[{"id": f"h{i}", "ok": True, "probs": {"李豆沙": 0.94, "礼墨Sumi": 0.03, "安晚awa": 0.03}} for i in range(974)],
        *[{"id": f"l{i}", "ok": True, "probs": {"李豆沙": 0.03, "礼墨Sumi": 0.94, "安晚awa": 0.03}} for i in range(15)],
        *[{"id": f"a{i}", "ok": True, "probs": {"李豆沙": 0.03, "礼墨Sumi": 0.03, "安晚awa": 0.94}} for i in range(11)],
    ]
    (seg / "voiceprint" / "pred.json").write_text(json.dumps({"predictions": seg_preds}), encoding="utf-8")
    known = {"礼墨Sumi": ["礼墨Sumi", "礼墨", "lmsm"], "安晚awa": ["安晚awa", "安晚"]}
    dummy: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    with patch.object(collab_guests, "streamers", return_value=known), patch.object(collab_guests, "all_person_surfaces", return_value=[]):
        scfg, _ = discover_guests.estimate_day_session(
            tmp_path, date, [seg], dummy,
            dynamics_reader=lambda _m: ({"李豆沙": []}, []),
            judge_asker=lambda _p: json.dumps({"in_call": [{"name": "礼墨Sumi", "quotes": ["lmsm"]}], "not_in_call": []}),
        )
    assert step_io.linked_session(scfg.as_session_block()) is False

    cues = [(0.0, 4.0, "你好听得到吗"), (4.0, 16.0, "听得到主播好我是水友来连麦的")]
    preds = [
        *[{"id": f"h{i}", "ok": True, "_s_ms": i * 1000, "_e_ms": (i + 1) * 1000, "probs": {"李豆沙": 0.94, "礼墨Sumi": 0.03, "安晚awa": 0.03}} for i in range(4)],
        *[{"id": f"g{i}", "ok": True, "_s_ms": 4000 + i * 1000, "_e_ms": 5000 + i * 1000, "probs": {"李豆沙": 0.03, "礼墨Sumi": 0.94, "安晚awa": 0.03}} for i in range(12)],
    ]
    ctx1225, cdir1225 = _r3_build_step4_clip(tmp_path, "c_1225_callin", scfg.as_session_block(), cues, preds)
    _o4, o6 = _r3_run_step4_and_step6(
        ctx1225, known,
        cpa_answer={"in_call": [{"name": "礼墨Sumi", "quotes": ["lmsm"]}], "not_in_call": []},
    )
    assert o6.rewind == ()
    assert json.loads((cdir1225 / presence.PATH).read_text(encoding="utf-8"))["regime"] == "LIVE_CALLIN"
    rec = json.loads((tmp_path / collab_guests.CACHE.format(date=date)).read_text(encoding="utf-8"))
    assert rec["interaction_regime"] == "VIEWER_CALLIN"
    assert rec["is_multi_state"] is False
    assert rec["guests"] == []
    assert step_io.linked_session(ctx1225.session) is False
    _assert_solo_and_paid_blocked(tmp_path, "c_1225_callin", ctx1225.session)

    # (b) BROADCAST_ONLY presence zeroes voice/subtitles and live_multi_speech
    ctx_bcast, cdir_bcast = _r3_build_step4_clip(tmp_path, "c_bcast", scfg.as_session_block(), cues, preds)
    (cdir_bcast / "speaker" / "speaker.srt").write_text(
        "1\n00:00:00,000 --> 00:00:04,000\n[李豆沙] 谢谢礼墨的醒目留言\n\n2\n00:00:04,000 --> 00:00:08,000\n[连线] 感谢老板送的礼物\n",
        encoding="utf-8",
    )
    (cdir_bcast / "speaker" / "presence.json").write_text(
        json.dumps({"verdict": "OTHERS_PRESENT", "regime": "BROADCAST_ONLY"}), encoding="utf-8",
    )
    ev_bcast = collab_guests.clip_evidence(ctx_bcast, known)
    assert ev_bcast["live_multi_speech"] is False
    assert ev_bcast["voice"].get("礼墨Sumi", 0) == 0
    assert ev_bcast["subtitles"] == {}


def test_ce_r3_1_pure_host_rollback_purges_stale_live_multi_speech_and_blocks_paid_audio(tmp_path: Path) -> None:
    """CE-R3-1: After Pass-1 upgrade (SOLO -> COLLEAGUE_COLLAB_OPEN) and Pass-2 convergence,
    if Pass-3 re-runs Step 4 + Step 6 with pure-host audio (0 guest cues), Step 6 MUST call
    `_day_record` to purge stale `live_multi_speech=True` / `subtitles`, transition back to `SOLO`,
    block paid Single-VOD audio (`solo_or_callin_regime`, 0 remote calls), rewind once, and converge
    cleanly at Pass-4 (`rewind=()`).  Also verifies `needed(ctx, heard=None)` catches stale cache
    entries even when `ctx.session` itself is solo."""
    from src.autoslice.manual_lane import presence, step4_single_vod_wiring as sv_wiring, step6_title, step_io

    known = {"礼墨Sumi": ["礼墨Sumi", "礼墨"], "安晚awa": ["安晚awa", "安晚"]}
    date = "2026-11-24"
    seg = tmp_path / "discover" / date / "seg1"
    seg.mkdir(parents=True)
    chat = ["北老师笑死"] * 5 + ["二叔也在现场同框"] * 4
    body = "".join(f'<d p="{i + 1}.0,1,25,16777215,0,0,0,0">{t}</d>' for i, t in enumerate(chat))
    (seg / "source.xml").write_text(
        f'<?xml version="1.0" encoding="utf-8"?><i><BililiveRecorderRecordInfo title="一个人的电影吗那很好了" />{body}</i>',
        encoding="utf-8",
    )
    dummy: Any = SimpleNamespace(cpa=None, remote=None, lookup=None)
    with patch.object(collab_guests, "streamers", return_value=known), patch.object(collab_guests, "all_person_surfaces", return_value=[]):
        scfg, _ = discover_guests.estimate_day_session(
            tmp_path, date, [seg], dummy,
            dynamics_reader=lambda _m: ({"李豆沙": []}, []),
            judge_asker=lambda _p: '{"in_call":[],"not_in_call":[]}',
        )

    cues = [(0.0, 4.0, "大家快看看这个盒子里有什么"), (4.0, 16.0, "哇这个居然是限量版太离谱了吧哈哈哈哈")]
    preds_multi = [
        *[{"id": f"h{i}", "ok": True, "_s_ms": i * 1000, "_e_ms": (i + 1) * 1000, "probs": {"李豆沙": 0.94, "礼墨Sumi": 0.03, "安晚awa": 0.03}} for i in range(4)],
        *[{"id": f"g{i}", "ok": True, "_s_ms": 4000 + i * 1000, "_e_ms": 5000 + i * 1000, "probs": {"李豆沙": 0.05, "礼墨Sumi": 0.48, "安晚awa": 0.47}} for i in range(12)],
    ]
    ctx, cdir = _r3_build_step4_clip(tmp_path, "cc_rb", scfg.as_session_block(), cues, preds_multi)

    # Pass 1: SOLO -> COLLEAGUE_COLLAB_OPEN + rewind
    _o4_1, o6_1 = _r3_run_step4_and_step6(ctx, known)
    assert o6_1.rewind == step6_title.REWIND_SPEAKER
    assert step_io.linked_session(ctx.session) is True

    # Pass 2: rewind converges without oscillation
    _o4_2, o6_2 = _r3_run_step4_and_step6(ctx, known)
    assert o6_2.rewind == ()
    assert json.loads((cdir / presence.PATH).read_text(encoding="utf-8"))["regime"] == "LINKED_COLLAB"

    # Pass 3: audio settles to pure host (0 guest cues) -> stale live_multi_speech MUST be purged
    preds_solo = [{"id": f"hs{i}", "ok": True, "probs": {"李豆沙": 0.96, "礼墨Sumi": 0.02, "安晚awa": 0.02}} for i in range(16)]
    units_solo = [{"id": f"hs{i}", "seg": "cc_rb", "s": i * 1000, "e": (i + 1) * 1000, "lw": (i + 1) * 1000, "cue": (i % 2) + 1} for i in range(16)]
    (cdir / "speaker" / "chunks-units.json").write_text(json.dumps({"units": units_solo}), encoding="utf-8")
    (cdir / "speaker" / "chunks-pred.json").write_text(json.dumps({"predictions": preds_solo}), encoding="utf-8")
    _o4_3, o6_3 = _r3_run_step4_and_step6(ctx, known)
    rec_3 = json.loads((tmp_path / collab_guests.CACHE.format(date=date)).read_text(encoding="utf-8"))
    assert rec_3["clips"]["cc_rb"]["live_multi_speech"] is False
    assert rec_3["clips"]["cc_rb"]["subtitles"] == {}
    assert rec_3["interaction_regime"] == "SOLO" and rec_3["is_multi_state"] is False
    assert step_io.linked_session(ctx.session) is False
    assert sv_wiring._single_vod_skip_reason(ctx) == "solo_or_callin_regime"
    _assert_solo_and_paid_blocked(tmp_path, "cc_rb", ctx.session)
    assert o6_3.rewind == step6_title.REWIND_SPEAKER

    # Pass 4: converges cleanly at SOLO with rewind=()
    _o4_4, o6_4 = _r3_run_step4_and_step6(ctx, known)
    assert o6_4.rewind == ()
    assert step_io.linked_session(ctx.session) is False
    assert collab_guests.needed(ctx, heard=None) is False

    # Direct cache-level stale guard: even if ctx.session is already solo, stale live_multi_speech in cache triggers needed()
    cache_path = tmp_path / collab_guests.CACHE.format(date=date)
    rec_stale = json.loads(cache_path.read_text(encoding="utf-8"))
    rec_stale["clips"]["cc_rb"]["live_multi_speech"] = True
    cache_path.write_text(json.dumps(rec_stale, ensure_ascii=False, indent=1), encoding="utf-8")
    assert collab_guests.needed(ctx, heard=None) is True


def test_ce_r3_2_open_set_collab_respects_has_nonhost_voice_false() -> None:
    """CE-R3-2: On open-set collab days (`is_multi_state=True, peer_guests=()`), a pure-solo
    segment (`has_nonhost_voice=False`) MUST strip `collab` so it cannot bypass `daily_cap=3`
    as a seat-free `must_cut`, while `has_nonhost_voice=True` and `None` (unavailable voiceprint)
    still preserve `collab`."""
    from src.autoslice.manual_lane import core_draws

    asset = core_draws.load()
    assert asset is not None

    def _entry(nh: bool | None) -> dict[str, Any]:
        e: dict[str, Any] = {
            "candidate_id": f"cand_{nh}",
            "hook": "单人开场吐槽",
            "text": "单人开场吐槽今天好冷 自己玩一会游戏",
            "core_draws": {
                "version": asset["version"],
                "draws": ["collab"],
                "why": "开场吐槽",
                "story": "person",
                "role": "party",
                "her_line": "今天好冷",
                "understood": True,
                "missing": "",
                "dropped": [],
            },
        }
        if nh is not None:
            e["has_nonhost_voice"] = nh
        return e

    # Open-set collab: has_nonhost_voice=False strips collab (not must_cut -> takes_seat=False, points=0)
    e_false = _entry(False)
    assert core_draws._collab_peer_active(e_false, (), is_multi_state=True) is False
    assert core_draws.must_cut(e_false, asset, peer_guests=(), is_multi_state=True) == []
    assert core_draws.takes_seat(e_false, asset, peer_guests=(), is_multi_state=True) is False
    assert core_draws.points(e_false, asset, peer_guests=(), is_multi_state=True) == 0.0

    # Open-set collab: has_nonhost_voice=True and None (missing) preserve collab
    for nh_val in (True, None):
        e_ok = _entry(nh_val)
        assert core_draws._collab_peer_active(e_ok, (), is_multi_state=True) is True
        assert core_draws.must_cut(e_ok, asset, peer_guests=(), is_multi_state=True) == ["collab"]
        assert core_draws.takes_seat(e_ok, asset, peer_guests=(), is_multi_state=True) is False

    # Named collab parity: has_nonhost_voice=False without guest mention also strips collab
    assert core_draws.must_cut(e_false, asset, peer_guests=("礼墨Sumi",), is_multi_state=True) == []
    # Solo day: strips collab regardless of has_nonhost_voice
    assert core_draws.must_cut(_entry(True), asset, peer_guests=(), is_multi_state=False) == []
