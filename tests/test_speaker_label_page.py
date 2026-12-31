"""the channel owner's speaker-label export becomes subtitles only after every note of his has a decision (11-24: 「我不是都已经导出了，
跟你说了是系统提示音，你怎么还加成字幕了？」)."""

import argparse
import json

import pytest

from scripts import speaker_label_page as page_tool

CID = "semantictalk_583860_806500_11232100"


def _page(tmp_path):
    cues = [
        dict(id=f"{CID}:1", seg=CID, seg_start_ms=0, seg_end_ms=1000, text="我又是 MVP", speaker="礼墨Sumi", in_cut=True),
        dict(id=f"{CID}:2", seg=CID, seg_start_ms=1000, seg_end_ms=2000, text="Ladies and", speaker="李豆沙", in_cut=True),
        dict(id=f"{CID}:3", seg=CID, seg_start_ms=2000, seg_end_ms=3000, text="啊，天啊，啊", speaker="礼墨Sumi", in_cut=True),
    ]
    d = tmp_path / "page"
    d.mkdir()
    (d / "cues.json").write_text(json.dumps(dict(people=["李豆沙", "礼墨Sumi", "安晚awa"], cues=cues)), encoding="utf-8")
    return d


def _export(tmp_path):
    labels = {f"{CID}:2": dict(speaker="未知", in_cut=True, text="Ladies and", note="是系统音"),
              f"{CID}:3": dict(speaker="礼墨Sumi", in_cut=True, text="啊，天啊，啊", note="多人混说，这里不用区分。")}
    p = tmp_path / "labels.json"
    p.write_text(json.dumps(dict(labels=labels), ensure_ascii=False), encoding="utf-8")
    return p


