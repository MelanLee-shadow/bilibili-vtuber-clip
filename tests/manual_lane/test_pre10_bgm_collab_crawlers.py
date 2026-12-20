"""Regression tests for pre-1.0 fixes:
1. Crawler snapshot 0o644 permissions & `dynamics_feed.host_recent` fallback/merge;
2. `discover_guests` pre-estimation confusion matrix (TN chat gossip / solo singing vs TP announced / unannounced collab)
   and single-source-of-truth session sync + piecewise Step 3 solo/collab prompt;
3. `listen/obs` `【唱】` detection + off-screen BGM lyric verification (unmentioned omitted vs mentioned kept without pills,
   never poisoning `collab_guests`).
"""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from fakes import FakeCpa, FakeRemote, make_ctx
from src.autoslice.burned_subtitles import burn_rule
from src.autoslice.manual_lane import (
    bgm_lyrics,
    collab_guests,
    discover,
    discover_guests,
    dynamics_feed,
    speaker_v8 as sv,
    step3_materials,
    step4_speaker as s4,
    step5_burn,
    step6_title,
    subtitle_track as st,
    voice_kind,
)
from src.autoslice.manual_lane.adapters import Adapters
from src.autoslice.manual_lane.srt_text import parse_srt
from src.autoslice.manual_lane.state import SCHEMA as STATE_SCHEMA, ClipState
from src.autoslice.subtitle_rendering import _write_sapphire_ass_from_srt
from src.autoslice.manual_lane.subtitle_visual_ass import write_visual_ass_beside

H, G = sv.HOST, sv.GUEST_LABEL


def test_crawler_atomic_writes_produce_world_readable_0o644_snapshots_and_dynamics_feed_merges(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import scripts.crawl_psplive_roster as c_psp
    import scripts.crawl_streamer_dynamics as c_dyn
    import scripts.crawl_streamer_registry as c_reg

    p_dyn = tmp_path / "streamer_dynamics.json"
    p_reg = tmp_path / "streamer_registry.json"
    p_psp = tmp_path / "psplive_roster.json"

    snap_payload = {
        "schema_version": "vtuber-slice.streamer-dynamics.v1",
        "generated_at": "2026-11-23T06:00:00+00:00",
        "expires_at": "2026-11-25T06:00:00+00:00",
        "status": "fresh",
        "uid": 12345,
        "room_id": "22966160",
        "occurrence_policy": "THEME_HINT_NOT_CUE_OCCURRENCE_OR_MUTATION_AUTHORITY",
        "items": [
            {"dynamic_id": "1273000000000000001", "published_at": "2026-11-22T13:22:00+00:00", "text": "明天晚上八点的女大矿工见"},
        ],
    }
    c_dyn._atomic_write(p_dyn, json.dumps(snap_payload, ensure_ascii=False))
    c_reg._atomic_write(p_reg, "{}\n")
    c_psp._atomic_write(p_psp, "{}\n")

    for path in (p_dyn, p_reg, p_psp):
        assert stat.S_IMODE(path.stat().st_mode) == 0o644

    # 1) Live feed succeeds -> merges live + snapshot items without duplicates
    monkeypatch.setattr(dynamics_feed, "room_uid", lambda _room: 12345)
    monkeypatch.setattr(
        dynamics_feed,
        "recent",
        lambda _uid: [
            {"dynamic_id": "1273999999999999999", "published_at": "2026-11-23T15:00:00+00:00", "text": "下播啦晚安"},
            {"dynamic_id": "1273000000000000001", "published_at": "2026-11-22T13:22:00+00:00", "text": "明天晚上八点的女大矿工见"},
        ],
    )
    merged = dynamics_feed.host_recent("22966160", snapshot_path=str(p_dyn))
    assert [r["dynamic_id"] for r in merged] == ["1273999999999999999", "1273000000000000001"]

    # 2) Live feed hits HTTP 412 / risk control -> gracefully falls back to readable crawler snapshot
    def _fail_feed(_uid: int) -> list[dict[str, str]]:
        raise dynamics_feed.FeedError("HTTP 412 risk control")

    monkeypatch.setattr(dynamics_feed, "recent", _fail_feed)
    fallback = dynamics_feed.host_recent("22966160", snapshot_path=str(p_dyn))
    assert [r["text"] for r in fallback] == ["明天晚上八点的女大矿工见"]


def _write_seg_xml_and_vp(seg_dir: Path, title: str, comments: list[str], vp_counts: dict[str, int] | None = None) -> None:
    seg_dir.mkdir(parents=True, exist_ok=True)
    d_lines = "\n".join(f'  <d p="{i}.0,1,25,16777215,0,0,0,0">{c}</d>' for i, c in enumerate(comments, 1))
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>\n<i>\n'
        f'  <BililiveRecorderRecordInfo roomid="22966160" title="{title}" />\n'
        f"{d_lines}\n</i>\n"
    )
    (seg_dir / "danmaku.xml").write_text(xml, encoding="utf-8")
    if vp_counts is not None:
        preds = []
        idx = 0
        for spk, cnt in vp_counts.items():
            for _ in range(cnt):
                probs = {H: 0.05, "安晚awa": 0.05, "礼墨Sumi": 0.05}
                probs[spk] = 0.90
                preds.append({"id": f"u{idx}", "ok": True, "probs": probs})
                idx += 1
        (seg_dir / "voiceprint").mkdir(exist_ok=True)
        (seg_dir / "voiceprint/pred.json").write_text(json.dumps({"predictions": preds}, ensure_ascii=False), encoding="utf-8")


