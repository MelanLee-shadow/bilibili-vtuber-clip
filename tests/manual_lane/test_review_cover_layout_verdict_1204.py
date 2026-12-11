"""The review reads the renderer's ink-position layout verdict the way step 6 does (REQUIREMENTS §12).

render_cover.actual_layout decides which side of the host's face the text is on; a template whose ink lands on
another side exits COVER_LAYOUT_MISMATCH. Step 6 (cover_compose) calls that LAYOUT_INAPPLICABLE and tries the next
template with the same words. The review used to stop on it as an unexplained render failure.
"""
import json
import subprocess
import sys

import pytest
from PIL import Image

from test_cover_actual_layout_1203 import ASSETS, FONT, STYLE
from test_review_cover_reaches_package import NEW_LINES, SHORT_LINES, SHORTEST_LINES, _answer, _run

from src.autoslice.manual_lane import review_cover
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane.adapters import RemoteResult

MISMATCH = RemoteResult(1, "", "COVER_LAYOUT_MISMATCH: requested=left actual=top\n")


def _process(ctx):
    return (ctx.clip_dir / "PROCESS.md").read_text(encoding="utf-8")


def test_review_moves_to_the_next_fresh_layout_with_the_same_words(tmp_path, monkeypatch):
    attempts = []

    def first_lands_elsewhere(job):
        attempts.append(job)
        return MISMATCH if len(attempts) == 1 else None

    ctx, _, report, cpa = _run(tmp_path, monkeypatch, _answer({"cover": NEW_LINES}),
                               rewrites=[SHORT_LINES, SHORTEST_LINES], render_failure=first_lands_elsewhere)
    assert report.stopped_at is None, (report.stopped_at, report.reason)
    # The verdict moves the same words to the next fresh template; it never becomes a request to rewrite them.
    assert attempts[0]["lines"] == attempts[1]["lines"] == NEW_LINES
    assert not any("COVER_LAYOUT_MISMATCH" in prompt for prompt in cpa.rewrite_prompts)
    assert "不适用（渲染器按墨迹落点判定）" in _process(ctx) and "（同一封面字）" in _process(ctx)
    selected = json.loads((ctx.clip_dir / "title/candidates.json").read_text())["cover_route"]["chosen"]
    choice = json.loads((ctx.clip_dir / "cover/cand/choose.json").read_text())
    assert selected["template_id"] == choice["review_render"]["render"]["template_id"]


def test_renderer_verdicts_take_the_ordinary_fresh_layout_path_not_a_render_fault(tmp_path, monkeypatch):
    ctx, _, report, cpa = _run(tmp_path, monkeypatch, _answer({"cover": NEW_LINES}),
                               rewrites=[SHORT_LINES, SHORTEST_LINES], render_failure=lambda job: MISMATCH)
    process = _process(ctx)
    assert "封面重渲或像素审核失败" not in process
    assert not any("COVER_LAYOUT_MISMATCH" in prompt for prompt in cpa.rewrite_prompts)
    # No fresh template applies: the ordinary RECENT_REPEAT_FORCED rewind to step 6 runs, then its budget ends it.
    assert "已自动回第 6 步" in process and report.reason == "COVER_LAYOUTS_EXHAUSTED"


def test_recomposed_review_reads_the_same_verdict():
    from src.autoslice.manual_lane import review_cover_recompose as recompose

    doc = {"rows": [{"id": "screenshot", "route": "screenshot", "status": "RENDER_FAILED",
                     "failure": "LAYOUT_INAPPLICABLE: collab-stacked: RENDER_REFUSED: "
                                "COVER_LAYOUT_MISMATCH: requested=left actual=top；容量"}]}
    with pytest.raises(recompose.LayoutRefused) as refused:
        recompose._match_row(doc, {"template_id": "collab-stacked"})
    assert review_cover.LAYOUT_MISMATCH.search(str(refused.value))


def test_the_review_parser_reads_the_real_renderer_exit(tmp_path):
    """Same message on both sides: the renderer's own exit line is what the review recognizes."""
    if not (FONT.is_file() and si.COVER_RENDERER.is_file()):
        pytest.skip("private cover font or skill renderer not present")
    frame = tmp_path / "frame.png"
    Image.new("RGB", (1920, 1080), (38, 42, 49)).save(frame)
    host = [1605, 700, 1805, 892]
    spec = {"frame": str(frame), "style_id": STYLE, "route": "emote", "layout": "left", "face": [1763, 1002, 1865, 1067],
            "main_face": host, "keep": [host], "lines": [{"text": "看这边"}, {"text": "这句话写得长一点"}]}
    code = ("import importlib.util, json, sys\n"
            "s = importlib.util.spec_from_file_location('r', sys.argv[1]); r = importlib.util.module_from_spec(s)\n"
            "s.loader.exec_module(r); r.install_table(r.load_styles(sys.argv[2]))\n"
            "r.render(json.loads(sys.argv[3]), sys.argv[4])\n")
    styles = ASSETS / "cover_style_rotation.json"
    done = subprocess.run([sys.executable, "-c", code, str(si.COVER_RENDERER), str(styles), json.dumps(spec), str(FONT)],
                          capture_output=True, text=True, timeout=120)
    last = done.stderr.strip().splitlines()[-1]
    assert done.returncode == 1 and review_cover.LAYOUT_MISMATCH.fullmatch(last), done.stderr[-400:]
