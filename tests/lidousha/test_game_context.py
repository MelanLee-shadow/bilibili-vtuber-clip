"""Session game-context lane: registry validation, detection, binding, prompt."""

from __future__ import annotations

from pathlib import Path


from src.autoslice.channel_profile import load_channel_profile

ROOT = Path(__file__).resolve().parents[2]


def test_profile_declares_game_glossary_asset() -> None:
    profile = load_channel_profile(ROOT)
    assert profile.asset_file("game_glossary").name == "game_glossary.v1.json"


def _write_day(tmp_path: Path, chat: str, title: str = "呃呃呃呃呀沙") -> tuple[Path, Path]:
    day_source = tmp_path / "rec" / "2026-08-07"
    day_cache = tmp_path / "cache" / "2026-08-07"
    day_source.mkdir(parents=True)
    day_cache.mkdir(parents=True)
    (day_source / "seg1.xml").write_text(
        "<i><BililiveRecorderRecordInfo roomid=\"1\" title=\""
        + title
        + "\" areanameparent=\"虚拟主播\" areanamechild=\"虚拟Singer\" />"
        + f"<d p=\"1.0,1,25,16777215,0,0,0,0\">{chat}</d></i>",
        encoding="utf-8",
    )
    (day_cache / "seg1.bcut.srt").write_text(
        "1\n00:00:00,000 --> 00:00:02,000\n我就是复仇者、通灵者、跟踪者\n\n"
        "2\n00:00:02,000 --> 00:00:04,000\n法医当一当二不如当三，警长跟踪者\n",
        encoding="utf-8",
    )
    return day_source, day_cache