def test_discover_preestimation_confusion_matrix_and_piecewise_step3_prompt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(collab_guests, "streamers", lambda _ctx: {"安晚awa": ["安晚", "awa", "安晚awa"], "礼墨Sumi": ["礼墨", "lmsm", "礼墨Sumi"]})
    monkeypatch.setattr(collab_guests, "accounts", lambda: {"安晚awa": 1, "礼墨Sumi": 2})

    # Cell 1 (TN - 11-25 shape): solo stream with chat gossip about colleagues, weak voiceprint -> ZERO CPA calls, stays solo!
    t_tn = tmp_path / "tn_gossip"
    s1 = t_tn / "discover/2026-11-25/seg1"
    _write_seg_xml_and_vp(
        s1,
        "不可以骂李小妹的呀",
        ["安晚和礼墨昨天好好笑"] * 8 + ["awa没有嘉宾气质"] * 4,
        vp_counts={H: 40, "安晚awa": 1, "礼墨Sumi": 1},
    )
    asked_tn: list[str] = []
    sess_tn, note_tn = discover_guests.estimate_day_session(
        t_tn, "2026-11-25", [s1], Adapters(),
        dynamics_reader=lambda _u: ({H: [{"published_at": "2026-11-25T10:00:00+00:00", "text": "八点来八点来"}]}, []),
        judge_asker=lambda p: (asked_tn.append(p) or '{"in_call":[]}'),
    )
    assert asked_tn == []
    assert [g[0] for g in sess_tn.participants] == [H]
    assert note_tn["source"] == "channel_default"

    # Cell 2 (TP - 11-23 shape): announced collab (room title + peer dynamic lexical tie `矿工`) -> pre-confirmed in discover!
    t_tp1 = tmp_path / "tp_announced"
    s23 = t_tp1 / "discover/2026-11-23/seg1"
    _write_seg_xml_and_vp(
        s23,
        "？！女大矿工？！",
        ["awa电脑好了吗"] * 6 + ["礼墨在抢石头"] * 6,
        vp_counts={H: 20, "安晚awa": 8, "礼墨Sumi": 10},
    )
    dyn_23 = {
        H: [{"published_at": "2026-11-22T13:22:00+00:00", "text": "明天晚上八点的女大矿工见"}],
        "安晚awa": [{"published_at": "2026-11-23T15:33:00+00:00", "text": "矿工是对的但我要晕倒了"}],
    }
    ans_23 = {
        "in_call": [
            {"name": "安晚awa", "quotes": ["矿工是对的但我要晕倒了"]},
            {"name": "礼墨Sumi", "quotes": ["礼墨在抢石头"]},
        ],
        "not_in_call": [],
    }
    sess_tp1, note_tp1 = discover_guests.estimate_day_session(
        t_tp1, "2026-11-23", [s23], Adapters(),
        dynamics_reader=lambda _u: (dyn_23, []),
        judge_asker=lambda _p: json.dumps(ans_23, ensure_ascii=False),
    )
    assert [g[0] for g in sess_tp1.participants] == [H, "安晚awa", "礼墨Sumi"]
    assert note_tp1["source"] == "collab_guests"
    block_tp1 = sess_tp1.as_session_block()
    assert block_tp1.get("guest_evidence") is not None

    # Piecewise Step 3 prompt check:
    # - Solo session keeps exact `你为单人直播决定字幕。` prefix;
    # - Linked collab session switches opening line to `你为多人连线直播（在场参与者：…）决定字幕。` without contradictory solo header.
    solo_prompt = step3_materials.base_prompt([], [], {}, 10.0, {}, {"status": "OFF"}, {"leads": []}, session=sess_tn.as_session_block())
    collab_prompt = step3_materials.base_prompt([], [], {}, 10.0, {}, {"status": "OFF"}, {"leads": []}, session=block_tp1)
    assert "你为单人直播决定字幕。" in solo_prompt and "多人连线补充规则" not in solo_prompt
    assert "你为多人连线直播（在场参与者：李豆沙、安晚awa、礼墨Sumi）决定字幕。" in collab_prompt
    assert "你为单人直播决定字幕。" not in collab_prompt
    assert "多人连线补充规则" in collab_prompt

    # Cell 3 (Single-source-of-truth sync - 11-24 shape): when Step 4 later confirms a 2nd shared-mic guest (`安晚awa`),
    # `discover/<date>/session.json` and unstarted clip states on that day automatically sync!
    t_sync = tmp_path / "tp_sync"
    s24_a = t_sync / "discover/2026-11-24/seg1"
    s24_b = t_sync / "discover/2026-11-24/seg2"
    _write_seg_xml_and_vp(s24_a, "一个人的电影吗那很好了", ["礼墨声音好大"] * 6, vp_counts={H: 20, "礼墨Sumi": 12, "安晚awa": 6})
    _write_seg_xml_and_vp(s24_b, "三个人的电影吗那很好了", ["礼墨别闹"] * 6, vp_counts={H: 20, "礼墨Sumi": 10, "安晚awa": 5})

    sess_24, _ = discover_guests.estimate_day_session(
        t_sync, "2026-11-24", [s24_a, s24_b], Adapters(),
        dynamics_reader=lambda _u: ({}, []),
        judge_asker=lambda _p: json.dumps({"in_call": [{"name": "礼墨Sumi", "quotes": ["礼墨声音好大"]}], "not_in_call": []}, ensure_ascii=False),
    )
    assert [g[0] for g in sess_24.participants] == [H, "礼墨Sumi"]

    # Create an unstarted clip state initialized before 安晚awa was confirmed
    st_unstarted = ClipState(
        t_sync / "state/c_pending.json",
        {
            "schema": STATE_SCHEMA,
            "clip": {"cid": "c_pending", "recording_date": "2026-11-24"},
            "session": sess_24.as_session_block(),
            "steps": {"boundary": {"status": "DONE"}},
        },
    )
    st_unstarted.save()

    # Now simulate Step 4 confirming 安晚awa into `collab-guests-2026-11-24.json` via 2 clips' voice + peers
    cache_24 = t_sync / "knowledge/collab-guests-2026-11-24.json"
    rec_24 = json.loads(cache_24.read_text(encoding="utf-8"))
    rec_24["clips"] = {
        "c1": {"voice": {"礼墨Sumi": 12, "安晚awa": 7}, "subtitles": {}, "peers": {"BV1": {"title": "t", "names": ["安晚awa", "礼墨Sumi"]}}, "paths": []},
        "c2": {"voice": {"礼墨Sumi": 10, "安晚awa": 6}, "subtitles": {}, "peers": {"BV1": {"title": "t", "names": ["安晚awa", "礼墨Sumi"]}}, "paths": []},
    }
    cache_24.write_text(json.dumps(rec_24, ensure_ascii=False), encoding="utf-8")
    discover_guests.sync_day_session_file(t_sync, "2026-11-24")

    res_after, _ = discover.resolve_session(t_sync, "2026-11-24")
    assert [g[0] for g in res_after.participants] == [H, "礼墨Sumi", "安晚awa"]
    pending_ctx = discover.Ctx(
        state=st_unstarted,
        session=st_unstarted.data["session"],
        clip_dir=t_sync / "clips/c_pending",
        remote_dir="/r/c_pending",
        adapters=Adapters(),
    )
    discover_guests.sync_clip_session_before_step3(pending_ctx)
    reloaded = ClipState.load(st_unstarted.path)
    assert [g[0] for g in reloaded.data["session"]["participants"]] == [H, "礼墨Sumi", "安晚awa"]