def _run(tmp_path, splits):
    s = tmp_path / "splits.json"
    s.write_text(json.dumps(splits, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "out"
    page_tool.apply(argparse.Namespace(export=str(_export(tmp_path)), page=str(_page(tmp_path)), out=str(out),
                                       splits=str(s)))
    return (out / CID / "subs" / "final.srt").read_text(encoding="utf-8")


def test_a_noted_line_without_a_decision_stops_the_export_from_becoming_subtitles(tmp_path):
    with pytest.raises(SystemExit) as e:
        _run(tmp_path, {})
    assert f"{CID}:2" in str(e.value) and "是系统音" in str(e.value) and f"{CID}:3" in str(e.value)


def test_a_system_sound_he_noted_is_dropped_and_a_keep_note_keeps_his_label(tmp_path):
    srt = _run(tmp_path, {f"{CID}:2": [], f"{CID}:3": "keep"})
    assert "Ladies" not in srt
    assert "我又是 MVP" in srt and "啊，天啊，啊" in srt


def test_a_line_he_decided_has_no_person_is_handed_on_with_his_note_for_the_speech_check(tmp_path):
    _run(tmp_path, {f"{CID}:2": [], f"{CID}:3": "keep"})
    decided = json.loads((tmp_path / "out" / CID / "subs" / "not_subtitled.json").read_text(encoding="utf-8"))
    assert decided == [{"start_s": 1.0, "end_s": 2.0, "text": "Ladies and", "reason": "是系统音"}]


def test_who_said_each_line_is_handed_on_by_name(tmp_path):
    # speaker.srt has only host / guest colour; the names go to step 6 (guest_identity.owner_lines, U467)
    _run(tmp_path, {f"{CID}:2": [], f"{CID}:3": "keep"})
    names = json.loads((tmp_path / "out" / CID / "speaker" / "speakers.json").read_text(encoding="utf-8"))
    assert [(r["text"], r["speaker"]) for r in names] == [("我又是 MVP", "礼墨Sumi"), ("啊，天啊，啊", "礼墨Sumi")]
    assert "[连线] 我又是 MVP" in (tmp_path / "out" / CID / "speaker" / "speaker.srt").read_text(encoding="utf-8")


def test_his_export_becomes_one_truth_set_with_where_each_label_comes_from(tmp_path):
    s = tmp_path / "splits.json"
    s.write_text(json.dumps({f"{CID}:2": [], f"{CID}:3": [["啊，天啊，", "礼墨Sumi", 2000, 2600], ["啊", "李豆沙", 2600, 3000]]},
                            ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "2026-11-23.owner-x.json"
    args = argparse.Namespace(export=str(_export(tmp_path)), page=str(_page(tmp_path)), splits=str(s), day="2026-11-23",
                              authority="the channel's request", supersedes="", out=str(out))
    page_tool.truth(args)
    doc = json.loads(out.read_text(encoding="utf-8"))
    rows = [(r["id"].rpartition(":")[2], r["speaker"], r["basis"], r.get("note", "")) for r in doc["rows"]]
    # 1 is the pipeline's prefill he was not asked about (not his: left out, listed); 2 is a system sound (no person:
    # not truth); 3 is cut where his note says, his note kept word for word
    assert rows == [("3.1", "礼墨Sumi", "export", "多人混说，这里不用区分。"), ("3.2", "李豆沙", "export", "多人混说，这里不用区分。")]
    assert doc["unconfirmed"] == [f"{CID}:1"]
    assert doc["tier"] == "owner" and doc["authority"] == "the channel's request"
    with pytest.raises(SystemExit):        # a set is written once
        page_tool.truth(args)


def _clip_dir(tmp_path, probs):
    d = tmp_path / "clip"
    (d / "subs").mkdir(parents=True)
    (d / "speaker").mkdir()
    lines = ["今天打什么", "打这个吧", "可以可以"]
    srt = "\n".join(f"{i}\n00:00:0{2 * (i - 1)},000 --> 00:00:0{2 * i},000\n{t}\n" for i, t in enumerate(lines, 1))
    (d / "subs" / "final.srt").write_text(srt, encoding="utf-8")
    (d / "speaker" / "speaker.srt").write_text(srt.replace("今天", "[连线] 今天").replace("打这", "[李豆沙] 打这")
                                               .replace("可以可", "[连线] 可以可"), encoding="utf-8")
    (d / "pred.json").write_text(json.dumps({"predictions": [{"id": f"{CID}:{i}", "ok": True, "probs": p}
                                                             for i, p in enumerate(probs, 1)]}), encoding="utf-8")
    letters = [[ch, 2000 * k + 300 * j, 2000 * k + 300 * j + 250] for k, t in enumerate(lines) for j, ch in enumerate(t)]
    evidence = {"segments": [{"start_ms": 0, "end_ms": 2000, "speaker": "g0"}, {"start_ms": 2000, "end_ms": 4000, "speaker": "g2"},
                             {"start_ms": 4000, "end_ms": 6000, "speaker": "g1"}],
                "persons": {"g0": "礼墨Sumi", "g1": "安晚awa", "g2": "李豆沙"}, "letters": {"bcut": letters}}
    return d, evidence


def test_the_session_page_marks_only_unsure_lines_and_lines_where_the_evidence_disagrees(tmp_path):
    people = ["李豆沙", "礼墨Sumi", "安晚awa"]
    probs = [{"李豆沙": 0.4, "礼墨Sumi": 0.45, "安晚awa": 0.15},      # weak voiceprint, the arrival sure: not to confirm
             {"李豆沙": 0.95, "礼墨Sumi": 0.03, "安晚awa": 0.02},     # both say the host
             {"李豆沙": 0.05, "礼墨Sumi": 0.9, "安晚awa": 0.05}]      # the arrival says 安晚, the voiceprint 礼墨
    d, evidence = _clip_dir(tmp_path, probs)
    cs = page_tool.clip_cues(CID, d, 1, people, evidence=evidence)
    assert [(c["todo"], c["role"]) for c in cs] == [(False, ""), (False, ""), (True, page_tool.ARRIVAL_VS_VOICE)]
    assert "到达时间高把握：礼墨Sumi" in cs[0]["basis"]
    # a line he labelled before is prefilled with his label, as his, and not asked again
    cs = page_tool.clip_cues(CID, d, 1, people, evidence=evidence, owner={3: "礼墨Sumi"})
    assert (cs[2]["speaker"], cs[2]["维护者"], cs[2]["todo"]) == ("礼墨Sumi", True, False)


def test_the_session_page_shows_his_labels_from_the_truth_store_as_his(tmp_path, monkeypatch):
    """11-25: 443680's lines he relabelled reached the truth store only (no speakers.json import); the session page
    must show them as his, not ask him again with the machine's prefill."""
    from src.autoslice.manual_lane import channel
    from src.autoslice.manual_lane.state import SCHEMA

    probs = [{"李豆沙": 0.4, "礼墨Sumi": 0.45, "安晚awa": 0.15}, {"李豆沙": 0.3, "礼墨Sumi": 0.6, "安晚awa": 0.1},
             {"李豆沙": 0.3, "礼墨Sumi": 0.6, "安晚awa": 0.1}]
    d, _evidence = _clip_dir(tmp_path, probs)
    task = tmp_path / "task"
    clip_dir = task / "clips" / f"{CID}_r3"
    (clip_dir / "subs").mkdir(parents=True)
    (clip_dir / "speaker").mkdir()
    for rel in ("subs/final.srt", "speaker/speaker.srt"):
        (clip_dir / rel).write_text((d / rel).read_text(encoding="utf-8"), encoding="utf-8")
    remote = tmp_path / "media"
    (remote / "cut").mkdir(parents=True)
    (remote / "cut" / "cut.mp4").write_bytes(b"")
    (task / "state").mkdir()
    state = {"schema": SCHEMA, "clip": {"cid": f"{CID}_r3", "remote_dir": str(remote), "status": "DONE"},
             "session": {"recording_date": "2026-11-23", "participants": [["李豆沙"], ["礼墨Sumi"], ["安晚awa"]]}}
    (task / "state" / f"{CID}_r3.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    store = tmp_path / "speaker_truth"
    store.mkdir()
    (store / "2026-11-23.owner-x.json").write_text(json.dumps(
        {"set": "2026-11-23.owner-x", "tier": "owner", "supersedes": None,
         "rows": [{"clip": CID, "start_ms": 2000, "end_ms": 4000, "text": "打这个吧", "speaker": "李豆沙"}]},
        ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(channel, "asset", lambda name: tmp_path / name)
    monkeypatch.setattr(page_tool.subprocess, "run", lambda *_a, **_k: None)
    out = tmp_path / "page-out"
    page_tool.session(argparse.Namespace(task_dir=str(task), day="2026-11-23", out=str(out)))
    cues = {c["id"].rpartition(":")[2]: c for c in json.loads((out / "cues.json").read_text(encoding="utf-8"))["cues"]}
    assert (cues["2"]["speaker"], cues["2"].get("维护者"), cues["2"]["todo"]) == ("李豆沙", True, False)
    assert cues["3"]["todo"] and not cues["3"].get("维护者")


def test_single_vod_result_auto_detected_maps_guest_and_flags_high_risk(tmp_path):
    d = tmp_path / "clip_sv"
    (d / "speaker").mkdir(parents=True)
    # no subs/final.srt: clip_cues reconstructs timeline and text from single_vod_result.json
    sv_doc = {
        "schema": "single-vod-result.v2",
        "host": "李豆沙",
        "rows": [
            {"idx": 0, "start_ms": 0, "end_ms": 2000, "text": "稳定嘉宾句", "speaker": "嘉宾",
             "margin": 0.92, "other_mass": 0.80, "p_graph": {"李豆沙": 0.04, "嘉宾": 0.96}, "review": None},
            {"idx": 1, "start_ms": 2000, "end_ms": 3500, "text": "低余量拒改句", "speaker": "李豆沙",
             "margin": 0.40, "other_mass": 0.55, "p_graph": {"李豆沙": 0.70, "嘉宾": 0.30},
             "review": {"verdict": "REJECT_KEEP_S0", "speaker": ""}},
            {"idx": 2, "start_ms": 3500, "end_ms": 5500, "text": "拆句高风险", "speaker": "李豆沙",
             "margin": 0.95, "other_mass": 0.10, "p_graph": {"李豆沙": 0.97, "嘉宾": 0.03},
             "parts": [{"start_ms": 3500, "end_ms": 4500, "text": "拆句", "speaker": "李豆沙"},
                       {"start_ms": 4500, "end_ms": 5500, "text": "高风险", "speaker": "嘉宾"}],
             "review": {"verdict": "ADOPT_SPLIT", "speaker": ""}},
            {"idx": 3, "start_ms": 5500, "end_ms": 7500, "text": "和成片不一致", "speaker": "嘉宾",
             "margin": 0.90, "other_mass": 0.75, "p_graph": {"李豆沙": 0.05, "嘉宾": 0.95},
             "review": {"verdict": "ADOPT_SPEAKER", "speaker": "嘉宾"}},
        ],
    }
    (d / "speaker" / "single_vod_result.json").write_text(json.dumps(sv_doc, ensure_ascii=False), encoding="utf-8")
    srt = (
        "1\n00:00:00,000 --> 00:00:02,000\n[连线] 稳定嘉宾句\n\n"
        "2\n00:00:02,000 --> 00:00:03,500\n[李豆沙] 低余量拒改句\n\n"
        "3\n00:00:03,500 --> 00:00:05,500\n[李豆沙] 拆句高风险\n\n"
        "4\n00:00:05,500 --> 00:00:07,500\n[李豆沙] 和成片不一致\n"
    )
    (d / "speaker" / "speaker.srt").write_text(srt, encoding="utf-8")

    cs = page_tool.clip_cues(CID, d, 1, ["李豆沙", "口哨"])
    assert len(cs) == 4
    assert cs[0]["speaker"] == "口哨" and cs[0]["vp"] == {"李豆沙": 0.04, "口哨": 0.96} and not cs[0]["todo"]
    assert "margin=0.92" in cs[0]["basis"] and "other_mass=0.80" in cs[0]["basis"]
    assert cs[1]["todo"] and page_tool.SV_LOW_MARGIN in cs[1]["role"] and page_tool.SV_REJECT in cs[1]["role"]
    assert "S3-Wide=REJECT_KEEP_S0" in cs[1]["basis"]
    assert cs[2]["todo"] and page_tool.SV_SPLIT in cs[2]["role"] and "S3-Wide=ADOPT_SPLIT(2段)" in cs[2]["basis"]
    assert cs[3]["todo"] and page_tool.SV_VS_SRT in cs[3]["role"] and "S3-Wide=ADOPT_SPEAKER(嘉宾)" in cs[3]["basis"]


def test_build_supports_five_people_preload_none_media_extract_and_missing_final_srt(tmp_path, monkeypatch):
    d = tmp_path / "clip5"
    (d / "speaker").mkdir(parents=True)
    people = ["李豆沙", "礼墨Sumi", "安晚awa", "嘉宾四", "嘉宾五"]
    sv_doc = {
        "schema": "single-vod-result.v2",
        "host": "李豆沙",
        "rows": [{
            "idx": 0, "start_ms": 0, "end_ms": 1800, "text": "五人测试句", "speaker": "嘉宾五",
            "margin": 0.88, "other_mass": 0.05,
            "p_graph": {"李豆沙": 0.02, "礼墨Sumi": 0.02, "安晚awa": 0.02, "嘉宾四": 0.03, "嘉宾五": 0.91},
            "review": None,
        }],
    }
    (d / "speaker" / "single_vod_result.json").write_text(json.dumps(sv_doc, ensure_ascii=False), encoding="utf-8")
    media = tmp_path / "source.mp4"
    media.write_bytes(b"fake-mp4")
    ffmpeg_calls: list[list[str]] = []

    def fake_run(cmd, *, check=False):
        ffmpeg_calls.append(list(cmd))
        out_mp3 = tmp_path / "out_page" / "audio" / f"{CID}.mp3"
        assert cmd[-1] == str(out_mp3) and check is True
        out_mp3.write_bytes(b"fake-mp3")

    monkeypatch.setattr(page_tool.subprocess, "run", fake_run)
    out = tmp_path / "out_page"
    page_tool.build(argparse.Namespace(
        out=str(out), clip=[f"{CID}={d}"], media=[f"{CID}={media}"],
        people=",".join(people), package="five-person-test", title="五人测试",
    ))
    assert len(ffmpeg_calls) == 1 and str(media) in ffmpeg_calls[0]
    assert (out / "audio" / f"{CID}.mp3").read_bytes() == b"fake-mp3"
    html_text = (out / "index.html").read_text(encoding="utf-8")
    assert '<audio id="aud" preload="none"></audio>' in html_text
    assert ".slice(0, 5)" in html_text and "sp-p4" in html_text and "sp-p5" in html_text
    for act in ('data-act="dual"', 'data-act="nonvoice"', 'data-act="split"'):
        assert act in html_text
    payload = json.loads((out / "cues.json").read_text(encoding="utf-8"))
    assert payload["people"] == people
    assert payload["cues"][0]["speaker"] == "嘉宾五" and payload["cues"][0]["text"] == "五人测试句"
    assert payload["mode"] == "speaker"


def test_build_supports_top_multitrack_switcher_and_combined_doubts_mode(tmp_path, monkeypatch):
    import re
    import shutil
    import subprocess

    d = tmp_path / "clip_combo"
    (d / "speaker").mkdir(parents=True)
    (d / "subs").mkdir(parents=True)
    (d / "audio.mp3").write_bytes(b"mix-mp3")
    sv_doc = {
        "schema": "single-vod-result.v2",
        "host": "主播甲",
        "rows": [
            {"idx": 0, "start_ms": 0, "end_ms": 2000, "text": "原句一", "speaker": "主播甲",
             "margin": 0.91, "other_mass": 0.05, "p_graph": {"主播甲": 0.96, "嘉宾乙": 0.04}, "review": None},
            {"idx": 1, "start_ms": 2000, "end_ms": 4000, "text": "原句二", "speaker": "嘉宾乙",
             "margin": 0.85, "other_mass": 0.12, "p_graph": {"主播甲": 0.10, "嘉宾乙": 0.90}, "review": None},
        ],
    }
    (d / "speaker" / "single_vod_result.json").write_text(json.dumps(sv_doc, ensure_ascii=False), encoding="utf-8")
    doubts = [
        {"id": "d001", "cue_id": 1, "current": "原句一", "final_text": "候选改字一", "state": "UNRESOLVED",
         "reason_key": "近音", "readings": {"bcut": "原句一", "asr:mai": "候选改字一"}, "danmaku": ["弹幕提示"]},
    ]
    (d / "subs" / "doubts.json").write_text(json.dumps(doubts, ensure_ascii=False), encoding="utf-8")

    host_mp3 = tmp_path / "host_solo.mp3"
    host_mp3.write_bytes(b"host-mp3")
    guest_wav = tmp_path / "guest_solo.wav"
    guest_wav.write_bytes(b"RIFF-fake-wav")
    ffmpeg_calls: list[list[str]] = []

    def fake_run(cmd, *, check=False):
        ffmpeg_calls.append(list(cmd))
        assert check is True
        from pathlib import Path
        Path(cmd[-1]).write_bytes(b"transcoded-mp3")

    monkeypatch.setattr(page_tool.subprocess, "run", fake_run)
    out = tmp_path / "combo_page"
    page_tool.build(argparse.Namespace(
        out=str(out),
        clip=[f"{CID}={d}"],
        media=[],
        track=[f"主轨={host_mp3}", f"客轨={guest_wav}"],
        include_doubts=True,
        people="主播甲,嘉宾乙",
        package="combo-test",
        title="联合审校测试",
    ))

    assert len(ffmpeg_calls) == 1 and str(guest_wav) in ffmpeg_calls[0]
    assert (out / "tracks" / "t1.mp3").read_bytes() == b"host-mp3"
    assert (out / "tracks" / "t2.mp3").read_bytes() == b"transcoded-mp3"

    payload = json.loads((out / "cues.json").read_text(encoding="utf-8"))
    assert payload["mode"] == "combined"
    assert payload["tracks"] == [
        {"id": "mix", "label": "混音", "dir": "audio"},
        {"id": "t1", "label": "主轨", "src": "tracks/t1.mp3"},
        {"id": "t2", "label": "客轨", "src": "tracks/t2.mp3"},
    ]
    assert payload["cues"][0]["doubt_id"] == "d001"
    assert [c["text"] for c in payload["cues"][0]["candidates"]] == ["原句一", "候选改字一"]
    assert payload["cues"][0]["todo"] is True

    html_text = (out / "index.html").read_text(encoding="utf-8")
    assert 'data-mode="combined"' in html_text
    assert 'id="trackBar"' in html_text and "switchTrack" in html_text
    assert 'data-act="cand"' in html_text and 'id="fDoubt"' in html_text
    assert "autoplay" not in html_text.lower() and ".play(" not in html_text
    scripts = re.findall(r"<script>(.*?)</script>", html_text, flags=re.S)
    assert len(scripts) == 1
    monkeypatch.undo()
    if shutil.which("node") is None:
        pytest.skip("node binary not found in PATH")
    assert subprocess.run(["node", "--check"], input=scripts[0].encode("utf-8"), check=False).returncode == 0


def test_unified_template_is_single_source_of_truth():
    assert page_tool.TEMPLATE.name == "unified_review_page.html"
    assert page_tool.TEMPLATE.is_file()
    assert not (page_tool.TEMPLATE.parent / "speaker_review_page.html").exists()
