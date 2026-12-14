"""Text-only CPA authority for source-backed short cover hooks."""

from __future__ import annotations


import hashlib
import re
import unicodedata
from typing import Mapping


# v2（梗字不必是标题的连续子串；封面字块里的梗字可以和标题不一致，承接解释原因或补充说明，不需要与标题重复
# 抽取式（连续子串）硬约束因此退役——它从来不是 频道的要求自造的机械代理（`409e22f`，docstring
# 自述「防的是 LLM 编造封面字」），`e35b74a` 又在终审层复制加固。
# 那个防编造动机**仍然成立**，只是改由判官的 `no_fabricated_fact` 承担：梗字
# 可以改写、解释原因、补充说明，但不得断言片中没有的事。
SCHEMA_VERSION = "lidousha-cover-punch-semantic-review.v2"
PUNCH_LINE_MAX_EM = 9.0
COVER_THUMBNAIL_MAX_LINES = 2
LEGACY_PUNCH_SHAPE = "lidousha-cover-punch-shape.legacy-v2"
SKILL_PUNCH_SHAPE = "lidousha-title-cover-punch-shape.v1"
# 陌生观众可理解具体钩子、具体主体且无编造是放行门；四个 v2 回执布尔字段都必须
# 据实给出布尔值。`contains_action_or_conflict` 是描述项，不要求每条有效原话、反应
# 或立场反差都硬填 true。`no_fabricated_fact` 是 v2 新增的反编造门（fail-closed：
# 缺字段或非布尔值=不通过）。
REQUIRED_REVIEW_BOOLEANS = (
    "stranger_can_infer_event",
    "contains_concrete_subject",
    "no_fabricated_fact",
)
_REVIEW_BOOLEAN_FIELDS = (
    "stranger_can_infer_event",
    "contains_concrete_subject",
    "contains_action_or_conflict",
    "no_fabricated_fact",
)
_CLOSING_PUNCT = tuple("，,、；;！!？?。）》】”’")
_OPENING_PUNCT = tuple("“‘《〈「『（(【[｛{")
_COVER_PUNCH_COLONS = frozenset(":：")


def extractive_punch_fragment_is_source_safe(
    fragment: str,
    cover_text: str,
) -> bool:
    """Reject extractive fragments cut immediately before a bracketed atom.

    An ordinary substring check accepted ``让新3D永久保留`` from
    ``让新3D永久保留“白色奶龙”表情``.  The text was source-bound but
    had dropped the verb's concrete object.  A left bracket/quote immediately
    after an extracted occurrence is a deterministic proof that the fragment
    stopped before one source atom. Accept repeated text when at least one
    occurrence has a safe right boundary. A quote on the next physical source
    line is not adjacent; semantic completeness still belongs to CPA.
    """

    needle = _canon(fragment)
    haystack = _canon(cover_text)
    if not needle:
        return False
    source_positions = [
        index for index, char in enumerate(cover_text) if not char.isspace()
    ]
    start = haystack.find(needle)
    while start >= 0:
        end = start + len(needle)
        if end >= len(haystack) or haystack[end] not in _OPENING_PUNCT:
            return True
        gap = cover_text[source_positions[end - 1] + 1:source_positions[end]]
        if any(separator in gap for separator in ("\r", "\n", "\u2028", "\u2029")):
            return True
        start = haystack.find(needle, start + 1)
    return False


def punch_fragment_whitespace_is_source_safe(
    fragment: str, cover_text: str
) -> bool:
    """Never let canonicalization invent whitespace inside a physical line."""

    if any(
        unicodedata.category(char) in {"Cc", "Zl", "Zp"}
        for char in fragment
    ):
        return False
    if any(char.isspace() and char != " " for char in fragment):
        return False
    return " " not in fragment or fragment in cover_text


def _canon(text: str) -> str:
    return re.sub(r"\s+", "", text)


def punch_line_em_width(text: str) -> float:
    """Approximate one rendered punch line in full-width em units."""

    return sum(0.5 if " " <= char <= "~" else 1.0 for char in text)


def wrap_approved_punch_line(fragment: str, *, max_em: float = PUNCH_LINE_MAX_EM) -> list[str]:
    """Keep one reviewed fragment as one immutable physical line."""

    value = fragment.strip()
    if not value:
        return []
    if punch_line_em_width(value) > max_em:
        raise ValueError("COVER_PUNCH_LINE_REQUIRES_CPA_REVISE")
    return [value]


