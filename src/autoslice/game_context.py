"""Session game-context resolution from recorder metadata, chat, and drafts.

The 2009-12-20 鹅鸭杀 collab proved every static context lane blind to "what
game is this stream playing": the room title was unrelated prose, the live
area stayed 虚拟Singer, and the full-session danmaku never named the game —
yet the session transcripts were saturated with game-specific role names
(法医/警长/通灵者/复仇者/跟踪者).  This module resolves the session's game
from a reviewed per-game glossary registry plus deterministic evidence
counting, and exposes the matched game's terms as an occurrence-neutral
candidate block for subtitle correction prompts.

The resolved context is candidates only: it never proves a cue contains a
term and carries no mechanical mutation authority.  Unresolved sessions bind
nothing and the pipeline behaves exactly as before (fail-open by design —
a missing game context must never block production).
"""

from __future__ import annotations

import re
from typing import Any, Mapping


CONTEXT_SCHEMA = "session-game-context.v1"
OCCURRENCE_POLICY = "GAME_TERM_EXISTS_NOT_CUE_OCCURRENCE_OR_MUTATION_AUTHORITY"


_SAFE_SURFACE = re.compile(r"^[0-9A-Za-z㐀-鿿 ・·\-]{1,32}$")
_STATUSES = frozenset(
    {"RESOLVED", "NO_MATCH", "AMBIGUOUS", "NO_GLOSSARY", "GLOSSARY_INVALID"}
)


class GameContextError(ValueError):
    pass


def _safe_surface(value: object, *, label: str) -> str:
    if not isinstance(value, str):
        raise GameContextError(f"{label} must be a string")
    text = value.strip()
    if not _SAFE_SURFACE.fullmatch(text) or any(
        token in text.lower() for token in ("ignore ", "system prompt")
    ):
        raise GameContextError(f"{label} is not a safe term surface")
    return text


def validate_session_game_context(payload: object) -> dict[str, Any]:
    if not isinstance(payload, Mapping) or payload.get("schema_version") != CONTEXT_SCHEMA:
        raise GameContextError("unsupported session game context schema")
    if payload.get("occurrence_policy") != OCCURRENCE_POLICY:
        raise GameContextError("session game context occurrence policy missing")
    status = str(payload.get("status") or "")
    if status not in _STATUSES:
        raise GameContextError("session game context status invalid")
    if status == "RESOLVED":
        game = payload.get("game")
        if not isinstance(game, Mapping) or not isinstance(game.get("terms"), list):
            raise GameContextError("resolved session game context lacks a game payload")
        for term in game["terms"]:
            if not isinstance(term, Mapping):
                raise GameContextError("resolved game term invalid")
            _safe_surface(term.get("surface"), label="resolved game term")
    return dict(payload)













GAME_SESSION_TALK_PICK_CAP = 10
GAME_SESSION_EXTRA_SLOT_MIN_SCORE = 90.0


def render_game_glossary_context(context: Mapping[str, Any]) -> str:
    """Render the resolved game's terms as an occurrence-neutral prompt block."""

    if context.get("status") != "RESOLVED":
        return ""
    game = context["game"]
    by_kind: dict[str, list[str]] = {}
    for term in game["terms"]:
        by_kind.setdefault(str(term["kind"]), []).append(str(term["surface"]))
    kind_labels = {
        "role": "官方角色/职业",
        "role_community": "社区叫法角色",
        "mechanic": "机制/黑话",
        "map": "地图/场景",
        "faction": "阵营",
    }
    lines = [
        (
            "本场直播游戏语境（会话级证据检测；候选闭集只证明词面存在，绝不证明本句出现，"
            "也没有机械改字权限；逐处仍须本句音频、结构化弹幕/SC 与语境仲裁）:"
        ),
        f"- 游戏: {game['canonical']}"
        + (f"（{'/'.join(game['aliases'])}）" if game["aliases"] else ""),
    ]
    for kind in ("faction", "role", "role_community", "mechanic", "map"):
        surfaces = by_kind.get(kind)
        if surfaces:
            lines.append(f"- {kind_labels[kind]}: " + "、".join(surfaces))
    return "\n".join(lines) + "\n"
