"""Unit, counterexample, and Hypothesis property tests for single-pass surface canon."""

from __future__ import annotations

from dataclasses import dataclass
import random
from typing import Any

import pytest

try:
    from hypothesis import given, settings, strategies as st
except ImportError:  # Deterministic multi-sample runner for minimal repo .venv without hypothesis
    def settings(*_a: Any, **_kw: Any):  # type: ignore[no-redef]
        return lambda fn: fn

    class _MiniStrategy:
        def __init__(self, sampler: Any) -> None:
            self._sampler = sampler

        def sample(self, rng: random.Random) -> Any:
            return self._sampler(rng)

        def map(self, fn: Any) -> _MiniStrategy:
            return _MiniStrategy(lambda r: fn(self._sampler(r)))

    class _FallbackSt:
        @staticmethod
        def integers(min_value: int = 0, max_value: int = 10) -> _MiniStrategy:
            return _MiniStrategy(lambda r: r.randint(min_value, max_value))

        @staticmethod
        def booleans() -> _MiniStrategy:
            return _MiniStrategy(lambda r: bool(r.getrandbits(1)))

        @staticmethod
        def sampled_from(seq: Any) -> _MiniStrategy:
            items = list(seq)
            return _MiniStrategy(lambda r: r.choice(items))

        @staticmethod
        def lists(elem: _MiniStrategy, min_size: int = 0, max_size: int = 8) -> _MiniStrategy:
            return _MiniStrategy(lambda r: [elem.sample(r) for _ in range(r.randint(min_size, max_size))])

        @staticmethod
        def text(alphabet: str | None = None, min_size: int = 0, max_size: int = 24) -> _MiniStrategy:
            chars = list(alphabet) if alphabet else list("直女侄1一scSCgalgame \x00ab")
            return _MiniStrategy(lambda r: "".join(r.choice(chars) for _ in range(r.randint(min_size, max_size))))

        @staticmethod
        def one_of(*strats: _MiniStrategy) -> _MiniStrategy:
            return _MiniStrategy(lambda r: r.choice(strats).sample(r))

    st = _FallbackSt()  # type: ignore[assignment]

    def given(**kw_strats: Any):  # type: ignore[no-redef]
        def _wrap(fn: Any) -> Any:
            def _runner() -> None:
                rng = random.Random(20261224)
                for _ in range(30):
                    fn(**{k: v.sample(rng) for k, v in kw_strats.items()})

            _runner.__name__ = fn.__name__
            return _runner

        return _wrap

from src.autoslice.chat_evidence import canonicalize_hard_surfaces
from src.autoslice.manual_lane import normalize as nz
from src.autoslice.profile.channel_profile import load_channel_profile
from src.autoslice.text import surface_canon as sc_mod
from src.autoslice.text.surface_canon import (
    _HARD_MEME_SURFACE_RULES,
    _canonicalize_surface_rules,
    _profile_protected_terms,
    _run_surface_rules,
    canonicalize_caption_display_surfaces,
    canonicalize_hard_meme_surfaces,
    canonicalize_hard_meme_surfaces_text,
    compile_surface_rewriter,
)


@dataclass(frozen=True)
class _Rule:
    surface: str
    canonical: str
    authority: str = "test-caption-display-canon.v1"


def test_surface_canon_compound_protection_and_role_boundaries():
    # 1) Plain meme surface + compound non-protected meme
    t1, h1 = nz.canon_text("纯直女微拉，直女卖姬")
    assert t1 == "纯侄女微拉，侄女卖姬"
    assert any(h["surface"] == "直女" and h["canonical"] == "侄女" and h["count"] == 2 for h in h1)

    # 2) Registered compound canonical "直女1" protected atomically (zero count)
    t2, h2 = nz.canon_text("她是直女1，不是纯直女")
    assert t2 == "她是直女1，不是纯侄女"
    assert any(h["surface"] == "直女" and h["canonical"] == "侄女" and h["count"] == 1 for h in h2)
    assert canonicalize_hard_surfaces("她是直女1，不是纯直女") == "她是直女1，不是纯侄女"

    # 3) Role-boundary Chinese numeral "直女一" -> "直女1"
    t3, h3 = nz.canon_text("她是直女一吗？直女一还是零")
    assert t3 == "她是直女1吗？直女1还是零"
    assert any(h["surface"] == "直女一" and h["canonical"] == "直女1" and h["count"] == 2 for h in h3)

    # 4) Corpus witness: classifier/adverb phrases must NOT become "直女1句/个/直"
    t4, h4 = nz.canon_text("【李豆沙】直女一句“最最最喜欢”，暂时只有直女一个梗，直女一直不懂")
    assert t4 == "【李豆沙】侄女一句“最最最喜欢”，暂时只有侄女一个梗，侄女一直不懂"
    assert any(h["surface"] == "直女" and h["canonical"] == "侄女" and h["count"] == 3 for h in h4)

    # 5) Multi-stage composite idempotence + numeric suffix boundary
    t5, _ = nz.canon_text("直女1伊索尔和直女1kmx以及姐0和姐01")
    assert t5 == "直女1142和直女1kmx以及姐零和姐01"
    assert nz.canon_text(t5) == (t5, [])

    # 6) NUL poison pill + multi-stage + protected official name 伊索尔Sol
    t6, _ = nz.canon_text("直女\x00直女1\x00直女一\x00直女一基默熊\x00伊索尔Sol")
    assert t6 == "侄女\x00直女1\x00直女1\x00侄女一kmx\x00伊索尔Sol"
    assert nz.canon_text(t6) == (t6, [])
    assert nz.canon_text_only(t6) == t6
    assert canonicalize_hard_meme_surfaces_text(t6) == t6