def cover_thumbnail_lines_are_readable(rendered_lines: object) -> bool:
    """Return whether the final hook is a literal 1-2 line thumbnail unit."""

    return bool(
        isinstance(rendered_lines, list)
        and 1 <= len(rendered_lines) <= COVER_THUMBNAIL_MAX_LINES
        and all(
            isinstance(line, str)
            and line.strip()
            and punch_line_em_width(line.strip()) <= PUNCH_LINE_MAX_EM
            for line in rendered_lines
        )
    )


def cover_text_requires_punch_for_thumbnail(cover_text: str) -> bool:
    """Detect full text that cannot fit the 1-2 line thumbnail contract."""

    explicit_lines = [
        line.strip() for line in str(cover_text or "").splitlines() if line.strip()
    ]
    if not explicit_lines:
        return False
    if len(explicit_lines) > COVER_THUMBNAIL_MAX_LINES:
        return True
    if len(explicit_lines) > 1:
        return any(
            punch_line_em_width(line) > PUNCH_LINE_MAX_EM
            for line in explicit_lines
        )
    return (
        punch_line_em_width(explicit_lines[0])
        > COVER_THUMBNAIL_MAX_LINES * PUNCH_LINE_MAX_EM
    )


def _validated_punch_lines(
    value: object,
    cover_text: str,
    *,
    shape_contract: str = SKILL_PUNCH_SHAPE,
) -> tuple[str, ...]:
    """Validate the selected shape contract; new candidate callers stay strict.

    梗字不必是 ``cover_text`` 的连续子串（维护者）。这一层只管可渲染性
    与断字安全：每行 1–9 字、单物理行、允许冒号、行首禁闭标点/行末禁开标点。
    语义真实性由判官的 ``REQUIRED_REVIEW_BOOLEANS``（含 ``no_fabricated_fact``）承担。

    白色奶龙护栏保留但**收窄到它原本的射程**：只有当片段确实是原文的连续子串时，
    「正好停在左引号/书名号/括号前」才是"截掉了一个语义原子"的确定性证据。对
    自由改写的梗字，原文里的括号位置说明不了任何事，套用只会误杀。
    """

    if (
        not isinstance(value, Mapping)
        or shape_contract not in (LEGACY_PUNCH_SHAPE, SKILL_PUNCH_SHAPE)
    ):
        return ()
    haystack = _canon(cover_text)
    lines: list[str] = []
    for key in ("main", "sub"):
        raw = value.get(key)
        if raw is None:
            if key == "main":
                return ()
            continue
        if not isinstance(raw, str):
            return ()
        fragment = raw.strip()
        canonical = _canon(fragment)
        is_extractive = canonical in haystack
        if (
            not (
                2 <= len(canonical) <= 12
                if shape_contract == LEGACY_PUNCH_SHAPE
                else 1 <= len(fragment) <= 9
            )
            or punch_line_em_width(fragment) > PUNCH_LINE_MAX_EM
            or "\n" in fragment
            or any(
                char in (_COVER_PUNCH_COLONS if shape_contract == LEGACY_PUNCH_SHAPE else "，,")
                for char in fragment
            )




            or (
                is_extractive
                and (
                    not punch_fragment_whitespace_is_source_safe(
                        fragment,
                        cover_text,
                    )
                    or not extractive_punch_fragment_is_source_safe(
                        fragment,
                        cover_text,
                    )
                )
            )
            or fragment.startswith(_CLOSING_PUNCT)
            or fragment.endswith(_OPENING_PUNCT)
        ):
            return ()
        lines.append(fragment)
    if len(lines) == 2 and lines[0] == lines[1]:
        lines = lines[:1]
    return tuple(lines)


# 旧名保留为别名：`_validated_extractive_punch` 曾是"必须抽取式"这条已退役规则的
# 载体，外部只按名字引用它做形状校验。
_validated_extractive_punch = _validated_punch_lines


