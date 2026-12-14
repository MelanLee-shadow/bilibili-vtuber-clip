"""Is anyone but the host there? (the channel owner, witness semantictalk_426670: a lone 0.68 s 「嗯」 came out in the guest's
colour in a clip where she barks, shouts and sings alone.) presence.py is the one definition; step 4 settles its rows
with it, and checks for lines with no content once every line has its speaker. No ssh, no network, no model: fakes."""

from __future__ import annotations

import json
import re

import pytest
from test_other_voices_speaker import SINGLE, _ctx, _heard, _labels

from src.autoslice.manual_lane import normalize, presence
from src.autoslice.manual_lane import speaker_v8 as sv
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane import subtitle_track as st

H, G = sv.HOST, sv.GUEST_LABEL


def line(i, a, b, who, text="好"):
    return {"index": i, "start_s": a, "end_s": b, "text": text, "speaker": who}


def write(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


def moss(clip_dir, clusters):
    """MOSS's files of step 4: {cluster: (cosine to the host voiceprint, [(start_s, end_s) ...])}."""
    units = [(name, a, b) for name, (_cos, spans) in clusters.items() for a, b in spans]
    write(clip_dir / "speaker/moss-centroids.json", {n: {"n": len(s), "dur_ms": 0, "cos": c} for n, (c, s) in clusters.items()})
    write(clip_dir / "speaker/moss-index.json", [{"id": f"m{i}", "cluster": n} for i, (n, _, _) in enumerate(units)])
    write(clip_dir / "speaker/moss-units.json", {"units": [{"id": f"m{i}", "seg": "clip", "s": round(a * 1000), "e": round(b * 1000),
                                                            "lw": round(b * 1000)} for i, (_, a, b) in enumerate(units)]})


# ----- the measures: two durations, not lines or a share ------------------------------------------------------------

def test_the_non_host_speech_is_measured_in_seconds_and_in_its_longest_run_not_in_lines():
    lines = [line(1, 0, 4, H), line(2, 4, 5, G), line(3, 5, 9, H), line(4, 9, 11, G), line(5, 11, 12.5, G), line(6, 12.5, 20, H)]
    assert presence.measure(lines) == (4.5, 3.5)       # 1 + 2 + 1.5 s; the last two lines are one run from 9 to 12.5
    assert presence.measure([line(1, 0, 3, H)]) == (0.0, 0.0)


@pytest.mark.parametrize("total, run, expected", [(0.68, 0.68, True), (7.9, 4.0, True), (8.5, 3.0, False),
                                                  (6.0, 4.5, False), (0.0, 0.0, False)])
def test_a_clip_is_suspicious_when_both_durations_are_small_and_there_is_something_to_doubt(total, run, expected):
    assert presence.suspicious(total, run) is expected


# ----- the evidence --------------------------------------------------------------------------------------------------

def test_two_clusters_of_one_voice_are_no_evidence_but_a_sustained_other_voice_is(tmp_path):
    # 426670: MOSS split the host in two (cosine 0.641 and 0.619: 0.022 apart; the lower one was named the guest)
    moss(tmp_path, {"S01": (0.619, [(0, 2), (5, 7), (9, 11.5)]), "S02": (0.641, [(2, 5), (7, 9)])})
    assert presence.cluster_evidence(tmp_path) == []
    # a collab: 0.71 and 0.22, the guest's cluster 12 s in 4 segments
    moss(tmp_path, {"S1": (0.71, [(0, 6), (12, 20)]), "S2": (0.22, [(6, 9), (9, 12), (20, 24), (24, 26)])})
    [ev] = presence.cluster_evidence(tmp_path)
    assert ev["kind"] == presence.VOICE_CLUSTER and ev["source"] == "speaker/moss-centroids.json" and (ev["start_s"], ev["end_s"]) == (6, 26)
    # another voice, but 3 s of it: weak evidence, not enough to stand on
    moss(tmp_path, {"S1": (0.71, [(0, 20)]), "S2": (0.22, [(20, 23)])})
    assert [e["kind"] for e in presence.cluster_evidence(tmp_path)] == [presence.VOICE_CLUSTER_WEAK]
    moss(tmp_path, {"S1": (0.71, [(0, 20)])})            # one cluster: the host alone
    assert presence.cluster_evidence(tmp_path) == []


def test_a_non_host_line_that_starts_just_after_an_sc_or_gift_event_lines_up_with_the_voice_broadcast(tmp_path):
    write(tmp_path / "danmaku/lines.json", [{"t_s": 10.0, "text": "加油", "type": "sc", "sender": "某人"},
                                            {"t_s": 30.0, "text": "", "type": "gift", "sender": "某某"},
                                            {"t_s": 50.0, "text": "路过"}])          # an ordinary comment broadcasts nothing
    lines = [line(1, 11.0, 12.5, G), line(2, 31.0, 32.0, H), line(3, 33.0, 34.0, G), line(4, 51.0, 52.0, G)]
    got = presence.broadcast_evidence(tmp_path, lines)
    assert [e["line"] for e in got] == [1, 3] and all(e["kind"] == presence.BROADCAST and e["source"] == "danmaku/lines.json" for e in got)


def test_the_session_and_the_screen_say_who_else_is_there(tmp_path):
    assert presence.session_evidence(SINGLE) == []
    [ev] = presence.session_evidence({"participants": [["李豆沙"], ["连线"]]})
    assert ev["kind"] == presence.GUEST_KNOWN and ev["detail"] == "李豆沙、连线"
    [ev] = presence.session_evidence({"participants": [["李豆沙"]], "guest_evidence": {"guests": ["礼墨Sumi"]}})
    assert ev["kind"] == presence.GUEST_KNOWN and ev["source"].endswith("guest_evidence")
    frames = [{"id": f"s{i}", "t": 5.0 * i, "ok": True, "video_playing": i < 2} for i in range(6)]
    write(tmp_path / presence.SCREEN_FILE, {"frames": frames})
    [ev] = presence.screen_evidence(tmp_path)
    assert ev["kind"] == presence.VIDEO_PLAYING and (ev["start_s"], ev["end_s"]) == (0.0, 5.0)
    write(tmp_path / presence.SCREEN_FILE, {"frames": [dict(f, video_playing=False) for f in frames]})
    assert presence.screen_evidence(tmp_path) == []


# ----- the verdict ----------------------------------------------------------------------------------------------------

LONE = [line(i, 2.0 * i, 2.0 * i + 1.8, H) for i in range(1, 6)] + [line(6, 32.54, 33.22, G, "嗯")] + [line(7, 40, 42, H)]


def test_a_lone_non_host_sound_with_no_evidence_is_the_host_s_and_no_model_is_asked():
    asked = []
    p = presence.assess(LONE, [], listen=lambda q: asked.append(q))
    assert (p.verdict, p.suspicious, asked) == (presence.HOST_ONLY, True, [])
    [r] = p.reverted
    assert r == {"index": 6, "start_s": 32.54, "end_s": 33.22, "text": "嗯", "original_label": G, "why": r["why"]} and "0.7 秒" in r["why"]
    assert (p.nonhost_total_s, p.nonhost_longest_run_s) == (0.68, 0.68)


def test_small_non_host_speech_with_evidence_of_someone_there_keeps_its_labels():
    seen = presence.session_evidence({"participants": [["李豆沙"], ["连线"]]})
    p = presence.assess(LONE, seen)
    assert (p.verdict, p.reverted) == (presence.OTHERS_PRESENT, []) and p.suspicious


def test_substantial_non_host_speech_is_not_doubted_and_its_labels_stand():
    lines = [line(1, 0, 10, H), line(2, 10, 22, G), line(3, 22, 30, H)]       # 12 s in one run: no stray mishearing
    p = presence.assess(lines, [])
    assert (p.verdict, p.suspicious, p.reverted) == (presence.OTHERS_PRESENT, False, [])
    assert presence.assess([line(1, 0, 5, H)], []).verdict == presence.HOST_ONLY and presence.assess([line(1, 0, 5, H)], []).reverted == []


def test_a_line_that_lines_up_with_a_voice_broadcast_keeps_its_label_and_the_others_go_back(tmp_path):
    write(tmp_path / "danmaku/lines.json", [{"t_s": 10.0, "text": "加油", "type": "sc", "sender": "某人"}])
    lines = [line(1, 0, 5, H), line(2, 11.0, 12.0, G, "感谢老板的SC"), line(3, 30.0, 30.7, G, "嗯"), line(4, 35, 40, H)]
    p = presence.assess(lines, presence.broadcast_evidence(tmp_path, lines))
    assert [r["index"] for r in p.reverted] == [3] and p.verdict == presence.HOST_ONLY


def test_weak_evidence_is_listened_to_between_a_host_sample_and_a_guest_sample_and_what_cannot_be_told_apart_is_the_host(tmp_path):
    moss(tmp_path, {"S1": (0.71, [(0, 20)]), "S2": (0.22, [(20, 23)])})
    weak = presence.cluster_evidence(tmp_path)
    lines = [line(1, 0, 6, H), line(2, 20.0, 21.0, G, "嗯"), line(3, 21.5, 22.5, G, "对"), line(4, 30, 35, H)]
    asked = []

    def hears(answers):
        def listen(q):
            asked.append(q)
            return answers[q["line"]["index"]]
        return listen

    p = presence.assess(lines, weak, listen=hears({2: "guest", 3: None}))
    assert p.verdict == presence.AMBIGUOUS_LISTENED and [r["index"] for r in p.reverted] == [3]
    assert asked[0]["host_sample"] == {"start_s": 0, "end_s": 6} and asked[0]["guest_sample"] == {"start_s": 20.0, "end_s": 23.0}
    assert p.listening == {"status": "heard", "asked": [2, 3], "answers": {"2": "guest", "3": "undecided"}}
    p = presence.assess(lines, weak, listen=hears({2: "host", 3: "host"}))
    assert [r["index"] for r in p.reverted] == [2, 3] and "听音判为主播" in p.reverted[0]["why"]
    p = presence.assess(lines, weak)                                           # no listener: the same, and it says so
    assert [r["index"] for r in p.reverted] == [2, 3] and p.listening["status"] == "unavailable"


def test_the_sound_events_ask_presence_whether_the_host_is_alone(tmp_path):
    (tmp_path / "speaker").mkdir()
    (tmp_path / "speaker/speaker.srt").write_text(st.format_blocks([{"start_s": 0, "end_s": 1, "text": "好", "speaker": H}], labels=True),
                                                  encoding="utf-8")
    assert not presence.host_alone(tmp_path)                                   # nothing was settled, the voiceprint said nothing
    write(tmp_path / presence.PATH, {"verdict": presence.OTHERS_PRESENT})
    assert not presence.host_alone(tmp_path)
    write(tmp_path / presence.PATH, {"verdict": presence.HOST_ONLY})
    assert presence.host_alone(tmp_path)
    (tmp_path / "speaker/speaker.srt").write_text(st.format_blocks([{"start_s": 0, "end_s": 1, "text": "好", "speaker": G}], labels=True),
                                                  encoding="utf-8")
    assert not presence.host_alone(tmp_path)


# ----- step 4 -------------------------------------------------------------------------------------------------------

TEXTS_426670 = ["大家好呀", "不行不行", "好的呀", "谢谢你呀"]


def _lone_clip(tmp_path, **kw):
    """The witness's shape: four lines, the third a lone sub-second one (426670: 「嗯」, which is dropped as a line with no
    content once it is the host's again; here a word, so that the label can be read) the voiceprint scores 0.013 for the
    host, the voiceprint's share of not-host-like voice (23.6 %) past step 4's trigger, no video, nobody registered."""
    ctx, remote, cpa = _ctx(tmp_path, playing=False, host_probs=(0.95, 0.95, 0.013, 0.95), step=12.0, **kw)
    (ctx.clip_dir / "subs/final.srt").write_text(
        "\n\n".join(f"{i}\n{si.fmt_ts(a)} --> {si.fmt_ts(b)}\n{t}" for i, (a, b, t) in enumerate(
            zip((0.0, 12.0, 24.0, 36.0), (11.0, 23.0, 24.68, 47.0), TEXTS_426670, strict=True), 1)) + "\n", encoding="utf-8")
    _heard(ctx, 0.236, 3)
    return ctx, remote, cpa


def _presence_json(ctx):
    return json.loads((ctx.clip_dir / presence.PATH).read_text(encoding="utf-8"))


def test_a_lone_sub_second_interjection_the_voiceprint_calls_not_the_host_is_the_host_s_when_nothing_in_the_session_says_others_are_there(tmp_path):
    ctx, _, cpa = _lone_clip(tmp_path, answers=[{"n": 3, "speaker": G, "evidence": "无", "quote": "", "reason": "单独一句不能表明身份"}])
    out = si.step4_speaker(ctx)
    assert out.ok, out.reason
    assert _labels(ctx) == [H, H, H, H]                       # on the old code: the third line came out as 连线
    doc = _presence_json(ctx)
    assert doc["verdict"] == presence.HOST_ONLY and doc["nonhost_total_s"] == 0.68 and doc["nonhost_longest_run_s"] == 0.68
    assert doc["evidence"] == [] and [(r["index"], r["text"], r["original_label"]) for r in doc["reverted"]] == [(3, "好的呀", G)]
    row = json.loads((ctx.clip_dir / "speaker/decision.json").read_text(encoding="utf-8"))["cues"][2]
    assert row["speaker"] == H and row["label_from"] == "presence" and row["presence_previous"]["speaker"] == G
    assert any("场内有没有别人" in p and "HOST_ONLY" in p for p in out.process)


def test_the_share_of_not_host_like_voice_alone_does_not_make_anyone_else_present(tmp_path):
    # the same clip with the share far past the trigger (72.8 %, 22 chunks in a row): still a few seconds and no evidence
    ctx, _, _ = _lone_clip(tmp_path)
    _heard(ctx, 0.728, 22)
    assert si.step4_speaker(ctx).ok and _labels(ctx) == [H, H, H, H] and _presence_json(ctx)["verdict"] == presence.HOST_ONLY


def test_with_a_guest_cluster_in_the_session_the_same_small_clip_keeps_its_guest_line(tmp_path):
    ctx, _, _ = _lone_clip(tmp_path)
    moss(ctx.clip_dir, {"S1": (0.71, [(0, 11), (12, 23)]), "S2": (0.22, [(24, 26), (30, 33), (34, 36), (36, 38)])})
    assert si.step4_speaker(ctx).ok
    doc = _presence_json(ctx)
    assert doc["verdict"] == presence.OTHERS_PRESENT and doc["reverted"] == [] and doc["evidence"][0]["kind"] == presence.VOICE_CLUSTER
    assert _labels(ctx)[2] == G


def test_a_line_that_lines_up_with_a_voice_broadcast_stays_the_guest_s_in_step_4(tmp_path):
    ctx, _, _ = _lone_clip(tmp_path)
    write(ctx.clip_dir / "danmaku/lines.json", [{"t_s": 23.0, "text": "加油", "type": "sc", "sender": "某人"}])
    assert si.step4_speaker(ctx).ok
    assert _presence_json(ctx)["verdict"] == presence.OTHERS_PRESENT and _labels(ctx)[2] == G


def test_a_clip_with_nobody_but_the_host_still_says_so(tmp_path):
    ctx, _, _ = _ctx(tmp_path, playing=False)
    assert si.step4_speaker(ctx).ok
    doc = _presence_json(ctx)
    assert (doc["verdict"], doc["reverted"], doc["nonhost_total_s"]) == (presence.HOST_ONLY, [], 0.0)


# ----- no line without content, after the speakers are labelled, whoever says it ------------------------------------

def test_lines_of_sounds_only_are_dropped_and_a_line_with_words_is_not():
    cues = [{"start_s": 0, "end_s": 1, "text": "嗯", "speaker": H}, {"start_s": 1, "end_s": 3, "text": "嗯，算了，卖一个这个", "speaker": H},
            {"start_s": 3, "end_s": 3.5, "text": "啊？", "speaker": G}, {"start_s": 3.5, "end_s": 4, "text": "对", "speaker": H},
            {"start_s": 5, "end_s": 6, "text": "哈哈哈", "speaker": G}]
    kept, rows = normalize.drop_contentless(cues)
    assert [c["text"] for c in kept] == ["嗯，算了，卖一个这个", "对"] and [r["text"] for r in rows] == ["嗯", "啊？", "哈哈哈"]
    assert all(r["action"] == "dropped" for r in rows)
    assert normalize.join_lone_chars(cues)[1] == [] or all(r["text"] != "嗯" for r in normalize.join_lone_chars(cues)[1])   # the old check never saw it


def _srt_of(rows):
    return "\n".join(f"{i}\n{si.fmt_ts(a)} --> {si.fmt_ts(b)}\n{t}\n" for i, (a, b, t) in enumerate(rows, 1))


def test_step_4_drops_a_line_with_no_content_of_a_single_host_clip_and_records_it(tmp_path):
    ctx, _, _ = _ctx(tmp_path, playing=False)
    rows = [(0.0, 2.0, "大家好呀"), (2.0, 2.5, "嗯"), (4.0, 6.0, "谢谢你呀")]
    (ctx.clip_dir / "subs/final.srt").write_text(_srt_of(rows), encoding="utf-8")
    out = si.step4_speaker(ctx)
    assert out.ok, out.reason
    assert [c["text"] for c in st.parse_blocks((ctx.clip_dir / "subs/final.srt").read_text(encoding="utf-8"))] == ["大家好呀", "谢谢你呀"]
    assert _labels(ctx) == [H, H]
    assert json.loads((ctx.clip_dir / "subs/lone_dropped.json").read_text(encoding="utf-8")) == [{"start_s": 2.0, "end_s": 2.5, "text": "嗯"}]
    assert any("无内容的句" in p and "「嗯」" in p for p in out.process)


def test_step_4_drops_a_line_with_no_content_whoever_says_it_in_a_linked_clip(tmp_path):
    ctx, _, _ = _ctx(tmp_path, playing=False, host_probs=(0.95, 0.05, 0.95, 0.05), step=12.0)
    ctx.session["participants"] = [["李豆沙"], ["雾深Girimi"]]
    (ctx.clip_dir / "subs/final.srt").write_text(
        _srt_of([(0.0, 11.0, "大家好呀"), (12.0, 23.0, "不行不行"), (24.0, 35.0, "这动画好奇怪"), (36.0, 36.5, "嗯")]), encoding="utf-8")
    out = si.step4_speaker(ctx)
    assert out.ok, out.reason
    assert _labels(ctx) == [H, G, H] and not re.search(r"嗯", (ctx.clip_dir / "speaker/speaker.srt").read_text(encoding="utf-8"))
    assert json.loads((ctx.clip_dir / "subs/lone_dropped.json").read_text(encoding="utf-8"))[0]["text"] == "嗯"


def test_a_clip_with_no_content_less_line_keeps_its_files_byte_for_byte(tmp_path):
    ctx, _, _ = _ctx(tmp_path, playing=False)
    before = (ctx.clip_dir / "subs/final.srt").read_bytes()
    assert si.step4_speaker(ctx).ok
    assert (ctx.clip_dir / "subs/final.srt").read_bytes() == before and not (ctx.clip_dir / "subs/lone_dropped.json").exists()
