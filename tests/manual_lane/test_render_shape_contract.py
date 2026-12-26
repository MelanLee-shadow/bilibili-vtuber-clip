"""Manual step 5 and finished-media A3 replay the same physical line limit."""

from pathlib import Path

from src.autoslice import subtitle_rendering
from src.autoslice.manual_lane import normalize, subtitle_shape, subtitle_track
from src.autoslice.review_package_ass_audit import audit_review_package_ass
from scripts.audit_review_package import DEFAULT_MAX_VISUAL_LINE_CHARS


def _audit(tmp_path: Path, srt: Path, ass: Path):
    return audit_review_package_ass(
        root=tmp_path, item={"ass_path": ass.name, "speaker_srt": srt.name},
        portable_required=False, max_visual_lines=2, max_visual_line_chars=DEFAULT_MAX_VISUAL_LINE_CHARS,
    )


def test_renderer_and_finished_media_replay_share_manual_width(tmp_path):
    srt, ass, generic_ass = tmp_path / "speaker.srt", tmp_path / "manual.ass", tmp_path / "generic.ass"
    srt.write_text("1\n00:00:00,000 --> 00:00:04,000\n[李豆沙] " + "甲" * 20 + "\n", encoding="utf-8")
    subtitle_rendering._write_sapphire_ass_from_srt(
        srt, ass, max_chars_per_line=DEFAULT_MAX_VISUAL_LINE_CHARS)
    subtitle_rendering._write_sapphire_ass_from_srt(srt, generic_ass)
    assert _audit(tmp_path, srt, ass).issues == ()
    assert ass.read_bytes() != generic_ass.read_bytes()
    assert any(issue.code == "SUBTITLE_ASS_LINE_TOO_LONG" for issue in _audit(tmp_path, srt, generic_ass).issues)


def test_shaped_srt_keeps_words_and_whitespace_within_renderer_width(tmp_path):
    text = "这次请 Amy 和朋友一起去看《晚风中的花园》好不好"
    shaped = normalize.split_cue(text, 0.0, 4.0, normalize._audit())
    assert all(len(line) <= DEFAULT_MAX_VISUAL_LINE_CHARS
               for cue in shaped for line in cue["text"].splitlines())
    assert any("《晚风中的花园》" in line for cue in shaped for line in cue["text"].splitlines())
    srt, ass = tmp_path / "speaker.srt", tmp_path / "manual.ass"
    srt.write_text(subtitle_track.format_blocks([dict(cue, speaker="李豆沙") for cue in shaped], labels=True),
                   encoding="utf-8")
    subtitle_rendering._write_sapphire_ass_from_srt(
        srt, ass, max_chars_per_line=DEFAULT_MAX_VISUAL_LINE_CHARS)
    assert _audit(tmp_path, srt, ass).issues == ()


def test_renderer_uses_word_and_title_boundaries_for_unshaped_input():
    text = "把这两个大学校园的事情告诉大家之后再去寻找《晚风，花园》好不好"
    segments = subtitle_rendering._split_text_segments(text, max_chars=DEFAULT_MAX_VISUAL_LINE_CHARS)
    assert "".join(segments) == text
    assert all(len(segment) <= DEFAULT_MAX_VISUAL_LINE_CHARS for segment in segments)
    boundaries = set()
    offset = 0
    for segment in segments[:-1]:
        offset += len(segment)
        boundaries.add(offset)
    assert boundaries <= subtitle_shape.legal_breaks(text)
    assert any("《晚风，花园》" in segment for segment in segments)


# ---- display width: the shaper, the renderer and both audits measure one line the same way ----------------------
# The line the channel owner saw folded on 19 characters, but only about 16 full-width characters wide.
_FITS_BY_WIDTH = "而且没有那个，没有南町nightin。"
_TOO_WIDE = "甲" * 19


def _one_cue_srt(path: Path, text: str, *, label: str = "") -> Path:
    path.write_text(f"1\n00:00:00,000 --> 00:00:04,500\n{label}{text}\n", encoding="utf-8")
    return path


