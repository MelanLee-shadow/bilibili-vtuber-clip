"""The private per-clip performance records (src/autoslice/clip_performance.py)."""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

import pytest

from src.autoslice import clip_performance as cp
from src.autoslice.manual_lane import core_draws

OWNER, UPLOADER, GUEST = 1703797642, 777000111, 435243735
PUB = dt.datetime(2026, 11, 10, 13, 0, tzinfo=dt.timezone.utc)          # 21:00 in Shanghai, a Tuesday
CONFIG = {"schema": cp.CONFIG_SCHEMA, "owner_mid": OWNER, "known_mids": {"礼墨Sumi": GUEST}}


def _w(path: Path, doc: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


def _task(tmp_path: Path) -> Path:
    task = tmp_path / "task"
    for cid, at in (("semantictalk_100000_160000_11092100", "2026-11-10T12:00:00Z"),
                    ("semantictalk_100000_160000_11092100_r2", "2026-11-10T12:50:00Z")):
        clip_dir = task / "clips" / cid
        _w(clip_dir / "upload" / "authorized-upload-manifest.json.uploaded.json",
           {"status": "VERIFIED_PUBLIC", "bvid": "BV1aaaaaaaaa", "verified_at": at})
        _w(clip_dir / "upload" / "online.json", {"written_at": at, "bvid": "BV1aaaaaaaaa"})
        _w(clip_dir / "cover" / "spec.json", {"lines": [{"text": "第一行" if cid.endswith("_r2") else "旧封面"}, {"text": "第二行"}]})
        _w(clip_dir / "burn" / "intro_result.json", {"status": "PREPENDED", "intro_id": "z5"})
        (clip_dir / "pkg").mkdir(parents=True)
        (clip_dir / "pkg" / "final.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\n礼墨Sumi 连麦一起打游戏\n\n", encoding="utf-8")
        _w(task / "state" / f"{cid}.json", {"clip": {
            "cid": cid, "recording_date": "2026-11-09", "source_name": "22966160_20261109-21-00-00.flv",
            "start_ms": 100000, "end_ms": 160000, "hook": "和礼墨连麦"},
            "session": {"speaker_mode": "collab", "participants": [["李豆沙", "小李"], ["礼墨Sumi", "礼墨"]]}})
    _w(task / "discover" / "2026-11-09" / "22966160_20261109-21-00-00" / "recall.json", {"input_pool": [
        {"candidate_id": "semantictalk_100000_160000", "kind": "talk", "owner_mark": {"at_ms": 120000},
         "selection_scorecard": {"dimensions": {"audience_salience": 3}, "effective_score": 77.5, "tier": 1}}]})
    _w(task / "discover" / "ledger.json", {"days": {"2026-11-09": {"segments": [
        {"stub": True, "mtime": "1794900000.0"},
        {"stub": False, "mtime": str(PUB.timestamp() - 15 * 3600)}]}}})
    return task


class FakeBili:
    def __init__(self, *, medal_code: int = 0, view: int = 500) -> None:
        self.calls: list[str] = []
        self.medal_code, self.views = medal_code, view

    def public(self, url: str) -> dict:
        self.calls.append(url)
        if "/view?" in url:
            bvid = re.search(r"bvid=(\w+)", url).group(1)
            pub = PUB if bvid == "BV1aaaaaaaaa" else PUB - dt.timedelta(days=60)
            return {"code": 0, "data": {"aid": 42 if bvid == "BV1aaaaaaaaa" else 43, "title": f"【李豆沙】{bvid}", "tid": 27,
                                        "tname": "", "duration": 60, "pubdate": int(pub.timestamp()), "owner": {"mid": UPLOADER},
                                        "stat": {"view": self.views, "like": 30, "coin": 2, "favorite": 9, "danmaku": 1,
                                                 "reply": 4, "share": 1}}}
        if "/tags?" in url:
            return {"code": 0, "data": [{"tag_name": "李豆沙"}, {"tag_name": "礼墨Sumi"}]}
        if "relation/stat" in url:
            mid = int(re.search(r"vmid=(\d+)", url).group(1))
            return {"code": 0, "data": {"follower": 1000 if mid == UPLOADER else 197482}}
        raise AssertionError(url)

    def login(self, url: str) -> dict:
        self.calls.append(url)
        if "/reply?" in url:
            page = int(re.search(r"pn=(\d+)", url).group(1))
            mids = [UPLOADER, 1, 2, 3, 2] if page == 1 else []
            return {"code": 0, "data": {"replies": [{"member": {"mid": str(m)}} for m in mids]}}
        if "MedalWall" in url:
            if self.medal_code:
                return {"code": self.medal_code, "message": "risk"}
            mid = int(re.search(r"target_id=(\d+)", url).group(1))
            walls = {1: [{"medal_info": {"target_id": OWNER, "wearing_status": 1}, "target_name": "李豆沙_Channel"}],
                     2: [{"medal_info": {"target_id": 9, "wearing_status": 1}, "target_name": "花礼Harei"},
                         {"medal_info": {"target_id": OWNER, "wearing_status": 0}, "target_name": "李豆沙_Channel"}],
                     3: []}
            return {"code": 0, "data": {"list": walls[mid]}}
        raise AssertionError(url)


def _readers(fake: FakeBili, budget: int = 400) -> cp.Readers:
    return cp.Readers(public=fake.public, login=fake.login, pause=lambda s: None, medal_budget=budget)


def _ask(log: list[str]):
    def ask(prompt: str) -> str:
        log.append(prompt)
        ids = re.findall(r'"id": "(BV\w+)"', prompt)
        return json.dumps({"labels": [{"id": i, "draws": ["collab"], "why": "连麦"} for i in ids]})
    return ask


def test_a_lane_clip_gets_its_selection_packaging_and_day_one_numbers(tmp_path):
    task, out, prompts = _task(tmp_path), tmp_path / "out", []
    summary = cp.run(task=task, out_dir=out, readers=_readers(FakeBili()), ask=_ask(prompts),
                     now=PUB + dt.timedelta(days=1, hours=3), config=CONFIG)
    record = json.loads((out / "BV1aaaaaaaaa.json").read_text(encoding="utf-8"))
    assert summary.clips == 1 and summary.new == 1 and dict(summary.snapshots) == {"d1": 1}
    assert record["lane_cid"] == "semantictalk_100000_160000_11092100"
    assert record["revision_cid"] == "semantictalk_100000_160000_11092100_r2"
    selection = record["selection"]
    assert selection["dimensions"] == {"audience_salience": 3} and selection["effective_score"] == 77.5
    assert selection["owner_marked"] is True and selection["guests"] == ["礼墨Sumi"]
    assert selection["start_s"] == 100.0 and selection["recording_date"] == "2026-11-09"
    packaging = record["packaging"]
    assert packaging["cover_lines"] == ["第一行", "第二行"]                      # the revision's packaging
    assert packaging["intro"] == "z5" and packaging["tags"] == ["李豆沙", "礼墨Sumi"] and packaging["tid"] == 27
    assert (packaging["publish_hour_cst"], packaging["publish_weekday_cst"]) == (21, 2)
    assert packaging["upload_gap_hours"] == 15.0
    assert record["snapshots"]["d1"]["view"] == 500 and record["snapshots"]["d1"]["account_followers"] == 1000
    assert "audience" not in record and record["missed"] == []
    assert record["draws_final_subtitles"]["draws"] == ["collab"]
    assert record["draws_final_subtitles"]["version"] == core_draws.load()["version"]
    assert "礼墨Sumi 连麦一起打游戏" in prompts[0] and "【李豆沙】" not in prompts[0]     # read from the subtitles, not the title


def test_day_seven_samples_the_commenters_medals_as_counts_only(tmp_path):
    task, out, prompts = _task(tmp_path), tmp_path / "out", []
    fake = FakeBili()
    cp.run(task=task, out_dir=out, readers=_readers(fake), ask=_ask(prompts), now=PUB + dt.timedelta(days=1, hours=3),
           config=CONFIG)
    fake.views = 900
    summary = cp.run(task=task, out_dir=out, readers=_readers(fake), ask=_ask(prompts), now=PUB + dt.timedelta(days=7, hours=5),
                     config=CONFIG)
    record = json.loads((out / "BV1aaaaaaaaa.json").read_text(encoding="utf-8"))
    assert dict(summary.snapshots) == {"d7": 1} and record["missed"] == ["d3"]     # day 3 passed unseen: never faked
    assert record["snapshots"]["d1"]["view"] == 500 and record["snapshots"]["d7"]["view"] == 900
    audience = record["audience"]
    assert audience["commenters"] == 3                                              # the uploader and a repeat left out
    assert (audience["wears_owner"], audience["wears_other"], audience["wears_none"]) == (1, 1, 1)
    assert audience["owns_owner_medal"] == 2 and audience["no_medal"] == 1
    assert audience["wears_other_by_streamer"] == {"花礼Harei": 1} and audience["late"] is False
    assert audience["guest_followers"] == {"礼墨Sumi": 197482}
    assert len(prompts) == 1                                                        # labelled once per asset version
    text = (out / "BV1aaaaaaaaa.json").read_text(encoding="utf-8")
    assert str(UPLOADER) not in text and '"1"' not in text                         # no commenter or uploader id kept


def test_a_seeded_old_clip_records_what_the_page_says_and_marks_the_days_it_missed(tmp_path):
    out = tmp_path / "out"
    seed = [{"bvid": "BV1bbbbbbbbb", "draws_title": ["yuri"], "draws_title_version": "2026-11-17"}]
    summary = cp.run(task=None, out_dir=out, readers=_readers(FakeBili()), ask=None, now=PUB, config=CONFIG, seeds=seed)
    record = json.loads((out / "BV1bbbbbbbbb.json").read_text(encoding="utf-8"))
    assert summary.new == 1 and record["source"] == "seed" and record["selection"] is None
    assert record["snapshots"] == {} and record["missed"] == ["d1", "d3", "d30", "d7"]
    assert record["latest"]["view"] == 500 and record["seed"]["draws_title"] == ["yuri"]
    assert record["audience"]["late"] is True and record["audience"]["commenters"] == 3


def test_a_budget_that_cannot_cover_a_clip_records_no_partial_sample(tmp_path):
    out = tmp_path / "out"
    cp.run(task=None, out_dir=out, readers=_readers(FakeBili(), budget=2), ask=None, now=PUB, config=CONFIG,
           seeds=[{"bvid": "BV1bbbbbbbbb"}])
    assert "audience" not in json.loads((out / "BV1bbbbbbbbb.json").read_text(encoding="utf-8"))


def test_a_refused_medal_read_stops_the_upload_account_reads_for_the_run(tmp_path):
    out, fake = tmp_path / "out", FakeBili(medal_code=-352)
    seeds = [{"bvid": "BV1bbbbbbbbb"}, {"bvid": "BV1ccccccccc"}]
    summary = cp.run(task=None, out_dir=out, readers=_readers(fake), ask=None, now=PUB, config=CONFIG, seeds=seeds)
    assert summary.clips == 2 and any("-352" in p for p in summary.problems)
    assert sum("MedalWall" in c for c in fake.calls) == 1                           # the second clip is not tried
    for bvid in ("BV1bbbbbbbbb", "BV1ccccccccc"):
        record = json.loads((out / f"{bvid}.json").read_text(encoding="utf-8"))
        assert "audience" not in record and record["latest"]["view"] == 500        # the numbers are still recorded


def test_the_channel_config_is_checked(tmp_path):
    assert cp.load_config()["owner_mid"] == OWNER                                  # the lidousha asset
    bad = tmp_path / "clip_performance.json"
    bad.write_text(json.dumps({"schema": cp.CONFIG_SCHEMA, "owner_mid": "x"}), encoding="utf-8")
    with pytest.raises(ValueError):
        cp.load_config(bad)
    assert cp.load_config(tmp_path / "absent.json") is None


def test_the_record_says_when_the_line_the_title_ends_on_is_said():
    from src.autoslice.clip_performance import title_line_s
    cues = [(0.0, "大家好"), (12.5, "然后我就说，我之前问过她呀"), (31.0, "她说她不是啊！真的")]
    assert title_line_s("【李豆沙】香蕉牛奶不是侄女？什么？我之前问过她呀，她说她不是啊！", cues) == 31.0
    assert title_line_s("【李豆沙】我之前问过她呀", cues) == 12.5
    assert title_line_s("【李豆沙】完全没说过的一句话", cues) is None
