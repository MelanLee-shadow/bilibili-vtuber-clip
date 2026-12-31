"""Pure collaboration regime & guest confirmation core (isomorphic to `specs/CollabRegimeSpec.hs`).

Zero relative imports so this module loads cleanly both as a package member and under
`contract-gate diff-oracle` file-path loading.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from enum import Enum
from typing import Any

from src.autoslice.base._contracts import ensure, require


class SessionRegime(str, Enum):
    """Four-element closed interaction regime lattice."""

    SOLO = "SOLO"
    VIEWER_CALLIN = "VIEWER_CALLIN"
    COLLEAGUE_COLLAB_OPEN = "COLLEAGUE_COLLAB_OPEN"
    COLLEAGUE_COLLAB_NAMED = "COLLEAGUE_COLLAB_NAMED"


class AudioSupportState(str, Enum):
    """Three-valued closed acoustic observation lattice separating unobserved, solo-verified, and multi-verified audio."""

    AUDIO_UNOBSERVED = "AUDIO_UNOBSERVED"
    AUDIO_SOLO_OBSERVED = "AUDIO_SOLO_OBSERVED"
    AUDIO_MULTI_OBSERVED = "AUDIO_MULTI_OBSERVED"


VALID_SESSION_REGIMES: frozenset[str] = frozenset(r.value for r in SessionRegime)
VALID_AUDIO_SUPPORT_STATES: frozenset[str] = frozenset(s.value for s in AudioSupportState)
DEFAULT_COMMON_EXCLUSIONS: tuple[str, ...] = ("无奈", "奈何", "奈斯")


@require(
    lambda total_candidate_hits, confirmed_count, guest_count: (
        total_candidate_hits >= 0 and confirmed_count >= 0 and guest_count >= 0
    )
)
@ensure(
    lambda xml_ingested, room_title, total_candidate_hits, local_xml_nonempty, result: (
        isinstance(result, bool)
        and result == (
            (not xml_ingested)
            and local_xml_nonempty
            and (not room_title.strip())
            and total_candidate_hits == 0
        )
    )
)
def is_degraded_record(
    xml_ingested: bool,
    room_title: str,
    total_candidate_hits: int,
    confirmed_count: int,
    guest_count: int,
    local_xml_nonempty: bool,
) -> bool:
    """P1 & B3: True iff a pre-XML cache has empty room_title and zero candidate hits while local XML is non-empty.

    Stale polluted `confirmed_count` / `guest_count` entries from pre-XML runs never suppress self-healing.
    """
    _ = (confirmed_count, guest_count)
    return (
        (not xml_ingested)
        and local_xml_nonempty
        and (not room_title.strip())
        and total_candidate_hits == 0
    )


@require(lambda total_chunks, base_min_chunks: total_chunks >= 0 and base_min_chunks >= 1)
@ensure(
    lambda total_chunks, is_segment, base_min_chunks, result: (
        isinstance(result, int)
        and result >= 1
        and (not (is_segment and total_chunks == 0) or result >= max(25, base_min_chunks))
        and (not (is_segment and total_chunks >= 700) or result >= 25)
        and (not (is_segment and total_chunks >= base_min_chunks) or result <= total_chunks)
        and (not (total_chunks > 0) or result >= (base_min_chunks if is_segment else 3))
    )
)
def voice_min_chunks_for_window(
    total_chunks: int,
    is_segment: bool,
    base_min_chunks: int = 4,
) -> int:
    """P5: Scale-homogeneous voiceprint threshold using exact rational integer ceilings (0-ULP drift vs Haskell)."""
    n = max(0, int(total_chunks))
    base = max(1, int(base_min_chunks))
    if is_segment:
        if n == 0:
            return max(25, base)
        scaled_seg = (7 * n + 199) // 200
        return max(base, scaled_seg)
    if n == 0:
        return base
    floor_base = min(base, 3) + (1 if n >= 75 else 0)
    scaled_clip = (n + 24) // 25
    return max(3, floor_base, scaled_clip)


@require(lambda total_chunks, base_min_chunks: total_chunks >= 0 and base_min_chunks >= 1)
@ensure(
    lambda total_chunks, base_min_chunks, result: (
        isinstance(result, int)
        and result >= base_min_chunks
        and result <= voice_min_chunks_for_window(total_chunks, True, base_min_chunks)
        and (total_chunks != 0 or result >= max(16, base_min_chunks))
        and (not (total_chunks >= base_min_chunks) or result <= total_chunks)
        and (not (total_chunks >= 800) or result >= 16)
    )
)
def open_nonhost_min_chunks(
    total_chunks: int,
    base_min_chunks: int = 4,
) -> int:
    """P3 & P5: Scale-homogeneous open-set non-host audio threshold (2.0% = ceil(N/50), floor base_min_chunks).

    Strictly <= closed-set single-peer segment threshold for all N >= 0, rejecting sub-2% solo noise (e.g. 1/800)
    while accepting open-set OOD/unprofiled non-host speech (e.g. 25/800 or 200/800).
    """
    n = max(0, int(total_chunks))
    base = max(1, int(base_min_chunks))
    if n == 0:
        return max(16, base)
    scaled = (n + 49) // 50
    return max(base, scaled)


@require(
    lambda seg_total_chunks, seg_open_nonhost_chunks, seg_open_multi_segs, observed_clips, nonmedia_live_multi_clips, base_min_chunks: (
        seg_total_chunks >= 0
        and seg_open_nonhost_chunks >= 0
        and seg_open_multi_segs >= 0
        and observed_clips >= 0
        and nonmedia_live_multi_clips >= 0
        and base_min_chunks >= 1
    )
)
@ensure(
    lambda has_seg_vp, seg_total_chunks, seg_open_nonhost_chunks, seg_open_multi_segs, observed_clips, nonmedia_live_multi_clips, base_min_chunks, result: (
        isinstance(result, AudioSupportState)
        and result.value in VALID_AUDIO_SUPPORT_STATES
        and (
            not (nonmedia_live_multi_clips >= 1 or seg_open_multi_segs >= 1)
            or result is AudioSupportState.AUDIO_MULTI_OBSERVED
        )
        and (
            not (
                nonmedia_live_multi_clips == 0
                and seg_open_multi_segs == 0
                and has_seg_vp
                and seg_total_chunks >= 20
                and seg_open_nonhost_chunks < open_nonhost_min_chunks(seg_total_chunks, base_min_chunks)
            )
            or result is AudioSupportState.AUDIO_SOLO_OBSERVED
        )
        and (
            not (
                nonmedia_live_multi_clips == 0
                and seg_open_multi_segs == 0
                and (not has_seg_vp or seg_total_chunks < 20)
                and observed_clips >= 1
            )
            or result is AudioSupportState.AUDIO_SOLO_OBSERVED
        )
    )
)
def classify_audio_support(
    *,
    has_seg_vp: bool,
    seg_total_chunks: int,
    seg_open_nonhost_chunks: int,
    seg_open_multi_segs: int,
    observed_clips: int,
    nonmedia_live_multi_clips: int,
    base_min_chunks: int = 4,
) -> AudioSupportState:
    """Classify session-level open-set acoustic support into {AUDIO_UNOBSERVED, AUDIO_SOLO_OBSERVED, AUDIO_MULTI_OBSERVED}."""
    if nonmedia_live_multi_clips >= 1 or seg_open_multi_segs >= 1:
        return AudioSupportState.AUDIO_MULTI_OBSERVED
    if has_seg_vp and seg_total_chunks >= 20:
        thr = open_nonhost_min_chunks(seg_total_chunks, base_min_chunks)
        if seg_open_nonhost_chunks >= thr:
            return AudioSupportState.AUDIO_MULTI_OBSERVED
        return AudioSupportState.AUDIO_SOLO_OBSERVED
    if observed_clips >= 1:
        return AudioSupportState.AUDIO_SOLO_OBSERVED
    return AudioSupportState.AUDIO_UNOBSERVED


@require(
    lambda voice_clips_passed, routes_needed, voice_min_clips: (
        voice_clips_passed >= 0 and routes_needed >= 1 and voice_min_clips >= 1
    )
)
@ensure(
    lambda in_prior_confirmed, is_chat, has_linked, subtitles_passed, peers_passed, result: (
        isinstance(result, tuple)
        and len(result) == 3
        and isinstance(result[0], bool)
        and isinstance(result[1], int)
        and 0 <= result[1] <= 4
        and isinstance(result[2], bool)
        and (
            in_prior_confirmed
            or is_chat
            or has_linked
            or subtitles_passed
            or peers_passed
            or (not result[0] and not result[2] and result[1] == 0)
        )
    )
)
def confirm_candidate(
    *,
    in_prior_confirmed: bool,
    is_chat: bool,
    has_linked: bool,
    voice_clips_passed: int,
    subtitles_passed: bool,
    peers_passed: bool,
    callin_regime_veto: bool,
    routes_needed: int = 2,
    voice_min_clips: int = 2,
) -> tuple[bool, int, bool]:
    """P3 & P4: Per-candidate locally independent confirmation lattice returning (confirmed, route_count, voice_used)."""
    r_need = max(1, int(routes_needed))
    v_min = max(1, int(voice_min_clips))
    has_non_voice = bool(is_chat or has_linked or subtitles_passed or peers_passed)
    voice_usable = (not callin_regime_veto) and has_non_voice
    r_linked = bool(is_chat and has_linked)
    voice_req = 1 if is_chat else v_min
    r_voice = bool(voice_usable and voice_clips_passed >= voice_req)
    r_sub = bool(subtitles_passed)
    r_peers = bool(peers_passed)
    route_count = int(r_linked) + int(r_voice) + int(r_sub) + int(r_peers)
    req_routes = 1 if is_chat else r_need
    confirmed = bool(in_prior_confirmed or route_count >= req_routes)
    return confirmed, route_count, r_voice


@require(
    lambda named_guest_count, chat_callin_hits, chat_group_peer_hits, nonmedia_live_multi_clips, callin_clips, audio_support: (
        named_guest_count >= 0
        and chat_callin_hits >= 0
        and chat_group_peer_hits >= 0
        and nonmedia_live_multi_clips >= 0
        and callin_clips >= 0
        and (audio_support is None or isinstance(audio_support, AudioSupportState))
    )
)
@ensure(
    lambda named_guest_count, audio_support, result: (
        isinstance(result, SessionRegime)
        and result.value in VALID_SESSION_REGIMES
        and (not (named_guest_count >= 1) or result is SessionRegime.COLLEAGUE_COLLAB_NAMED)
        and (
            not (named_guest_count == 0 and audio_support is AudioSupportState.AUDIO_SOLO_OBSERVED)
            or result is not SessionRegime.COLLEAGUE_COLLAB_OPEN
        )
    )
)
def classify_session_regime(
    *,
    named_guest_count: int,
    title_collab_cue: bool,
    title_callin_cue: bool,
    chat_callin_hits: int,
    chat_group_peer_hits: int,
    nonmedia_live_multi_clips: int,
    callin_clips: int,
    audio_support: AudioSupportState | None = None,
) -> SessionRegime:
    """P2: Total 4-state session interaction regime classifier coupled with 3-state acoustic evidence."""
    if named_guest_count >= 1:
        return SessionRegime.COLLEAGUE_COLLAB_NAMED
    callin_dominant = bool(
        title_callin_cue
        or (
            not title_collab_cue
            and (chat_callin_hits >= 5 or (callin_clips >= 1 and nonmedia_live_multi_clips == 0))
        )
    )
    if callin_dominant:
        return SessionRegime.VIEWER_CALLIN
    eff_audio = (
        audio_support
        if audio_support is not None
        else (
            AudioSupportState.AUDIO_MULTI_OBSERVED
            if nonmedia_live_multi_clips >= 1
            else AudioSupportState.AUDIO_UNOBSERVED
        )
    )
    if eff_audio is AudioSupportState.AUDIO_SOLO_OBSERVED:
        open_collab = False
    elif eff_audio is AudioSupportState.AUDIO_UNOBSERVED:
        open_collab = bool(title_collab_cue and chat_group_peer_hits >= 5)
    else:
        open_collab = bool(
            (title_collab_cue and (chat_group_peer_hits >= 3 or nonmedia_live_multi_clips >= 1))
            or (nonmedia_live_multi_clips >= 1 and chat_group_peer_hits >= 5)
        )
    if open_collab:
        return SessionRegime.COLLEAGUE_COLLAB_OPEN
    return SessionRegime.SOLO


@require(lambda regime: isinstance(regime, SessionRegime))
@ensure(lambda regime, result: result == (regime in (SessionRegime.COLLEAGUE_COLLAB_OPEN, SessionRegime.COLLEAGUE_COLLAB_NAMED)))
def is_multi_state(regime: SessionRegime) -> bool:
    """Contract Surface A projection from SessionRegime."""
    return regime in (SessionRegime.COLLEAGUE_COLLAB_OPEN, SessionRegime.COLLEAGUE_COLLAB_NAMED)


@require(lambda regime: isinstance(regime, SessionRegime))
@ensure(lambda regime, raw_has_collab, result: result == (raw_has_collab and is_multi_state(regime)))
def must_cut_keep_collab(regime: SessionRegime, raw_has_collab: bool) -> bool:
    """P9: core_draws must_cut collab admission gate."""
    return bool(raw_has_collab and is_multi_state(regime))


@require(lambda ok_vp_count, ok_vp_with_text_count, min_hits: ok_vp_count >= 0 and ok_vp_with_text_count >= 0 and min_hits >= 1)
@ensure(
    lambda ok_vp_count, ok_vp_with_text_count, result: (
        isinstance(result, bool) and (not (ok_vp_count <= 1 and ok_vp_with_text_count == 0) or not result)
    )
)
def is_played_media_frames(
    ok_vp_count: int,
    ok_vp_with_text_count: int,
    min_hits: int = 1,
) -> bool:
    """P7: 6-frame structured played-media predicate blocking 1/6 subtitle-less false positives."""
    h_min = max(1, int(min_hits))
    return (ok_vp_count >= max(2, h_min)) or (ok_vp_count >= max(1, h_min) and ok_vp_with_text_count >= 1)


@require(lambda regime: isinstance(regime, SessionRegime))
@ensure(
    lambda regime, is_callin_clip, config_enabled, audio_verified, result: (
        result
        == (
            is_multi_state(regime)
            and (not is_callin_clip)
            and config_enabled
            and (regime is SessionRegime.COLLEAGUE_COLLAB_NAMED or audio_verified)
        )
    )
)
def single_vod_allowed(
    regime: SessionRegime,
    is_callin_clip: bool,
    config_enabled: bool,
    audio_verified: bool = True,
) -> bool:
    """P8: R2 cost absorbing barrier for _try_single_vod_infer (open-set collabs require acoustic verification)."""
    return bool(
        is_multi_state(regime)
        and (not is_callin_clip)
        and config_enabled
        and (regime is SessionRegime.COLLEAGUE_COLLAB_NAMED or audio_verified)
    )


@require(lambda raw: isinstance(raw, str))
@ensure(lambda result: isinstance(result, str) and result in VALID_SESSION_REGIMES)
def normalize_regime_key(raw: str) -> str:
    """Idempotent canonicalizer for persisted interaction_regime keys."""
    cleaned = re.sub(r"[\s\-]+", "_", raw.strip()).upper()
    if cleaned in VALID_SESSION_REGIMES:
        return cleaned
    return SessionRegime.SOLO.value


_HONORIFIC_ALLOWED_PREV: frozenset[str] = frozenset({"我", "的", "她", "他", "是", "找", "跟", "和", "给", "问"})


def _mark_exclusions(text: str, occupied: list[bool], common_exclusions: Sequence[str]) -> None:
    for ex in common_exclusions:
        if not ex:
            continue
        start = text.find(ex)
        while start >= 0:
            for idx in range(start, start + len(ex)):
                occupied[idx] = True
            start = text.find(ex, start + 1)


def _is_repeated_seam(text: str, surface: str, at: int) -> bool:
    n = len(surface)
    for j in range(1, n):
        twice = (surface[n - j:] + surface[:n - j]) * 2
        st = at - j
        if (st >= 0 and text[st:st + 2 * n] == twice) or (st >= n and text[st - n:st + n] == twice):
            return True
    return False


def _is_prefixed_honorific(text: str, surface: str, at: int) -> bool:
    if surface not in ("老师", "导师") or at <= 0:
        return False
    prev = text[at - 1]
    return "\u4e00" <= prev <= "\u9fff" and prev not in _HONORIFIC_ALLOWED_PREV


def _find_surface_spans(
    text: str,
    surface: str,
    latin_min_letters: int,
    common_set: set[str],
) -> list[tuple[int, int]]:
    if not surface.isascii():
        n = len(surface)
        if n < 2:
            return []
        spans: list[tuple[int, int]] = []
        at = text.find(surface)
        while at >= 0:
            if not _is_repeated_seam(text, surface, at) and not _is_prefixed_honorific(text, surface, at):
                spans.append((at, at + n))
            at = text.find(surface, at + 1)
        return spans
    if any(ch.isdigit() for ch in surface) and not any(ch.isalpha() for ch in surface):
        return [
            (m.start(), m.end())
            for m in re.finditer(rf"(?<![A-Za-z0-9.]){re.escape(surface)}(?![A-Za-z0-9]|\.\d)", text, re.ASCII)
        ]
    if sum(ch.isalpha() for ch in surface) >= latin_min_letters and surface.lower() not in common_set:
        return [
            (m.start(), m.end())
            for m in re.finditer(
                rf"(?<![A-Za-z0-9]){re.escape(surface)}(?![A-Za-z0-9])", text, re.ASCII | re.IGNORECASE
            )
        ]
    return []


@require(lambda text, latin_min_letters: isinstance(text, str) and latin_min_letters >= 1)
@ensure(lambda target_spellings, result: isinstance(result, list) and all(name in target_spellings for name in result))
def match_longest_entities(
    text: str,
    target_spellings: Mapping[str, Sequence[str]],
    masker_surfaces: Sequence[str] = (),
    common_exclusions: Sequence[str] = DEFAULT_COMMON_EXCLUSIONS,
    *,
    latin_min_letters: int = 2,
    latin_common_words: Collection[str] = (),
) -> list[str]:
    """P6: Greedy non-overlapping longest-surface-first entity matcher with common-word & full-person masking."""
    if not text:
        return []
    occupied = [False] * len(text)
    _mark_exclusions(text, occupied, common_exclusions)

    common_set = {w.lower() for w in latin_common_words}
    surface_to_targets: dict[str, list[str]] = {}
    all_surfaces: set[str] = {ms for ms in masker_surfaces if ms}
    for ent, spellings in target_spellings.items():
        for s in spellings:
            if s:
                surface_to_targets.setdefault(s, []).append(ent)
                all_surfaces.add(s)

    matched: set[str] = set()
    for surface in sorted(all_surfaces, key=lambda s: (-len(s), s)):
        spans = _find_surface_spans(text, surface, latin_min_letters, common_set)
        targets = surface_to_targets.get(surface)
        for a, b in spans:
            if not any(occupied[a:b]):
                for idx in range(a, b):
                    occupied[idx] = True
                if targets:
                    matched.update(targets)

    return [ent for ent in target_spellings if ent in matched]


@require(lambda case: isinstance(case, Mapping))
@ensure(
    lambda result: (
        isinstance(result, dict)
        and set(result.keys()) == {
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
    )
)
def oracle_evaluate(case: Mapping[str, Any]) -> dict[str, Any]:
    """Differential oracle target matching `specs/CollabRegimeSpec.hs --emit-cases`."""
    cache_exists = bool(case["cache_exists"])
    c_degraded = cache_exists and is_degraded_record(
        xml_ingested=bool(case["xml_ingested"]),
        room_title="title" if bool(case["room_title_nonempty"]) else "",
        total_candidate_hits=int(case["total_candidate_hits"]),
        confirmed_count=int(case["confirmed_count"]),
        guest_count=int(case["guest_count"]),
        local_xml_nonempty=bool(case["local_xml_nonempty"]),
    )
    v_thr = voice_min_chunks_for_window(
        total_chunks=int(case["voice_total_chunks"]),
        is_segment=bool(case["voice_is_segment"]),
        base_min_chunks=int(case["voice_base_min_chunks"]),
    )
    open_thr = open_nonhost_min_chunks(
        total_chunks=int(case["audio_seg_total_chunks"]),
        base_min_chunks=int(case["voice_base_min_chunks"]),
    )
    aud_sup = classify_audio_support(
        has_seg_vp=bool(case["audio_has_seg_vp"]),
        seg_total_chunks=int(case["audio_seg_total_chunks"]),
        seg_open_nonhost_chunks=int(case["audio_seg_open_nonhost_chunks"]),
        seg_open_multi_segs=int(case["audio_seg_open_multi_segs"]),
        observed_clips=int(case["audio_observed_clips"]),
        nonmedia_live_multi_clips=int(case["regime_live_multi_clips"]),
        base_min_chunks=int(case["voice_base_min_chunks"]),
    )
    c_conf, c_routes, _ = confirm_candidate(
        in_prior_confirmed=bool(case["cand_prior_confirmed"]),
        is_chat=bool(case["cand_is_chat"]),
        has_linked=bool(case["cand_has_linked"]),
        voice_clips_passed=int(case["cand_voice_clips_passed"]),
        subtitles_passed=bool(case["cand_subtitles_passed"]),
        peers_passed=bool(case["cand_peers_passed"]),
        callin_regime_veto=bool(case["cand_callin_veto"]),
        routes_needed=int(case["cand_routes_needed"]),
        voice_min_clips=int(case["cand_voice_min_clips"]),
    )
    reg = classify_session_regime(
        named_guest_count=int(case["regime_named_guests"]),
        title_collab_cue=bool(case["regime_title_collab"]),
        title_callin_cue=bool(case["regime_title_callin"]),
        chat_callin_hits=int(case["regime_chat_callin_hits"]),
        chat_group_peer_hits=int(case["regime_chat_group_hits"]),
        nonmedia_live_multi_clips=int(case["regime_live_multi_clips"]),
        callin_clips=int(case["regime_callin_clips"]),
        audio_support=aud_sup,
    )
    multi = is_multi_state(reg)
    keep_c = must_cut_keep_collab(reg, bool(case["raw_has_collab"]))
    pm = is_played_media_frames(
        ok_vp_count=int(case["media_vp_hits"]),
        ok_vp_with_text_count=int(case["media_vp_text_hits"]),
        min_hits=int(case["media_min_hits"]),
    )
    vod = single_vod_allowed(
        reg,
        bool(case["is_callin_clip"]),
        bool(case["single_vod_enabled"]),
        audio_verified=(aud_sup is AudioSupportState.AUDIO_MULTI_OBSERVED),
    )
    return {
        "cache_degraded": c_degraded,
        "voice_threshold": v_thr,
        "open_nonhost_threshold": open_thr,
        "audio_support": aud_sup.value,
        "candidate_confirmed": c_conf,
        "route_count": c_routes,
        "regime": reg.value,
        "is_multi_state": multi,
        "must_cut_keep_collab": keep_c,
        "played_media": pm,
        "single_vod_allowed": vod,
    }
