"""The burned lines have one definition (burned_subtitles): step 5 burns by it, and finished-media check A3 expects the
burned ASS from it.  semantictalk_1542160_1710440_12021330_m: a watched video with its own subtitles, its
lines left out of the burn as the rule says, and A3 rebuilt the ASS from all of speaker.srt and failed.  Cue text is
synthetic."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from fakes import SESSION, FakeCpa, FakeRemote, make_ctx
from src.autoslice import subtitle_rendering
from src.autoslice.burned_subtitles import burned_selection
from src.autoslice.manual_lane import step5_burn
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.srt_text import parse_srt
from src.autoslice.review_package_ass_audit import GUEST_SPEAKER, HOST_SPEAKER, audit_review_package_ass
from scripts.audit_review_package import DEFAULT_MAX_VISUAL_LINE_CHARS

H, G = HOST_SPEAKER, GUEST_SPEAKER
SPEAKER = [(0, 1800, H, "今天先看一个视频"), (2000, 3900, G, "视频里的人在说话"), (4000, 6500, H, "那当然是大熊猫可爱啊，真的是。"),
           (6600, 8000, G, "视频又说了一句"), (8100, 9900, H, "我一点都不羡慕"), (10000, 12000, H, "要不嗑一下吧")]
DECISION = {"video_subtitled": True, "cues": [{"burned_from": "那当然是大熊猫可爱啊，真的是。", "burned_text": "那当然是大熊猫可爱啊，"}]}


def _ms(ms: int) -> str:
    return f"00:00:{ms // 1000:02d},{ms % 1000:03d}"


def _srt(rows) -> str:
    return "\n".join(f"{i}\n{_ms(a)} --> {_ms(b)}\n{t}\n" for i, (a, b, t) in enumerate(rows, 1))


def _package(tmp_path: Path, burned_rows, *, rendered_rows=None):
    """speaker.srt, the member's burn block (rule + burned lines) and final.ass rendered by the burn step's renderer."""
    (tmp_path / "speaker.srt").write_text(_srt([(a, b, f"[{s}] {t}") for a, b, s, t in SPEAKER]), encoding="utf-8")
    (tmp_path / "burned.srt").write_text(_srt(rendered_rows if rendered_rows is not None else burned_rows), encoding="utf-8")
    subtitle_rendering._write_sapphire_ass_from_srt(
        tmp_path / "burned.srt", tmp_path / "final.ass", max_chars_per_line=DEFAULT_MAX_VISUAL_LINE_CHARS)
    rule = {"video_subtitled": True, "shortened": {"那当然是大熊猫可爱啊，真的是。": "那当然是大熊猫可爱啊，"},
            "cues": [{"start_ms": a, "end_ms": b, "text": t} for a, b, t in burned_rows]}
    return rule


def _codes(tmp_path: Path, burn):
    result = audit_review_package_ass(root=tmp_path, item={"ass_path": "final.ass", "speaker_srt": "speaker.srt"},
                                      portable_required=False, max_visual_lines=2,
                                      max_visual_line_chars=DEFAULT_MAX_VISUAL_LINE_CHARS, burn=burn)
    return sorted({issue.code for issue in result.issues})


# the burn step's lines: the video's left out, a tail the video shows cut, two lines moved to where they were said
BURNED = [(0, 1800, f"[{H}] 今天先看一个视频"), (4100, 5800, f"[{H}] 那当然是大熊猫可爱啊，"),
          (8200, 9900, f"[{H}] 我一点都不羡慕"), (10000, 12000, f"[{H}] 要不嗑一下吧")]


def test_a_burn_that_left_the_videos_lines_out_by_the_rule_passes(tmp_path):
    burn = _package(tmp_path, BURNED)
    assert _codes(tmp_path, burn) == []
    assert "SUBTITLE_ASS_SPEAKER_SRT_EVENT_COUNT_MISMATCH" in _codes(tmp_path, None)     # what A3 said before


def test_a_host_line_left_out_of_the_burn_fails(tmp_path):
    burn = _package(tmp_path, [row for row in BURNED if "羡慕" not in row[2]])
    assert _codes(tmp_path, burn) == ["SUBTITLE_BURNED_LINES_MISMATCH"]


def test_a_burned_host_line_missing_from_the_picture_fails(tmp_path):
    burn = _package(tmp_path, BURNED, rendered_rows=[row for row in BURNED if "羡慕" not in row[2]])
    assert "SUBTITLE_ASS_SPEAKER_SRT_EVENT_COUNT_MISMATCH" in _codes(tmp_path, burn)


def test_a_video_line_burned_anyway_or_a_tail_kept_fails(tmp_path):
    guest = _package(tmp_path, [*BURNED[:1], (2000, 3900, f"[{G}] 视频里的人在说话"), *BURNED[1:]])
    assert _codes(tmp_path, guest) == ["SUBTITLE_BURNED_LINES_MISMATCH"]
    tail = _package(tmp_path, [BURNED[0], (4100, 5800, f"[{H}] 那当然是大熊猫可爱啊，真的是。"), *BURNED[2:]])
    assert _codes(tmp_path, tail) == ["SUBTITLE_BURNED_LINES_MISMATCH"]


def test_without_a_watched_videos_subtitles_every_line_is_burned_as_it_is(tmp_path):
    rows = [(a, b, f"[{s}] {t}") for a, b, s, t in SPEAKER]
    _package(tmp_path, rows)
    assert _codes(tmp_path, {"video_subtitled": False, "shortened": {}}) == []
    _package(tmp_path, rows, rendered_rows=[r for r in rows if G not in r[2]])
    assert "SUBTITLE_ASS_SPEAKER_SRT_EVENT_COUNT_MISMATCH" in _codes(tmp_path, {"video_subtitled": False, "shortened": {}})


def test_the_burn_step_and_the_package_account_use_the_same_rule(tmp_path, monkeypatch):
    clip = tmp_path / "clip"
    (clip / "speaker").mkdir(parents=True)
    (clip / "speaker/speaker.srt").write_text(_srt([(a, b, f"[{s}] {t}") for a, b, s, t in SPEAKER]), encoding="utf-8")
    (clip / "speaker/decision.json").write_text(json.dumps(DECISION, ensure_ascii=False), encoding="utf-8")
    ctx = SimpleNamespace(clip_dir=clip)
    burned = step5_burn._burned_lines(ctx)               # no ASR tracks: nothing is moved
    member = step5_burn.burned_member(ctx)
    lines = [c["text"] for c in member["cues"]]
    assert burned == clip / "burn/speaker.burned.srt" and lines == [t for *_, t in BURNED]
    assert lines == [c["text"] for c in burned_selection([{"text": f"[{s}] {t}"} for *_, s, t in SPEAKER], member,
                                                         host=H, guest=G)]


def test_a_partly_visible_uncertain_cue_keeps_only_unconfirmed_text_and_its_original_identity(tmp_path):
    full = "大家不要着急。哎！"
    rows = [(0, 1800, G, full), (2000, 3900, G, full), (4000, 6500, H, full)]
    decision = {"video_subtitled": True, "cues": [
        {"start_ms": a, "end_ms": b, "speaker": speaker, "keep_screen_uncertain": speaker == G}
        for a, b, speaker, _ in rows
    ]}
    decision["cues"][0].update(burned_from=full, burned_text="哎！")
    (tmp_path / "speaker").mkdir()
    speaker = (tmp_path / "speaker/speaker.srt")
    speaker.write_text(_srt([(a, b, f"[{label}] {t}") for a, b, label, t in rows]), encoding="utf-8")
    (tmp_path / "speaker/decision.json").write_text(json.dumps(decision), encoding="utf-8")
    ctx = SimpleNamespace(clip_dir=tmp_path)
    burned = step5_burn._burned_lines(ctx)
    member = step5_burn.burned_member(ctx)
    assert member["cues"] == [
        {"start_ms": 0, "end_ms": 1800, "text": f"[{G}] 哎！"},
        {"start_ms": 2000, "end_ms": 3900, "text": f"[{G}] {full}"},
        {"start_ms": 4000, "end_ms": 6500, "text": f"[{H}] {full}"},
    ]
    assert member["shortened"] == {}
    subtitle_rendering._write_sapphire_ass_from_srt(burned, tmp_path / "final.ass",
                                                           max_chars_per_line=DEFAULT_MAX_VISUAL_LINE_CHARS)
    result = audit_review_package_ass(root=tmp_path, item={"ass_path": "final.ass", "speaker_srt": "speaker/speaker.srt"},
                                      portable_required=False, max_visual_lines=2,
                                      max_visual_line_chars=DEFAULT_MAX_VISUAL_LINE_CHARS, burn=member)
    assert not result.issues
    same = {"start_s": 0., "end_s": 1.8, "text": f"[{G}] {full}"}
    assert burned_selection([same, same], member, host=H, guest=G) == [dict(same, text=f"[{G}] 哎！"), same]
    shifted = dict(same, start_s=.1)
    assert burned_selection([shifted], member, host=H, guest=G) == [shifted]
    assert not burned_selection([same], dict(member, uncertain_intervals_ms=[]), host=H, guest=G)


@pytest.mark.parametrize(("shortened", "prior_end", "bcut_prefix", "expected_start"), [
    (True, 6000, True, 6.0),
    (True, 6000, False, 8.0),
    (True, 6000, None, 8.0),
    (False, 6000, True, 8.0),
    (True, 8000, True, 8.0),
])
def test_a_shortened_line_releases_its_earlier_end_only_when_both_tracks_agree(
    tmp_path, shortened, prior_end, bcut_prefix, expected_start,
):
    left = "前一行真的留着"
    full = "视频里已经显示。前一行真的留着"
    next_text = "经典现场，再讲一遍。"
    source_text = full if shortened else left
    (tmp_path / "speaker").mkdir()
    (tmp_path / "speaker/speaker.srt").write_text(
        _srt([(4000, 8000, f"[{H}] {source_text}"), (8000, 9000, f"[{H}] {next_text}")]), encoding="utf-8",
    )
    rows = [{"start_ms": 4000, "end_ms": 8000, "speaker": H}]
    if shortened:
        rows[0].update(burned_from=full, burned_text=left)
    (tmp_path / "speaker/decision.json").write_text(json.dumps({"video_subtitled": True, "cues": rows}), encoding="utf-8")
    (tmp_path / "asr").mkdir()
    earlier = [(5000, prior_end, left), (5700, 6800, "经典现场")]
    later = [(7400, 9000, "再讲一遍")]
    (tmp_path / "asr/jianying.srt").write_text(_srt(earlier + later), encoding="utf-8")
    if bcut_prefix is not None:
        (tmp_path / "asr/bcut.srt").write_text(_srt(earlier + later if bcut_prefix else later), encoding="utf-8")

    burned = step5_burn._burned_lines(SimpleNamespace(clip_dir=tmp_path))
    first, second = parse_srt(burned.read_text(encoding="utf-8"))
    assert (first["text"], first["end_s"]) == (f"[{H}] {left}", prior_end / 1000)
    assert (second["text"], second["start_s"], second["end_s"]) == (f"[{H}] {next_text}", expected_start, 9.)


@pytest.mark.parametrize(("second_start", "expected"), [(6200, 6.2), (8000, 4.0), (None, 4.0)])
def test_disputed_quote_needs_two_overlapping_transcripts_for_its_clock(tmp_path, second_start, expected):
    speaker = tmp_path / "speaker"
    speaker.mkdir()
    original = "敲门声。先等一下。"
    guest = "连线"
    (speaker / "speaker.srt").write_text(_srt([(4000, 9000, f"[{guest}] {original}")]), encoding="utf-8")
    row = {"start_ms": 4000, "end_ms": 9000, "speaker": guest, "keep_screen_uncertain": True,
           "burned_from": original, "burned_text": "先等一下。"}
    (speaker / "decision.json").write_text(json.dumps({"video_subtitled": True, "cues": [row]}), encoding="utf-8")
    asr = tmp_path / "asr"
    asr.mkdir()
    (asr / "jianying.srt").write_text(_srt([(6200, 6750, "先等一下")]), encoding="utf-8")
    if second_start is not None:
        (asr / "bcut.srt").write_text(_srt([(second_start, second_start + 900, "先等一下")]), encoding="utf-8")
    result = step5_burn._burned_lines(SimpleNamespace(clip_dir=tmp_path))
    [cue] = parse_srt(result.read_text(encoding="utf-8"))
    assert (cue["text"], cue["start_s"]) == (f"[{guest}] 先等一下。", expected)


@pytest.mark.parametrize("new_receipt", [True, False])
def test_watched_default_and_host_excerpt_render_and_audit_without_changing_old_contracts(tmp_path, new_receipt):
    remote = FakeRemote()
    ctx = make_ctx(tmp_path, remote=remote, cpa=FakeCpa([]), session=dict(SESSION, participants=[[H]]))
    tmp_path = ctx.clip_dir
    remote.files[f"{ctx.remote_dir}/burn/intro_result.json"] = json.dumps(
        {"status": "PREPENDED", "intro_id": "A", "intro_offset_ms": 0}).encode()
    rows = [
        (0, 1800, G, "画面里的停顿先留着"),
        (2000, 4200, H if new_receipt else G, "内层已经生气。是不是说得太直了？"),
        (4500, 5800, G, "还想再说一句"),
    ]
    state = [{"start_ms": a, "end_ms": b, "speaker": label} for a, b, label, _ in rows]
    state[0].update(keep_screen_uncertain=True, speaker_cpa="不确定")
    state[1].update(burned_from=rows[1][-1], burned_text="是不是说得太直了？", speaker_cpa=H, speaker_acoustic=G)
    if new_receipt:
        for row, (_, _, _, text), action in zip(state, rows, ("default", "host", "guest"), strict=True):
            row.update(watch_display=action, watch_original_text=text)
    else:
        state[1]["keep_screen_uncertain"] = True
    source = tmp_path / "speaker" / "speaker.srt"
    source.parent.mkdir(parents=True)
    original = _srt([(a, b, f"[{label}] {text}") for a, b, label, text in rows])
    source.write_text(original, encoding="utf-8")
    decision = source.parent / "decision.json"
    raw = json.dumps({"mode": "other_voices_video", "video_subtitled": True, "cues": state}, ensure_ascii=False)
    decision.write_text(raw, encoding="utf-8")
    (tmp_path / "asr").mkdir()
    for name in ("bcut", "jianying"):
        (tmp_path / f"asr/{name}.srt").write_text(_srt([(2700, 4000, "是不是说得太直了？")]), encoding="utf-8")
    outcome = step5_burn.step5_burn(ctx)
    assert outcome.ok and "subtitle_rule" in outcome.products
    burned = tmp_path / "burn/speaker.burned.srt"
    assert remote.files[f"{ctx.remote_dir}/burn/speaker.srt"] == burned.read_bytes()
    member = step5_burn.burned_member(ctx)
    assert source.read_text() == original and decision.read_text() == raw
    expected = [(0, 1800, rows[0][-1]), (2700, 4000, f"[{H}] 是不是说得太直了？")]
    if new_receipt:
        expected.append((4500, 5800, f"[{G}] 还想再说一句"))
    assert member["cues"] == [{"start_ms": a, "end_ms": b, "text": t} for a, b, t in expected]
    ass = tmp_path / "final.ass"
    subtitle_rendering._write_sapphire_ass_from_srt(burned, ass,
                                                           max_chars_per_line=DEFAULT_MAX_VISUAL_LINE_CHARS)
    assert [line.split(",")[3] for line in ass.read_text().splitlines() if line.startswith("Dialogue:")] == (
        ["Default", "LDS", "GUEST"] if new_receipt else ["Default", "LDS"]
    )
    result = audit_review_package_ass(root=tmp_path, item={"ass_path": "final.ass", "speaker_srt": "speaker/speaker.srt"},
                                      portable_required=False, max_visual_lines=2,
                                      max_visual_line_chars=DEFAULT_MAX_VISUAL_LINE_CHARS, burn=member)
    assert not result.issues
    decision.write_text("{}", encoding="utf-8")
    assert step5_burn.burned_member(ctx) == member
    burned.write_text("different subtitle file", encoding="utf-8")
    with pytest.raises(ValueError, match="does not match the subtitle files"):
        step5_burn.burned_member(ctx)


@pytest.mark.parametrize("has_subtitles", [False, True])
def test_package_only_uses_the_historical_rule_for_an_existing_watched_video(tmp_path, has_subtitles):
    original_text = "画面和声音都还不确定"
    source = tmp_path / "speaker/speaker.srt"
    source.parent.mkdir()
    content = _srt([(1000, 3000, f"[{G}] {original_text}")])
    source.write_text(content, encoding="utf-8")
    decision = {"mode": "other_voices_video", "cues": [
        {"start_ms": 1000, "end_ms": 3000, "speaker": G, "keep_screen_uncertain": True, "speaker_cpa": "不确定"}
    ]}
    (source.parent / "decision.json").write_text(json.dumps(decision | ({"video_subtitled": True} if has_subtitles else {})),
                                              encoding="utf-8")
    if has_subtitles:
        historical = tmp_path / "burn/speaker.burned.srt"
        historical.parent.mkdir()
        historical.write_text(content, encoding="utf-8")
        subtitle_rendering._write_sapphire_ass_from_srt(historical, tmp_path / "final.ass")
    ctx = SimpleNamespace(clip_dir=tmp_path, session={"participants": [[H]]})
    member = step5_burn.burned_member(ctx)
    assert "watch_projection" not in member and member["video_subtitled"] is has_subtitles
    assert not (tmp_path / step5_burn.BURN_RULE_RECEIPT).exists()
    if has_subtitles:
        assert member["cues"] == [{"start_ms": 1000, "end_ms": 3000, "text": f"[{G}] {original_text}"}]
        assert not audit_review_package_ass(root=tmp_path, item={"ass_path": "final.ass", "speaker_srt": "speaker/speaker.srt"},
                                            portable_required=False, max_visual_lines=2,
                                            max_visual_line_chars=DEFAULT_MAX_VISUAL_LINE_CHARS, burn=member).issues
    else:
        assert "cues" not in member and not (tmp_path / "burn").exists()


def test_failed_watch_reburn_does_not_mark_its_projection_as_used(tmp_path):
    remote = FakeRemote(on_script=lambda *_: RemoteResult(12, "", "burn failure"))
    ctx = make_ctx(tmp_path, remote=remote, cpa=FakeCpa([]), session=dict(SESSION, participants=[[H]]))
    source = ctx.clip_dir / "speaker/speaker.srt"
    source.parent.mkdir(parents=True)
    source.write_text(_srt([(1000, 3000, f"[{G}] 那边有人说话")]), encoding="utf-8")
    decision = {"mode": "other_voices_video", "cues": [
        {"start_ms": 1000, "end_ms": 3000, "speaker": G, "speaker_cpa": "不确定"}
    ]}
    (source.parent / "decision.json").write_text(json.dumps(decision), encoding="utf-8")
    assert step5_burn.step5_burn(ctx).reason == "BURN_FAILED_RC12"
    assert not (ctx.clip_dir / step5_burn.BURN_RULE_RECEIPT).exists()


def test_step9_wording_edit_on_omitted_guest_lyric_keeps_omit_while_host_reattribution_burns():
    from src.autoslice.burned_subtitles import burn_rule, burned_selection

    rule = burn_rule({
        "mode": "other_voices_video",
        "video_subtitled": True,
        "cues": [
            {"start_ms": 169000, "end_ms": 172000, "speaker": G, "watch_display": "omit", "watch_original_text": "云朵排队"},
            {"start_ms": 173000, "end_ms": 175000, "speaker": H, "watch_display": "host", "watch_original_text": "好整齐"},
        ],
    })
    # Step 9 review added punctuation / tweaked a word on the `[嘉宾]` lyric cue -> must still omit!
    edited_guest = [
        {"start_s": 169.0, "end_s": 172.0, "text": f"[{G}] 云朵排队。"},
        {"start_s": 173.0, "end_s": 175.0, "text": f"[{H}] 好整齐"},
    ]
    assert [c["text"] for c in burned_selection(edited_guest, rule, host=H, guest=G)] == [f"[{H}] 好整齐"]

    # Conversely, if Step 9 review explicitly changed the speaker from `[嘉宾]` to `[主播]`, it burns as host.
    reattributed_host = [
        {"start_s": 169.0, "end_s": 172.0, "text": f"[{H}] 云朵排队。"},
        {"start_s": 173.0, "end_s": 175.0, "text": f"[{H}] 好整齐"},
    ]
    assert [c["text"] for c in burned_selection(reattributed_host, rule, host=H, guest=G)] == [
        f"[{H}] 云朵排队。",
        f"[{H}] 好整齐",
    ]


def test_step9_edited_host_cues_strip_screen_subtitles_and_pass_a3_audit(tmp_path):
    from src.autoslice.burned_subtitles import burn_rule

    decision = {
        "mode": "other_voices_video",
        "video_subtitled": True,
        "cues": [
            {
                "start_ms": 1000,
                "end_ms": 4000,
                "speaker": H,
                "watch_display": "host",
                "watch_original_text": "烤，两只手被烤吗？ 。",
                "screen_subtitles": ["讲究弹牙"],
            },
            {
                "start_ms": 5000,
                "end_ms": 9000,
                "speaker": H,
                "watch_display": "host",
                "watch_original_text": "会吃自己鱼的下半身吗？ 深海的热……",
                "burned_from": "会吃自己鱼的下半身吗？ 深海的热……",
                "burned_text": "会吃自己鱼的下半身吗？",
                "screen_subtitles": ["深海的热", "隔着管道送进浴池"],
            },
            {
                "start_ms": 10000,
                "end_ms": 12000,
                "speaker": H,
                "watch_display": "host",
                "watch_original_text": "本来以为是主播其实全是旁白",
                "screen_subtitles": ["讲究弹牙", "火候代代相传"],
            },
            {
                "start_ms": 13000,
                "end_ms": 15000,
                "speaker": H,
                "watch_display": "host",
                "watch_original_text": "终其一生没有称帝。",
                "screen_subtitles": ["你称帝了吗"],
            },
        ],
    }
    rule = burn_rule(decision)
    assert rule["watch_projection"][0]["screen_subtitles"] == ["讲究弹牙"]
    assert rule["watch_projection"][1]["screen_subtitles"] == ["深海的热", "隔着管道送进浴池"]

    # Step 9 completed the full audible transcript on cues 1 & 2, replaced cue 3 with pure narrator words,
    # and left cue 4 unedited (so its coincidental 2-char overlap "称帝" is NOT stripped).
    edited_speaker_rows = [
        (1000, 4000, f"[{H}] 烤，两只手被烤吗？ 讲究弹牙。"),
        (5000, 9000, f"[{H}] 会吃自己鱼的下半身吗？ 深海的热隔着管道……"),
        (10000, 12000, f"[{H}] 讲究弹牙，火候代代相传。"),
        (13000, 15000, f"[{H}] 终其一生没有称帝。"),
    ]
    (tmp_path / "speaker").mkdir()
    (tmp_path / "speaker/speaker.srt").write_text(_srt(edited_speaker_rows), encoding="utf-8")
    (tmp_path / "speaker/decision.json").write_text(json.dumps(decision, ensure_ascii=False), encoding="utf-8")

    ctx = SimpleNamespace(clip_dir=tmp_path, session={"participants": [[H]]})
    burned_path = step5_burn._burned_lines(ctx, rule=rule)
    (tmp_path / step5_burn.BURN_RULE_RECEIPT).write_text(
        json.dumps({"version": 1, "inputs": step5_burn._subtitle_inputs(ctx, burned_path), "rule": rule}, ensure_ascii=False),
        encoding="utf-8",
    )
    member = step5_burn.burned_member(ctx)
    assert member["cues"] == [
        {"start_ms": 1000, "end_ms": 4000, "text": f"[{H}] 烤，两只手被烤吗？"},
        {"start_ms": 5000, "end_ms": 9000, "text": f"[{H}] 会吃自己鱼的下半身吗？"},
        {"start_ms": 13000, "end_ms": 15000, "text": f"[{H}] 终其一生没有称帝。"},
    ]
    ass = tmp_path / "final.ass"
    subtitle_rendering._write_sapphire_ass_from_srt(
        burned_path, ass, max_chars_per_line=DEFAULT_MAX_VISUAL_LINE_CHARS,
    )
    result = audit_review_package_ass(
        root=tmp_path,
        item={"ass_path": "final.ass", "speaker_srt": "speaker/speaker.srt"},
        portable_required=False,
        max_visual_lines=2,
        max_visual_line_chars=DEFAULT_MAX_VISUAL_LINE_CHARS,
        burn=member,
    )
    assert not result.issues
