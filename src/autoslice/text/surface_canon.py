"""搬自旧模块 autoslice.surface_canon：只含新流水线在用的名字，定义逐字照搬(搬迁表 scripts/gen1_move/tables/text.json)。"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from functools import lru_cache, wraps
import inspect
import json
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any, Callable, TypeVar, cast

from src.autoslice.profile.channel_profile import load_channel_profile

if TYPE_CHECKING:
    _F = TypeVar("_F", bound=Callable[..., Any])

    def ensure(cond: Callable[..., object], description: str = "") -> Callable[[_F], _F]: ...

else:
    _F = TypeVar("_F", bound=Callable[..., Any])

    def _fallback_ensure(cond: Callable[..., object], _description: str = "") -> Callable[[_F], _F]:
        sig = inspect.signature(cond)
        params = tuple(sig.parameters)

        def deco(fn: _F) -> _F:
            fn_sig = inspect.signature(fn)

            @wraps(fn)
            def wrapped(*args: object, **kwargs: object) -> object:
                bound = fn_sig.bind(*args, **kwargs)
                bound.apply_defaults()
                res = fn(*args, **kwargs)
                env = {**bound.arguments, "result": res}
                check_args = {k: env[k] for k in params if k in env}
                if not cond(**check_args):
                    raise AssertionError(f"Postcondition failed on {fn.__name__}")
                return res

            return cast(_F, wrapped)

        return deco

    try:
        from icontract import ensure
    except ImportError:
        ensure = _fallback_ensure


REPO_ROOT = Path(__file__).resolve().parents[3]


CHANNEL_PROFILE = load_channel_profile(REPO_ROOT)


_CAPTION_DISPLAY_CANON_AUTHORITY = "lidousha-caption-display-canon.v1"


_HARD_MEME_SURFACE_RULES = tuple(
    rule
    for rule in CHANNEL_PROFILE.canonical_surface_rules
    if rule.authority.endswith(("-hard-meme-canon.v1", "-caption-display-canon.v1"))
)


_CAPTION_DISPLAY_SURFACE_RULES = tuple(
    rule
    for rule in CHANNEL_PROFILE.canonical_surface_rules
    if rule.authority == _CAPTION_DISPLAY_CANON_AUTHORITY
)

_ROLE_TERMINAL_LOOKAHEAD = (
    r"(?=[吗啊呀吧呢嘛哦诶欸啦哇呗了的，。！？、；：,.!?;:…~—\s\x00”’」』》〉）)\]}]"
    r"|还是|或者|来着|的话|和|跟|或|与|及|$)"
)
_ROLE_NUMERAL_PAIRS = frozenset({("一", "1"), ("零", "0")})

_RuleTuple = tuple[str, str, str]


def _file_mtime_ns(path: Path | None) -> int:
    if path is None:
        return -1
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return -1


def _collect_nodes_terms(nodes_path: Path, terms: set[str]) -> None:
    if not nodes_path.is_file():
        return
    try:
        for raw_line in nodes_path.read_text(encoding="utf-8").splitlines():
            if not raw_line.strip():
                continue
            node = json.loads(raw_line)
            if not isinstance(node, dict) or node.get("status") != "accepted":
                continue
            names = node.get("names")
            if isinstance(names, dict):
                for raw_val in names.values():
                    if isinstance(raw_val, str):
                        val = raw_val.strip()
                        if val:
                            terms.add(val)
    except (OSError, UnicodeError, ValueError):
        pass


@lru_cache(maxsize=16)
def _load_protected_terms_cached(
    profile_id: str,
    table_path_str: str,
    table_mtime_ns: int,
    channel_nodes_path_str: str,
    channel_nodes_mtime_ns: int,
    shared_nodes_path_str: str,
    shared_nodes_mtime_ns: int,
    rule_canonicals: tuple[str, ...],
) -> frozenset[str]:
    del profile_id, table_mtime_ns, channel_nodes_mtime_ns, shared_nodes_mtime_ns
    terms: set[str] = set(rule_canonicals)
    if table_path_str:
        table_path = Path(table_path_str)
        if table_path.is_file():
            try:
                rows = json.loads(table_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, ValueError):
                rows = []
            if isinstance(rows, list):
                for row in rows:
                    if isinstance(row, dict):
                        canon = str(row.get("canonical") or "").strip()
                        if canon:
                            terms.add(canon)
    _collect_nodes_terms(Path(channel_nodes_path_str), terms)
    _collect_nodes_terms(Path(shared_nodes_path_str), terms)
    return frozenset(terms)


def _profile_protected_terms() -> frozenset[str]:
    """Lazily collect all registered canonical terms from the active profile's tables and knowledge graphs."""
    profile = CHANNEL_PROFILE
    table_path = getattr(profile, "spelling_table_path", None)
    table_path_obj = table_path if isinstance(table_path, Path) else None
    channel_nodes_path = profile.asset_root / "knowledge" / "nodes.jsonl"
    shared_nodes_path = REPO_ROOT / "assets" / "manual_lane" / "knowledge" / "nodes.jsonl"
    rule_canonicals = tuple(sorted({rule.canonical for rule in profile.canonical_surface_rules if rule.canonical}))
    return _load_protected_terms_cached(
        profile.profile_id,
        str(table_path_obj) if table_path_obj is not None else "",
        _file_mtime_ns(table_path_obj),
        str(channel_nodes_path),
        _file_mtime_ns(channel_nodes_path),
        str(shared_nodes_path),
        _file_mtime_ns(shared_nodes_path),
        rule_canonicals,
    )