def test_listen_obs_singing_and_offscreen_bgm_never_poison_collab_guests_or_emit_pills(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Part A: `listen/obs/*.json` carrying `【唱】` is recognized even when `playbook_step3` omits `audio:*` from `doubts.json`
    cdir_obs = tmp_path / "obs_case"
    (cdir_obs / "listen/obs").mkdir(parents=True)
    obs_doc = {
        "result": {
            "window": {"win": "AG1", "audio": [0.0, 20.0], "core": [0.5, 19.5], "tempo": 1.0},
            "record": {
                "status": "OK",
                "audio": [0.0, 20.0],
                "lines": [
                    {"start_s": 1.0, "text": "给你们听一段副歌"},
                    {"start_s": 5.0, "text": "【唱】早知道是这样像梦一场"},
                ],
            },
        }
    }
    (cdir_obs / "listen/obs/k1.json").write_text(json.dumps(obs_doc, ensure_ascii=False), encoding="utf-8")
    cues_obs = [
        {"start_s": 1.0, "end_s": 4.0, "text": "给你们听一段副歌"},
        {"start_s": 5.0, "end_s": 14.0, "text": "早知道是这样像梦一场"},
    ]
    assert voice_kind.step3_sung_or_video_cues(cdir_obs, cues_obs) == {2}

    # Part B: Full Step 4 -> Step 5 pipeline on a solo clip with:
    # - `subs/voices.json` passing `guests_heard` (`share=0.45, longest_run=6`);
    # - Danmaku gossiping about `安晚awa` (would confirm `安晚awa` if `_name_guests` ran with BGM singer chunks!);
    # - BGM singer scoring 8 chunks of `安晚awa` in `speaker/chunks-pred.json`;
    # - NO on-screen video player or synced-lyrics widget (`video_playing=False`);
    # Subcase B1: Unmentioned BGM -> BGM lyrics omitted from burned subtitles, `collab_guests` NOT called, NO pills!
    # Subcase B2: Host-mentioned song -> Song lyrics kept in GUEST colour, `other_voice_kind="played_media"`, NO pills, Step 6 `[播放声源]`!
    def fake_http_json(url: str) -> list[dict[str, str]]:
        assert "lrclib.net" in url
        return [{
            "trackName": "梦一场",
            "artistName": "那英",
            "plainLyrics": "[00:10.00] 我们都曾经寂寞而给对方承诺\n[00:15.00] 早知道是这样 像梦一场\n[00:22.00] 我才不会把爱都放在同一个地方",
        }]

    orig_offscreen = bgm_lyrics.resolve_offscreen_for_cues
    monkeypatch.setattr(
        bgm_lyrics,
        "resolve_offscreen_for_cues",
        lambda c, gt, at, **_kw: orig_offscreen(c, gt, at, http_json=fake_http_json),
    )

    for sub_name, host_intro, expect_omitted in (
        ("unmentioned_bgm", "今天这个地图怎么这么绕啊", True),
        ("mentioned_song", "这首歌的副歌真的超好听你们听", False),
    ):
        env_dir = tmp_path / sub_name
        # If `_name_guests` were called, FakeCpa([]) would fail or raise — proving 0 `collab-guests` CPA calls!
        ctx = make_ctx(env_dir, cpa=FakeCpa([]), remote=FakeRemote())
        ctx.session["participants"] = [[H]]
        cues = [
            {"start_s": 0.0, "end_s": 3.5, "text": host_intro},
            {"start_s": 4.0, "end_s": 9.0, "text": "早知道是这样像梦一场"},
            {"start_s": 9.2, "end_s": 14.5, "text": "我才不会把爱都放在同一个地方"},
            {"start_s": 15.0, "end_s": 18.0, "text": "我们继续往前走吧"},
        ]
        srt_text = st.format_blocks(cues, labels=False)
        st.write_track(ctx.clip_dir, cues, speakers=False)
        (ctx.clip_dir / "asr").mkdir(exist_ok=True)
        (ctx.clip_dir / "asr/bcut.srt").write_text(srt_text, encoding="utf-8")
        (ctx.clip_dir / "subs/voices.json").write_text(
            json.dumps({"others": True, "share": 0.48, "longest_run": 8, "basis": "test"}),
            encoding="utf-8",
        )
        (ctx.clip_dir / "danmaku").mkdir(exist_ok=True)
        (ctx.clip_dir / "danmaku/session.json").write_text(
            json.dumps({"rows": [{"t_s": float(i), "text": "安晚awa今天来吗"} for i in range(12)]}, ensure_ascii=False),
            encoding="utf-8",
        )
        units = [
            {"id": "u0", "s": 0, "e": 3500},
            *((
                {"id": f"ug{k}", "s": 4000 + k * 1200, "e": 5200 + k * 1200}
            ) for k in range(8)),
            {"id": "u9", "s": 15000, "e": 18000},
        ]
        preds = [
            {"id": "u0", "ok": True, "probs": {H: 0.96, "安晚awa": 0.04}},
            *(
                {"id": f"ug{k}", "ok": True, "probs": {H: 0.05, "安晚awa": 0.92, "礼墨Sumi": 0.03}}
                for k in range(8)
            ),
            {"id": "u9", "ok": True, "probs": {H: 0.95, "安晚awa": 0.05}},
        ]
        (ctx.clip_dir / "speaker").mkdir(exist_ok=True)
        (ctx.clip_dir / "speaker/chunks-units.json").write_text(json.dumps({"units": units}), encoding="utf-8")
        (ctx.clip_dir / "speaker/chunks-pred.json").write_text(json.dumps({"predictions": preds}), encoding="utf-8")

        monkeypatch.setattr(s4, "_v8_configured", lambda: True)
        monkeypatch.setattr(s4, "_inclip_after_fused", lambda _c, _fc, _cu, cand, *_a: (cand, {"enabled": True, "fallback": "test"}, ""))
        monkeypatch.setattr(
            s4.ov,
            "read_frames",
            lambda _ctx, _mode, reqs, **_kw: s4.ov.Readings(
                frames=[{"id": r["id"], "t": r["t"], "ok": True, "video_playing": False, "video_subtitle": ""} for r in reqs]
            ),
        )

        out = s4.step4_speaker(ctx)
        assert out.ok, (out.reason, out.note)
        # Never poisoned collab-guests or participants!
        assert [g[0] for g in ctx.session["participants"]] == [H]
        assert not (ctx.clip_dir.parent.parent / f"knowledge/collab-guests-{ctx.session['recording_date']}.json").exists()

        dec = json.loads((ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8"))
        assert dec["other_voice_kind"] == "played_media"
        rule = burn_rule(dec)
        assert voice_kind.is_played_media(ctx, rule) is True

        burned_path = step5_burn._burned_lines(ctx, rule=rule)
        burned_cues = parse_srt(burned_path.read_text(encoding="utf-8"))
        ass_path = env_dir / "final.ass"
        _write_sapphire_ass_from_srt(burned_path, ass_path)
        burn_ass = write_visual_ass_beside(ass_path, host_name=H, pill_badges=not voice_kind.is_played_media(ctx, rule))
        assert burn_ass is None  # NO nameplate pill badges in either case!

        if expect_omitted:
            assert [c["text"] for c in burned_cues] == [f"[{H}] {host_intro}", f"[{H}] 我们继续往前走吧"]
        else:
            assert [c["text"] for c in burned_cues] == [
                f"[{H}] {host_intro}",
                f"[{G}] 早知道是这样像梦一场",
                f"[{G}] 我才不会把爱都放在同一个地方",
                f"[{H}] 我们继续往前走吧",
            ]
            _, numbered, _ = step6_title.title_inputs(ctx, [H])
            assert "[播放声源] 早知道是这样像梦一场" in numbered
            assert "未具名嘉宾" not in numbered


def test_unified_observation_attachment_confusion_matrix_without_speech_rate_constants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify `evidence_attach.attach_observations` (shared by `playbook_step3.decisions` and `voice_kind`):
    1. Slow singing (>0.8s/char across 2 cues over 19s) is NOT truncated and slices `【唱】` onto both cues;
    2. Fast singing (3.0s for 10 chars) followed 0.5s later by an untranscribed human cue does NOT bleed into the human cue;
    3. Dropped song cue in `final.srt` does NOT jump 10s forward onto a remaining human cue;
    4. Multi-cue spoken line with homophone ASR mishearing on cue 2 extends via phonetic `sound_key` and slices cleanly.
    """
    from src.autoslice.manual_lane import evidence_attach, playbook_step3 as pb, references, work_context

    monkeypatch.setattr(work_context, "enabled", lambda: False)
    monkeypatch.setattr(references, "for_subtitles", lambda _ctx, _bcut: {"leads": [], "clues": [], "cpa": [], "line": ""})

    # Case 1 (Slow 19s chorus across 2 cues) + Case 2 (0.5s gap before untranscribed human cue 4)
    ctx_slow = make_ctx(tmp_path / "slow_and_fast", cpa=FakeCpa([]), remote=FakeRemote())
    (ctx_slow.clip_dir / "listen/obs").mkdir(parents=True, exist_ok=True)
    obs_slow = {
        "result": {
            "window": {"win": "AGslow", "audio": [0.0, 29.0], "core": [0.5, 28.5], "tempo": 1.0},
            "record": {
                "status": "OK",
                "win": "AGslow",
                "slug": "38m",
                "audio": [0.0, 29.0],
                "lines": [
                    {"start_s": 1.0, "text": "听一下这首慢歌"},
                    {"start_s": 5.0, "text": "【唱】早知道是这样像梦一场我才不会把爱都放在同一个地方"},
                ],
            },
        }
    }
    (ctx_slow.clip_dir / "listen/obs/slow.json").write_text(json.dumps(obs_slow, ensure_ascii=False), encoding="utf-8")
    bcut_slow = [
        {"id": 1, "start_s": 1.0, "end_s": 3.8, "text": "听一下这首慢歌"},
        {"id": 2, "start_s": 5.0, "end_s": 14.0, "text": "早知道是这样像梦一场"},
        {"id": 3, "start_s": 14.5, "end_s": 24.0, "text": "我才不会把爱都放在同一个地方"},
        {"id": 4, "start_s": 24.5, "end_s": 27.5, "text": "这句真人说话间隔仅半秒"},
    ]
    agent = pb._Agent(ctx_slow, bcut_slow, bcut_slow, {"start_ms": 0}, 29.0)
    agent.trace["events"].append({"event": "cpa_result", "call_id": "agent-001"})
    ans_slow = [
        {"id": f"d{c['id']:03d}", "state": "KEEP", "final_text": c["text"], "drop": False,
         "confidence": "高", "affects_meaning": False, "reason": "ok"}
        for c in bcut_slow
    ]
    _rows, doubts_slow = agent.decisions(ans_slow)
    assert doubts_slow[0]["readings"]["audio:38m@AGslow"] == "听一下这首慢歌"
    assert "【唱】" in doubts_slow[1]["readings"]["audio:38m@AGslow"]
    assert "【唱】" in doubts_slow[2]["readings"]["audio:38m@AGslow"]
    assert "audio:38m@AGslow" not in doubts_slow[3]["readings"]
    assert voice_kind.step3_sung_or_video_cues(ctx_slow.clip_dir, bcut_slow) == {2, 3}

    # Case 2b: Fast 3.0s 10-char singing followed 0.5s later by untranscribed human talk (breaks any 0.75s/char heuristic!)
    cdir_fast = tmp_path / "fast_no_bleed"
    (cdir_fast / "listen/obs").mkdir(parents=True)
    obs_fast = {
        "result": {
            "window": {"win": "AGfast", "audio": [0.0, 20.0], "core": [0.5, 19.5], "tempo": 1.0},
            "record": {
                "status": "OK",
                "win": "AGfast",
                "slug": "38m",
                "audio": [0.0, 20.0],
                "lines": [{"start_s": 5.0, "text": "【唱】早知道是这样像梦一场"}],
            },
        }
    }
    (cdir_fast / "listen/obs/fast.json").write_text(json.dumps(obs_fast, ensure_ascii=False), encoding="utf-8")
    cues_fast = [
        {"id": 1, "start_s": 5.0, "end_s": 8.0, "text": "早知道是这样像梦一场"},
        {"id": 2, "start_s": 8.5, "end_s": 11.5, "text": "那我们继续看下一个地图"},
    ]
    att_fast = evidence_attach.attach_observations(cues_fast, evidence_attach.load_clip_observations(cdir_fast))
    assert set(att_fast) == {1}
    assert voice_kind.step3_sung_or_video_cues(cdir_fast, cues_fast) == {1}

    # Case 3: Song cue was already dropped from `final.srt`; only intro (1-4s) and later talk (15-19s) remain
    cues_dropped_song = [
        {"start_s": 1.0, "end_s": 4.0, "text": "今天天气真不错"},
        {"start_s": 15.0, "end_s": 19.0, "text": "那我们继续看下一个地图"},
    ]
    assert voice_kind.step3_sung_or_video_cues(cdir_fast, cues_dropped_song) == set()

    # Case 4: Multi-cue spoken line where cue 2 has ASR homophone mishearing ("里都杀" vs "李豆沙")
    obs_homophone: list[evidence_attach.ObservationWindow] = [{
        "source": "audio:38m@AGh",
        "audio": (0.0, 12.0),
        "tempo": 1.0,
        "lines": [{"start_s": 2.0, "text": "今天晚上和李豆沙一起打游戏"}],
    }]
    cues_homophone = [
        {"id": 10, "start_s": 2.0, "end_s": 3.5, "text": "今天晚上和"},
        {"id": 11, "start_s": 3.6, "end_s": 5.8, "text": "里都杀一起打游戏"},
        {"id": 12, "start_s": 6.3, "end_s": 8.5, "text": "完全无关的下一句话"},
    ]
    att_h = evidence_attach.attach_observations(cues_homophone, obs_homophone)
    assert set(att_h) == {10, 11}
    assert "李豆沙" in att_h[11]["audio:38m@AGh"]
