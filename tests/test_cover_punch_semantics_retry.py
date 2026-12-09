"""封面梗字判官的有界重试回归。

合并 ft-a8600994 时的改动说明：本文件来自 ft 分支,写时该分支的
``SCHEMA_VERSION`` 还是 v1、判官只有三项布尔门,故 fixture 里硬编码了
``...review.v1`` 且不带 ``no_fabricated_fact``。主线 3301e4e 已按 公开规则
2009-12-24 裁定把 schema 抬到 v2 并新增 fail-closed 的反编造门
``no_fabricated_fact``。合并后取更严那侧(v2 四项布尔),因此这里把 fixture
的 schema 改成引用模块常量 ``SCHEMA_VERSION``、并给每个 payload 补上
``no_fabricated_fact``(一律 True,好让每条用例只在它自己的目标字段上判别)。
门与阈值一字未动,改的只是 fixture 的时代。
"""


from src.autoslice.cover_punch_semantics import _validated_extractive_punch


def test_cover_punch_rejects_all_non_physical_line_separators_from_source():
    for separator in ("\x0b", "\x0c", "\x85", "\u2028", "\u2029"):
        cover_text = f"公主抱{separator}又扯到脐带"
        assert not _validated_extractive_punch(
            {"main": cover_text, "sub": None}, cover_text
        )


def test_cover_punch_preserves_source_line_boundary_before_quoted_statement():
    proposal = {"main": "播放自己的录音", "sub": "赞同又反对"}
    for separator in ("\n", "\r\n", "\u2028", "\u2029"):
        cover_text = f"播放自己的录音{separator}“赞同”和“反对”交替"
        assert _validated_extractive_punch(proposal, cover_text) == (
            "播放自己的录音", "赞同又反对",
        )
    # Whitespace on the same source line still cannot hide a cut object.
    for separator in ("", " ", "\t"):
        assert not _validated_extractive_punch(
            {"main": "永久保留", "sub": None},
            f"永久保留{separator}“完整表情”",
        )
