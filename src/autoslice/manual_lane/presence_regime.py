"""Pure five-regime speaker presence ADT, nickname sanitizer, and Haskell differential oracle bridge.

Zero relative imports so this module loads cleanly both as a package member and under
`contract-gate diff-oracle` file-path loading.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping
from typing import Any, Literal, cast

from src.autoslice.base._contracts import ensure, require

Regime = Literal["HOST_ONLY", "PLAYED_MEDIA", "BROADCAST_ONLY", "LIVE_CALLIN", "LINKED_COLLAB"]
VALID_REGIMES: frozenset[str] = frozenset({"HOST_ONLY", "PLAYED_MEDIA", "BROADCAST_ONLY", "LIVE_CALLIN", "LINKED_COLLAB"})
RESERVED_ROLE_WORDS: frozenset[str] = frozenset({
    "嘉宾", "连线", "观众", "主播", "舰长", "提督", "总督", "水友", "老板",
    "队友", "群友", "网友", "粉丝", "路人", "朋友", "老师", "大佬", "兄弟",
    "姐妹", "大哥", "大姐", "大家", "各位", "你们", "我们", "咱们", "本人",
    "对面", "那位", "这位", "有人", "别人",
})


@require(lambda total_s, run_s: math.isfinite(total_s) and math.isfinite(run_s) and total_s >= 0.0 and run_s >= 0.0)
@ensure(lambda result: result in VALID_REGIMES)
def settle_piece_regime(
    *,
    is_colleague_collab: bool,
    has_nonhost_cue: bool,
    owner_external: bool,
    has_peer_known_or_voice: bool,
    is_played_media: bool,
    all_aligned_broadcast: bool,
    total_s: float,
    run_s: float,
    moss_kind: Literal["none", "same_voice_split", "distinct_cluster"],
    moss_cos_gap_bp: int = 0,
    moss_cluster_dur_ms: int = 0,
    weak_confirmed: bool = False,
) -> Regime:
    """Pure 5-state regime partition isomorphic to `specs/SpeakerPresenceSpec.hs:settlePieceRegime`."""
    if is_colleague_collab:
        return "LINKED_COLLAB" if (has_nonhost_cue or owner_external or has_peer_known_or_voice) else "HOST_ONLY"
    if owner_external:
        return "LIVE_CALLIN"
    if not has_nonhost_cue:
        return "HOST_ONLY"
    if is_played_media:
        return "PLAYED_MEDIA"
    if all_aligned_broadcast:
        return "BROADCAST_ONLY"
    total_ms = int(round(total_s * 1000.0))
    run_ms = int(round(run_s * 1000.0))
    not_sus = total_ms > 8000 or run_ms > 4000
    is_sus = 0 < total_ms <= 8000 and run_ms <= 4000
    if moss_kind == "same_voice_split":
        live_acoustic = False
    elif moss_kind == "distinct_cluster":
        live_acoustic = moss_cos_gap_bp >= 500 and (moss_cluster_dur_ms >= 8000 or not_sus or weak_confirmed)
    else:
        live_acoustic = not_sus and not is_sus
    return "LIVE_CALLIN" if live_acoustic else "HOST_ONLY"


@ensure(lambda result: isinstance(result, str) and len(result.strip()) > 0 and result.strip() != "嘉宾")
def sanitize_callin_nick(
    raw_nick: str | None,
    host_names: Collection[str] = (),
    peer_names: Collection[str] = (),
) -> str:
    """Idempotent nickname sanitizer for LIVE_CALLIN pills; never emits '嘉宾' or reserved role words."""
    if not isinstance(raw_nick, str):
        return "连线"
    cleaned = raw_nick.strip()
    if not cleaned or cleaned == "嘉宾":
        return "连线"
    banned = {str(w).strip().lower() for w in (*host_names, *peer_names, *RESERVED_ROLE_WORDS) if str(w).strip()}
    return "连线" if cleaned.lower() in banned else cleaned


@ensure(
    lambda result: isinstance(result, dict)
    and result["piece_regime"] in VALID_REGIMES
    and isinstance(result["sanitized_nick"], str) and result["sanitized_nick"] != "嘉宾"
)
def oracle_evaluate(inp: Mapping[str, Any]) -> dict[str, Any]:
    """Python counterpart of `specs/SpeakerPresenceSpec.hs --emit-cases` for `contract-gate diff-oracle`."""
    rel = str(inp["social_rel"])
    raw_collab = bool(inp["raw_collab"])
    story = str(inp["story"])
    role = str(inp["role"])
    eff_collab = raw_collab and rel == "COLLEAGUE_COLLAB"
    must_cut_flag = eff_collab and story == "person" and role == "party"
    pts_x10 = 94 if (eff_collab and role == "party" and story in ("person", "self", "gag")) else 0

    ve = inp["voice_evidence"]
    moss = ve["moss_obs"]
    mk = str(moss["kind"])
    piece_regime = settle_piece_regime(
        is_colleague_collab=(rel == "COLLEAGUE_COLLAB"),
        has_nonhost_cue=bool(ve["has_nonhost_cue"]),
        owner_external=bool(ve["owner_external"]),
        has_peer_known_or_voice=bool(ve["has_peer_known_or_voice"]),
        is_played_media=bool(ve["is_played_media"]),
        all_aligned_broadcast=bool(ve["all_aligned_broadcast"]),
        total_s=int(ve["nonhost_total_ms"]) / 1000.0,
        run_s=int(ve["nonhost_run_ms"]) / 1000.0,
        moss_kind=cast(Literal["none", "same_voice_split", "distinct_cluster"], mk),
        moss_cos_gap_bp=int(moss.get("cos_gap_bp", 0)),
        moss_cluster_dur_ms=int(moss.get("cluster_dur_ms", 0)),
        weak_confirmed=bool(ve["weak_confirmed"]),
    )
    has_guest = bool(inp["has_guest_cue"])
    pills_on = piece_regime in ("LIVE_CALLIN", "LINKED_COLLAB") and has_guest
    host_short = str(inp["host_short"])
    host_names = [host_short, *[str(x) for x in inp["host_aliases"]]]
    peer_names = [str(x) for x in inp["peer_names"]]
    raw_nick = inp.get("raw_nick")
    san_nick = sanitize_callin_nick(raw_nick if isinstance(raw_nick, str) else None, host_names, peer_names)

    cs = inp["cue_style"]
    cs_kind = str(cs["kind"])
    cue_pill: str | None = None
    if pills_on:
        if cs_kind == "host":
            cue_pill = host_short.strip() or "主播"
        elif cs_kind == "guest_named":
            pname = str(cs.get("name") or "")
            cue_pill = (pname.strip() or "嘉宾") if piece_regime == "LINKED_COLLAB" else sanitize_callin_nick(pname, host_names, peer_names)
        elif cs_kind == "guest_generic":
            if piece_regime == "LINKED_COLLAB":
                cue_pill = raw_nick.strip() if isinstance(raw_nick, str) and raw_nick.strip() else "嘉宾"
            else:
                cue_pill = san_nick

    rp = inp["rapid_push_up"]
    prev_on = str(rp["prev_regime"]) in ("LIVE_CALLIN", "LINKED_COLLAB") and bool(rp["prev_has_guest"])
    prev_cs = rp["prev_style"]
    allow_push = (
        int(rp["prev_piece"]) == int(rp["cur_piece"])
        and prev_on and pills_on
        and prev_cs.get("kind") != "default" and cs_kind != "default"
        and prev_cs != cs
        and int(rp["gap_ms"]) <= 500
    )

    s9 = inp["step9"]
    direction = str(s9["direction"])
    aligned_bcast = bool(s9["cue_aligned_broadcast"])
    has_ev = bool(s9["has_content_evidence"])
    if direction == "SAME_SPEAKER":
        s9_policy, s9_ok = "ALLOW_NO_CHANGE", True
    elif direction == "GUEST_TO_HOST" or piece_regime in ("LIVE_CALLIN", "LINKED_COLLAB") or aligned_bcast:
        s9_policy, s9_ok = "ALLOW_WITH_CONTENT_EVIDENCE", has_ev
    elif piece_regime == "HOST_ONLY":
        s9_policy, s9_ok = "REFUSE_HOST_ONLY", False
    else:
        s9_policy, s9_ok = f"REFUSE_NON_LIVE:{piece_regime}", False

    return {
        "collab_admission": {"effective_collab": eff_collab, "must_cut": must_cut_flag, "points_x10": pts_x10},
        "piece_regime": piece_regime,
        "pills_enabled": pills_on,
        "sanitized_nick": san_nick,
        "cue_pill": cue_pill,
        "allow_rapid_push_up": allow_push,
        "step9_policy": s9_policy,
        "step9_admitted": s9_ok,
    }
