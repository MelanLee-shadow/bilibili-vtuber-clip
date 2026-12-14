"""The package review is shown the verdict on the picture that is cover.png, never the chosen candidate's verdict when a blocks cover was written."""

from __future__ import annotations

import hashlib
import json

from test_review_once import _package, _review, _srt

from src.autoslice.manual_lane import stage_package as sp


def _ctx(tmp_path, monkeypatch):
    return _package(tmp_path, monkeypatch, _review(verdict="PASS"), final=_srt([(0, 2, "新合成台词")]), doubts=[])


def _section(prompt: str) -> str:
    return prompt.split("## 选中封面", 1)[1].split("\n", 1)[1].split("\n\n##", 1)[0]


def _write(ctx, *, cover_record, blocks_applied=True):
    cand = ctx.clip_dir / "cover/cand"
    cand.mkdir(parents=True)
    candidate, blocks = b"candidate-picture", b"blocks-picture"
    (cand / "screenshot.png").write_bytes(candidate)
    (cand / "screenshot-blocks.png").write_bytes(blocks)
    written = blocks if blocks_applied else candidate
    (ctx.clip_dir / "cover/cover.png").write_bytes(written)
    choose = {"chosen": "screenshot", "rows": [{"id": "screenshot", "verdict": {"hook_fit": {"reason": "CANDIDATE_VERDICT"}}}],
              "cover_blocks": {"applied": blocks_applied, "result": {"image_sha256": hashlib.sha256(blocks).hexdigest()}}}
    if cover_record:
        choose["cover"] = {"image_sha256": hashlib.sha256(written).hexdigest(), "source": "blocks", "file": "screenshot-blocks.png",
                           "verdict": {"status": "PASS", "reason": "BLOCKS_VERDICT", "image_sha256": hashlib.sha256(written).hexdigest()}}
    (cand / "choose.json").write_text(json.dumps(choose), encoding="utf-8")


def test_a_blocks_cover_is_reviewed_with_the_verdict_of_the_blocks_picture(tmp_path, monkeypatch):
    ctx, cpa, _ = _ctx(tmp_path, monkeypatch)
    _write(ctx, cover_record=True)
    assert sp.step9_review(ctx).ok
    section = _section(cpa.prompts[0])
    assert "BLOCKS_VERDICT" in section and "CANDIDATE_VERDICT" not in section


def test_a_blocks_cover_without_a_record_of_its_verdict_never_shows_the_candidates(tmp_path, monkeypatch):
    ctx, cpa, _ = _ctx(tmp_path, monkeypatch)
    _write(ctx, cover_record=False)
    assert sp.step9_review(ctx).ok
    section = _section(cpa.prompts[0])
    assert "CANDIDATE_VERDICT" not in section and "未提供" in section


def test_a_candidate_cover_keeps_the_candidates_verdict_when_it_is_the_written_file(tmp_path, monkeypatch):
    ctx, cpa, _ = _ctx(tmp_path, monkeypatch)
    _write(ctx, cover_record=False, blocks_applied=False)
    assert sp.step9_review(ctx).ok
    assert "CANDIDATE_VERDICT" in _section(cpa.prompts[0])
