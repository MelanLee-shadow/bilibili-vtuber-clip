"""The published-subtitle corpus (administrator): one asset made from its producers, regenerated identically, and the
ordinary-word judgement of the noun settlement that reads it (noun_common) - the acceptance of the second ruling."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

from src.autoslice.manual_lane import noun_common

ROOT = Path(__file__).resolve().parents[2]


def builder():
    spec = importlib.util.spec_from_file_location("build_published_subtitle_corpus", ROOT / "scripts/build_published_subtitle_corpus.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_committed_corpus_is_what_its_sources_give():
    b = builder()
    assert (ROOT / b.OUT).read_text(encoding="utf-8") == b.render(b.build(ROOT))


def test_the_corpus_is_han_runs_only_and_carries_no_upload_account_clue():
    doc = json.loads((ROOT / "assets/manual_lane/published_subtitle_corpus.v1.json").read_text(encoding="utf-8"))
    assert doc["schema"] == "published-subtitle-corpus.v1" and doc["runs"] == sorted(set(doc["runs"]))
    assert all(re.fullmatch(r"[一-鿿]{2,}", r) for r in doc["runs"])                 # no id, number, letter, time or speaker
    assert not re.search(r"BV[0-9A-Za-z]{10}|\baid\b|\buid\b|mid", json.dumps(doc["sources"]))


def test_the_sources_are_published_finals_only():
    b = builder()
    files = b.sources(ROOT)
    registry = {e["candidate_id"]: e["status"] for e in json.loads((ROOT / b.REGISTRY).read_text(encoding="utf-8"))["entries"]}
    reviewed = [f for f in files if f.endswith(".reviewed.srt")]
    assert reviewed and all(registry[Path(f).name.split(".")[0]] in b.RELEASED for f in reviewed)
    assert all(f.startswith(("reports/publication-evidence-", "assets/lidousha/")) for f in files)


def test_the_sources_need_no_git_checkout(tmp_path):
    """CI runs the tests in an archive of the commit (no .git): the globs match there as git matches them (`*` crosses
    `/`, so a package's pkg/final.srt is a source; `**/` needs a directory)."""
    b = builder()
    (tmp_path / b.REGISTRY).parent.mkdir(parents=True)
    (tmp_path / b.REGISTRY).write_text(json.dumps({"entries": [{"candidate_id": "c1", "status": "published"},
                                                               {"candidate_id": "c2", "status": "hold"}]}), encoding="utf-8")
    srt = "1\n00:00:00,000 --> 00:00:01,000\n今天好开心\n"
    for rel in ("assets/lidousha/x/c1.reviewed.srt", "assets/lidousha/x/y/c2.reviewed.srt", "assets/lidousha/c1.reviewed.srt",
                "reports/publication-evidence-1/BV1/final.srt", "reports/publication-evidence-1/BV1/draft.srt",
                "reports/publication-evidence-1/BV2-r2/pkg/final.srt"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(srt, encoding="utf-8")
    assert not (tmp_path / ".git").exists()
    assert b.sources(tmp_path) == ["assets/lidousha/x/c1.reviewed.srt", "reports/publication-evidence-1/BV1/final.srt",
                                   "reports/publication-evidence-1/BV2-r2/pkg/final.srt"]
    assert b.build(tmp_path)["runs"] == ["今天好开心"]


def test_common_is_the_union_of_the_phrase_dictionary_and_the_published_subtitles():
    assert noun_common.in_phrase_dict("理解") and noun_common.in_phrase_dict("道是") and not noun_common.in_published("轴伊")
    assert noun_common.in_published("周一") and not noun_common.in_phrase_dict("周一") and noun_common.is_common("周一")
    assert not noun_common.is_common("轴伊") and not noun_common.is_common("导师") and not noun_common.is_common("泥摸")


def test_without_the_asset_only_the_phrase_dictionary_judges(monkeypatch, tmp_path):
    noun_common.corpus_text.cache_clear()
    noun_common.is_common.cache_clear()
    monkeypatch.setattr(noun_common, "CORPUS", tmp_path / "absent.json")
    try:
        assert noun_common.is_common("理解") and not noun_common.is_common("周一")
    finally:
        monkeypatch.undo()
        noun_common.corpus_text.cache_clear()
        noun_common.is_common.cache_clear()
