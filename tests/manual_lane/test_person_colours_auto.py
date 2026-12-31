"""Tests for automatic on-the-spot guest subtitle colour resolution and persistent runtime caching."""

from __future__ import annotations

import io
import json
from pathlib import Path

from PIL import Image, ImageDraw
import pytest

from fakes import FakeCpa, FakeRemote, make_ctx
from src.autoslice.manual_lane import adapters, person_colour_auto, person_colours
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.step4_speaker import PERSONS
from src.autoslice.manual_lane.step5_burn import step5_burn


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


@pytest.fixture
def isolated_caches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    reg = tmp_path / "person_colours.v1.json"
    reg.write_text(
        json.dumps(
            {
                "schema_version": person_colours.SCHEMA,
                "policy": {},
                "missing": [],
                "people": [{"name": "李豆沙", "id": "lidousha", "outline": "#0F52BA"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    auto = tmp_path / "person_colours_auto.v1.json"
    monkeypatch.setattr(person_colours, "REGISTRY", reg)
    monkeypatch.setattr(person_colours, "AUTO_REGISTRY", auto)
    return reg, auto


def test_committed_registry_overrides_auto_cache(isolated_caches: tuple[Path, Path]) -> None:
    reg, auto = isolated_caches
    person_colours.save_auto_entries(
        [
            {"name": "李豆沙", "id": "wrong", "outline": "#993366", "sources": ["https://example.com/a"], "fetched_at": "2026-12-13"},
            {"name": "星汐Seki", "id": "seki", "outline": "#936C9A", "sources": ["https://example.com/b"], "fetched_at": "2026-12-13"},
        ],
        path=auto,
    )
    merged = person_colours.people()
    assert merged["李豆沙"]["outline"] == "#0F52BA"
    assert merged["星汐Seki"]["outline"] == "#936C9A"
    assert set(person_colours.people(include_auto=False)) == {"李豆沙"}


def test_sibling_channel_profile_resolves_offline(isolated_caches: tuple[Path, Path]) -> None:
    created, notes = person_colour_auto.ensure_guest_colours(
        ["枝堇Sumire"],
        known=person_colours.people(),
        lookup=adapters._Forbidden("lookup"),
        host_outline="#0F52BA",
        guest_outline="#404040",
        clip_people=["李豆沙", "枝堇Sumire"],
    )
    assert "枝堇Sumire" in created
    assert created["枝堇Sumire"]["outline"] == "#B4A6BF"
    assert notes and "枝堇Sumire" in notes[0]


def test_official_hex_and_light_darkening_and_white_rejection(isolated_caches: tuple[Path, Path]) -> None:
    url_a = "https://zh.moegirl.org.cn/%E6%98%9F%E6%B1%90"
    url_b = "https://zh.moegirl.org.cn/%E6%B5%85%E8%89%B2"
    url_w = "https://zh.moegirl.org.cn/%E7%99%BD%E8%89%B2"

    # 1) Legible official hex with escaped backslash in Moegirlpedia markdown (`\#8E3B96`)
    lookup = _FakeLookup(
        rows=[
            {"title": "印象色 - 萌娘百科", "url": "https://zh.moegirl.org.cn/noise", "snippet": "|代表色 |\\#111111 |"},
            {"title": "星汐 - 萌娘百科", "url": url_a, "snippet": ""},
        ],
        pages={url_a: "|代表色 |\\#8E3B96 |\n|瞳色 |紫瞳 |"},
    )
    created, _ = person_colour_auto.ensure_guest_colours(
        ["星汐Seki"],
        known=person_colours.people(),
        lookup=lookup,
        host_outline="#0F52BA",
        guest_outline="#404040",
        clip_people=["李豆沙", "星汐Seki"],
        fetch_bytes=lambda _u: b"",
    )
    assert created["星汐Seki"]["outline"] == "#8E3B96"
    assert created["星汐Seki"]["id"] == "seki"

    # 2) Pastel chromatic official hex (#87CEEB, sky blue contrast ~1.63) -> darkened while keeping cyan/blue hue
    lookup_pastel = _FakeLookup(
        rows=[{"title": "浅色测试 - 萌娘百科", "url": url_b, "snippet": ""}],
        pages={url_b: "|应援色 |#7FE0D4 |"},
    )
    created2, _ = person_colour_auto.ensure_guest_colours(
        ["浅色测试"],
        known=person_colours.people(),
        lookup=lookup_pastel,
        host_outline="#0F52BA",
        guest_outline="#404040",
        clip_people=["李豆沙", "浅色测试"],
        fetch_bytes=lambda _u: b"",
    )
    hx2 = created2["浅色测试"]["outline"]
    assert hx2 != "#7FE0D4"
    assert person_colour_auto.contrast_with_white(hx2) >= 3.0

    # 3) Pure white official hex (#FFFFFF) is rejected -> falls back to eye colour from wiki keyword palette
    lookup_white = _FakeLookup(
        rows=[{"title": "白毛 - 萌娘百科", "url": url_w, "snippet": ""}],
        pages={url_w: "|代表色 |#FFFFFF |\n|瞳色 |绿瞳 |"},
    )
    created3, _ = person_colour_auto.ensure_guest_colours(
        ["白毛"],
        known=person_colours.people(),
        lookup=lookup_white,
        host_outline="#0F52BA",
        guest_outline="#404040",
        clip_people=["李豆沙", "白毛"],
        fetch_bytes=lambda _u: b"",
    )
    assert created3["白毛"]["outline"] == "#3C7A57"


def test_host_collision_rejection_and_portrait_eye_extraction(isolated_caches: tuple[Path, Path]) -> None:
    # Build synthetic portrait: anime skin face, vivid purple eyes in upper head, dull navy dress at bottom.
    portrait = _png_bytes(
        (200, 300),
        [
            ((60, 20, 140, 120), (255, 224, 200, 255)),   # skin -> must be filtered out
            ((78, 55, 122, 75), (150, 75, 165, 255)),     # vivid purple eyes -> target
            ((40, 130, 160, 280), (40, 48, 72, 255)),     # dark muted navy dress
        ],
    )
    wiki_url = "https://zh.moegirl.org.cn/%E6%98%9F%E6%B1%90"
    lookup = _FakeLookup(
        rows=[{"title": "星汐 - 萌娘百科", "url": wiki_url, "snippet": ""}],
        # Official hex #1E377F collides visually with host #0F52BA (CIE76 < 25) -> must skip to purple eye!
        pages={wiki_url: "|代表色 |#1E377F |\n|瞳色 |紫瞳 |\n|发色 |黑发 |"},
    )

    def fake_fetch(url: str) -> bytes:
        if url == person_colour_auto.PSPLIVE_HOME:
            return b'<script src="static/js/homepage-config-abc123.js"></script>'
        if "homepage-config-abc123.js" in url:
            return (
                '{key:"seki",name:"星汐",name_en:"Seki",buid:51030552,'
                'body_image:"liver/seki-body.png",avatar_image:"liver/seki-av.png"}'
            ).encode("utf-8")
        if "seki-body.png" in url:
            return portrait
        raise OSError(f"unexpected url {url}")

    created, _ = person_colour_auto.ensure_guest_colours(
        ["星汐Seki"],
        known=person_colours.people(),
        lookup=lookup,
        host_outline="#0F52BA",
        guest_outline="#404040",
        clip_people=["李豆沙", "星汐Seki"],
        fetch_bytes=fake_fetch,
    )
    outline = created["星汐Seki"]["outline"]
    assert person_colour_auto.lab_distance(outline, "#0F52BA") >= 25.0
    assert person_colour_auto.contrast_with_white(outline) >= 2.0
    assert "瞳色" in str(created["星汐Seki"].get("kind") or "")
    # Should be purple-ish (#964BA5), not navy dress or skin
    r, g, b = (int(outline[i : i + 2], 16) for i in (1, 3, 5))
    assert r > g and b > g


def test_same_clip_two_missing_guests_never_collide(isolated_caches: tuple[Path, Path]) -> None:
    wiki_a = "https://zh.moegirl.org.cn/%E7%94%B2%E5%90%8C%E8%89%B2"
    wiki_b = "https://zh.moegirl.org.cn/%E4%B9%99%E5%90%8C%E8%89%B2"

    class _TwoLookup(_FakeLookup):
        def web(self, query: str, **_kwargs: object) -> list[dict[str, str]]:
            if "甲同色" in query:
                return [{"title": "甲同色 - 萌娘百科", "url": wiki_a, "snippet": ""}]
            return [{"title": "乙同色 - 萌娘百科", "url": wiki_b, "snippet": ""}]

    lookup = _TwoLookup(
        pages={
            wiki_a: "|代表色 |#9C4E64 |",
            wiki_b: "|代表色 |#9E5066 |\n|瞳色 |绿瞳 |",
        }
    )
    created, _ = person_colour_auto.ensure_guest_colours(
        ["甲同色", "乙同色"],
        known=person_colours.people(),
        lookup=lookup,
        host_outline="#0F52BA",
        guest_outline="#404040",
        clip_people=["李豆沙", "甲同色", "乙同色"],
        fetch_bytes=lambda _u: b"",
    )
    assert created["甲同色"]["outline"] == "#9C4E64"
    assert created["乙同色"]["outline"] == "#3C7A57"
    assert person_colour_auto.lab_distance(created["甲同色"]["outline"], created["乙同色"]["outline"]) >= 25.0


def test_step5_burn_auto_resolves_caches_and_populates_legend(
    isolated_caches: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reg, auto = isolated_caches
    wiki_url = "https://zh.moegirl.org.cn/%E6%97%A0%E5%89%8D"
    lookup = _FakeLookup(
        rows=[{"title": "无前 - 萌娘百科", "url": wiki_url, "snippet": ""}],
        pages={wiki_url: "|代表色 |#A63A4B |"},
    )
    monkeypatch.setattr(person_colour_auto, "_default_fetch", lambda _u: b"")

    def run(name: str, _body: str, remote: FakeRemote) -> RemoteResult:
        if name == "s5-burn":
            remote.files["/r/clip/burn/intro_result.json"] = json.dumps(
                {"status": "PREPENDED", "intro_id": "A", "intro_offset_ms": 1000}
            ).encode()
        return RemoteResult(0, "", "")

    srt = (
        "1\n00:00:00,000 --> 00:00:01,500\n[李豆沙] 哈喽。\n\n"
        "2\n00:00:01,600 --> 00:00:03,200\n[连线] 早上好！\n\n"
        "3\n00:00:03,400 --> 00:00:05,000\n[连线] 对对对。\n"
    )
    rows = [
        {"start_s": 0.0, "end_s": 1.5, "speaker": "李豆沙", "person": "李豆沙"},
        {"start_s": 1.6, "end_s": 3.2, "speaker": "连线", "person": "无前"},
        {"start_s": 3.4, "end_s": 5.0, "speaker": "连线", "person": None},
    ]

    # Run 1: auto-resolves "无前" -> caches in auto registry -> uses GUEST-<id>, leaves line 3 on generic GUEST ("嘉宾")
    ctx1 = make_ctx(tmp_path / "r1", remote=FakeRemote(on_script=run), cpa=FakeCpa([]))
    ctx1.adapters.lookup = lookup
    (ctx1.clip_dir / "speaker").mkdir(parents=True)
    (ctx1.clip_dir / "speaker/speaker.srt").write_text(srt, encoding="utf-8")
    (ctx1.clip_dir / PERSONS).write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    out1 = step5_burn(ctx1)
    assert out1.ok
    assert auto.is_file()
    sent1 = json.loads(ctx1.adapters.remote.files["/r/clip/burn/speaker.persons.json"])
    pid = person_colours.people()["无前"]["id"]
    assert sent1["cues"] == [None, f"GUEST-{pid}", None]
    assert sent1["names"]["GUEST"] == "嘉宾"
    assert any("自动补色：无前 #A63A4B" in line for line in out1.process)
    assert "无前 描边 #A63A4B" in person_colours.legend("李豆沙", ["无前"])

    # Run 2: network failing, hits cache without invoking web lookup
    failing_lookup = _FakeLookup(web_exc=TimeoutError("offline"))
    ctx2 = make_ctx(tmp_path / "r2", remote=FakeRemote(on_script=run), cpa=FakeCpa([]))
    ctx2.adapters.lookup = failing_lookup
    (ctx2.clip_dir / "speaker").mkdir(parents=True)
    (ctx2.clip_dir / "speaker/speaker.srt").write_text(srt, encoding="utf-8")
    (ctx2.clip_dir / PERSONS).write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    out2 = step5_burn(ctx2)
    assert out2.ok and failing_lookup.queries == []
    sent2 = json.loads(ctx2.adapters.remote.files["/r/clip/burn/speaker.persons.json"])
    assert sent2["cues"] == [None, f"GUEST-{pid}", None]


def test_network_error_fails_open_and_caches_nothing(isolated_caches: tuple[Path, Path]) -> None:
    _reg, auto = isolated_caches
    lookup = _FakeLookup(web_exc=RuntimeError("network down"))
    created, notes = person_colour_auto.ensure_guest_colours(
        ["不存在的主播XYZ"],
        known=person_colours.people(),
        lookup=lookup,
        host_outline="#0F52BA",
        guest_outline="#404040",
        clip_people=["李豆沙", "不存在的主播XYZ"],
        fetch_bytes=lambda _u: (_ for _ in ()).throw(OSError("offline")),
    )
    assert created == {} and notes == [] and not auto.exists()


def test_step5_guest_pill_name_stays_generic_when_any_guest_line_is_unidentified(tmp_path: Path) -> None:
    def run(name: str, _body: str, remote: FakeRemote) -> RemoteResult:
        if name == "s5-burn":
            remote.files["/r/clip/burn/intro_result.json"] = json.dumps(
                {"status": "PREPENDED", "intro_id": "A", "intro_offset_ms": 1000}
            ).encode()
        return RemoteResult(0, "", "")

    srt = (
        "1\n00:00:00,000 --> 00:00:01,800\n[李豆沙] 大家好。\n\n"
        "2\n00:00:02,000 --> 00:00:03,800\n[连线] 哈喽。\n\n"
        "3\n00:00:04,000 --> 00:00:05,800\n[连线] 哈哈。\n"
    )
    # 1) One uncoloured named guest ("无前") with zero person=None lines -> GUEST pill uses "无前"
    c1 = make_ctx(tmp_path / "c1", remote=FakeRemote(on_script=run), cpa=FakeCpa([]))
    (c1.clip_dir / "speaker").mkdir(parents=True)
    (c1.clip_dir / "speaker/speaker.srt").write_text(srt, encoding="utf-8")
    (c1.clip_dir / PERSONS).write_text(json.dumps([
        {"start_s": 0.0, "end_s": 1.8, "speaker": "李豆沙", "person": "李豆沙"},
        {"start_s": 2.0, "end_s": 3.8, "speaker": "连线", "person": "无前"},
        {"start_s": 4.0, "end_s": 5.8, "speaker": "连线", "person": "无前"},
    ], ensure_ascii=False), encoding="utf-8")
    assert step5_burn(c1).ok
    sent1 = json.loads(c1.adapters.remote.files["/r/clip/burn/speaker.persons.json"])
    assert sent1["names"]["GUEST"] == "无前"

    # 2) Same uncoloured guest ("无前") plus an unidentified person=None line -> must fall back to "嘉宾"
    c2 = make_ctx(tmp_path / "c2", remote=FakeRemote(on_script=run), cpa=FakeCpa([]))
    (c2.clip_dir / "speaker").mkdir(parents=True)
    (c2.clip_dir / "speaker/speaker.srt").write_text(srt, encoding="utf-8")
    (c2.clip_dir / PERSONS).write_text(json.dumps([
        {"start_s": 0.0, "end_s": 1.8, "speaker": "李豆沙", "person": "李豆沙"},
        {"start_s": 2.0, "end_s": 3.8, "speaker": "连线", "person": "无前"},
        {"start_s": 4.0, "end_s": 5.8, "speaker": "连线", "person": None},
    ], ensure_ascii=False), encoding="utf-8")
    assert step5_burn(c2).ok
    assert "/r/clip/burn/speaker.persons.json" not in c2.adapters.remote.files
