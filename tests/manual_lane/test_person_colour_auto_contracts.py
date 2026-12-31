"""Pure unit, counterexample, and Hypothesis property tests for `person_colour_auto`."""

from __future__ import annotations

import colorsys
import io
from pathlib import Path
import random
import re
from typing import Any

from PIL import Image, ImageDraw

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

from src.autoslice.manual_lane import person_colour_auto


class _FakeLookup:
    def __init__(
        self,
        *,
        web_configured: bool = True,
        rows: list[dict[str, str]] | None = None,
        pages: dict[str, str] | None = None,
        web_exc: Exception | None = None,
        page_exc: Exception | None = None,
    ) -> None:
        self.web_configured = web_configured
        self._rows = rows or []
        self._pages = pages or {}
        self._web_exc = web_exc
        self._page_exc = page_exc
        self.queries: list[str] = []

    def web(self, query: str, **_kwargs: object) -> list[dict[str, str]]:
        self.queries.append(query)
        if self._web_exc is not None:
            raise self._web_exc
        return self._rows

    def page(self, url: str, _about: str, **_kwargs: object) -> str:
        if self._page_exc is not None:
            raise self._page_exc
        return self._pages.get(url, "")


def _png_bytes(size: tuple[int, int], rects: list[tuple[tuple[int, int, int, int], tuple[int, int, int, int]]]) -> bytes:
    im = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    for box, colour in rects:
        draw.rectangle(box, fill=colour)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def test_make_person_id_valid_and_collision_safe() -> None:
    a = person_colour_auto.make_person_id("星汐Seki", set())
    b = person_colour_auto.make_person_id("星汐Seki", {a})
    c = person_colour_auto.make_person_id("无前", set())
    assert a == "seki" and b != a
    assert all(ch.isalnum() and ch.islower() or ch.isdigit() for ch in c)
    assert c.startswith("g") and len(c) >= 9


def test_c4_counterexamples_near_black_silver_portrait_roi_and_pill_collapse(
    tmp_path: Path,
) -> None:
    # 1) Near-black dark navy bag (#182234), near-black blue (#00093B), dark skirt (#283048),
    #    unidentifiable silver-violet (#E3E5F0), and pure white (#FFFFFF) are all rejected.
    for rejected in ("#182234", "#00093B", "#283048", "#E3E5F0", "#FFFFFF"):
        assert person_colour_auto._ensure_legible(rejected, allow_darken=True) is None
    assert person_colour_auto._is_usable_pixel(24, 34, 52, 255)[0] is False

    # 2) Full-body portrait (rho > 1.45, face=None) with no blue pixels in head and dark navy bag below waist:
    #    eye_bands must never fall back to full-image and grab the lower-body bag.
    full_body = _png_bytes(
        (200, 360),
        [
            ((60, 20, 140, 110), (255, 224, 200, 255)),  # skin head
            ((78, 50, 122, 70), (140, 88, 52, 255)),     # amber-brown eyes (not blue)
            ((40, 180, 160, 340), (24, 34, 52, 255)),    # #182234 dark navy bag below waist
        ],
    )
    extracted = person_colour_auto._extract_from_portrait(
        {"data": full_body, "source_url": "local://tachie.png", "face": None, "hint_bands": []},
        {"page_url": "local://wiki", "official_hexes": [], "official_bands": [], "eye_bands": ["blue"], "hair_bands": []},
        avoid_hard=["#0F52BA", "#404040"],
        avoid_soft=["#0F52BA", "#404040"],
    )
    assert extracted is not None
    assert "瞳色" not in extracted[1]
    assert extracted[0] != "#182234"

    # 3) Secondary near-black official hex (#00093B) skipped in favour of portrait colour when first collides.
    portrait_ok = _png_bytes(
        (200, 300),
        [
            ((60, 20, 140, 110), (255, 224, 200, 255)),
            ((75, 48, 125, 68), (58, 148, 102, 255)),  # vivid green eyes
        ],
    )
    wiki_url = "local://wiki/test-dark-blue"
    lookup = _FakeLookup(
        rows=[{"title": "测试蓝黑 - 萌娘百科", "url": wiki_url, "snippet": ""}],
        pages={wiki_url: "|代表色 |#0F52BA #00093B |\n|瞳色 |绿瞳 |"},
    )

    def fake_fetch(url: str) -> bytes:
        if url == person_colour_auto.PSPLIVE_HOME:
            return b'<script src="static/js/homepage-config-xyz.js"></script>'
        if "homepage-config-xyz.js" in url:
            return b'{key:"tb",name:"\xe6\xb5\x8b\xe8\xaf\x95\xe8\x93\x9d\xe9\xbb\x91",name_en:"tb",buid:12345,body_image:"tb.png",avatar_image:""}'
        if "tb.png" in url:
            return portrait_ok
        raise OSError(url)

    created, _ = person_colour_auto.ensure_guest_colours(
        ["测试蓝黑"],
        known={"李豆沙": {"name": "李豆沙", "id": "lidousha", "outline": "#0F52BA"}},
        lookup=lookup,
        host_outline="#0F52BA",
        guest_outline="#404040",
        clip_people=["李豆沙", "测试蓝黑"],
        cache_path=tmp_path / "person_colours_auto.v1.json",
        fetch_bytes=fake_fetch,
    )
    assert created["测试蓝黑"]["outline"] != "#00093B"
    assert "瞳色" in str(created["测试蓝黑"]["kind"])

    # 4) Joint outline + pill distinctiveness blocks hue-matched grey-blue #586898 against host #0F52BA
    #    even though outline CIE76 distance >= 25.0.
    assert person_colour_auto.lab_distance("#586898", "#0F52BA") >= 25.0
    assert person_colour_auto._distinct("#586898", ["#0F52BA"]) is False