def _valid_hex_digest(value: object) -> bool:
    return bool(
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def _retry_lineage_is_valid(
    review: Mapping[str, object],
    final_punch: list[object],
    *,
    allow_legacy_retryless: bool,
) -> bool:
    """Validate current retry receipts while retaining explicit legacy v1 read."""

    has_count = "attempt_count" in review
    has_attempts = "attempts" in review
    if not has_count and not has_attempts:
        # Current receipts cannot be distinguished from a current proof whose
        # retry lineage was deleted.  Fail closed even when a legacy caller asks
        # for compatibility; same-schema retryless proofs need rematerializing.
        return False
    if not has_count or not has_attempts:
        return False
    count = review.get("attempt_count")
    attempts = review.get("attempts")
    if (
        not isinstance(count, int)
        or isinstance(count, bool)
        or not (1 <= count <= 2)
        or not isinstance(attempts, list)
        or len(attempts) != count
    ):
        return False
    accepted_rows: list[Mapping[str, object]] = []
    for index, row in enumerate(attempts, start=1):
        if not isinstance(row, Mapping) or row.get("attempt") != index:
            return False
        if not _valid_hex_digest(row.get("request_sha256")):
            return False
        status = row.get("status")
        if status not in {"CALL_OR_JSON_FAILED", "REJECTED", "ACCEPTED"}:
            return False
        if status in {"REJECTED", "ACCEPTED"}:
            if set(row) != {
                "attempt",
                "request_sha256",
                "response_sha256",
                "model_status",
                "validated_final_punch",
                "status",
            }:
                return False
            if not _valid_hex_digest(row.get("response_sha256")):
                return False
            if not isinstance(row.get("validated_final_punch"), list):
                return False
        else:
            allowed = {"attempt", "request_sha256", "response_sha256", "status"}
            if not set(row).issubset(allowed) or not {
                "attempt",
                "request_sha256",
                "status",
            }.issubset(row):
                return False
            if "response_sha256" in row and not _valid_hex_digest(
                row.get("response_sha256")
            ):
                return False
        if status == "ACCEPTED":
            accepted_rows.append(row)
    if len(accepted_rows) != 1 or accepted_rows[0] is not attempts[-1]:
        return False
    accepted = accepted_rows[0]
    expected_model_status = "PASS" if review.get("status") == "PASS" else "REVISE"
    return bool(
        accepted.get("model_status") == expected_model_status
        and accepted.get("validated_final_punch") == final_punch
        and review.get("request_sha256") == accepted.get("request_sha256")
        and review.get("response_sha256") == accepted.get("response_sha256")
    )


def validate_cover_punch_semantic_review(
    review: object,
    *,
    rendered_lines: object,
    cover_text: str,
    story_hook: str,
    allow_legacy_retryless: bool = False,
    shape_contract: str | None = None,
) -> bool:
    """Recheck a frozen receipt under its version or the stricter current route."""

    if not isinstance(review, Mapping):
        return False
    declared = review.get("shape_contract")
    if "shape_contract" in review and declared not in (LEGACY_PUNCH_SHAPE, SKILL_PUNCH_SHAPE):
        return False
    if shape_contract not in (None, LEGACY_PUNCH_SHAPE, SKILL_PUNCH_SHAPE):
        return False
    if shape_contract == SKILL_PUNCH_SHAPE and declared == LEGACY_PUNCH_SHAPE:
        return False
    # A caller cannot use the historical contract to relax a newly issued receipt.
    contract = (
        SKILL_PUNCH_SHAPE
        if SKILL_PUNCH_SHAPE in (shape_contract, declared)
        else LEGACY_PUNCH_SHAPE
    )
    if review.get("schema_version") != SCHEMA_VERSION or review.get("status") not in {
        "PASS",
        "REVISED",
    }:
        return False
    # fail-closed：缺字段或非布尔值（例如 v1 老回执被塞进 v2 校验）一律不通过。
    if not all(
        isinstance(review.get(field), bool) for field in _REVIEW_BOOLEAN_FIELDS
    ):
        return False
    if any(review.get(field) is not True for field in REQUIRED_REVIEW_BOOLEANS):
        return False
    if not all(
        isinstance(review.get(key), str)
        and len(str(review.get(key)).strip()) >= minimum
        for key, minimum in (
            ("story_summary", 6),
            ("click_motivation", 6),
        )
    ):
        return False
    final_punch = review.get("final_punch")
    if (
        not isinstance(final_punch, list)
        or not isinstance(rendered_lines, list)
        or final_punch != rendered_lines
        or not (1 <= len(final_punch) <= 2)
    ):
        return False
    # 合并说明：ft 新增的重试谱系校验是新增 fail-closed 门,保留;形状校验用主线的
    # `_validated_punch_lines`(`_validated_extractive_punch` 已是它的别名,等价)。
    if not _retry_lineage_is_valid(
        review,
        final_punch,
        allow_legacy_retryless=allow_legacy_retryless,
    ):
        return False
    if _validated_punch_lines(
        {
            "main": final_punch[0],
            "sub": final_punch[1] if len(final_punch) > 1 else None,
        },
        cover_text,
        shape_contract=contract,
    ) != tuple(final_punch):
        return False
    expected_hashes = {
        "cover_text_sha256": hashlib.sha256(
            cover_text.encode("utf-8")
        ).hexdigest(),
        "story_hook_sha256": hashlib.sha256(
            story_hook.encode("utf-8")
        ).hexdigest(),
    }
    return all(
        review.get(key) == value for key, value in expected_hashes.items()
    )