def _normalize_rules(rules: Iterable[Any]) -> tuple[_RuleTuple, ...]:
    out: list[_RuleTuple] = []
    for rule in rules:
        surface = str(rule.surface)
        canonical = str(rule.canonical)
        authority = str(rule.authority)
        if not surface or surface == canonical:
            continue
        out.append((surface, canonical, authority))
    return tuple(out)


def _is_ci_ascii_rule(surface: str, authority: str) -> bool:
    return authority.endswith(("-caption-display-canon.v1", "-japanese-native-script-canon.v1")) and surface.isascii()


def _rule_pattern(surface: str, canonical: str, authority: str) -> str:
    is_caption = authority.endswith("-caption-display-canon.v1")
    if _is_ci_ascii_rule(surface, authority):
        return rf"(?i:(?<![A-Za-z0-9_]){re.escape(surface)}(?![A-Za-z0-9_]))"
    if is_caption and surface[-1:].isascii() and surface[-1:].isdigit():
        return re.escape(surface) + r"(?![A-Za-z0-9_])"
    if (
        is_caption
        and len(surface) >= 2
        and len(canonical) >= 2
        and surface[:-1] == canonical[:-1]
        and (surface[-1], canonical[-1]) in _ROLE_NUMERAL_PAIRS
    ):
        return re.escape(surface) + _ROLE_TERMINAL_LOOKAHEAD
    return re.escape(surface)


@lru_cache(maxsize=64)
def _compile_rewriter_cached(
    rules_key: tuple[_RuleTuple, ...],
    protected_key: tuple[str, ...],
) -> re.Pattern[str] | None:
    if not rules_key:
        return None
    chained: set[str] = set()
    for _sa, ca, _autha in rules_key:
        if not ca:
            continue
        ca_is_ascii = ca.isascii()
        ca_lower = ca.lower()
        for sb, cb, authb in rules_key:
            if ca == cb:
                continue
            if ca == sb or (_is_ci_ascii_rule(sb, authb) and ca_is_ascii and ca_lower == sb.lower()):
                chained.add(ca)
    if chained:
        raise ValueError(f"Chained surface rewrite rules violate idempotence: {sorted(chained)}")

    surfaces_set = {surface for surface, _canon, _auth in rules_key}
    canonicals_set = {canon for _surface, canon, _auth in rules_key if canon}

    branches: list[tuple[int, int, int, str, str]] = []
    seen_exact_ascii_protected: set[str] = set()
    case_prot_idx = 0
    for idx, (surface, canonical, authority) in enumerate(rules_key):
        pat = _rule_pattern(surface, canonical, authority)
        branches.append((-len(surface), 1, idx, f"R{idx}", pat))
        if (
            _is_ci_ascii_rule(surface, authority)
            and surface.lower() == canonical.lower()
            and surface != canonical
            and canonical not in seen_exact_ascii_protected
        ):
            seen_exact_ascii_protected.add(canonical)
            exact_pat = rf"(?<![A-Za-z0-9_]){re.escape(canonical)}(?![A-Za-z0-9_])"
            branches.append((-len(canonical), 0, case_prot_idx, f"PC{case_prot_idx}", exact_pat))
            case_prot_idx += 1

    ascii_surfaces_lower = tuple(s.lower() for s in surfaces_set if s.isascii())
    non_ascii_surfaces = tuple(s for s in surfaces_set if not s.isascii())
    all_protected = sorted((set(protected_key) | canonicals_set) - surfaces_set)

    for p_idx, term in enumerate(all_protected):
        if not term or term in seen_exact_ascii_protected:
            continue
        term_lower = term.lower()
        has_rule_substr = any(s in term_lower for s in ascii_surfaces_lower) or any(
            s in term for s in non_ascii_surfaces
        )
        if not has_rule_substr:
            continue
        if term.isascii():
            # Case-sensitive word-boundary protection preserves exact ASCII terms (e.g. "SC")
            # without shadowing case-insensitive rules for distinct-case surfaces (e.g. "sc").
            pat = rf"(?<![A-Za-z0-9_]){re.escape(term)}(?![A-Za-z0-9_])"
        else:
            # Context-free literal protection guarantees multi-stage composite idempotence.
            pat = re.escape(term)
        branches.append((-len(term), 0, case_prot_idx + p_idx, f"P{p_idx}", pat))

    branches.sort(key=lambda item: (item[0], item[1], item[2]))
    return re.compile("|".join(f"(?P<{name}>{pat})" for _, _, _, name, pat in branches))