def test_p2_2_resolve_missing_guest_how_cites_actual_chosen_raw_hex() -> None:
    wiki_url = "local://wiki/test-second-hex"
    lookup = _FakeLookup(
        rows=[{"title": "测试二号色 - 萌娘百科", "url": wiki_url, "snippet": ""}],
        pages={wiki_url: "|代表色 |#0F52BA #B84A7A |"},
    )

    def _no_net(url: str) -> bytes:
        raise OSError(url)

    entry = person_colour_auto.resolve_missing_guest(
        "测试二号色",
        known={"李豆沙": {"name": "李豆沙", "id": "lidousha", "outline": "#0F52BA"}},
        lookup=lookup,
        avoid_hard=["#0F52BA", "#404040"],
        avoid_soft=["#0F52BA", "#404040"],
        fetch_bytes=_no_net,
        today="2026-12-24",
    )
    assert entry is not None
    assert entry["outline"] == "#B84A7A"
    assert "#B84A7A" in str(entry.get("how") or "")
    assert "#0F52BA" not in str(entry.get("how") or "")


@settings(max_examples=120, deadline=None)
@given(
    r=st.integers(0, 255),
    g=st.integers(0, 255),
    b=st.integers(0, 255),
    allow_darken=st.booleans(),
)
def test_prop_ensure_legible_idempotent_and_hue_preserving(
    r: int, g: int, b: int, allow_darken: bool
) -> None:
    hx = f"#{r:02X}{g:02X}{b:02X}"
    res = person_colour_auto._ensure_legible(hx, allow_darken=allow_darken)
    v_in = max(r, g, b) / 255.0
    l_in = person_colour_auto._lab(hx)[0]
    w_in = person_colour_auto.contrast_with_white(hx)
    if w_in >= person_colour_auto.MIN_CONTRAST and (l_in < 22.0 or v_in < 0.28):
        assert res is None
    if res is not None:
        out, darkened = res
        assert person_colour_auto._in_outline_domain(out)
        assert person_colour_auto._ensure_legible(out, allow_darken=True) == (out, False)
        assert person_colour_auto._distinct(out, []) is True
        if darkened:
            h0, _s0, _v0 = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
            ro, go, bo = person_colour_auto._hex_to_rgb(out)
            h1, _s1, _v1 = colorsys.rgb_to_hsv(ro / 255.0, go / 255.0, bo / 255.0)
            if (max(ro, go, bo) - min(ro, go, bo)) / 255.0 >= 0.12:
                dh = abs(h0 - h1) * 360.0
                dh = min(dh, 360.0 - dh)
                assert dh <= 4.0


@settings(max_examples=60, deadline=None)
@given(
    r=st.integers(0, 255),
    g=st.integers(0, 255),
    b=st.integers(0, 255),
    guest_name=st.sampled_from(["离线测试甲", "离线测试乙", "离线测试丙"]),
)
def test_prop_resolve_missing_guest_offline_contract(r: int, g: int, b: int, guest_name: str) -> None:
    hx = f"#{r:02X}{g:02X}{b:02X}"
    wiki_url = f"local://wiki/{guest_name}"
    lookup = _FakeLookup(
        rows=[{"title": f"{guest_name} - 萌娘百科", "url": wiki_url, "snippet": ""}],
        pages={wiki_url: f"|代表色 |{hx} |"},
    )

    def _no_net(url: str) -> bytes:
        raise OSError(url)

    entry = person_colour_auto.resolve_missing_guest(
        guest_name,
        known={"李豆沙": {"name": "李豆沙", "id": "lidousha", "outline": "#0F52BA"}},
        lookup=lookup,
        avoid_hard=["#0F52BA", "#404040"],
        avoid_soft=["#0F52BA", "#404040"],
        fetch_bytes=_no_net,
        today="2026-12-24",
    )
    if entry is not None:
        assert entry["name"] == guest_name
        assert re.fullmatch(r"#[0-9A-F]{6}", str(entry["outline"])) is not None
        assert person_colour_auto.contrast_with_white(str(entry["outline"])) >= person_colour_auto.MIN_CONTRAST
