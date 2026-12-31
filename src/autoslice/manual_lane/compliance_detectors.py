"""Pure deterministic redline detectors and prompt selection helpers for the manual-lane
orthogonal compliance gate.

Zero disk I/O, zero network calls, zero streamer/clip hardcoding, zero untyped dicts.
Every public function carries non-vacuous ``@icontract`` contracts and is protected by
``config/contract_gate.v1.json``.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Sequence

try:
    from .compliance_types import (
        ChannelComplianceConfig,
        ComplianceScanInput,
        DanmakuLineInput,
        DanmakuSamplingMode,
        EvidenceAnchor,
        EvidenceSourceKind,
        FindingSeverity,
        RawCandidateFinding,
        RiskCategory,
        SubtitleCueInput,
    )
    from .single_vod_clause_split import icontract
except ImportError:  # pragma: no cover - direct file load by contract-gate
    import sys as _sys
    from pathlib import Path as _Path

    _repo_root = str(_Path(__file__).resolve().parents[3])
    if _repo_root not in _sys.path:
        _sys.path.insert(0, _repo_root)
    from src.autoslice.manual_lane.compliance_types import (
        ChannelComplianceConfig,
        ComplianceScanInput,
        DanmakuLineInput,
        DanmakuSamplingMode,
        EvidenceAnchor,
        EvidenceSourceKind,
        FindingSeverity,
        RawCandidateFinding,
        RiskCategory,
        SubtitleCueInput,
    )
    from src.autoslice.manual_lane.single_vod_clause_split import icontract

CLOCK_EPSILON_S = 0.5
ADJACENT_PII_WINDOW_GAP_S = 2.0
PROMPT_DANMAKU_BUDGET = 100
PROMPT_FAMILIAR_BUDGET = 120

_SPACE_PUNCT_RE = re.compile(r"[\s\W_]+", re.UNICODE)
_ID_18_RE = re.compile(
    r"(?<![0-9A-Za-z])([1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[0-9Xx])(?![0-9A-Za-z])"
)
_BANK_CARD_RE = re.compile(r"(?<!\d)((?:62|4\d|5[1-5])(?:[\s-]?\d){14,17})(?!\d)")
_BANK_CTX_RE = re.compile(r"(?:银行卡|卡号|储蓄卡|信用卡|开户行|打款|转账|尾号)")
_MOBILE_RE = re.compile(r"(?<!\d)(1[3-9]\d(?:[\s-]?\d{4}){2})(?!\d)")
_MOBILE_PRIVATE_CTX_RE = re.compile(
    r"(?:私人手机|个人手机|我手机号|手机号是|电话号码是|打我电话|外卖电话|收件人电话|快递单|加我微信|私人电话)"
)
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})(?![A-Za-z0-9._%+-])"
)
_EMAIL_PRIVATE_CTX_RE = re.compile(
    r"(?:私人邮箱|个人邮箱|私密邮箱|我的邮箱|邮箱账号|找回邮箱|绑定邮箱|登录邮箱|密保邮箱|私人.*邮箱|邮箱.*找回)"
)
_EXAMPLE_EMAIL_DOMAINS: frozenset[str] = frozenset(
    {"example.com", "example.org", "example.net", "test.com", "localhost", "invalid"}
)
_PUBLIC_NUM_CTX_RE = re.compile(
    r"(?:房间|房号|密码|直播间|UID|uid|BV1|av\d|群号|粉丝群|企划|商务|热线|客服|官方|置顶|金币|伤害|战力|分数|得分|血量|倍率|积分|编号|第\d|202\d年)"
)
_SECRET_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|Bearer\s+[A-Za-z0-9._\-]{24,})(?![A-Za-z0-9_-])"
)
_DANMAKU_PRIORITY_ALERT_RE = re.compile(
    r"(?:(?:露|漏|拍到|看到|念出|爆出|泄露|泄漏).{0,6}(?:真名|实名|姓名|地址|住址|门牌|手机|电话|微信|身份证|银行卡|邮箱|隐私|密码|密钥)"
    r"|快删|别发切片|消音|切屏|切画面|打码|开盒|人肉|户籍|网暴|举报|封号|涉政|键政|地狱笑话|冲塔)",
    re.IGNORECASE,
)
_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CHECK_CHARS = "10X98765432"

_BLOCKED_TERM_CATEGORIES: dict[str, RiskCategory] = {
    RiskCategory.PRIVACY_LEAK.value: RiskCategory.PRIVACY_LEAK,
    RiskCategory.POLITICAL_ILLEGAL.value: RiskCategory.POLITICAL_ILLEGAL,
    RiskCategory.SEVERE_ABUSE_HARASSMENT.value: RiskCategory.SEVERE_ABUSE_HARASSMENT,
    RiskCategory.SENSITIVE_THIRD_PARTY.value: RiskCategory.SENSITIVE_THIRD_PARTY,
}


def _norm_key(text: str) -> str:
    return _SPACE_PUNCT_RE.sub("", unicodedata.normalize("NFKC", text).strip()).casefold()


def _is_valid_cn_id18(token: str) -> bool:
    up = token.upper()
    if len(up) != 18 or not up[:17].isdigit() or len(set(up[:17])) == 1:
        return False
    total = sum(int(ch) * w for ch, w in zip(up[:17], _ID_WEIGHTS, strict=True))
    return _ID_CHECK_CHARS[total % 11] == up[17]


def _luhn_valid(digits: str) -> bool:
    if not digits.isdigit() or not (16 <= len(digits) <= 19) or len(set(digits)) == 1:
        return False
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        val = int(ch)
        if idx % 2 == 1:
            val *= 2
            if val > 9:
                val -= 9
        total += val
    return total % 10 == 0


def _is_public_safe_token(token: str, full_text: str, span: tuple[int, int], cfg: ChannelComplianceConfig) -> bool:
    digits = re.sub(r"[\s-]+", "", token)
    norm_tok = _norm_key(token)
    for safe in cfg.public_safe_identifiers:
        safe_digits = re.sub(r"[\s-]+", "", safe)
        if token == safe or (digits and digits == safe_digits) or (norm_tok and norm_tok == _norm_key(safe)):
            return True
    around = full_text[max(0, span[0] - 12) : min(len(full_text), span[1] + 12)]
    return bool(_PUBLIC_NUM_CTX_RE.search(around)) and not bool(
        _MOBILE_PRIVATE_CTX_RE.search(around) or _EMAIL_PRIVATE_CTX_RE.search(around)
    )


def _det_hit(
    source_kind: EvidenceSourceKind,
    cue_no: int | None,
    start_s: float,
    end_s: float,
    tok: str,
    reason: str,
    *,
    category: RiskCategory = RiskCategory.PRIVACY_LEAK,
    severity: FindingSeverity = FindingSeverity.HIGH,
) -> RawCandidateFinding:
    return RawCandidateFinding(
        category, severity, start_s, end_s, (EvidenceAnchor(source_kind, cue_no, start_s, tok),), reason
    )


@icontract.require(lambda raw_term: isinstance(raw_term, str))
@icontract.ensure(
    lambda result: result[1] == FindingSeverity.HIGH
    and result[0] != RiskCategory.MISLEADING_EDIT
    and result[2] == result[2].strip()
)
def parse_blocked_term_spec(raw_term: str) -> tuple[RiskCategory, FindingSeverity, str]:
    """Single-source-of-truth parser for ``channel_blocked_terms`` entries.

    Plain literal terms default to deterministic ``(POLITICAL_ILLEGAL, HIGH)`` hard-block.
    Optional documented closed-enum prefix ``<category>:<term>`` selects an explicit risk
    category (``privacy_leak`` / ``political_illegal`` / ``severe_abuse_harassment`` /
    ``sensitive_third_party``) while always preserving deterministic ``HIGH`` blocking.
    """
    cleaned = raw_term.strip()
    if not cleaned:
        return RiskCategory.POLITICAL_ILLEGAL, FindingSeverity.HIGH, ""
    if ":" in cleaned:
        prefix, rest = cleaned.split(":", 1)
        explicit_cat = _BLOCKED_TERM_CATEGORIES.get(prefix.strip())
        if explicit_cat is not None:
            return explicit_cat, FindingSeverity.HIGH, rest.strip()
    return RiskCategory.POLITICAL_ILLEGAL, FindingSeverity.HIGH, cleaned


def _scan_private_emails_and_terms(
    text: str,
    *,
    source_kind: EvidenceSourceKind,
    cue_no: int | None,
    start_s: float,
    end_s: float,
    cfg: ChannelComplianceConfig,
    reason_suffix: str = "",
) -> list[RawCandidateFinding]:
    hits: list[RawCandidateFinding] = []
    if _EMAIL_PRIVATE_CTX_RE.search(text):
        for m in _EMAIL_RE.finditer(text):
            tok = m.group(1)
            domain = tok.rsplit("@", 1)[-1].casefold()
            if domain not in _EXAMPLE_EMAIL_DOMAINS and not _is_public_safe_token(tok, text, m.span(1), cfg):
                hits.append(
                    _det_hit(
                        source_kind,
                        cue_no,
                        start_s,
                        end_s,
                        tok,
                        f"命中带私人账号/找回语境的非公开个人邮箱，属真实个人隐私泄露红线{reason_suffix}",
                    )
                )
    for raw_term in cfg.channel_blocked_terms:
        cat, sev, term = parse_blocked_term_spec(raw_term)
        if not term:
            continue
        if (m_term := re.search(re.escape(term), text, re.IGNORECASE)) is not None:
            hits.append(
                _det_hit(
                    source_kind,
                    cue_no,
                    start_s,
                    end_s,
                    m_term.group(0),
                    f"命中当前频道合规配置禁项「{term}」{reason_suffix}",
                    category=cat,
                    severity=sev,
                )
            )
    return hits


def _scan_text_for_hard_pii(
    text: str,
    *,
    source_kind: EvidenceSourceKind,
    cue_no: int | None,
    start_s: float,
    end_s: float,
    cfg: ChannelComplianceConfig,
    reason_suffix: str = "",
) -> list[RawCandidateFinding]:
    hits: list[RawCandidateFinding] = []
    for m in _ID_18_RE.finditer(text):
        tok = m.group(1)
        if _is_valid_cn_id18(tok) and not _is_public_safe_token(tok, text, m.span(1), cfg):
            hits.append(
                _det_hit(
                    source_kind,
                    cue_no,
                    start_s,
                    end_s,
                    tok,
                    f"命中通过校验位核验的 18 位身份证号，属真实个人隐私泄露红线{reason_suffix}",
                )
            )
    if _BANK_CTX_RE.search(text):
        for m in _BANK_CARD_RE.finditer(text):
            tok = m.group(1)
            if _luhn_valid(re.sub(r"[\s-]+", "", tok)) and not _is_public_safe_token(tok, text, m.span(1), cfg):
                hits.append(
                    _det_hit(
                        source_kind,
                        cue_no,
                        start_s,
                        end_s,
                        tok,
                        f"命中通过 Luhn 校验且带金融账户语境的银行卡号，属真实隐私泄露红线{reason_suffix}",
                    )
                )
    if _MOBILE_PRIVATE_CTX_RE.search(text):
        for m in _MOBILE_RE.finditer(text):
            tok = m.group(1)
            if not _is_public_safe_token(tok, text, m.span(1), cfg):
                hits.append(
                    _det_hit(
                        source_kind,
                        cue_no,
                        start_s,
                        end_s,
                        tok,
                        f"命中带私人联络/快递单语境的非公开 11 位手机号，属真实个人隐私泄露红线{reason_suffix}",
                    )
                )
    for m in _SECRET_TOKEN_RE.finditer(text):
        tok = m.group(0)
        if not _is_public_safe_token(tok, text, m.span(0), cfg):
            hits.append(
                _det_hit(
                    source_kind,
                    cue_no,
                    start_s,
                    end_s,
                    tok,
                    f"命中高熵凭据/API 密钥字面量，属敏感账号隐私泄露红线{reason_suffix}",
                )
            )
    hits.extend(
        _scan_private_emails_and_terms(
            text,
            source_kind=source_kind,
            cue_no=cue_no,
            start_s=start_s,
            end_s=end_s,
            cfg=cfg,
            reason_suffix=reason_suffix,
        )
    )
    return hits


def _cross_cue_pii_hit(
    ctx_cue: SubtitleCueInput,
    ctx_quote: str,
    tok_cue: SubtitleCueInput,
    tok: str,
    reason: str,
) -> RawCandidateFinding:
    s0 = max(0.0, min(ctx_cue.start_s, tok_cue.start_s))
    e0 = max(s0, max(ctx_cue.end_s, tok_cue.end_s))
    a_ctx = EvidenceAnchor(EvidenceSourceKind.SUBTITLE_CUE, ctx_cue.cue_no, max(0.0, ctx_cue.start_s), ctx_quote)
    a_tok = EvidenceAnchor(EvidenceSourceKind.SUBTITLE_CUE, tok_cue.cue_no, max(0.0, tok_cue.start_s), tok)
    anchors = (a_ctx, a_tok) if ctx_cue.cue_no <= tok_cue.cue_no else (a_tok, a_ctx)
    return RawCandidateFinding(RiskCategory.PRIVACY_LEAK, FindingSeverity.HIGH, s0, e0, anchors, reason)


def _scan_pair_direction(
    ctx_cue: SubtitleCueInput,
    tok_cue: SubtitleCueInput,
    cfg: ChannelComplianceConfig,
    seen: set[tuple[int, str]],
) -> list[RawCandidateFinding]:
    hits: list[RawCandidateFinding] = []
    if (m_ctx := _MOBILE_PRIVATE_CTX_RE.search(ctx_cue.text)) and not _MOBILE_PRIVATE_CTX_RE.search(tok_cue.text):
        for m in _MOBILE_RE.finditer(tok_cue.text):
            tok = m.group(1)
            key = (tok_cue.cue_no, tok)
            if key not in seen and not _is_public_safe_token(tok, tok_cue.text, m.span(1), cfg):
                seen.add(key)
                hits.append(_cross_cue_pii_hit(ctx_cue, m_ctx.group(0), tok_cue, tok, "跨相邻短句命中带私人联络/快递单语境的非公开 11 位手机号，属真实个人隐私泄露红线"))
    if (m_ctx := _BANK_CTX_RE.search(ctx_cue.text)) and not _BANK_CTX_RE.search(tok_cue.text):
        for m in _BANK_CARD_RE.finditer(tok_cue.text):
            tok = m.group(1)
            key = (tok_cue.cue_no, tok)
            if key not in seen and _luhn_valid(re.sub(r"[\s-]+", "", tok)) and not _is_public_safe_token(tok, tok_cue.text, m.span(1), cfg):
                seen.add(key)
                hits.append(_cross_cue_pii_hit(ctx_cue, m_ctx.group(0), tok_cue, tok, "跨相邻短句命中通过 Luhn 校验且带金融账户语境的银行卡号，属真实隐私泄露红线"))
    if (m_ctx := _EMAIL_PRIVATE_CTX_RE.search(ctx_cue.text)) and not _EMAIL_PRIVATE_CTX_RE.search(tok_cue.text):
        for m in _EMAIL_RE.finditer(tok_cue.text):
            tok = m.group(1)
            domain = tok.rsplit("@", 1)[-1].casefold()
            key = (tok_cue.cue_no, tok)
            if key not in seen and domain not in _EXAMPLE_EMAIL_DOMAINS and not _is_public_safe_token(tok, tok_cue.text, m.span(1), cfg):
                seen.add(key)
                hits.append(_cross_cue_pii_hit(ctx_cue, m_ctx.group(0), tok_cue, tok, "跨相邻短句命中带私人账号/找回语境的非公开个人邮箱，属真实个人隐私泄露红线"))
    return hits


def _scan_adjacent_subtitle_pii(
    subtitles: Sequence[SubtitleCueInput],
    cfg: ChannelComplianceConfig,
) -> list[RawCandidateFinding]:
    hits: list[RawCandidateFinding] = []
    seen: set[tuple[int, str]] = set()
    for c_a, c_b in zip(subtitles, subtitles[1:], strict=False):
        if c_b.start_s < c_a.start_s or (c_b.start_s - c_a.end_s) > ADJACENT_PII_WINDOW_GAP_S:
            continue
        hits.extend(_scan_pair_direction(c_a, c_b, cfg, seen))
        hits.extend(_scan_pair_direction(c_b, c_a, cfg, seen))
    return hits


@icontract.require(lambda scan_input: math.isfinite(scan_input.duration_s) and scan_input.duration_s >= 0.0)
@icontract.ensure(lambda result: all(len(c.evidence_refs) >= 1 and bool(c.reason.strip()) for c in result))
def scan_deterministic_candidates(scan_input: ComplianceScanInput) -> tuple[RawCandidateFinding, ...]:
    """Scan subtitles (single + <=2.0s cross-cue PII), danmaku, title, tags, cover, and OCR."""
    cfg = scan_input.channel_config
    out: list[RawCandidateFinding] = []
    for cue in scan_input.subtitles:
        s0 = max(0.0, cue.start_s)
        out.extend(
            _scan_text_for_hard_pii(
                cue.text,
                source_kind=EvidenceSourceKind.SUBTITLE_CUE,
                cue_no=cue.cue_no,
                start_s=s0,
                end_s=max(s0, cue.end_s),
                cfg=cfg,
            )
        )
    out.extend(_scan_adjacent_subtitle_pii(scan_input.subtitles, cfg))
    if scan_input.danmaku is not None:
        max_s = scan_input.duration_s + CLOCK_EPSILON_S
        for dm in scan_input.danmaku:
            if not dm.text.strip() or dm.t_s < -1.0 or dm.t_s > max_s + 1.0:
                continue
            ts = round(max(0.0, min(dm.t_s, max_s)), 3)
            out.extend(
                _scan_text_for_hard_pii(
                    dm.text,
                    source_kind=EvidenceSourceKind.DANMAKU,
                    cue_no=None,
                    start_s=ts,
                    end_s=ts,
                    cfg=cfg,
                )
            )
    if scan_input.title_text.strip():
        out.extend(
            _scan_text_for_hard_pii(
                scan_input.title_text,
                source_kind=EvidenceSourceKind.TITLE,
                cue_no=None,
                start_s=0.0,
                end_s=0.0,
                cfg=cfg,
            )
        )
    for tag in scan_input.tags:
        if tag.strip():
            out.extend(
                _scan_text_for_hard_pii(
                    tag,
                    source_kind=EvidenceSourceKind.TITLE,
                    cue_no=None,
                    start_s=0.0,
                    end_s=0.0,
                    cfg=cfg,
                    reason_suffix="（位于投稿标签）",
                )
            )
    for line in scan_input.cover_lines:
        if line.strip():
            out.extend(
                _scan_text_for_hard_pii(
                    line,
                    source_kind=EvidenceSourceKind.COVER_TEXT,
                    cue_no=None,
                    start_s=0.0,
                    end_s=0.0,
                    cfg=cfg,
                )
            )
    for vis in (*scan_input.existing_visual.ocr_texts, *scan_input.existing_visual.cover_vision_texts):
        if vis.strip():
            out.extend(
                _scan_text_for_hard_pii(
                    vis,
                    source_kind=EvidenceSourceKind.EXISTING_OCR,
                    cue_no=None,
                    start_s=0.0,
                    end_s=0.0,
                    cfg=cfg,
                )
            )
    return tuple(out)


@icontract.require(lambda title, tags: isinstance(title, str) and isinstance(tags, Sequence))
@icontract.ensure(lambda result: all(len(c.evidence_refs) >= 1 and bool(c.reason.strip()) for c in result))
def scan_published_retitle_redlines(
    title: str,
    tags: Sequence[str],
    cfg: ChannelComplianceConfig,
) -> tuple[RawCandidateFinding, ...]:
    """Deterministic redline check for out-of-band ``retitle --published`` title and tags."""
    out: list[RawCandidateFinding] = []
    if title.strip():
        out.extend(
            _scan_text_for_hard_pii(
                title,
                source_kind=EvidenceSourceKind.TITLE,
                cue_no=None,
                start_s=0.0,
                end_s=0.0,
                cfg=cfg,
            )
        )
    for tag in tags:
        if tag.strip():
            out.extend(
                _scan_text_for_hard_pii(
                    tag,
                    source_kind=EvidenceSourceKind.TITLE,
                    cue_no=None,
                    start_s=0.0,
                    end_s=0.0,
                    cfg=cfg,
                    reason_suffix="（位于投稿标签）",
                )
            )
    return tuple(out)


def _is_sc_danmaku(dm: DanmakuLineInput) -> bool:
    return bool(dm.msg_type and "sc" in dm.msg_type.casefold())


def _is_alert_danmaku(dm: DanmakuLineInput) -> bool:
    return bool(
        _DANMAKU_PRIORITY_ALERT_RE.search(dm.text)
        or _ID_18_RE.search(dm.text)
        or _SECRET_TOKEN_RE.search(dm.text)
    )


def _stratify_indexed(items: Sequence[tuple[int, DanmakuLineInput]], count: int) -> list[tuple[int, DanmakuLineInput]]:
    if count <= 0 or not items:
        return []
    if len(items) <= count:
        return list(items)
    ordered = sorted(items, key=lambda pair: (pair[1].t_s, pair[0]))
    t_lo, t_hi = ordered[0][1].t_s, ordered[-1][1].t_s
    if t_hi <= t_lo or count == 1:
        if count == 1:
            return [ordered[0]]
        step = (len(ordered) - 1) / (count - 1)
        picked_pos = sorted({round(i * step) for i in range(count)})
        return [ordered[p] for p in picked_pos[:count]]
    buckets: list[list[tuple[int, DanmakuLineInput]]] = [[] for _ in range(count)]
    span = t_hi - t_lo
    for pair in ordered:
        b_idx = min(count - 1, max(0, int(((pair[1].t_s - t_lo) / span) * count)))
        buckets[b_idx].append(pair)
    chosen: list[tuple[int, DanmakuLineInput]] = []
    used: set[int] = set()
    for bucket in buckets:
        if bucket:
            rep = max(bucket, key=lambda pair: (len(pair[1].text), -pair[0]))
            chosen.append(rep)
            used.add(rep[0])
    if len(chosen) < count:
        leftover = [p for p in ordered if p[0] not in used]
        need = count - len(chosen)
        if len(leftover) <= need:
            chosen.extend(leftover)
        else:
            step = (len(leftover) - 1) / max(1, need - 1)
            chosen.extend(leftover[min(len(leftover) - 1, round(idx * step))] for idx in range(need))
    return sorted(chosen, key=lambda pair: (pair[1].t_s, pair[0]))


@icontract.require(lambda budget: budget >= 1)
@icontract.ensure(
    lambda danmaku, budget, result: (
        (danmaku is None and result == ((), "none", 0, 0))
        or (
            danmaku is not None
            and len(result[0]) <= min(budget, len(danmaku))
            and result[1] == ("full" if len(danmaku) <= budget else "stratified_priority")
            and all(a.t_s <= b.t_s for a, b in zip(result[0], result[0][1:], strict=False))
        )
    )
)
def select_prompt_danmaku(
    danmaku: Sequence[DanmakuLineInput] | None,
    *,
    budget: int = PROMPT_DANMAKU_BUDGET,
) -> tuple[tuple[DanmakuLineInput, ...], DanmakuSamplingMode, int, int]:
    """Select danmaku within prompt budget: keep all SC + alert rows, stratify remaining across clip."""
    if danmaku is None:
        return (), "none", 0, 0
    indexed = sorted(enumerate(danmaku), key=lambda pair: (pair[1].t_s, pair[0]))
    if len(indexed) <= budget:
        sc_n = sum(1 for _, d in indexed if _is_sc_danmaku(d))
        alert_n = sum(1 for _, d in indexed if not _is_sc_danmaku(d) and _is_alert_danmaku(d))
        return tuple(d for _, d in indexed), "full", sc_n, alert_n
    sc_items = [(i, d) for i, d in indexed if _is_sc_danmaku(d)]
    alert_items = [(i, d) for i, d in indexed if not _is_sc_danmaku(d) and _is_alert_danmaku(d)]
    other_items = [(i, d) for i, d in indexed if not _is_sc_danmaku(d) and not _is_alert_danmaku(d)]

    priority_items = sorted([*sc_items, *alert_items], key=lambda pair: (pair[1].t_s, pair[0]))
    if len(priority_items) >= budget:
        chosen = _stratify_indexed(priority_items, budget)
    else:
        strat_other = _stratify_indexed(other_items, budget - len(priority_items))
        chosen = sorted([*priority_items, *strat_other], key=lambda pair: (pair[1].t_s, pair[0]))
    sc_kept = sum(1 for _, d in chosen if _is_sc_danmaku(d))
    alert_kept = sum(1 for _, d in chosen if not _is_sc_danmaku(d) and _is_alert_danmaku(d))
    return tuple(d for _, d in chosen), "stratified_priority", sc_kept, alert_kept


def _fuzzy_name_in_corpus(name: str, norm_corpus: str) -> bool:
    key = _norm_key(name)
    if not key or not norm_corpus:
        return False
    if key in norm_corpus:
        return True
    if key.isascii():
        return len(key) >= 4 and key[:3] in norm_corpus
    if len(key) >= 3:
        return any(key[i : i + 2] in norm_corpus for i in range(len(key) - 1))
    return False


@icontract.require(lambda budget: budget >= 1)
@icontract.ensure(
    lambda scan_input, budget, result: len(result[0]) <= min(budget, len(scan_input.familiar_roster.verified_names))
    and len(result[0]) == len(set(result[0]))
    and 0 <= result[1] <= len(result[0])
)
def select_prompt_familiar_names(
    scan_input: ComplianceScanInput,
    *,
    budget: int = PROMPT_FAMILIAR_BUDGET,
) -> tuple[tuple[str, ...], int]:
    """Prioritize host/session guests and in-clip mentioned/fuzzy-matched familiar names within budget."""
    roster = scan_input.familiar_roster
    all_names = sorted(roster.verified_names)
    if not all_names:
        return (), 0

    speaker_keys = {_norm_key(c.speaker) for c in scan_input.subtitles if c.speaker and _norm_key(c.speaker)}
    priority_keys = {_norm_key(n) for n in roster.priority_names if _norm_key(n)} | speaker_keys
    corpus_parts: list[str] = [
        scan_input.title_text,
        *scan_input.cover_lines,
        *scan_input.tags,
        *(c.text for c in scan_input.subtitles),
        *(d.text for d in (scan_input.danmaku or ())),
    ]
    if scan_input.surrounding_context is not None:
        corpus_parts.extend(c.text for c in scan_input.surrounding_context.pre_cues)
        corpus_parts.extend(c.text for c in scan_input.surrounding_context.post_cues)
    norm_corpus = _norm_key(" ".join(corpus_parts))

    tier1: list[str] = []
    tier2_exact: list[str] = []
    tier2_fuzzy: list[str] = []
    tier3: list[str] = []
    for name in all_names:
        key = _norm_key(name)
        if name in roster.priority_names or (key and key in priority_keys):
            tier1.append(name)
        elif key and key in norm_corpus:
            tier2_exact.append(name)
        elif _fuzzy_name_in_corpus(name, norm_corpus):
            tier2_fuzzy.append(name)
        else:
            tier3.append(name)

    prioritized = [*tier1, *tier2_exact, *tier2_fuzzy]
    selected = [*prioritized, *tier3][:budget]
    prio_kept = min(len(prioritized), len(selected))
    return tuple(selected), prio_kept
