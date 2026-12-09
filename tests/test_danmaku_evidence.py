import pytest

from scripts.gemini_slice_jingting import agy_prompt
from src.autoslice.danmaku_evidence import (
    DanmakuItem,
    danmaku_in_window,
    find_danmaku_bursts,
    format_danmaku_lines,
    parse_blrec_danmaku_xml,
)
from src.autoslice.semantic_candidate_selector import build_semantic_recall_prompt


def _xml(entries: list[tuple[float, str]]) -> str:
    body = "\n".join(
        f'<d p="{offset:.3f},1,25,16777215,1782961247649,0,ea71f718,578340245" uid="0" user="塔***">{text}</d>'
        for offset, text in entries
    )
    return f"""<?xml version='1.0' encoding='utf-8'?>
<i>
    <metadata><room_id>123456</room_id></metadata>
    {body}
</i>"""


def test_parse_blrec_xml_extracts_offsets_and_text():
    items = parse_blrec_danmaku_xml(_xml([(0.0, "这个墨镜是怎么设计的"), (4.487, "我朝"), (4.612, "会赢吗家人们")]))
    assert [(item.offset_ms, item.text) for item in items] == [
        (0, "这个墨镜是怎么设计的"),
        (4487, "我朝"),
        (4612, "会赢吗家人们"),
    ]


def test_parse_rejects_broken_xml_and_skips_empty_text():
    with pytest.raises(ValueError):
        parse_blrec_danmaku_xml("not xml at all <d")
    items = parse_blrec_danmaku_xml(_xml([(1.0, ""), (2.0, "有内容")]))
    assert [item.text for item in items] == ["有内容"]


def test_bursts_found_relative_to_baseline():
    # Baseline chatter: 1 danmaku per 30s bucket; burst: 12 in one bucket.
    entries = [(float(t), f"平常{t}") for t in range(0, 1800, 30)]
    entries += [(1380.0 + i, f"突发{i}") for i in range(12)]
    bursts = find_danmaku_bursts(parse_blrec_danmaku_xml(_xml(entries)))
    assert bursts
    top = bursts[0]
    assert top.start_ms == 1_380_000
    assert top.count >= 12
    assert any("突发" in text for text in top.sample_texts)


def test_no_bursts_on_flat_traffic():
    entries = [(float(t), "平常") for t in range(0, 1800, 30)]
    assert find_danmaku_bursts(parse_blrec_danmaku_xml(_xml(entries))) == []


def test_window_extraction_and_line_formatting():
    items = [DanmakuItem(600_000, "这是ai吗"), DanmakuItem(620_000, "灰喜鹊拟人"), DanmakuItem(700_000, "窗外")]
    in_window = danmaku_in_window(items, 600_000, 690_000)
    assert [item.text for item in in_window] == ["这是ai吗", "灰喜鹊拟人"]
    lines = format_danmaku_lines(in_window, base_ms=600_000)
    assert lines == ["00:00 这是ai吗", "00:20 灰喜鹊拟人"]


def test_semantic_recall_prompt_includes_danmaku_hints():
    from src.autoslice.review_evidence import SourceCue

    cues = [
        SourceCue(cue_id="u_1", source_start_ms=0, source_end_ms=4_000, text="第一句", language="zh", kind="speech", confidence=1.0)
    ]
    hints = "23:00-24:00 (弹幕x12): 反沙 / 绕口令"
    prompt = build_semantic_recall_prompt(cues, max_candidates=3, danmaku_hints=hints)
    assert "弹幕突发区" in prompt
    assert "23:00-24:00 (弹幕x12)" in prompt
    # Without hints the block is absent.
    assert "弹幕突发区" not in build_semantic_recall_prompt(cues, max_candidates=3)


def test_agy_prompt_includes_danmaku_lines_and_visual_read_instruction():
    prompt = agy_prompt("1\n00:00:01,000 --> 00:00:02,000\n你好\n", danmaku_lines=["00:05 灰喜鹊拟人", "00:12 一眼AI"])
    assert "given to you VERBATIM" in prompt  # exact platform text, not re-OCR'd
    assert "not by itself proof" in prompt
    assert "PROPER-NAME CONFLICT RULE" in prompt
    assert "listen to the actual" in prompt
    assert "TEMPORAL PAIRING RULE" in prompt
    assert "00:05 灰喜鹊拟人" in prompt
    assert "READ the on-screen text" in prompt
    # Without danmaku the visual-read instruction still stands, hint block absent.
    bare = agy_prompt("1\n00:00:01,000 --> 00:00:02,000\n你好\n")
    assert "READ the on-screen text" in bare
    assert "given to you VERBATIM" not in bare