def test_a_line_that_fits_by_display_width_stays_one_line_everywhere(tmp_path):
    from src.autoslice.finished_media_review import checks

    assert normalize.shape_decided_cues([{"start_s": 0.0, "end_s": 4.5, "text": _FITS_BY_WIDTH}]) == [
        {"start_s": 0.0, "end_s": 4.5, "text": _FITS_BY_WIDTH}]
    assert normalize.wrap_lines(_FITS_BY_WIDTH, 2, DEFAULT_MAX_VISUAL_LINE_CHARS) == [_FITS_BY_WIDTH]
    assert "SUBTITLE_LINE_TOO_LONG" not in checks.srt_shape_problems(_one_cue_srt(tmp_path / "final.srt", _FITS_BY_WIDTH))
    srt, ass = _one_cue_srt(tmp_path / "speaker.srt", _FITS_BY_WIDTH, label="[李豆沙] "), tmp_path / "manual.ass"
    subtitle_rendering._write_sapphire_ass_from_srt(srt, ass, max_chars_per_line=DEFAULT_MAX_VISUAL_LINE_CHARS)
    assert _FITS_BY_WIDTH in ass.read_text(encoding="utf-8") and r"\N" not in ass.read_text(encoding="utf-8")
    assert _audit(tmp_path, srt, ass).issues == ()


def test_a_line_wider_than_the_limit_is_split_by_the_shaper_and_reported_by_both_audits(tmp_path):
    from src.autoslice.finished_media_review import checks

    shaped = normalize.shape_decided_cues([{"start_s": 0.0, "end_s": 4.5, "text": _TOO_WIDE}])
    assert [line for cue in shaped for line in cue["text"].splitlines()] != [_TOO_WIDE]
    assert "SUBTITLE_LINE_TOO_LONG" in checks.srt_shape_problems(_one_cue_srt(tmp_path / "final.srt", _TOO_WIDE))
    srt = _one_cue_srt(tmp_path / "speaker.srt", _TOO_WIDE, label="[李豆沙] ")
    generic = tmp_path / "generic.ass"   # the renderer's own wider limit keeps the 19 characters on one line
    subtitle_rendering._write_sapphire_ass_from_srt(srt, generic)
    assert any(issue.code == "SUBTITLE_ASS_LINE_TOO_LONG" for issue in _audit(tmp_path, srt, generic).issues)


def test_the_shaper_and_the_package_audit_agree_on_every_line(tmp_path):
    """Whatever the shaper leaves on one line the audit passes, and a line the shaper would not leave alone it reports:
    across Latin, digits, wide letters and spaces, at and around the limit."""
    from src.autoslice.finished_media_review import checks

    samples = [_FITS_BY_WIDTH, "甲" * 18, "甲" * 17 + "ab", "甲" * 17 + "abc", "甲" * 16 + "mmm", "甲" * 16 + "mm",
               "我们来玩 Hollow Knight 吧", "2026年12月19日的直播", "a" * 36, "a" * 37, "W" * 18, "W" * 19]
    for n, text in enumerate(samples):
        one_line = normalize.shape_decided_cues([{"start_s": 0.0, "end_s": 4.5, "text": text}])[0]["text"] == text
        flagged = "SUBTITLE_LINE_TOO_LONG" in checks.srt_shape_problems(_one_cue_srt(tmp_path / f"{n}.srt", text))
        assert one_line != flagged, text


def test_display_width_keeps_every_line_inside_the_frame_in_the_burn_font():
    """The half-width weights hold for the font and geometry actually burned: at the widest limit any caller uses (the
    renderer's ASS_SAFE_DISPLAY_CHARS), a line made only of the character of greatest advance per counted width still
    fits between the side margins, outline and shadow included."""
    import json

    from PIL import ImageFont

    from src.autoslice.manual_lane.subtitle_visual_ass import ASS_EM_RATIO
    from src.autoslice.subtitle_display_limits import display_width

    repo = Path(__file__).resolve().parents[2]
    font = ImageFont.truetype(str(repo / "assets/manual_lane/fonts/ResourceHanRoundedCN-Heavy.ttf"), 1000)
    styles = sorted(repo.glob("assets/*/subtitle_burn_style.json"))
    assert styles
    for path in styles:
        for value in (json.loads(path.read_text(encoding="utf-8"))[key] for key in ("host", "guest")):
            fields = value.split(",")
            assert fields[0] == "Resource Han Rounded CN Heavy" and (fields[10], fields[12]) == ("100", "0"), path
            size, outline, shadow = float(fields[1]), float(fields[15]), float(fields[16])
            margin_l, margin_r = int(fields[18]), int(fields[19])
            room_px = 1920 - margin_l - margin_r - 2 * outline - shadow
            em_px = size * ASS_EM_RATIO
            per_unit_px = room_px / subtitle_rendering.ASS_SAFE_DISPLAY_CHARS
            for ch in [chr(c) for c in range(0x20, 0x7F)] + list("汉字，。！？：；、…～（）「」“”《》—·"):
                advance_px = font.getlength(ch) / 1000 * em_px
                assert advance_px <= display_width(ch) * per_unit_px, (path.name, ch, advance_px)
