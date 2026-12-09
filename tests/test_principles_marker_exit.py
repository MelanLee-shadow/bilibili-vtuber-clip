"""The pronoun-class markers of the channel's §六 (`〔CLASS=token〕`) are for code; no model is shown one.

Every reader that hands the principles to a model goes through principles_markers.strip_markers.  The first test
renders every one of those prompts and fails if a marker is in it; the second fails when a new module reads the
principles file without that exit.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from src.autoslice.manual_lane import step_io

ROOT = Path(__file__).resolve().parents[1]
MARKER = re.compile(r"〔[A-Z]+=")


def test_the_principles_file_does_carry_markers():
    text = (ROOT / "assets/lidousha/subtitle_correction_principles.md").read_text(encoding="utf-8")
    assert MARKER.search(text)         # else the other tests prove nothing


@pytest.mark.parametrize("prompt", sorted(p.name for p in (ROOT / "assets/manual_lane/prompts").glob("*.md")))
def test_no_lane_prompt_renders_a_marker(prompt):
    assert not MARKER.search(step_io._render(prompt))


def test_lane_principle_sections_carry_no_marker():
    assert not MARKER.search(step_io.PRONOUN_RULE) and not MARKER.search(step_io.AGENT_PRINCIPLES)


def test_the_glossary_every_correction_prompt_embeds_carries_no_marker(monkeypatch):
    from scripts import gemini_slice_jingting as gsj

    monkeypatch.setattr(gsj, "PRINCIPLES_PATHS", [str(ROOT / "assets/lidousha/subtitle_correction_principles.md")])
    assert gsj.subtitle_principles() and not MARKER.search(gsj.subtitle_principles())
    assert not MARKER.search(gsj.glossary())


def test_every_reader_of_the_principles_file_uses_the_one_exit():
    readers = []
    for base in ("src", "scripts"):
        for path in (ROOT / base).rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if re.search(r"""asset_file\(\s*["']subtitle_correction_principles["']|lidousha_subtitle_principles\.md""", text):
                readers.append(path.relative_to(ROOT).as_posix())
    assert readers      # the readers exist
    missing = [r for r in readers if "strip_markers" not in (ROOT / r).read_text(encoding="utf-8")
               and "principles_markers" not in (ROOT / r).read_text(encoding="utf-8")]
    # (session_autoslice only names the file as a hash key and has no reader)
    assert not missing, missing