@ensure(
    lambda rules, result: (
        len(result) == 2
        and (result[0] is None) == (len(result[1]) == 0)
        and all(bool(s) and s != c for s, c, _ in result[1])
        and (result[0] is None or result[0].search("") is None)
    ),
    "Compiled surface rewriter pattern presence must match non-empty normalized rules and never match empty string.",
)
def compile_surface_rewriter(
    rules: Sequence[Any],
    protected_terms: Iterable[str] | None = None,
) -> tuple[re.Pattern[str] | None, tuple[_RuleTuple, ...]]:
    """Compile a sentinel-free single-pass NFA rewriter with longest-match canonical protection."""
    rules_key = _normalize_rules(rules)
    prot_source = _profile_protected_terms() if protected_terms is None else protected_terms
    protected_key = tuple(sorted({str(t) for t in prot_source if t}))
    return _compile_rewriter_cached(rules_key, protected_key), rules_key


def _run_surface_rules(
    text: str,
    rules: Sequence[Any],
    protected_terms: Iterable[str] | None = None,
) -> tuple[str, list[dict[str, str | int]]]:
    pattern, rules_key = compile_surface_rewriter(rules, protected_terms=protected_terms)
    if pattern is None or not text:
        return text, []
    counts = [0] * len(rules_key)

    def _replace(match: re.Match[str]) -> str:
        group = match.lastgroup
        if group is None or group.startswith("P"):
            return match.group(0)
        idx = int(group[1:])
        counts[idx] += 1
        return rules_key[idx][1]

    normalized = pattern.sub(_replace, text)
    replacements: list[dict[str, str | int]] = [
        {
            "surface": surface,
            "canonical": canonical,
            "authority": authority,
            "count": counts[idx],
        }
        for idx, (surface, canonical, authority) in enumerate(rules_key)
        if counts[idx] > 0
    ]
    return normalized, replacements


def _canonicalize_expected_value_surfaces_with_rules(
    text: str,
    rules: Sequence[Any],
) -> tuple[str, list[dict[str, str | int]]]:
    return _run_surface_rules(text, rules)


@ensure(
    lambda rules, result: (
        all(int(r["count"]) > 0 for r in result[1])
        and _run_surface_rules(result[0], rules) == (result[0], [])
    ),
    "Surface rule rewriting must be strictly idempotent with zero residual hits on second pass.",
)
def _canonicalize_surface_rules(
    text: str,
    rules: Sequence[Any],
) -> tuple[str, list[dict[str, str | int]]]:
    return _run_surface_rules(text, rules)


@ensure(
    lambda result: (
        all(int(r["count"]) > 0 for r in result[1])
        and _run_surface_rules(result[0], _HARD_MEME_SURFACE_RULES) == (result[0], [])
    ),
    "Hard meme surface canon must be idempotent with positive counts.",
)
def canonicalize_hard_meme_surfaces(
    text: str,
) -> tuple[str, list[dict[str, str | int]]]:
    return _canonicalize_surface_rules(text, _HARD_MEME_SURFACE_RULES)


@ensure(
    lambda result: _run_surface_rules(result, _HARD_MEME_SURFACE_RULES)[0] == result,
    "Text-only hard meme surface canon must be idempotent.",
)
def canonicalize_hard_meme_surfaces_text(text: str) -> str:
    """Pure text-only projection of `canonicalize_hard_meme_surfaces` for algebraic law checks."""
    return canonicalize_hard_meme_surfaces(text)[0]


@ensure(
    lambda result: (
        all(int(r["count"]) > 0 for r in result[1])
        and _run_surface_rules(result[0], _CAPTION_DISPLAY_SURFACE_RULES) == (result[0], [])
    ),
    "Caption display surface canon must be idempotent with positive counts.",
)
def canonicalize_caption_display_surfaces(
    text: str,
) -> tuple[str, list[dict[str, str | int]]]:
    """Apply only the profile's exact caption-display canon rules."""

    return _canonicalize_surface_rules(text, _CAPTION_DISPLAY_SURFACE_RULES)
