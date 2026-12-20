"""End-to-end verification of `live_person` vs `played_media` across Steps 3, 4, 5, 6, and trim/revise."""

from __future__ import annotations

import json

from fakes import FakeCpa, FakeRemote, make_ctx

from src.autoslice.burned_subtitles import burn_rule, burned_selection
from src.autoslice.manual_lane import game_sound as gs, speaker_v8, step4_speaker, step6_title, voice_kind
from src.autoslice.subtitle_rendering import _write_sapphire_ass_from_srt
from src.autoslice.manual_lane.subtitle_visual_ass import write_visual_ass_beside

H, G = speaker_v8.HOST, speaker_v8.GUEST_LABEL


def test_foreground_mentioned_played_song_keeps_subtitle_in_guest_colour_without_pills_and_labels_media_in_step6(tmp_path, monkeypatch):
    """维护者 920110 case: '好，放给你们听 -> Let it go, let it go -> 好听吧' with NO video player on screen."""
    verdicts = gs.decide(
        [{"start_s": 12.5, "end_s": 16.0, "text": "Let it go, let it go"}],
        [{"win": "GS001", "core": [12.5, 16.0], "audio": [11.5, 17.0], "cue_ids": [1], "text": "Let it go, let it go"}],
        [
            {"win": "GS001", "slug": "38m", "status": "OK", "lines": [{"source": "video", "start_s": 1.0, "text": "Let it go, let it go"}]},
            {"win": "GS001", "slug": "38m-again", "status": "OK", "lines": [{"source": "video", "start_s": 1.0, "text": "Let it go, let it go"}]},
        ],
        ["38m", "38m-again"],
    )
    assert verdicts[0]["removed"] == [] and verdicts[0]["video"] == [0, 2]

    cpa = FakeCpa([
        json.dumps([
            {"n": 1, "speaker": H, "evidence": "语境", "quote": "", "host_part": "", "caption_scope": "", "reason": "主播介绍放歌"},
            {"n": 2, "speaker": G, "evidence": "声音", "quote": "", "host_part": "", "caption_scope": "", "reason": "主播放给大家听的英文歌"},
            {"n": 3, "speaker": H, "evidence": "语境", "quote": "", "host_part": "", "caption_scope": "", "reason": "主播点评好听"},
        ], ensure_ascii=False)
    ])
    ctx = make_ctx(tmp_path, cpa=cpa, remote=FakeRemote())
    ctx.session["participants"] = [[H]]
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(
        "1\n00:00:10,000 --> 00:00:12,000\n好，放给你们听\n\n"
        "2\n00:00:12,500 --> 00:00:16,000\nLet it go, let it go\n\n"
        "3\n00:00:20,000 --> 00:00:22,000\n好听吧\n",
        encoding="utf-8",
    )
    (ctx.clip_dir / "subs/game_sound.json").write_text(
        json.dumps([{**verdicts[0], "cue": 2}], ensure_ascii=False),
        encoding="utf-8",
    )

    monkeypatch.setattr(step4_speaker, "_v8_configured", lambda: True)
    monkeypatch.setattr(
        step4_speaker,
        "_v8_predictions",
        lambda _ctx: (
            [{"id": "u1", "s": 10000, "e": 12000}, {"id": "u2", "s": 12500, "e": 16000}, {"id": "u3", "s": 20000, "e": 22000}],
            {"u1": {"ok": True, "probs": {H: 0.96, "安晚awa": 0.04}}, "u2": {"ok": True, "probs": {H: 0.04, "安晚awa": 0.96}}, "u3": {"ok": True, "probs": {H: 0.95, "安晚awa": 0.05}}},
            "chunks",
        ),
    )
    monkeypatch.setattr(
        step4_speaker.ov,
        "read_frames",
        lambda _ctx, mode, reqs, **_kw: step4_speaker.ov.Readings(
            frames=[{"id": r["id"], "t": r["t"], "ok": True, "video_playing": False, "video_subtitle": ""} for r in reqs]
        ),
    )

    out = step4_speaker.step4_speaker(ctx)
    assert out.ok, out
    spk_srt = (ctx.clip_dir / "speaker/speaker.srt").read_text(encoding="utf-8")
    assert f"[{G}] Let it go, let it go" in spk_srt
    dec = json.loads((ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8"))
    assert dec["other_voice_kind"] == "played_media"
    assert voice_kind.is_played_media(ctx) is True

    rule = burn_rule(dec)
    from src.autoslice.manual_lane.srt_text import parse_srt
    burned = burned_selection(parse_srt(spk_srt), rule, host=H, guest=G)
    assert [b["text"] for b in burned] == [f"[{H}] 好，放给你们听", f"[{G}] Let it go, let it go", f"[{H}] 好听吧"]

    ass_path = tmp_path / "final.ass"
    _write_sapphire_ass_from_srt(ctx.clip_dir / "speaker/speaker.srt", ass_path)
    ass_text = ass_path.read_text(encoding="utf-8")
    assert ",GUEST," in ass_text and "Let it go, let it go" in ass_text
    assert write_visual_ass_beside(ass_path, host_name=H, pill_badges=not voice_kind.is_played_media(ctx, rule)) is None

    track, numbered, _ = step6_title.title_inputs(ctx, [H])
    assert "[播放声源] Let it go, let it go" in numbered
    assert "未具名嘉宾" not in numbered
    assert step6_title.unnamed_guests(ctx, track) is False
    note = step6_title._speaker_note(
        track, [H],
        anonymous=step6_title.unnamed_guests(ctx, track),
        played_media=voice_kind.solo_played_media_for_title(ctx, track),
    )
    assert "[播放声源]" in note and "不是连线嘉宾" in note

    orig_cid = ctx.state.data["clip"]["cid"]
    trim_ctx = make_ctx(tmp_path / "trim_env", cpa=FakeCpa([]), remote=FakeRemote())
    trim_ctx.session["participants"] = [[H]]
    trim_cid = f"{orig_cid}_trim"
    trim_ctx.state.data["clip"]["cid"] = trim_cid
    trim_ctx.clip_dir = ctx.clip_dir.parent / trim_cid
    (trim_ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (trim_ctx.clip_dir / "subs/final.srt").write_text((ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8"), encoding="utf-8")
    (trim_ctx.clip_dir / "subs/import_speakers.json").write_text(json.dumps([H, G, H]), encoding="utf-8")
    trim_ctx.state.data["imported"] = {"source": "trim", "from": str(ctx.clip_dir / "trim/push"), "authority": "trim", "files": {}, "at": "now"}
    imp_out = step4_speaker.step4_speaker(trim_ctx)
    assert imp_out.ok
    trim_dec = json.loads((trim_ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8"))
    assert trim_dec["other_voice_kind"] == "played_media"
    assert voice_kind.is_played_media(trim_ctx) is True


def test_unannounced_guests_heard_distinguishes_live_phone_call_from_offscreen_played_song_without_extra_cpa(tmp_path):
    """In `guests_heard_v8` (solo session, no video on screen, >8s of non-host voice, ZERO extra CPA calls):
    - Live two-way phone call (no Step-3 `【唱】`/`video`) -> `None` written to decision.json (`live_person`) -> pills ON + `[未具名嘉宾]`;
    - Off-screen played song retained by Step 3 (`【唱】` in doubts.json) -> `played_media` -> subtitles KEPT in GUEST colour, pills OFF + `[播放声源]`.
    """
    for expected_kind, lines_text, is_song in (
        ("live_person", ("喂，你那边听得到我说话吗？", "听得到啊，你今天怎么还没睡？", "我在直播呢，跟观众打个招呼吧！"), False),
        ("played_media", ("给你们放一段我最喜欢的副歌啊", "君の知らない物語、あの日見た空", "是不是前奏一响就起鸡皮疙瘩了？"), True),
    ):
        sub = tmp_path / expected_kind
        ctx = make_ctx(sub, cpa=FakeCpa([]), remote=FakeRemote())
        ctx.session["participants"] = [[H]]
        (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
        if is_song:
            (ctx.clip_dir / "subs/doubts.json").write_text(
                json.dumps([{"id": "d002", "drop": False, "final_text": lines_text[1],
                             "readings": {"audio:38m": f"【唱】{lines_text[1]}"}}], ensure_ascii=False),
                encoding="utf-8",
            )
        cues = [
            {"start_s": 0.0, "end_s": 4.0, "text": lines_text[0]},
            {"start_s": 4.5, "end_s": 14.5, "text": lines_text[1]},
            {"start_s": 15.0, "end_s": 19.0, "text": lines_text[2]},
        ]
        decided = [
            {"start_ms": 0, "end_ms": 4000, "speaker": H},
            {"start_ms": 4500, "end_ms": 14500, "speaker": G},
            {"start_ms": 15000, "end_ms": 19000, "speaker": H},
        ]
        stored_kind = voice_kind.decide_step4_kind(ctx, "guests_heard_v8", cues, decided)
        assert stored_kind == ("played_media" if is_song else None)
        (ctx.clip_dir / "speaker").mkdir(parents=True, exist_ok=True)
        (ctx.clip_dir / "subs/final.srt").write_text(
            f"1\n00:00:00,000 --> 00:00:04,000\n{lines_text[0]}\n\n"
            f"2\n00:00:04,500 --> 00:00:14,500\n{lines_text[1]}\n\n"
            f"3\n00:00:15,000 --> 00:00:19,000\n{lines_text[2]}\n",
            encoding="utf-8",
        )
        (ctx.clip_dir / "speaker/speaker.srt").write_text(
            f"1\n00:00:00,000 --> 00:00:04,000\n[{H}] {lines_text[0]}\n\n"
            f"2\n00:00:04,500 --> 00:00:14,500\n[{G}] {lines_text[1]}\n\n"
            f"3\n00:00:15,000 --> 00:00:19,000\n[{H}] {lines_text[2]}\n",
            encoding="utf-8",
        )
        dec_doc = {"mode": "guests_heard_v8", **({"other_voice_kind": stored_kind} if stored_kind else {})}
        (ctx.clip_dir / "speaker/decision.json").write_text(json.dumps(dec_doc), encoding="utf-8")
        assert voice_kind.clip_other_voice_kind(ctx) == expected_kind
        ass_path = sub / "final.ass"
        _write_sapphire_ass_from_srt(ctx.clip_dir / "speaker/speaker.srt", ass_path)
        burn_ass = write_visual_ass_beside(ass_path, host_name=H, pill_badges=not voice_kind.is_played_media(ctx))
        _, numbered, _ = step6_title.title_inputs(ctx, [H])
        assert lines_text[1] in numbered
        if expected_kind == "live_person":
            assert burn_ass is not None and ",PillText," in burn_ass.read_text(encoding="utf-8")
            assert f"[未具名嘉宾] {lines_text[1]}" in numbered
        else:
            assert burn_ass is None and ",GUEST," in ass_path.read_text(encoding="utf-8")
            assert f"[播放声源] {lines_text[1]}" in numbered