# --------------------------------------------------------------------------
# 提示名额（`DANMAKU_HINT_MAX_BURSTS`）——the channel's request
#
# 旧实现是 `find_danmaku_bursts(items)`（被调方默认 max_bursts=8）再 `bursts[:6]`：
# **两道帽子，小的那道在调用方、大的那道藏在被调方**。8/7 那场 660000-690000 的
# 爆发排第 7，被 `[:6]` 丢掉，选题模型连提示都没看到。下面三件事各钉一条：
# 超过旧上限能进提示、仍然有上限、8/7 真实弹幕的那条爆发必须在提示里。
# --------------------------------------------------------------------------


def _bursty_session_xml(counts: list[int]) -> str:
    """奇数桶放强度递减的爆发、偶数桶放 1 条基线闲聊。

    非空桶中位数恒为 1 → 判定阈值 = max(6, 1×2.0) = 6，所以 `counts` 里每个
    ≥6 的值都会成为一条独立爆发（奇数桶互不相邻，不会被合并）。检测算术未被触碰，
    只是给它一个爆发数可控的输入。
    """

    entries: list[tuple[float, str]] = [(float(bucket * 30), "闲聊") for bucket in range(0, 60, 2)]
    for index, count in enumerate(counts):
        bucket = 1 + index * 2
        entries += [(bucket * 30 + i * 0.01, f"爆发{count}号") for i in range(count)]
    return _xml(sorted(entries))


def _hint_lines(hints: str | None) -> list[str]:
    assert hints is not None
    header, _, body = hints.partition("\n")
    assert "弹幕突发时段" in header
    return body.split("\n")


# 8/7 那场 `22966160_20091220-19-38-01.xml` 的真实 30 秒桶直方图（全场 602 条弹幕）。
# 与 `tests/test_boundary_payoff_extension.py::REAL_DANMAKU_BUCKETS` 是同一个文件、
# 同一份实测（2009-12-24 从 free 只读重放核对过，逐桶一致）。
# `find_danmaku_bursts` 只看桶计数，所以按直方图重放与用原始 XML 完全等价：
# 阈值同为 max(6, 2 × 非空桶中位数 9) = 18，检测出 8 个窗口，
# 660000-690000（x22）按 count 排第 7 —— 正是旧 `[:6]` 丢掉的那一条。
REAL_20091220_BUCKETS: tuple[tuple[int, int], ...] = (
    (0, 7), (1, 3), (2, 1), (3, 11), (4, 4), (5, 1), (6, 3), (7, 12), (8, 4), (9, 3),
    (10, 22), (11, 17), (12, 14), (13, 18), (14, 3), (15, 19), (16, 18), (17, 7),
    (18, 5), (19, 8), (20, 24), (21, 11), (22, 22), (23, 15), (24, 10), (25, 6),
    (26, 4), (27, 6), (28, 6), (29, 2), (30, 9), (31, 11), (32, 6), (33, 25),
    (34, 12), (35, 11), (36, 6), (37, 13), (38, 9), (39, 12), (41, 4), (42, 4),
    (43, 1), (44, 21), (45, 21), (46, 16), (47, 9), (48, 11), (49, 11), (50, 9),
    (51, 17), (52, 29), (53, 15), (54, 10), (55, 7), (56, 2), (57, 4), (58, 8),
    (59, 3),
)


def test_burst_hint_lines_number_by_time_and_sample_what_explains_the_joke():
    """2010-05-24 20:06: the first five danmaku of the burst were 「太对了／看看实力…」; 「矿工是老公属性」 came three seconds
    after it ended.  The sample runs to a minute past the burst, without emotes and floods, the longest first."""
    from src.autoslice.danmaku_evidence import DanmakuItem, burst_hint_lines, find_danmaku_bursts

    items = ([DanmakuItem(362_000 + n * 1000, text) for n, text in enumerate(
                ["太对了", "看看实力", "[李豆沙_大笑]", "笑死", "笑死", "哈哈哈哈", "？", "擅长玩黄金矿工吗 那很好了"])]
             + [DanmakuItem(393_000, "矿工是老公属性"), DanmakuItem(455_000, "太晚了不算")]
             + [DanmakuItem(b * 30_000 + 1000, "路过") for b in (1, 2, 3, 4) for _ in range(2)]
             + [DanmakuItem(31_000 + n * 1000, f"开场第{n}条") for n in range(8)])
    lines = burst_hint_lines(items, find_danmaku_bursts(items))
    assert [(number, burst.start_ms) for number, burst, _ in lines] == [("B1", 30_000), ("B2", 360_000)]
    assert lines[1][2] == ("B2 [06:00-06:30] 8 条；刷得最多：笑死×2；说了什么：06:02 太对了 / 06:03 看看实力 / 06:05 笑死 / 06:09 擅长玩黄金矿工吗 那很好了 "
                           "/ 06:33 矿工是老公属性")


