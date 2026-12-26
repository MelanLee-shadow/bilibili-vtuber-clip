"""按录制日期的配额授权面——话题与歌切名额的唯一政策来源。

`4af4a88` 事故：频道的要求是一条
**按日期**的裁定，却被写进了游戏 lane 的全局常量（`GAME_SESSION_TALK_PICK_CAP`
10→20、`GAME_SESSION_EXTRA_SLOT_MIN_SCORE` 90→85）。8/8 的 session_game_context
是 NO_MATCH，游戏 lane 根本不触发——那次改动**没管到 8/8**，却把全库唯一
RESOLVED 的游戏日 **8/7 回溯放宽了**，四条 89.0/87.25/86.75/86.0 因此进席
（考据内部设计文档留存）。

根因不是那两个数字，而是 cap 与分数门**每个 tick 由常量实时重算**、state 里没有
「该候选准入时生效的政策」——于是任何一次常量改动都能回溯改写一个已经裁定过的
日子的合法性，且无人察觉。

治法两件，缺一不可：
1. 本资产：按 `recording_date` + `scope` 的显式授权条目，每条自带频道主逐字出处；
2. `talk_quota_freeze`：候选拿到席位时冻结当时生效的政策，后续 tick 复用冻结值。

**fail-closed**：资产缺该日期条目 → 回落对应 scope 默认，
**绝不**回落到「最近一次全局常量」或任何别的日期的条目。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from src.autoslice.channel_profile import ChannelProfileError
from src.autoslice.channel_profile import load_channel_profile as _load_channel_profile

QUOTA_AUTHORITY_SCHEMA = "lidousha-talk-quota-policy-authority.v1"
PROFILE_ASSET_KEY = "talk_quota_policy_authority"
# 基础席位数：资产缺失或读不了时的代码缺省，与资产 default_policy.cap 同值（测试核对）。
# 1..基础席从不看分数门；把 cap 抬到基础席以上就是在开「额外席位」，必须同时给出分数门——
# 否则 cap=20/门=null 等于无限放宽。
BASE_TALK_PICK_CAP = 3
# Safe fallback for missing/invalid authority; the asset carries its provenance.
BASE_SONG_PICK_CAP = 1
SCOPES = frozenset({"game", "event", "talk", "song"})
_DATE_RX = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent


class TalkQuotaAuthorityError(ValueError):
    """The committed quota authority asset is malformed."""


@dataclass(frozen=True)
class TalkQuotaGrant:
    """One resolved quota grant plus the authority it came from."""

    cap: int
    extra_slot_min_score: float | None
    source: str
    base_cap: int       # the seats that never face the score gate: the dated entry's own base_seats, else the default policy's cap


def _default_authority_path() -> Path | None:
    """Profile-derived asset path; ``None`` for a profile without the key.

    A channel whose profile does not register the asset simply has no dated
    authority — it stays at the code default rather than inheriting anyone
    else's widening.
    """

    try:
        return _load_channel_profile(_REPO_ROOT).asset_file(PROFILE_ASSET_KEY)
    except (ChannelProfileError, OSError, ValueError):
        return None


DEFAULT_AUTHORITY_PATH = _default_authority_path()


def _authority_text(value: object, *, label: str) -> str:
    text = str(value or "").strip()
    if len(text) < 8:
        raise TalkQuotaAuthorityError(f"{label} authority quote missing")
    return text


def _cap(value: object, *, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise TalkQuotaAuthorityError(f"{label} cap invalid")
    return value


def _gate(value: object, *, label: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TalkQuotaAuthorityError(f"{label} extra_slot_min_score invalid")
    if not 0.0 <= float(value) <= 100.0:
        raise TalkQuotaAuthorityError(f"{label} extra_slot_min_score out of range")
    return float(value)


def _policy_body(
    payload: Mapping[str, object], *, label: str, scope: str = "talk"
) -> tuple[int, float | None]:
    cap = _cap(payload.get("cap"), label=label)
    gate = _gate(payload.get("extra_slot_min_score"), label=label)
    if scope == "song":
        if gate is not None:
            raise TalkQuotaAuthorityError(f"{label} song quota cannot have a score gate")
        return cap, gate
    if cap > BASE_TALK_PICK_CAP and gate is None:
        # 普通日的基础席没有分数门（当时是 5 席，现为 3 席）= 普通日没有额外席，不是额外席位门=0。
        raise TalkQuotaAuthorityError(f"{label} grants extra slots without a score gate")
    return cap, gate


def _base_seats(value: object, *, label: str, scope: str, cap: int) -> int | None:
    """A dated entry's own count of seats that never face the score gate (and 08-08 were granted on top of a
    5-seat day and keep that: the gate starts at seat 6 whatever the ordinary day's count is now).  Absent: the ordinary
    day's count, from the default policy."""
    if value is None:
        return None
    if scope == "song" or isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= cap:
        raise TalkQuotaAuthorityError(f"{label} base_seats invalid")
    return value


def _default_policy_body(payload: Mapping[str, object]) -> tuple[int, float | None]:
    """The document default may only ever be the base seats, never a widening.

    A dateless knob that can widen the whole library is the disease this asset
    exists to cure; ``default_policy`` carries the base seat count as authority for the code default, and nothing more.
    """

    cap, gate = _policy_body(payload, label="default_policy")
    if cap > BASE_TALK_PICK_CAP or gate is not None:
        raise TalkQuotaAuthorityError("default_policy may not widen the base cap")
    return cap, gate


