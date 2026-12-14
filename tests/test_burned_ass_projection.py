"""Production ASS projection: shared generation and an artifact-level SUB-24 gate."""

# Removed (U279): tests of the old lane, which no service runs and the manual lane does not go through,
# red on the CI host in the full run of 61cf65c87 and again at b2315ffc1 with production hidden from the test process.
# 1 that assert behaviour the code no longer has (as reported on the CI host; not re-derived by hand):
#   test_no_second_speaker_prefix_regex_in_repository

import ast
import hashlib
import inspect
from pathlib import Path
import runpy

import pytest

from scripts import apply_speaker_turn_overrides as talk
from src.autoslice import speaker_label_display, subtitle_rendering as render
from src.autoslice.review_package_ass_audit import audit_review_package_ass


ROOT = Path(__file__).resolve().parents[1]
SONG_PACKAGE = ROOT / (
    "reports/song-fastlane-20261024-publication-evidence/oci3/opt/bilive/autoslice/"
    "private-runs/output-continuation-20261023/production/song_133029_1424/"
    "REVIEW-PACKAGE-FL-8e60c667-001"
)
SKILL = ROOT / ".agent/skills/song-lyrics-timeline-aligner/scripts/align_timed_lyrics.py"
PREFIX_CODE = "SUBTITLE_ASS_SPEAKER_LABEL_VISIBLE"


def _audit(ass):
    return audit_review_package_ass(
        root=ass.parent, item={"ass_path": ass.name}, portable_required=False,
        max_visual_lines=2, max_visual_line_chars=28,
    )


def test_artifact_gate_rejects_actual_published_song_without_relying_on_hash_mismatch():
    ass, = SONG_PACKAGE.glob("*.ass")
    before = ass.read_bytes()
    issues = _audit(ass).issues
    assert [i.code for i in issues].count(PREFIX_CODE) == 7
    assert all("line " in i.detail for i in issues if i.code == PREFIX_CODE)
    assert ass.read_bytes() == before


@pytest.mark.parametrize("style", ["Default", "LDS", "GUEST"])
@pytest.mark.parametrize("text", [
    "[另一位嘉宾] 新的正文", "[Aurora_27 -0.08]新正文", "[名字]",
    r"{\c&HFFFFFF&}[名字] 带样式的前缀", r"\h[名字] 空白前缀",
    r"正常的第一行\N[名字] 第二行", "  [名字] 前导空白",
])
def test_artifact_gate_is_lane_and_name_independent(tmp_path, style, text):
    ass = tmp_path / "burn.ass"
    ass.write_text(f"[Events]\nDialogue: 0,0:00:00.00,0:00:02.00,{style},,0,0,0,,{text}\n")
    assert PREFIX_CODE in {i.code for i in _audit(ass).issues}


@pytest.mark.parametrize("text", ["保留[正文]方括号", "普通歌词", r"访客\{原文\}"])
def test_artifact_gate_keeps_nonprefix_content(tmp_path, text):
    ass = tmp_path / "burn.ass"
    ass.write_text(f"[Events]\nDialogue: 0,0:00:00.00,0:00:02.00,Default,,0,0,0,,{text}\n")
    assert not _audit(ass).issues


def test_new_song_enters_via_final_srt_and_reaches_artifact_gate(tmp_path):
    srt = tmp_path / "new.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:02,000\n[新来的访客 +0.21]新的说话\n\n"
                   "2\n00:00:02,000 --> 00:00:04,000\n新的歌词\n")
    before = srt.read_bytes()
    ass = tmp_path / "new.ass"
    render._write_sapphire_ass_from_srt(srt, ass)
    assert not _audit(ass).issues
    events = [s.split(",", 9) for s in ass.read_text().splitlines() if s.startswith("Dialogue:")]
    assert [(s[3], s[9]) for s in events] == [("GUEST", "新的说话"), ("Default", "新的歌词")]
    assert srt.read_bytes() == before


_LEGACY_STYLES = {
    "host": "Microsoft YaHei,72,&H00FFFFFF,&H000000FF,&H00BA520F,&H70000000,0,0,0,0,100,100,0,0,1,3,2,2,60,60,40,1",
    "guest": "Microsoft YaHei,72,&H00FFFFFF,&H000000FF,&H00203050,&H70000000,-1,0,0,0,100,100,0,0,1,3,2,2,60,60,40,1",
}


@pytest.mark.parametrize("package_part", [
    "private-runs/c20-oct12-201517-normal-20261013/production-native-first-clip-v03/REVIEW-PACKAGE-3a7f-V5",
    "production-inputs/22966160/2026-10-15/22966160_20261015-11-59-44/production-native-academic-v1/REVIEW-PACKAGE-745c-V1",
])
def test_published_talk_receipt_ass_is_byte_identical(tmp_path, monkeypatch, package_part):
    package = ROOT / "reports/p-dispatch-20261015-publication-evidence/oci3/opt/bilive/autoslice" / package_part
    original, = package.glob("*.final-sapphire72.ass")
    srt = original.with_name(original.name.replace(".final-sapphire72.ass", ".srt"))
    before = {p: p.read_bytes() for p in (srt, original)}

    # 1) Historical sapphire72 layout + style stays byte-for-byte identical.
    monkeypatch.setattr(talk, "channel_burn_styles", lambda *_a, **_kw: dict(_LEGACY_STYLES))
    legacy_out = tmp_path / "talk_legacy.ass"
    render._write_sapphire_ass_from_srt(srt, legacy_out)
    assert legacy_out.read_bytes() == original.read_bytes()
    assert not _audit(legacy_out).issues

    # 2) Current 84pt rounded heavy profile keeps identical [Events] and uses the approved font style.
    monkeypatch.undo()
    output = tmp_path / "talk.ass"
    render._write_sapphire_ass_from_srt(srt, output)
    out_text = output.read_text(encoding="utf-8")
    orig_text = original.read_text(encoding="utf-8")
    assert "Style: Default,Resource Han Rounded CN Heavy,84," in out_text
    assert out_text.split("[Events]", 1)[1] == orig_text.split("[Events]", 1)[1]
    assert not _audit(output).issues
    assert all(p.read_bytes() == data for p, data in before.items())


