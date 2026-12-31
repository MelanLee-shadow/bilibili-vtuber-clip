"""Deterministic Chinese numeral normalization engine (single-pass span-priority).

7-Line Math Spec Card:
1. Domain: UTF-8 subtitle strings (s, yuri, protected_spans) and timed cue tracks (C, masks).
2. Unknowns: Disjoint free replacement spans E outside high-priority shield mask Shield(s) >= M_prot(s).
3. Objective: Convert unambiguous explicit-place-value cardinals (Q), non-clock decimal scores (S),
   and local-window role tokens (Y) to Arabic digits while conservatively preserving all idioms,
   approximations, colloquial omitted-place forms, unit interpolations, weekdays, clock words,
   mahjong contexts, and protected spans.
4. Invariants: Strict idempotence f(f(s)) = f(s) and track fixed point F(F(C)) = F(C);
   exact bijection on [0, 10^8) under G_card; whole-token overlap veto on M_prot; zero case hardcoding.
5. Identifiability: Unique deterministic total function; ambiguous boundaries fall back to source Chinese.
6. Method: Pre-shield (M_prot -> spatial sizhou -> bidirectional weekday atoms) + monotone cursor
   span-priority state machine (Shield > Q > S > Y) + Tarski least fixed point BFS over |di|<=3, gap<=15s.
7. Complexity: O(|s|) time/space per cue and O(sum |c_i|) per track; ReDoS-free anchored lexers.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Any, TypedDict

from src.autoslice.base._contracts import ensure, require
from src.autoslice.manual_lane._numeral_tables import (
    UNITS_ALL_SORTED,
    UNITS_ANY,
    UNITS_COUNT,
    UNITS_COUNT_SET,
    _ARABIC_INT_END_RE,
    _BAN_COMPOUND_RE,
    _CLASSIFIER_AFTER_TAIL_RE,
    _D_0_9,
    _D_1_9,
    _INTERP_TAIL_RE,
    _INTERP_UNITS,
    _JIN_EXEMPT_LEFT,
    _LOCAL_YURI_MAX_GAP_S,
    _LOCAL_YURI_MAX_INDEX_DELTA,
    _MAHJONG_VETO_RE,
    _MIDNIGHT_ONE_RE,
    _MIDNIGHT_THREE_RE,
    _N_ALL,
    _N_CN,
    _RIGHT_COMPOUND_RE,
    _ROLE_FOLLOW_RE,
    _ROLE_PAIR_AT_RE,
    _SHU_EXEMPT_LEFT,
    _SINGLE_ONE_DETERMINERS,
    _SIZHOU_DURATION_LEFT_RE,
    _SIZHOU_DURATION_RIGHT_RE,
    _SIZHOU_SPATIAL_LEFT_RE,
    _SIZHOU_SPATIAL_RIGHT_RE,
    _TITLE_RE,
    _WEEKDAY_RE,
    _YURI_ANCHOR_RE,
    _ZERO_CHARS,
    _canonical_cn_int_surface,
    _encode_std_cn,
    _parse_sub_wan,
    _parse_wan_rem,
    _parse_year_4digit,
)


NumberHit = TypedDict("NumberHit", {"kind": str, "from": str, "to": str})
SpanMask = Sequence[tuple[int, int]] | AbstractSet[int]

__all__ = [
    "NumberHit",
    "SpanMask",
    "UNITS_ALL_SORTED",
    "UNITS_ANY",
    "UNITS_COUNT",
    "UNITS_COUNT_SET",
    "compute_local_yuri",
    "numeral_cues",
    "numeral_text",
    "numeral_text_yuri",
    "numerals",
    "parse_card_int",
    "parse_cardinal",
    "project_protected_spans",
    "yuri_topic",
]


@require(lambda text: isinstance(text, str))
@ensure(
    lambda text, result: result is None
    or (
        isinstance(result, int)
        and not isinstance(result, bool)
        and 0 <= result < 100_000_000
        and _encode_std_cn(result) == _canonical_cn_int_surface(text)
    )
)
def parse_card_int(text: str) -> int | None:
    """Parse an explicit-place-value Chinese integer in [0, 10^8) under G_card."""
    if not text:
        return None
    if len(text) == 1 and text in _ZERO_CHARS:
        return 0
    if "万" not in text:
        return _parse_sub_wan(text)
    pre, post = text.split("万", 1)
    if "万" in post:
        return None
    hi = _parse_sub_wan(pre)
    if hi is None:
        return None
    lo = _parse_wan_rem(post)
    if lo is None:
        return None
    return hi * 10_000 + lo


@require(lambda text, allow_year: isinstance(text, str) and isinstance(allow_year, bool))
@ensure(
    lambda result: result is None
    or (
        isinstance(result, tuple)
        and len(result) == 3
        and isinstance(result[0], str)
        and len(result[0]) > 0
        and isinstance(result[1], int)
        and not isinstance(result[1], bool)
        and result[1] >= 0
        and isinstance(result[2], bool)
        and (("." in result[0]) == result[2])
        and (result[0].split(".", 1)[0] == str(result[1]))
    )
)
def parse_cardinal(text: str, *, allow_year: bool = False) -> tuple[str, int, bool] | None:
    """Parse G_card cardinal integer, decimal, or 4-digit calendar year (when allow_year=True)."""
    if not text:
        return None
    if "点" in text:
        pre, post = text.split("点", 1)
        if not pre or not post or "点" in post or not all(ch in _D_0_9 for ch in post):
            return None
        whole = parse_card_int(pre)
        if whole is None:
            return None
        frac = "".join(str(_D_0_9[ch]) for ch in post)
        return f"{whole}.{frac}", whole, True
    val = parse_card_int(text)
    if val is not None:
        return str(val), val, False
    if allow_year:
        return _parse_year_4digit(text)
    return None


# ---- Span mask helpers & monotone projection ----

def _normalize_span_mask(text_len: int, mask: SpanMask | None) -> list[tuple[int, int]]:
    if not mask or text_len <= 0:
        return []
    raw: list[tuple[int, int]] = []
    if isinstance(mask, AbstractSet):
        for pos in sorted(mask):
            if isinstance(pos, int) and not isinstance(pos, bool) and 0 <= pos < text_len:
                raw.append((pos, pos + 1))
    else:
        for item in mask:
            lo = max(0, min(text_len, int(item[0])))
            hi = max(0, min(text_len, int(item[1])))
            if lo < hi:
                raw.append((lo, hi))
    if not raw:
        return []
    raw.sort()
    merged: list[tuple[int, int]] = []
    for lo, hi in raw:
        if merged and lo <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    return merged


@require(lambda text_len: isinstance(text_len, int) and not isinstance(text_len, bool) and text_len >= 0)
@ensure(
    lambda result: isinstance(result, list)
    and all(isinstance(p, tuple) and len(p) == 2 and 0 <= p[0] < p[1] for p in result)
    and all(a[1] <= b[0] for a, b in zip(result, result[1:]))
)
def project_protected_spans(
    text_len: int,
    protected_spans: SpanMask | None,
    edits: Sequence[tuple[int, int, str]],
) -> list[tuple[int, int]]:
    """Project protected intervals monotonically across disjoint replacements [(l, r, repl)]."""
    intervals = _normalize_span_mask(text_len, protected_spans)
    if not intervals:
        return []
    ordered_edits = sorted(edits, key=lambda e: (e[0], e[1]))
    out: list[tuple[int, int]] = []
    for lo, hi in intervals:
        delta = 0
        for el, er, repl in ordered_edits:
            if er <= lo:
                delta += len(repl) - (er - el)
        out.append((lo + delta, hi + delta))
    return out


# ---- Single-pass lexical guards (L1-L5, R1-R3, Weekday unshielding) ----

def _scan_maximal_cn_cluster(s: str, pos: int) -> int:
    n = len(s)
    k = pos
    while k < n and s[k] in _N_CN:
        if s[k] == "千" and k + 1 < n and s[k + 1] in ("克", "米") and (k == pos or parse_card_int(s[pos:k]) is not None):
            break
        k += 1
    if k > pos and k + 1 < n and s[k] == "点" and s[k + 1] in _N_CN:
        if not (s[k + 1] == "千" and k + 2 < n and s[k + 2] in ("克", "米")):
            j = k + 1
            while j < n and s[j] in _N_CN:
                if s[j] == "千" and j + 1 < n and s[j + 1] in ("克", "米"):
                    break
                j += 1
            k = j
    return k


def _match_longest_unit(s: str, pos: int) -> str | None:
    for u in UNITS_ALL_SORTED:
        if s.startswith(u, pos):
            return u
    return None


def _passes_left_guards(
    s: str,
    left: int,
    nu: str,
    unit: str,
    r_u: int,
    atom_ends: set[int],
    prot_only: bytearray,
    *,
    allow_sizhou_right_probe: bool = True,
) -> bool:
    # L2: ordinal & lunar
    if left > 0:
        prev = s[left - 1]
        if prev == "第":
            return False
        if prev == "初" and unit in ("年", "天", "岁"):
            return False
        # L3: indefinite approximation prefixes (all nu)
        prev2 = s[left - 2 : left] if left >= 2 else ""
        if prev == "几" and prev2 != "茶几":
            return False
        if prev == "数" and nu[0] in "十百千万" and prev2 not in _SHU_EXEMPT_LEFT:
            return False
        if prev in ("近", "逾") and prev2 not in _JIN_EXEMPT_LEFT:
            return False
        if prev == "半":
            return False
        if prev in ("余", "多") and left >= 2 and s[left - 2] in _N_ALL:
            return False
        # L4: single-one determiners
        if nu == "一" and prev in _SINGLE_ONE_DETERMINERS:
            return False
    # L5: spatial vs duration framing for 四周
    if nu == "四" and unit == "周":
        if _SIZHOU_SPATIAL_LEFT_RE.search(s[:left]) or _SIZHOU_SPATIAL_RIGHT_RE.match(s[r_u:]):
            return False
        if left in atom_ends:
            return True
        if _SIZHOU_DURATION_LEFT_RE.search(s[:left]) or _SIZHOU_DURATION_RIGHT_RE.match(s[r_u:]):
            return True
        if allow_sizhou_right_probe and _can_parse_quantity_at(s, r_u, atom_ends | {r_u}, prot_only, probe_depth=1):
            return True
        return False
    return True


def _right_rejection_end(s: str, r_u: int, unit: str, is_decimal: bool) -> int | None:
    """Return expanded rejection end offset (> r_u) if R1 or R2 vetoes (Q), else None."""
    # R1: single-char polysemous unit compound morpheme veto
    comp_re = _RIGHT_COMPOUND_RE.get(unit)
    if comp_re is not None:
        m_comp = comp_re.match(s[r_u:])
        if m_comp is not None:
            return r_u + m_comp.end()
    # R2: colloquial half-tail & unit interpolation retention (integer cardinals only)
    if not is_decimal and r_u < len(s):
        if s[r_u] == "半":
            if _BAN_COMPOUND_RE.match(s[r_u:]) is None:
                after_half = s[r_u + 1 :]
                if not after_half or _CLASSIFIER_AFTER_TAIL_RE.match(after_half) is None:
                    return r_u + 1
        if unit in _INTERP_UNITS:
            m_tail = _INTERP_TAIL_RE.match(s, r_u)
            if m_tail is not None:
                tail_end = m_tail.end()
                if tail_end == len(s) or _CLASSIFIER_AFTER_TAIL_RE.match(s[tail_end:]) is None:
                    return tail_end
    return None


def _can_parse_quantity_at(
    s: str,
    pos: int,
    atom_ends: set[int],
    prot_only: bytearray,
    *,
    probe_depth: int = 0,
) -> bool:
    if pos >= len(s) or s[pos] not in _N_CN:
        return False
    if not (pos == 0 or pos in atom_ends or s[pos - 1] not in _N_ALL):
        return False
    k = _scan_maximal_cn_cluster(s, pos)
    if k <= pos:
        return False
    unit = _match_longest_unit(s, k)
    if unit is None:
        return False
    r_u = k + len(unit)
    if any(prot_only[p] for p in range(pos, r_u)):
        return False
    nu = s[pos:k]
    parsed = parse_cardinal(nu, allow_year=(unit == "年"))
    if parsed is None:
        return False
    _rendered, val, is_dec = parsed
    if unit in UNITS_COUNT_SET and (is_dec or val < 2):
        return False
    if not _passes_left_guards(
        s, pos, nu, unit, r_u, atom_ends, prot_only, allow_sizhou_right_probe=(probe_depth == 0)
    ):
        return False
    if _right_rejection_end(s, r_u, unit, is_dec) is not None:
        return False
    return True


def _left_valid_duration_before_weekday(
    s: str,
    ws: int,
    prefix: str,
    shield: bytearray,
    atom_ends: set[int],
    prot_only: bytearray,
) -> bool:
    if ws <= 0:
        return False
    # Case 1: Arabic integer >= 2 directly before 周/星期
    if s[ws - 1].isdigit():
        m_ar = _ARABIC_INT_END_RE.search(s[:ws])
        if m_ar is None:
            return False
        d_start = m_ar.start(1)
        if any(shield[p] for p in range(d_start, ws)):
            return False
        if d_start > 0 and s[d_start - 1] == "第":
            return False
        return int(m_ar.group(1)) >= 2
    # Case 2: Free Chinese integer >= 2 ending at ws
    if s[ws - 1] not in _N_CN:
        return False
    left = ws
    while left > 0 and s[left - 1] in _N_CN and not shield[left - 1]:
        left -= 1
    if left == ws:
        return False
    if not (left == 0 or left in atom_ends or s[left - 1] not in _N_ALL):
        return False
    if any(shield[p] for p in range(left, ws)):
        return False
    nu = s[left:ws]
    val = parse_card_int(nu)
    if val is None or val < 2:
        return False
    u_end = ws + len(prefix)
    return _passes_left_guards(
        s, left, nu, prefix, u_end, atom_ends, prot_only, allow_sizhou_right_probe=False
    )


def _has_mahjong_veto(text: str) -> bool:
    return bool(_MAHJONG_VETO_RE.search(text))


def _has_yuri_anchor(text: str) -> bool:
    return bool(_YURI_ANCHOR_RE.search(text))


# ---- Main single-pass span-priority engine ----

def _mark_shield_range(shield: bytearray, lo: int, hi: int) -> None:
    for p in range(lo, hi):
        shield[p] = 1


def _build_initial_shields(
    text: str,
    protected_spans: SpanMask | None,
) -> tuple[bytearray, bytearray, set[int]]:
    n = len(text)
    shield = bytearray(n)
    atom_ends: set[int] = set()

    # Layer 0: M_prot (book titles + external protected_spans)
    for m_title in _TITLE_RE.finditer(text):
        _mark_shield_range(shield, m_title.start(), m_title.end())
        atom_ends.add(m_title.end())
    for lo, hi in _normalize_span_mask(n, protected_spans):
        _mark_shield_range(shield, lo, hi)
    prot_only = bytearray(shield)

    # Pre-scan 1: spatial 四周 before weekday scan so 环顾四周五分钟 never locks 周五
    idx = 0
    while idx <= n - 2:
        pos_sz = text.find("四周", idx)
        if pos_sz < 0:
            break
        if not shield[pos_sz] and not shield[pos_sz + 1]:
            is_left = pos_sz == 0 or pos_sz in atom_ends or text[pos_sz - 1] not in _N_ALL
            if is_left and (
                _SIZHOU_SPATIAL_LEFT_RE.search(text[:pos_sz])
                or _SIZHOU_SPATIAL_RIGHT_RE.match(text[pos_sz + 2 :])
            ):
                shield[pos_sz] = 1
                shield[pos_sz + 1] = 1
        idx = pos_sz + 2

    # Pre-scan 2: weekday atoms with bidirectional duration unshielding
    for m_wk in _WEEKDAY_RE.finditer(text):
        ws, we = m_wk.start(), m_wk.end()
        if any(shield[p] for p in range(ws, we)):
            continue
        prefix, tail_ch = m_wk.group(1), m_wk.group(2)
        u_end = ws + len(prefix)
        unshield = (
            prefix in ("周", "星期")
            and tail_ch in _D_1_9
            and _left_valid_duration_before_weekday(text, ws, prefix, shield, atom_ends, prot_only)
            and _can_parse_quantity_at(text, u_end, atom_ends | {u_end}, prot_only)
        )
        if not unshield:
            _mark_shield_range(shield, ws, we)
            atom_ends.add(we)

    return shield, prot_only, atom_ends


def _consume_quantity_at(
    text: str,
    pos: int,
    k: int,
    unit: str,
    shield: bytearray,
    prot_only: bytearray,
    atom_ends: set[int],
    out_parts: list[str],
    hits: list[NumberHit],
) -> int:
    r_u = k + len(unit)
    if any(shield[p] for p in range(pos, r_u)):
        stop = r_u if any(prot_only[p] for p in range(k, r_u)) else k
        _mark_shield_range(shield, pos, stop)
        out_parts.append(text[pos:stop])
        return stop

    nu = text[pos:k]
    parsed = parse_cardinal(nu, allow_year=(unit == "年"))
    accepted = False
    rej_end = r_u
    rendered_val = ""
    if parsed is not None:
        rendered_val, int_val, is_dec = parsed
        if not (unit in UNITS_COUNT_SET and (is_dec or int_val < 2)):
            if _passes_left_guards(text, pos, nu, unit, r_u, atom_ends, prot_only):
                r_veto = _right_rejection_end(text, r_u, unit, is_dec)
                if r_veto is None:
                    accepted = True
                else:
                    rej_end = max(r_u, r_veto)
    if accepted:
        repl = rendered_val + unit
        hits.append({"kind": "quantity", "from": text[pos:r_u], "to": repl})
        out_parts.append(repl)
        return r_u
    _mark_shield_range(shield, pos, rej_end)
    out_parts.append(text[pos:rej_end])
    return rej_end


def _consume_score_at(
    text: str,
    pos: int,
    k: int,
    shield: bytearray,
    out_parts: list[str],
    hits: list[NumberHit],
) -> int:
    n = len(text)
    frac_cn = text[pos + 2 : k]
    ok_score = not any(shield[p] for p in range(pos, k)) and all(c in _D_0_9 for c in frac_cn)
    if ok_score:
        j = k
        while j < n and text[j].isspace():
            j += 1
        if j < n and text[j] in _N_ALL:
            ok_score = False
    if ok_score:
        if frac_cn == "一" and _MIDNIGHT_ONE_RE.match(text[k:]) is not None:
            ok_score = False
        elif frac_cn == "三" and _MIDNIGHT_THREE_RE.match(text[k:]) is not None:
            ok_score = False
    if ok_score:
        repl = "0." + "".join(str(_D_0_9[c]) for c in frac_cn)
        hits.append({"kind": "score", "from": text[pos:k], "to": repl})
        out_parts.append(repl)
    else:
        _mark_shield_range(shield, pos, k)
        out_parts.append(text[pos:k])
    return k


def _consume_yuri_role_at(
    text: str,
    pos: int,
    shield: bytearray,
    out_parts: list[str],
    hits: list[NumberHit],
) -> int | None:
    ch = text[pos]
    m_pair = _ROLE_PAIR_AT_RE.match(text, pos)
    if m_pair is not None:
        p_end = m_pair.end()
        if any(shield[p] for p in range(pos, p_end)):
            _mark_shield_range(shield, pos, p_end)
            out_parts.append(text[pos:p_end])
            return p_end
        a_dig = "1" if m_pair.group(1) == "一" else "0"
        b_dig = "1" if m_pair.group(3) == "一" else "0"
        repl = a_dig + m_pair.group(2) + b_dig
        hits.append({"kind": "role", "from": m_pair.group(0), "to": repl})
        out_parts.append(repl)
        return p_end

    prefix_ok = (
        (pos >= 2 and text[pos - 2 : pos] == "一个")
        or (pos >= 1 and text[pos - 1] in "当做纯偏")
        or (pos >= 1 and text[pos - 1] == "是" and not (pos >= 2 and text[pos - 2 : pos] == "还是"))
    )
    if prefix_ok and _ROLE_FOLLOW_RE.match(text, pos + 1) is not None:
        repl = "1" if ch == "一" else "0"
        hits.append({"kind": "role", "from": ch, "to": repl})
        out_parts.append(repl)
        return pos + 1
    return None


def _numerals_impl(
    text: str,
    *,
    yuri: bool = False,
    protected_spans: SpanMask | None = None,
) -> tuple[str, list[NumberHit]]:
    n = len(text)
    if n == 0:
        return "", []
    shield, prot_only, atom_ends = _build_initial_shields(text, protected_spans)
    eff_yuri = bool(yuri) and not _has_mahjong_veto(text)
    out_parts: list[str] = []
    hits: list[NumberHit] = []
    pos = 0

    while pos < n:
        if shield[pos]:
            out_parts.append(text[pos])
            pos += 1
            continue

        ch = text[pos]
        is_left = pos == 0 or pos in atom_ends or text[pos - 1] not in _N_ALL
        if ch in _N_CN and is_left:
            k = _scan_maximal_cn_cluster(text, pos)
            unit = _match_longest_unit(text, k) if k > pos else None
            if unit is not None:
                pos = _consume_quantity_at(text, pos, k, unit, shield, prot_only, atom_ends, out_parts, hits)
                continue
            if text.startswith("零点", pos) and k > pos + 2:
                pos = _consume_score_at(text, pos, k, shield, out_parts, hits)
                continue
            if k - pos >= 2:
                _mark_shield_range(shield, pos, k)
                out_parts.append(text[pos:k])
                pos = k
                continue

        if eff_yuri and ch in ("一", "零") and is_left:
            nxt = _consume_yuri_role_at(text, pos, shield, out_parts, hits)
            if nxt is not None:
                pos = nxt
                continue

        out_parts.append(ch)
        pos += 1

    return "".join(out_parts), hits


@require(lambda text, yuri: isinstance(text, str) and isinstance(yuri, bool))
@ensure(
    lambda text, result: isinstance(result, tuple)
    and len(result) == 2
    and isinstance(result[0], str)
    and isinstance(result[1], list)
    and (bool(result[1]) == (result[0] != text))
    and all(
        isinstance(h, dict)
        and h.get("kind") in {"quantity", "score", "role"}
        and h.get("from") != h.get("to")
        for h in result[1]
    )
    and _TITLE_RE.findall(text) == _TITLE_RE.findall(result[0])
)
def numerals(
    text: str,
    *,
    yuri: bool = False,
    protected_spans: SpanMask | None = None,
) -> tuple[str, list[NumberHit]]:
    """Normalize exact Chinese cardinal quantities, decimal scores, and local yuri roles."""
    return _numerals_impl(text, yuri=yuri, protected_spans=protected_spans)


@require(lambda text: isinstance(text, str))
@ensure(lambda text, result: isinstance(result, str) and result == numerals(text, yuri=False)[0])
def numeral_text(text: str) -> str:
    """Idempotent single-argument text projection (yuri=False) for algebraic law checks."""
    return numerals(text, yuri=False)[0]


@require(lambda text: isinstance(text, str))
@ensure(lambda text, result: isinstance(result, str) and result == numerals(text, yuri=True)[0])
def numeral_text_yuri(text: str) -> str:
    """Idempotent single-argument text projection (yuri=True) for algebraic law checks."""
    return numerals(text, yuri=True)[0]


@require(lambda texts: all(isinstance(t, str) for t in texts))
@ensure(
    lambda texts, result: isinstance(result, bool)
    and result == any(_has_yuri_anchor(t) and not _has_mahjong_veto(t) for t in texts)
)
def yuri_topic(texts: Sequence[str]) -> bool:
    """Whether any non-mahjong subtitle sentence carries a genuine yuri-role anchor."""
    return any(_has_yuri_anchor(t) and not _has_mahjong_veto(t) for t in texts)


def _within_local_window(cues: Sequence[Mapping[str, Any]], i: int, j: int) -> bool:
    if abs(i - j) > _LOCAL_YURI_MAX_INDEX_DELTA:
        return False
    if i == j:
        return True
    ci, cj = cues[i], cues[j]
    if "start_s" in ci and "end_s" in ci and "start_s" in cj and "end_s" in cj:
        s1, e1 = float(ci["start_s"]), float(ci["end_s"])
        s2, e2 = float(cj["start_s"]), float(cj["end_s"])
        gap = max(0.0, max(s1, s2) - min(e1, e2))
        if gap > _LOCAL_YURI_MAX_GAP_S + 1e-9:
            return False
    return True


@require(lambda cues: all(isinstance(c, Mapping) and "text" in c for c in cues))
@ensure(
    lambda cues, result: isinstance(result, list)
    and len(result) == len(cues)
    and all(isinstance(f, bool) for f in result)
    and all(not (f and _has_mahjong_veto(str(c["text"]))) for c, f in zip(cues, result))
)
def compute_local_yuri(
    cues: Sequence[Mapping[str, Any]],
    *,
    protected_spans: Sequence[SpanMask | None] | None = None,
) -> list[bool]:
    """Compute per-cue yuri activation as the Tarski least fixed point over local windows."""
    n = len(cues)
    if n == 0:
        return []
    texts = [str(c["text"]) for c in cues]
    vetoed = [_has_mahjong_veto(t) for t in texts]
    active = [False] * n
    is_anchor = [False] * n
    queue: deque[int] = deque()

    for i in range(n):
        if not vetoed[i] and _has_yuri_anchor(texts[i]):
            is_anchor[i] = True
            active[i] = True
            queue.append(i)

    checked_becomes: dict[int, bool] = {}

    def _becomes_anchor_when_yuri(idx: int) -> bool:
        if idx not in checked_becomes:
            mask = protected_spans[idx] if (protected_spans is not None and idx < len(protected_spans)) else None
            conv, _ = _numerals_impl(texts[idx], yuri=True, protected_spans=mask)
            checked_becomes[idx] = _has_yuri_anchor(conv)
        return checked_becomes[idx]

    while queue:
        src = queue.popleft()
        lo = max(0, src - _LOCAL_YURI_MAX_INDEX_DELTA)
        hi = min(n, src + _LOCAL_YURI_MAX_INDEX_DELTA + 1)
        for nb in range(lo, hi):
            if vetoed[nb]:
                continue
            if not _within_local_window(cues, src, nb):
                continue
            if not active[nb]:
                active[nb] = True
            if not is_anchor[nb] and _becomes_anchor_when_yuri(nb):
                is_anchor[nb] = True
                queue.append(nb)

    return active


@require(lambda cues: all(isinstance(c, Mapping) and "text" in c for c in cues))
@ensure(
    lambda cues, single_fn, result: isinstance(result, tuple)
    and len(result) == 2
    and len(result[0]) == len(cues)
    and (
        single_fn is not None
        or bool(result[1]) == ([str(c["text"]) for c in result[0]] != [str(c["text"]) for c in cues])
    )
)
def numeral_cues(
    cues: Sequence[Mapping[str, Any]],
    *,
    protected_spans: Sequence[SpanMask | None] | None = None,
    single_fn: Callable[..., tuple[str, list[NumberHit]]] | None = None,
) -> tuple[list[dict[str, Any]], list[NumberHit]]:
    """Normalize a cue track with local-window yuri fixed-point semantics and optional masks."""
    flags = compute_local_yuri(cues, protected_spans=protected_spans)
    fn = single_fn if single_fn is not None else numerals
    out: list[dict[str, Any]] = []
    hits: list[NumberHit] = []
    for idx, (cue, flag) in enumerate(zip(cues, flags)):
        raw = str(cue["text"])
        mask = protected_spans[idx] if (protected_spans is not None and idx < len(protected_spans)) else None
        if mask is None:
            text, h = fn(raw, yuri=flag)
        else:
            text, h = fn(raw, yuri=flag, protected_spans=mask)
        hits.extend(h)
        out.append(dict(cue, text=text))
    return out, hits
