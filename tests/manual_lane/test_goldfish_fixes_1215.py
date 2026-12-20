"""Regression tests for cold-start multi-channel production findings:
1. Post-lone-join cue index shift in `burned_subtitles.burned_selection` & partial BGM lyric overlap in `bgm_lyrics`;
2. Live2D chat-sidebar popup placement in `reply_layout.position` (left-sidebar and right-sidebar geometries);
3. Dynamic host-shared free-ASR cooldown/serial lock, CapCut-first external dedupe CLI, and Step 8 FMR witness snapshot;
4. `.uuid` fontconfig cache ignored in private and OSS `.gitignore`.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

from fakes import FakeRemote, make_ctx
from scripts import check_external_duplicate_clips as dedup_cli, free_asr_client as fac
from src.autoslice import burned_subtitles
from src.autoslice.manual_lane import bgm_lyrics, fmr_witness_reuse, reply_cards, reply_layout, reply_popup_ass, step_cut


def test_burned_selection_omits_and_shortens_after_step4_lone_char_join_shifts_indices():
    """When Step 4 drops lone-char fillers, speaker.srt has fewer cues than decision.json; matching stays aligned."""
    decision = {
        "mode": "other_voices_video",
        "video_subtitled": True,
        "cues": [
            {"start_ms": 0, "end_ms": 2000, "speaker": "主播甲", "watch_display": "host", "watch_original_text": "开场说明"},
            {"start_ms": 55030, "end_ms": 55680, "speaker": "主播甲", "watch_display": "host", "watch_original_text": "嗯嗯。"},
            {"start_ms": 79840, "end_ms": 84280, "speaker": "主播甲", "watch_display": "host",
             "watch_original_text": "今天这个练习题目大家选第几组？ 的角落",
             "burned_from": "今天这个练习题目大家选第几组？ 的角落", "burned_text": "今天这个练习题目大家选第几组？"},
            {"start_ms": 168390, "end_ms": 173610, "speaker": "主播甲", "watch_display": "omit",
             "watch_original_text": "穿过云层，看见远处明亮的灯火"},
            {"start_ms": 175100, "end_ms": 179660, "speaker": "主播甲", "watch_display": "host",
             "watch_original_text": "后续还会再发一次汇总说明"},
        ],
    }
    rule = burned_subtitles.burn_rule(decision)
    speaker_cues = [
        {"id": 1, "start_s": 0.0, "end_s": 2.0, "text": "[主播甲] 开场说明"},
        {"id": 2, "start_s": 79.84, "end_s": 84.28, "text": "[主播甲] 今天这个练习题目大家选第几组？ 的角落"},
        {"id": 3, "start_s": 168.39, "end_s": 173.61, "text": "[主播甲] 穿过云层，看见远处明亮的灯火"},
        {"id": 4, "start_s": 175.10, "end_s": 179.66, "text": "[主播甲] 后续还会再发一次汇总说明"},
    ]
    kept = burned_subtitles.burned_selection(speaker_cues, rule, host="主播甲", guest="嘉宾")
    assert [c["text"] for c in kept] == [
        "[主播甲] 开场说明",
        "[主播甲] 今天这个练习题目大家选第几组？",
        "[主播甲] 后续还会再发一次汇总说明",
    ]


def test_bgm_lyrics_refuses_fast_path_when_host_speech_has_glued_lyric_fragment(tmp_path):
    """Mixed host+lyric cues (<80% full-line match) must NOT skip speaker-video adjudication."""
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=None)
    screen_frames = [{"id": "s0", "t": 10.0, "ok": True, "video_playing": True, "synced_lyrics": True,
                      "has_burned_subtitles": True, "video_subtitle": "每当微风吹过山坡安静的角落"}]
    cue_frames = [
        {"id": "c0-0", "t": 81.0, "ok": True, "video_playing": True, "synced_lyrics": True,
         "has_burned_subtitles": True, "video_subtitle": "每当微风吹过山坡安静的角落"},
        {"id": "c1-0", "t": 160.0, "ok": True, "video_playing": True, "synced_lyrics": True,
         "has_burned_subtitles": True, "video_subtitle": "只管去追逐天边那一束"},
    ]
    assert bgm_lyrics.has_partial_lyric_overlap("今天这个练习题目大家选第几组？ 的角落", 79.84, 84.28, cue_frames)
    assert bgm_lyrics.has_partial_lyric_overlap("追逐天边那一束 可以吗？", 158.78, 163.04, cue_frames)
    assert not bgm_lyrics.has_partial_lyric_overlap("今天分享的整理方法挺实用的", 1.92, 4.56, cue_frames)

    video = SimpleNamespace(
        screen=SimpleNamespace(frames=screen_frames),
        cue=SimpleNamespace(frames=cue_frames),
        screen_only=True,
    )
    final_cues = [
        {"id": 1, "start_s": 79.84, "end_s": 84.28, "text": "今天这个练习题目大家选第几组？ 的角落"},
        {"id": 2, "start_s": 158.78, "end_s": 163.04, "text": "追逐天边那一束 可以吗？"},
    ]
    fused = [{"speaker": "嘉宾", "units": 0}, {"speaker": "嘉宾", "units": 0}]
    got = bgm_lyrics.try_fast_omit_synced_lyrics(
        ctx, fused, [0, 1], final_cues, video, [], [],
        plain_fn=lambda s: s, already_on_screen_fn=lambda *_a: [], apply_watch_display_fn=lambda *_a: None,
    )
    assert got is None


def test_left_and_right_sidebar_layouts_place_reply_cards_without_covering_face_or_sc():
    left_sidebar_zones = {
        "chat_roi": [0.108, 0.257, 0.36, 0.886],
        "person_rois": [[0.255, 0.0, 0.824, 0.922]],
        "popup_rois": [[0.108, 0.178, 0.373, 0.458], [0.786, 0.174, 1.0, 0.708]],
        "ignore_rois": [[0.0, 0.0, 0.039, 0.051], [0.008, 0.026, 0.115, 0.173], [0.0, 0.961, 0.188, 1.0]],
    }
    left_pos = reply_layout.position(left_sidebar_zones)
    assert left_pos is not None and left_pos["side"] == "left"
    px0, py0, px1, py1 = left_pos["box"]
    assert px0 >= 0.108 - 1e-6 and px1 <= 0.36 + 1e-6 and py0 >= 0.183 - 1e-6 and py1 <= 0.61 + 1e-6
    font = str(Path(__file__).resolve().parents[2] / "assets/manual_lane/fonts/SourceHanSansSC-Heavy.otf")
    base_ass = (
        "[Script Info]\nPlayResX: 1920\nPlayResY: 1080\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize\nStyle: LDS,Sans,56\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:43.97,0:00:46.01,LDS,,0,0,0,,测试清单一点开就排在第一页\n"
    )
    rendered_left = reply_popup_ass.append_popups(base_ass, [{
        "start_ms": 43970, "end_ms": 47970, "type": "danmaku",
        "text": "我整理的那个测试清单一点开就排在第一页", **left_pos,
    }], font)
    assert ",ReplyPopup," in rendered_left

    right_sidebar_zones = {
        "chat_roi": [0.69, 0.102, 0.926, 0.835],
        "person_rois": [[0.141, 0.0, 0.721, 1.0], [0.671, 0.269, 0.974, 1.0]],
        "popup_rois": [],
        "sc_roi": [0.69, 0.105, 0.857, 0.179],
        "ignore_rois": [[0.897, 0.006, 1.0, 0.09], [0.887, 0.038, 0.937, 0.088], [0.879, 0.003, 1.0, 0.092]],
    }
    right_pos = reply_layout.position(right_sidebar_zones)
    assert right_pos is not None and right_pos["side"] == "right"
    assert not reply_layout._overlap(right_pos["box"], right_sidebar_zones["sc_roi"])
    rendered_right = reply_popup_ass.append_popups(base_ass, [{
        "start_ms": 61240, "end_ms": 65240, "type": "danmaku",
        "text": "主要是平时桌面的工具都摆不下", **right_pos,
    }], font)
    assert ",ReplyPopup," in rendered_right


def test_dynamic_cooldown_dir_capcut_first_dedupe_and_witness_snapshot(tmp_path, monkeypatch):
    shared_pace = tmp_path / "host-pace"
    monkeypatch.setenv("FREE_ASR_COOLDOWN_DIR", str(shared_pace))
    assert fac._cooldown_file("bcut") == shared_pace / "free-asr-bcut-cooldown.json"
    assert fac._cooldown_file("jianying") == shared_pace / "free-asr-jianying-cooldown.json"

    called = []
    monkeypatch.setitem(fac.PROVIDERS, "jianying", lambda *_a, **_k: called.append("jianying") or {"utterances": []})
    monkeypatch.setitem(fac.PROVIDERS, "bcut", lambda *_a, **_k: called.append("bcut") or {"utterances": []})
    res = fac.transcribe(b"mp3", "jianying,bcut")
    assert called == ["jianying"] and res["provider"] == "jianying"

    scripts_seen = []

    def on_script(name, body, _remote):
        scripts_seen.append((name, body))
        if name == "s0-dedupe":
            _remote.files["/r/clip/dedup/result.json"] = json.dumps({
                "schema_version": "external-duplicate-check.v2", "candidate_id": "clip", "complete": True,
                "decision": "NONE_FOUND", "block_upload": False, "videos": [],
                "overlap": {"verdict": "NONE_FOUND", "largest": None, "undetermined": []},
            }).encode("utf-8")
        from src.autoslice.manual_lane.adapters import RemoteResult
        return RemoteResult(0, "", "")

    ctx = make_ctx(tmp_path / "dedup-ctx", remote=FakeRemote(on_script=on_script), cpa=None)
    ctx.state.data["clip"].update({"start_ms": 0, "end_ms": 10000, "source_name": "10000001_20261024-20-00-00.flv"})
    bcut_dir = ctx.clip_dir.parent.parent / "discover" / ctx.session["recording_date"] / "10000001_20261024-20-00-00"
    bcut_dir.mkdir(parents=True, exist_ok=True)
    (bcut_dir / "bcut.srt").write_text("1\n00:00:01,000 --> 00:00:03,000\n测试台词\n", encoding="utf-8")
    monkeypatch.setenv("AUTOSLICE_DEDUPE_NO_AUDIO_ASR", "1")
    out = step_cut.step0_dedupe(ctx)
    assert out.ok
    s0_body = next(b for n, b in scripts_seen if n == "s0-dedupe")
    assert "--no-audio-asr" in s0_body and "FREE_ASR_COOLDOWN_DIR=" in s0_body

    pkg_dir = tmp_path / "fmr-pkg"
    (pkg_dir / "evidence").mkdir(parents=True)
    (pkg_dir / "clip.subtitle-audio-bcut.raw.json").write_bytes(b'{"utterances":[]}')
    (pkg_dir / "clip.subtitle-audio.bcut.raw.json").write_bytes(b'{"utterances":[]}')
    (pkg_dir / "evidence/jianying.raw.json").write_bytes(b'{"utterances":[]}')
    (pkg_dir / "evidence/jianying.video.sha256").write_text("sha256:abc", encoding="utf-8")
    snap = fmr_witness_reuse.snapshot_witness_files(pkg_dir)
    shutil.rmtree(pkg_dir)
    pkg_dir.mkdir()
    fmr_witness_reuse.restore_witness_files(pkg_dir, snap)
    assert (pkg_dir / "clip.subtitle-audio-bcut.raw.json").is_file()
    assert (pkg_dir / "clip.subtitle-audio.bcut.raw.json").is_file()
    assert (pkg_dir / "evidence/jianying.raw.json").is_file()


def test_gitignore_ignores_fontconfig_uuid_files():
    root = Path(__file__).resolve().parents[2]
    # The export installs the template at the root and omits the private template directory.
    paths = [".gitignore"]
    if (root / "docs/oss").is_dir():
        paths.append("docs/oss/.gitignore")
    for rel in paths:
        lines = {ln.strip() for ln in (root / rel).read_text(encoding="utf-8").splitlines()}
        assert ".uuid" in lines, f"{rel} missing .uuid"
    assert dedup_cli is not None and reply_cards is not None


def test_reply_cards_survive_trim_centisecond_rounding_and_ocr_sender_variants(tmp_path):
    clip = tmp_path / "clip"
    (clip / "subs").mkdir(parents=True)
    (clip / "danmaku").mkdir(parents=True)
    zones = {
        "chat_roi": [0.108, 0.257, 0.36, 0.886],
        "person_rois": [[0.255, 0.0, 0.824, 0.922]],
        "popup_rois": [[0.108, 0.178, 0.373, 0.458]],
        "ignore_rois": [[0.008, 0.026, 0.115, 0.173]],
    }
    (clip / "subs/screen_layout.json").write_text(json.dumps({"available": True, "zones": zones}), encoding="utf-8")
    # Case 1: trim rebased lines.json to 41.66s and reply_links.json to 41.67s (10ms rounding drift)
    # Case 2: OCR split one screen comment across simplified/traditional sender variants
    (clip / "danmaku/lines.json").write_text(json.dumps([
        {"t_s": 41.66, "text": "我整理的那个测试清单一点开就排在第一页"},
        {"t_s": 40.7, "end_t_s": 51.2, "text": "还没到截止日还没交", "clock": "screen", "source": "screen_ocr", "sender": "测试员甲"},
        {"t_s": 52.7, "end_t_s": 58.7, "text": "还没到截止日还没交", "clock": "screen", "source": "screen_ocr", "sender": "測試員甲"},
    ], ensure_ascii=False), encoding="utf-8")
    (clip / "subs/reply_links.json").write_text(json.dumps([
        {"t_s": 41.67, "text": "我整理的那个测试清单一点开就排在第一页", "spoken": "测试清单一点开就排在第一页", "start_s": 43.97, "end_s": 46.01},
    ], ensure_ascii=False), encoding="utf-8")
    cues = [
        {"start_s": 43.97, "end_s": 46.01, "text": "测试清单一点开就排在第一页"},
        {"start_s": 55.03, "end_s": 57.13, "text": "还没到截止日还没交"},
    ]
    cards = reply_cards.plan(clip, cues)
    assert [c["text"] for c in cards] == ["我整理的那个测试清单一点开就排在第一页", "还没到截止日还没交"]


def test_stage_package_fmr_passes_shared_free_asr_state_dir(monkeypatch):
    from src.autoslice.manual_lane import layout as layout_mod, stage_package

    captured = {}

    def fake_run(cmd, **kw):
        captured["env"] = kw.get("env") or {}
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(stage_package.subprocess, "run", fake_run)
    stage_package._fmr("--help")
    want = layout_mod.layout().free_asr_state_dir
    assert captured["env"]["FREE_ASR_COOLDOWN_DIR"] == want
    assert captured["env"]["FREE_ASR_SERIAL_LOCK_DIR"] == want


def test_skirt_and_sleeve_edge_overlap_allowed_without_chat_roi_or_exiling_to_far_corner():
    # 1. No on-screen chat_roi (native XML stream): wide skirt/hair flare [0.21..0.79] clips left popup [0.03..0.28] to 0.17 clear,
    #    but overlapping the outer skirt/sleeve margin places the card cleanly without touching head/torso core [0.314..0.686].
    xml_only_zones = {
        "chat_roi": None,
        "person_rois": [[0.21, 0.02, 0.79, 1.0]],
        "popup_rois": [[0.03, 0.16, 0.28, 0.58]],
        "ignore_rois": [],
    }
    p_xml = reply_layout.position(xml_only_zones)
    assert p_xml is not None and p_xml["side"] == "left"
    assert p_xml["box"][2] <= 0.28 + 1e-6 and p_xml["box"][2] < 0.31  # never reaches head/face core

    # 2. Medium-width avatar (pw=0.38 < 0.45) next to left chat_roi:
    med_avatar = {
        "chat_roi": [0.04, 0.18, 0.26, 0.85],
        "person_rois": [[0.21, 0.05, 0.59, 0.98]],
        "popup_rois": [[0.04, 0.18, 0.26, 0.58]],
        "ignore_rois": [],
    }
    p_med = reply_layout.position(med_avatar)
    assert p_med is not None and p_med["side"] == "left"

    # 3. Left chat_roi clipped 3% by skirt edge beats exiling the card to a far-right non-chat corner:
    two_side = {
        "chat_roi": [0.04, 0.20, 0.26, 0.85],
        "person_rois": [[0.22, 0.02, 0.75, 1.0]],
        "popup_rois": [[0.04, 0.20, 0.26, 0.58], [0.76, 0.05, 0.97, 0.35]],
        "ignore_rois": [],
    }
    p_near_chat = reply_layout.position(two_side)
    assert p_near_chat is not None and p_near_chat["side"] == "left"