def test_session_bursts_are_the_broadcasts_densest_half_minutes_and_skip_what_is_not_a_reaction():
    """the channel's request: a half minute at three times the broadcast's own baseline
    (and at least six) is a burst; adjacent ones are one; nothing is capped.  In a broadcast busy from start to end three times
    the baseline leaves almost nothing (11-24: baseline 10, 30 needed, two bursts in three and a half hours), so its eight
    densest half minutes are always bursts.  A platform 口令 (info[0][9] != 0) is not typed."""
    from src.autoslice.danmaku_evidence import DanmakuItem, SessionDensity, find_session_bursts, session_density

    items = ([DanmakuItem(1000 + n * 1000, "哈哈") for n in range(6)] + [DanmakuItem(31_000 + n * 1000, "笑死") for n in range(9)]
             + [DanmakuItem(91_000 + n * 1000, "好") for n in range(5)] + [DanmakuItem(301_000 + n, "x") for n in range(7)])
    every = lambda item: True
    bursts = find_session_bursts(items, threshold=6.0, counted=every)
    assert [(b.start_ms, b.end_ms, b.count) for b in bursts] == [(0, 60_000, 15), (300_000, 330_000, 7)]
    assert [b.start_ms for b in find_session_bursts(items, threshold=7.5, counted=every)] == [30_000]
    assert find_session_bursts(items, threshold=6.0, counted=lambda item: item.text != "笑死")[0].end_ms == 30_000

    def recording(counts):                   # one half minute after another with these many danmaku
        return [DanmakuItem(b * 30_000 + n, "x") for b, c in enumerate(counts) for n in range(c)]

    # a quiet broadcast: baseline 2, three times it is 6 -- its densest eight half minutes (2) do not lower that
    assert session_density([recording([2] * 40), recording([2] * 20 + [9, 7])], every) == SessionDensity(2.0, 6.0)
    # a busy one: baseline 10, three times it would be 30, the densest half minutes are 28, 27 ... -- the eighth (21) is it
    busy = session_density([recording([10] * 60 + [28, 27, 26, 25]), recording([10] * 60 + [24, 23, 22, 21, 20, 19])], every)
    assert busy == SessionDensity(10.0, 21.0)
    assert session_density([recording([1] * 5)], every) == SessionDensity(1.0, 6.0)    # never fewer than six
    assert session_density([[]], every) is None

    xml = ('<i><d p="1,1,25,1,0,0,7,0" raw=\'[[0,1,25,1,0,0,0,"",0,2]]\'>口令</d>'
           '<d p="2,1,25,1,0,0,7,0" raw=\'[[0,1,25,1,0,0,0,"",0,0]]\'>打字的</d><d p="3,1,25,1,0,0,7,0">没有原始消息</d></i>')
    assert [(i.text, i.machine) for i in parse_blrec_danmaku_xml(xml)] == [("口令", True), ("打字的", False), ("没有原始消息", False)]


def test_the_shadow_counts_count_viewers_once_a_half_minute_and_only_the_laughs():
    """The two shadow counts (20-selection.md 链路 2「影子」) take the bursts' threshold rule and change only what is counted:
    a viewer who sends ten in a half minute counts once (the recorder's uid, the 7th field of `p`; a file without one counts
    every danmaku), and only the danmaku that laugh.  Frozen 2010-05-27, weighed on later broadcasts only."""
    from src.autoslice.danmaku_evidence import DanmakuItem, laughs, reaction_buckets

    xml = '<i><d p="1,1,25,1,0,0,42,0">哈哈哈哈</d><d p="2,1,25,1,0,0,42,0">笑死</d><d p="3">没有用户</d></i>'
    assert [(i.text, i.user) for i in parse_blrec_danmaku_xml(xml)] == [("哈哈哈哈", "42"), ("笑死", "42"), ("没有用户", "")]
    items = [DanmakuItem(1000 + n, "刷", user="9") for n in range(10)] + [DanmakuItem(2000, "好", user="8"),
                                                                        DanmakuItem(3000, "无名"), DanmakuItem(4000, "无名")]
    every = lambda item: True
    assert reaction_buckets(items, every) == {0: 13} and reaction_buckets(items, every, per_user=True) == {0: 4}
    assert [t for t in ("哈哈", "哈", "笑死我了", "[李豆沙_大笑]", "绷不住了", "2333", "好可怜", "草")
            if laughs(DanmakuItem(0, t))] == ["哈哈", "笑死我了", "[李豆沙_大笑]", "绷不住了", "2333"]