def _default_song_policy_body(payload: Mapping[str, object]) -> tuple[int, float | None]:
    """Additive v1 field; legacy talk-only documents retain the safe default."""

    if "song" not in payload:
        return BASE_SONG_PICK_CAP, None
    song = payload["song"]
    if not isinstance(song, Mapping):
        raise TalkQuotaAuthorityError("default_policy.song missing")
    cap, gate = _policy_body(song, label="default_policy.song", scope="song")
    if cap > BASE_SONG_PICK_CAP:
        raise TalkQuotaAuthorityError("default_policy.song may not widen the base cap")
    _authority_text(song.get("authority"), label="default_policy.song")
    return cap, gate


def validate_talk_quota_policy_authority(payload: object) -> dict:
    """Structurally validate the authority document; raise on malformation."""

    if not isinstance(payload, Mapping):
        raise TalkQuotaAuthorityError("quota authority payload is not a mapping")
    if payload.get("schema_version") != QUOTA_AUTHORITY_SCHEMA:
        raise TalkQuotaAuthorityError("quota authority schema unsupported")
    _authority_text(payload.get("authority"), label="document")
    default_policy = payload.get("default_policy")
    if not isinstance(default_policy, Mapping):
        raise TalkQuotaAuthorityError("quota authority default_policy missing")
    _default_policy_body(default_policy)
    _default_song_policy_body(default_policy)
    _authority_text(default_policy.get("authority"), label="default_policy")
    entries = payload.get("entries")
    if not isinstance(entries, list):
        raise TalkQuotaAuthorityError("quota authority entries invalid")
    seen_ids: set[str] = set()
    seen_scopes: set[tuple[str, str]] = set()
    for row in entries:
        if not isinstance(row, Mapping):
            raise TalkQuotaAuthorityError("quota authority entry is not a mapping")
        entry_id = str(row.get("entry_id") or "").strip()
        if not entry_id:
            raise TalkQuotaAuthorityError("quota authority entry_id missing")
        if entry_id in seen_ids:
            raise TalkQuotaAuthorityError(f"quota authority duplicate entry_id {entry_id}")
        seen_ids.add(entry_id)
        recording_date = str(row.get("recording_date") or "")
        if not _DATE_RX.fullmatch(recording_date):
            raise TalkQuotaAuthorityError(f"{entry_id} recording_date invalid")
        scope = str(row.get("scope") or "")
        if scope not in SCOPES:
            raise TalkQuotaAuthorityError(f"{entry_id} scope invalid")
        key = (recording_date, scope)
        if key in seen_scopes:
            raise TalkQuotaAuthorityError(
                f"quota authority duplicate {recording_date}/{scope}"
            )
        seen_scopes.add(key)
        cap, _gate_value = _policy_body(row, label=entry_id, scope=scope)
        _base_seats(row.get("base_seats"), label=entry_id, scope=scope, cap=cap)
        _authority_text(row.get("authority"), label=entry_id)
    return dict(payload)


def load_talk_quota_policy_authority(path: Path | None = None) -> dict | None:
    """Load and validate the committed authority, or ``None`` when absent."""

    authority_path = path or DEFAULT_AUTHORITY_PATH
    if authority_path is None or not Path(authority_path).is_file():
        return None
    try:
        payload = json.loads(Path(authority_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise TalkQuotaAuthorityError("quota authority unreadable") from exc
    return validate_talk_quota_policy_authority(payload)


def resolve_quota_grant(
    recording_date: str | None,
    scope: str,
    *,
    default_cap: int | None = None,
    path: Path | None = None,
) -> TalkQuotaGrant:
    """Return the quota grant in force for one recording date and scope.

    Never raises: a missing, unreadable or malformed authority denies every
    widening instead of taking down the tick, and the refusal is visible in
    ``TalkQuotaGrant.source`` (which selection discloses into state and logs).
    Lookup is an **exact** ``(recording_date, scope)`` match — there is no
    nearest-date, no most-recent-entry and no lane-constant fallback.
    """

    if scope == "song":
        # The legacy caller override belongs to talk; song has one policy source.
        default_cap = BASE_SONG_PICK_CAP
    elif default_cap is None:
        default_cap = BASE_TALK_PICK_CAP
    try:
        document = load_talk_quota_policy_authority(path)
    except TalkQuotaAuthorityError:
        return TalkQuotaGrant(default_cap, None, "default:authority_invalid", default_cap)
    if document is None:
        return TalkQuotaGrant(default_cap, None, "default:authority_absent", default_cap)
    default_body = _default_song_policy_body if scope == "song" else _default_policy_body
    base_cap = min(default_cap, default_body(document["default_policy"])[0])
    if recording_date is not None and _DATE_RX.fullmatch(str(recording_date)):
        for row in document["entries"]:
            if row["recording_date"] == recording_date and row["scope"] == scope:
                cap, gate = _policy_body(row, label=str(row["entry_id"]), scope=scope)
                own = _base_seats(row.get("base_seats"), label=str(row["entry_id"]), scope=scope, cap=cap)
                return TalkQuotaGrant(cap, gate, f"asset:{row['entry_id']}", own or base_cap)
    # 无该日期条目 → 代码默认与文档默认里更紧的那个，额外席位一律没有。
    # 文档默认只是这条默认的授权出处，不是能悄悄放宽全库的旋钮。
    if scope == "song":
        source = (
            "asset:default_policy.song"
            if "song" in document["default_policy"] else "default:legacy_song_policy"
        )
        return TalkQuotaGrant(base_cap, None, source, base_cap)
    return TalkQuotaGrant(base_cap, None, "asset:default_policy", base_cap)