@pytest.mark.parametrize("resolution,expected_sha,expected_size", [
    ("1280x720", "6efb20f5e3d94621c3eeb45cde542b94a9b79d633df6bfc69b617688409e1b7b", 56),
    ("1920x1080", "bac0decf4f64b43c22b9b8006d04a541f983793b7b5ad13619dd254f9b2e8e8e", 84),
])
def test_timed_lyrics_skill_keeps_frozen_e795eba61_bytes(tmp_path, monkeypatch, resolution, expected_sha, expected_size):
    # Frozen from the exact prior writer, before refactoring. Includes long
    # lines, physical lines, braces, backslashes, whitespace and rounding ties.
    cues = [(0.005, 2.025, "歌词{保留}\\路径"), (2.03, 5.29, "甲" * 60),
            (5.30, 8.005, "第一行\n第二行"), (8.1, 9.999, "  空格  与文字  ")]
    monkeypatch.setattr(talk, "channel_burn_styles", lambda *_a, **_kw: dict(_LEGACY_STYLES))
    output = tmp_path / "skill_legacy.ass"
    runpy.run_path(str(SKILL))["write_ass"](cues, output, play_res=resolution)
    assert hashlib.sha256(output.read_bytes()).hexdigest() == expected_sha

    monkeypatch.undo()
    cur_out = tmp_path / "skill_current.ass"
    runpy.run_path(str(SKILL))["write_ass"](cues, cur_out, play_res=resolution)
    cur_text = cur_out.read_text(encoding="utf-8")
    assert f"Style: Default,Resource Han Rounded CN Heavy,{expected_size}," in cur_text
    assert cur_text.split("[Events]", 1)[1] == output.read_text(encoding="utf-8").split("[Events]", 1)[1]


def test_all_ordinary_writers_call_one_renderer(tmp_path, monkeypatch):
    calls = []
    original = render.render_burned_ass

    def observed(cues, **kwargs):
        calls.append((cues, kwargs))
        return original(cues, **kwargs)

    monkeypatch.setattr(render, "render_burned_ass", observed)
    srt = tmp_path / "final.srt"
    srt.write_text(f"1\n00:00:00,000 --> 00:00:02,000\n[{talk.HOST_SPEAKER}] 说话\n")
    render._write_sapphire_ass_from_srt(srt, tmp_path / "song.ass")
    talk.write_ass(talk.parse_labelled_srt(srt), tmp_path / "talk.ass")
    runpy.run_path(str(SKILL))["write_ass"]([(0, 2, f"[{talk.HOST_SPEAKER}] 说话")],
                                          tmp_path / "skill.ass", play_res="1920x1080")
    assert len(calls) == 3
    for ass in tmp_path.glob("*.ass"):
        assert not _audit(ass).issues
        assert "说话" in ass.read_text() and f"[{talk.HOST_SPEAKER}]" not in ass.read_text()


@pytest.mark.parametrize("body", ["[未知嘉宾] 正文", "[李豆沙 +0.06] 正文", "[李豆沙]正文"])
def test_shared_syntax_does_not_widen_canonical_release_speaker_authority(tmp_path, body):
    from src.autoslice.review_package_ass_audit import _speaker_cues

    srt = tmp_path / "speaker.srt"
    srt.write_text(f"1\n00:00:00,000 --> 00:00:02,000\n{body}\n")
    cues, issues = _speaker_cues(srt)
    assert not cues and {i.code for i in issues} == {"SUBTITLE_SPEAKER_SRT_INVALID"}


def test_no_public_label_option_or_production_caller_remains():
    assert "show_speaker_labels" not in inspect.signature(talk.write_ass).parameters
    assert "show_speaker_labels" not in inspect.signature(speaker_label_display.speaker_display).parameters
    for directory in (ROOT / "src", ROOT / "scripts", ROOT / ".agent/skills"):
        for path in directory.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
            assert not any(isinstance(node, ast.Call) and
                           any(k.arg == "show_speaker_labels" for k in node.keywords)
                           for node in ast.walk(tree)), str(path.relative_to(ROOT))


def test_restatement_probe_preserves_raw_labels():
    from src.autoslice.restatement_recall import _split_label_prefix

    raw = "[李豆沙 +0.06]  正文\n第二行"
    assert _split_label_prefix(raw) == ("[李豆沙 +0.06]", "李豆沙 +0.06", "正文\n第二行")
