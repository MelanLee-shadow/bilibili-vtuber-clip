"""Contract, Hypothesis property, and Haskell oracle differential tests for numeral_norm."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

try:
    from hypothesis import given, settings
    from hypothesis import strategies as st
except ImportError:  # pragma: no cover
    class _StStub:
        def __getattr__(self, _name: str) -> _StStub:
            return self

        def __call__(self, *_a: object, **_k: object) -> _StStub:
            return self

        def __or__(self, _other: object) -> _StStub:
            return self

    st = _StStub()  # type: ignore[assignment]

    def given(*_a: object, **_k: object):  # type: ignore[misc]
        return pytest.mark.skip(reason="hypothesis not installed")

    def settings(*_a: object, **_k: object):  # type: ignore[misc]
        return lambda fn: fn

from src.autoslice.manual_lane import normalize, numeral_norm, subtitle_track

REPO_ROOT = Path(__file__).resolve().parents[2]
HASKELL_SPEC = REPO_ROOT / "specs" / "NumeralGrammarSpec.hs"

_FRAGMENTS = (
    "零", "〇", "一", "二", "两", "三", "四", "五", "十", "十二", "二十",
    "一百", "一百零五", "一百十", "一百五", "两千五", "两千五百", "一万",
    "三五", "零点五", "零点一", "一点八", "二零一九",
    "分钟", "秒", "米", "克", "千克", "升", "元", "块钱", "岁", "天", "周", "星期", "年", "斤",
    "环顾", "连续", "等了", "几", "数", "近", "第", "每", "茶几", "最近", "倒数",
    "四周", "周一", "周五", "礼拜四", "服", "级", "次", "王", "懂", "饭", "半", "八", "到",
    "攻受", "百合", "女同", "是", "当", "纯", "还是", "一还是零", "你是一吗", "时间是一分钟",
    "麻将", "立直", "纯一色", "副牌",
    "0", "1", "0.5", " ", "，", "。", "《三体》", "《周二周三》",
)
_TEXT_ST = st.lists(st.sampled_from(_FRAGMENTS), min_size=0, max_size=7).map("".join)


@settings(max_examples=80, deadline=None, derandomize=True)
@given(n=st.integers(min_value=0, max_value=99_999_999))
def test_hypothesis_parse_card_int_bijection(n: int) -> None:
    cn = numeral_norm._encode_std_cn(n)
    assert numeral_norm.parse_card_int(cn) == n
    parsed = numeral_norm.parse_cardinal(cn, allow_year=False)
    assert parsed == (str(n), n, False)


@settings(max_examples=80, deadline=None, derandomize=True)
@given(
    whole=st.integers(min_value=0, max_value=9999),
    frac=st.text(alphabet="零〇一二三四五六七八九", min_size=1, max_size=4),
    allow_year=st.booleans(),
)
def test_hypothesis_parse_cardinal_decimal(whole: int, frac: str, allow_year: bool) -> None:
    cn = f"{numeral_norm._encode_std_cn(whole)}点{frac}"
    parsed = numeral_norm.parse_cardinal(cn, allow_year=allow_year)
    expected_frac = "".join(str(numeral_norm._D_0_9[c]) for c in frac)
    assert parsed == (f"{whole}.{expected_frac}", whole, True)


@settings(max_examples=80, deadline=None, derandomize=True)
@given(
    text_len=st.integers(min_value=0, max_value=30),
    spans=st.lists(st.tuples(st.integers(0, 30), st.integers(0, 30)), max_size=4),
    delta=st.integers(min_value=-2, max_value=3),
)
def test_hypothesis_project_protected_spans_monotone(
    text_len: int,
    spans: list[tuple[int, int]],
    delta: int,
) -> None:
    edits = [(0, 2, "x" * max(0, 2 + delta))] if text_len >= 2 else []
    shifted = numeral_norm.project_protected_spans(text_len, spans, edits)
    assert all(0 <= a < b for a, b in shifted)
    assert all(p[1] <= q[0] for p, q in zip(shifted, shifted[1:]))


@settings(max_examples=100, deadline=None, derandomize=True)
@given(text=_TEXT_ST, yuri=st.booleans())
def test_hypothesis_numerals_and_projections_idempotent(text: str, yuri: bool) -> None:
    out1, hits1 = numeral_norm.numerals(text, yuri=yuri)
    out2, hits2 = numeral_norm.numerals(out1, yuri=yuri)
    assert out2 == out1 and hits2 == []
    assert bool(hits1) == (out1 != text)
    if yuri:
        assert numeral_norm.numeral_text_yuri(text) == out1
    else:
        assert numeral_norm.numeral_text(text) == out1


@settings(max_examples=80, deadline=None, derandomize=True)
@given(
    texts=st.lists(_TEXT_ST, min_size=1, max_size=6),
    gaps=st.lists(st.sampled_from([0.5, 3.0, 14.0, 25.0]), min_size=6, max_size=6),
)
def test_hypothesis_track_local_yuri_and_numeral_cues_idempotent(
    texts: list[str],
    gaps: list[float],
) -> None:
    t = 0.0
    cues = []
    for idx, (txt, g) in enumerate(zip(texts, gaps), 1):
        s = round(t + g, 2)
        e = round(s + 1.5, 2)
        t = e
        cues.append({"id": idx, "start_s": s, "end_s": e, "text": txt})
    _ = numeral_norm.yuri_topic(texts)
    flags1 = numeral_norm.compute_local_yuri(cues)
    c1, h1 = numeral_norm.numeral_cues(cues)
    flags2 = numeral_norm.compute_local_yuri(c1)
    c2, h2 = numeral_norm.numeral_cues(c1)
    assert flags1 == flags2
    assert c2 == c1 and h2 == []
    assert bool(h1) == ([c["text"] for c in c1] != texts)


def test_haskell_oracle_differential_numeral_grammar() -> None:
    """Differential check against compiled specs/NumeralGrammarSpec.hs (--oracle TSV protocol)."""
    ghc = shutil.which("ghc")
    if ghc is None:
        pytest.skip("ghc compiler not found in PATH")
    with tempfile.TemporaryDirectory(prefix="num_hs_") as td:
        bin_path = Path(td) / "NumeralGrammarSpec"
        subprocess.run(
            [ghc, "-Wall", "-Werror", "-O0", "-outputdir", td, "-o", str(bin_path), str(HASKELL_SPEC)],
            check=True,
            capture_output=True,
            text=True,
        )
        queries: list[str] = []
        expected_py: list[str] = []

        # 1) Card grammar bijection & edge cases
        samples = [
            (False, "零"), (False, "〇"), (False, "十"), (False, "一十"), (False, "十二"),
            (False, "两千五百"), (False, "一万零五十"), (False, "十万"), (False, "一点八"),
            (False, "两千五"), (False, "一百五"), (False, "三万五"), (False, "三五"),
            (False, "一百十"), (False, "一万十"), (False, "万"), (False, "二零一九"),
            (True, "二零一九"), (True, "一九九八"), (True, "一二三四"), (True, "三五"),
            (False, "两千五十"), (False, "一万五百"), (False, "十两"), (False, "两十"),
        ]
        for n in (0, 1, 9, 10, 11, 19, 20, 100, 101, 110, 115, 999, 1000, 1005, 1010, 1100, 10000, 10005, 10010, 10100, 99999, 100000, 1234567):
            samples.append((False, numeral_norm._encode_std_cn(n)))
        for allow_yr, cn in samples:
            queries.append(f"CARD\t{1 if allow_yr else 0}\t{cn}")
            res = numeral_norm.parse_cardinal(cn, allow_year=allow_yr)
            expected_py.append("NONE" if res is None else f"OK:{res[0]}")

        # 2) Yuri fixed point wavefront propagation
        wavefront_cues = [
            {"start_s": 0.0, "end_s": 1.0, "text": "聊聊攻受"},
            {"start_s": 2.0, "end_s": 3.0, "text": "嗯"},
            {"start_s": 4.0, "end_s": 5.0, "text": "嗯"},
            {"start_s": 6.0, "end_s": 7.0, "text": "你是一吗"},
            {"start_s": 8.0, "end_s": 9.0, "text": "他是一吗"},
        ]
        py_fp = numeral_norm.compute_local_yuri(wavefront_cues)
        queries.append("YURI_FP\t0,1000,0,1,1;2000,3000,0,0,0;4000,5000,0,0,0;6000,7000,0,0,1;8000,9000,0,0,1")
        expected_py.append("".join("1" if f else "0" for f in py_fp))

        proc = subprocess.run(
            [str(bin_path), "--oracle"],
            input="\n".join(queries) + "\n",
            check=True,
            capture_output=True,
            text=True,
        )
        hs_lines = [ln for ln in proc.stdout.splitlines() if ln]
        assert hs_lines == expected_py


def test_clip_dir_auto_derives_protected_spans_for_read_aloud_and_nicknames(tmp_path: Path) -> None:
    """Automatic read-only protection of viewer nicknames and read-aloud copies in release_shape."""
    clip_dir = tmp_path / "clip_auto_prot"
    (clip_dir / "danmaku").mkdir(parents=True)
    (clip_dir / "subs").mkdir(parents=True)
    (clip_dir / "danmaku/lines.json").write_text(
        json.dumps(
            [
                {"t_s": 0.5, "sender": "三岁小猫", "text": "两千五百块钱太贵了"},
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (clip_dir / "subs/read_aloud_records.json").write_text(
        json.dumps(
            [{"cue": 2, "record": "两千五百块钱太贵了", "dt_s": -1.5}],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    cues: list[subtitle_track.TrackCue] = [
        {"start_s": 0.0, "end_s": 1.8, "speaker": "李豆沙", "text": "感谢三岁小猫送的五分钟体验卡"},
        {"start_s": 2.0, "end_s": 4.2, "speaker": "李豆沙", "text": "弹幕说两千五百块钱太贵了，我等了三分钟"},
    ]
    out, _ = normalize.release_shape(cues, one_speaker=True, clip_dir=clip_dir)
    assert out[0]["text"] == "感谢三岁小猫送的5分钟体验卡"
    assert out[1]["text"] == "弹幕说两千五百块钱太贵了，我等了3分钟"