def test_p0_1_ascii_case_insensitive_self_collision_chain_and_protected_terms():
    # 1) Case-only canonicalization sc -> SC must NOT self-collide on already-canonical "SC"
    r_sc = [_Rule("sc", "SC")]
    assert _canonicalize_surface_rules("发SC", r_sc) == ("发SC", [])

    out_mix, hits_mix = _canonicalize_surface_rules("发sc和SC", r_sc)
    assert out_mix == "发SC和SC"
    assert len(hits_mix) == 1 and hits_mix[0]["surface"] == "sc" and hits_mix[0]["canonical"] == "SC" and hits_mix[0]["count"] == 1
    assert _canonicalize_surface_rules(out_mix, r_sc) == ("发SC和SC", [])

    # 2) Case-only canonicalization galgame -> Galgame
    r_gal = [_Rule("galgame", "Galgame")]
    out_gal, hits_gal = _canonicalize_surface_rules("玩galgame", r_gal)
    assert out_gal == "玩Galgame"
    assert len(hits_gal) == 1 and hits_gal[0]["surface"] == "galgame" and hits_gal[0]["count"] == 1
    assert _canonicalize_surface_rules(out_gal, r_gal) == ("玩Galgame", [])

    # 3) Case-insensitive chained rules rejected at compile time with ValueError
    with pytest.raises(ValueError, match="Chained surface rewrite rules"):
        _canonicalize_surface_rules("foo", [_Rule("foo", "bar"), _Rule("BAR", "baz")])

    # 4) Exact-case registered ASCII protected term ("SC") is NOT stripped by rule sc -> SuperChat
    out_prot, hits_prot = _run_surface_rules("发SC和sc", [_Rule("sc", "SuperChat")], protected_terms={"SC"})
    assert out_prot == "发SC和SuperChat"
    assert len(hits_prot) == 1 and hits_prot[0]["count"] == 1
    assert _run_surface_rules(out_prot, [_Rule("sc", "SuperChat")], protected_terms={"SC"}) == (out_prot, [])


def test_p1_1_shared_knowledge_graph_and_profile_cache_invalidation(monkeypatch):
    # Shared knowledge graph accepted term ("自嬷") is included in protected terms
    lidousha_terms = _profile_protected_terms()
    assert "自嬷" in lidousha_terms

    # Switching CHANNEL_PROFILE at runtime invalidates the cache immediately
    sumi_profile = load_channel_profile(sc_mod.REPO_ROOT, profile_id="sumi")
    monkeypatch.setattr(sc_mod, "CHANNEL_PROFILE", sumi_profile)
    sumi_terms = _profile_protected_terms()
    assert "自嬷" in sumi_terms
    assert sumi_terms != lidousha_terms


_SURFACE_TOKENS = [
    "直女", "侄女", "直女1", "直女一", "直女100", "一句", "一个", "一直",
    "吗", "kmx", "基默熊", "superchat", "SC", "sc", "galgame", "Galgame",
    "姐0", "伊索尔", "伊索尔Sol", "\x00", " ", "a",
]


@settings(max_examples=120, deadline=None)
@given(
    text=st.one_of(
        st.lists(st.sampled_from(_SURFACE_TOKENS), max_size=12).map("".join),
        st.text(max_size=40),
    )
)
def test_prop_surface_canon_idempotent_and_null_safe(text: str):
    for fn in (canonicalize_hard_meme_surfaces, canonicalize_caption_display_surfaces, nz.canon_text):
        out1, _hits1 = fn(text)
        out2, hits2 = fn(out1)
        assert out2 == out1
        assert hits2 == []
        assert out1.count("\x00") == text.count("\x00")
    out_r1, _ = _canonicalize_surface_rules(text, _HARD_MEME_SURFACE_RULES)
    assert _canonicalize_surface_rules(out_r1, _HARD_MEME_SURFACE_RULES) == (out_r1, [])
    assert canonicalize_hard_meme_surfaces_text(out_r1) == out_r1


@settings(max_examples=80, deadline=None)
@given(
    use_case_rules=st.booleans(),
    text=st.lists(st.sampled_from(["sc", "SC", "Sc", "galgame", "Galgame", "发", "玩", " "]), max_size=8).map("".join),
)
def test_prop_compile_surface_rewriter_idempotent_and_empty_safe(use_case_rules: bool, text: str):
    rules = [_Rule("sc", "SC"), _Rule("galgame", "Galgame")] if use_case_rules else []
    pattern, rules_key = compile_surface_rewriter(rules, protected_terms={"SC"})
    if not rules:
        assert pattern is None and rules_key == ()
    else:
        assert pattern is not None and len(rules_key) == 2
        assert pattern.search("") is None
    out1, _ = _run_surface_rules(text, rules, protected_terms={"SC"})
    assert _run_surface_rules(out1, rules, protected_terms={"SC"}) == (out1, [])
