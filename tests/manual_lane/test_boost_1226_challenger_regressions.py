"""Permanent regression tests for 维护者 Boost 1226 Challenger B confirmed counterexamples (Objects 1-4)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from src.autoslice import mai_transcription as mai_mod
from src.autoslice.base import mai_gate
from src.autoslice.manual_lane import (
    compilation_coherence_gate as ccg,
    core_draws as cd,
    discover_select as ds,
    discover_topics as dt,
    numeral_norm as nn,
    person_colour_auto,
    presence,
    speaker_v8 as sv,
    step3_evidence as s3,
    step4_presence as s4p,
    step5_burn as s5,
    subtitle_visual_ass as sva,
    wide_held,
)
from src.autoslice.manual_lane.adapters import Adapters
from src.autoslice.manual_lane.runner import Ctx
from src.autoslice.manual_lane.srt_text import fmt_ts
from src.autoslice.manual_lane.state import ClipState

HOST = sv.HOST
GUEST = sv.GUEST_LABEL
REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_DATE = "2026-11-15"

_ASS_HEAD = (
    "[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\nWrapStyle: 2\n\n"
    "[V4+ Styles]\n"
    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
    "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
    "Alignment, MarginL, MarginR, MarginV, Encoding\n"
    "Style: Default,Resource Han Rounded CN Heavy,84,&H00FFFFFF,&H000000FF,&H00BA520F,&H70000000,"
    "0,0,0,0,100,100,0,0,1,6,2,2,60,60,40,1\n"
    "Style: LDS,Resource Han Rounded CN Heavy,84,&H00FFFFFF,&H000000FF,&H00BA520F,&H70000000,"
    "0,0,0,0,100,100,0,0,1,6,2,2,60,60,40,1\n"
    "Style: GUEST,Resource Han Rounded CN Heavy,84,&H00FFFFFF,&H000000FF,&H00203050,&H70000000,"
    "0,0,0,0,100,100,0,0,1,6,2,2,60,60,40,1\n\n"
    "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
)


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def _strip_tags(raw: str) -> str:
    return re.sub(r"\{[^}]*\}", "", raw).strip()


def _line(idx: int, s: float, e: float, spk: str, text: str) -> presence.Line:
    return {"index": idx, "start_s": float(s), "end_s": float(e), "speaker": spk, "text": text}


def _format_srt(lines: list[presence.Line]) -> str:
    return "\n\n".join(
        f"{r['index']}\n{fmt_ts(r['start_s'])} --> {fmt_ts(r['end_s'])}\n[{r['speaker']}] {r['text']}"
        for r in lines
    ) + "\n"


def _write_moss(clip_dir: Path, clusters: dict[str, tuple[float, list[tuple[float, float]]]]) -> None:
    flat = [(name, s, e) for name, (_cos, spans) in clusters.items() for s, e in spans]
    _write_json(
        clip_dir / "speaker/moss-centroids.json",
        {n: {"n": len(sp), "dur_ms": round(sum((e - s) * 1000 for s, e in sp)), "cos": cos} for n, (cos, sp) in clusters.items()},
    )
    _write_json(clip_dir / "speaker/moss-index.json", [{"id": f"m{i}", "cluster": n} for i, (n, _, _) in enumerate(flat)])
    _write_json(
        clip_dir / "speaker/moss-units.json",
        {"units": [{"id": f"m{i}", "seg": "clip", "s": round(s * 1000), "e": round(e * 1000), "lw": round(e * 1000)} for i, (_, s, e) in enumerate(flat)]},
    )


def _make_ctx(root: Path, *, participants: list[list[str]] | None = None) -> Ctx:
    root.mkdir(parents=True, exist_ok=True)
    bcut = root / "bcut.srt"
    bcut.write_text("1\n00:00:00,000 --> 00:00:02,000\n你好\n", encoding="utf-8")
    state = ClipState.create(
        root / "state/c.json",
        clip={
            "cid": "reg_clip", "recording_date": TEST_DATE, "source_name": "seg.flv",
            "start_ms": 0, "end_ms": 90_000, "start_cue": 1, "end_cue": 10,
            "hook": "回归测试", "mac_bcut_srt": str(bcut), "remote_dir": "/r/reg_clip",
        },
        session={
            "recording_date": TEST_DATE, "speaker_mode": "guests_heard_v8",
            "enablement_evidence": "test", "participants": participants or [[HOST]], "own_uploader_mids": [1],
        },
    )
    state.save()
    cdir = root / "clips/reg_clip"
    cdir.mkdir(parents=True, exist_ok=True)
    return Ctx(state=state, session=state.data["session"], clip_dir=cdir, remote_dir="/r/reg_clip", adapters=Adapters())


def _scorecard(audience: int = 3) -> dict[str, Any]:
    dims = {
        "lidousha_centrality": 4, "stance_intensity": 4, "audience_salience": audience,
        "relationship_interaction": 3, "persona_reversal": 3, "comedic_payoff": 3, "self_contained": 4,
    }
    weights = {
        "lidousha_centrality": 25, "stance_intensity": 20, "audience_salience": 15,
        "relationship_interaction": 15, "persona_reversal": 10, "comedic_payoff": 10, "self_contained": 5,
    }
    raw = sum(dims[k] * weights[k] for k in dims) / 4.0
    return {
        "schema_version": "lidousha-selection-scorecard.v1", "status": "VALID", "tier": 1, "requested_tier": 1,
        "tier_basis": "generic_event", "tier_reason": "完整事件", "tier_evidence_cues": [1, 2],
        "dimensions": dims, "weights": weights, "raw_score": raw, "uncertainty_penalty": 0.0,
        "fatigue_penalty": 0.0, "effective_score": raw, "reason_codes": [],
        "candidate_quality": {
            "schema_version": "candidate-selection-quality.v1", "watchability": "STRONG",
            "differentiation": "DISTINCTIVE", "production_disposition": "PRODUCTION",
            "reason": "完整成立", "evidence_cues": [1, 2],
        },
        "admission_policy": "selection-scorecard-admission.v4", "start_cue": 1, "end_cue": 3,
    }


def _cand(cid: str, seg: str, draws: list[str], *, hook: str = "双人互怼翻车", text: str = "你刚才坑死我了", aud: int = 3) -> dict[str, Any]:
    asset = cd.load()
    assert asset is not None
    return {
        "cid": cid, "candidate_id": cid, "kind": "talk", "start_ms": 0, "end_ms": 75_000,
        "confidence": 0.92, "hook": hook, "text": text, "cue_ids": ["1", "2", "3"],
        "selection_scorecard": _scorecard(aud),
        "source": {"name": seg, "path": f"/archive/{TEST_DATE}/{seg}.flv"},
        "core_draws": {
            "version": asset["version"], "draws": list(draws), "why": hook,
            "story": "person", "role": "party", "her_line": "我真服了",
            "understood": True, "missing": "", "dropped": [],
        },
        "peaks": [{"quote": "我真服了", "who": HOST, "at_ms": 5000, "why": "翻车笑点"}],
    }


# ---------------------------------------------------------------------------
# Object 1 Regressions (CE-1 .. CE-6)
# ---------------------------------------------------------------------------

def test_ce01_verify_callin_nickname_requires_danmaku_corroboration(tmp_path: Path) -> None:
    """CE-1 (B1-1): Free speech after '我是' without danmaku/SC corroboration must fall back to '连线'."""
    cues_uncorrob = [
        {"start_s": 0.0, "end_s": 4.0, "text": f"[{HOST}] 请开始答题"},
        {"start_s": 5.0, "end_s": 12.0, "text": f"[{GUEST}] 我是连麦水友来答题的"},
        {"start_s": 13.0, "end_s": 19.0, "text": f"[{GUEST}] 我是第一次来直播间连麦"},
    ]
    assert presence.verify_callin_nickname(tmp_path, (0.0, 20.0), cues_uncorrob, {HOST}, set()) is None

    # Positive control: corroborated by danmaku sender (both raw and shortened self-intro).
    _write_json(
        tmp_path / "danmaku/lines.json",
        [{"t_s": 2.0, "sender": "星海旅人233", "text": "到我连麦啦"}],
    )
    cues_raw = [{"start_s": 5.0, "end_s": 12.0, "text": f"[{GUEST}] 我是星海旅人233听得到吗"}]
    cues_short = [{"start_s": 5.0, "end_s": 12.0, "text": f"[{GUEST}] 我是星海旅人听得到吗"}]
    assert presence.verify_callin_nickname(tmp_path, (0.0, 20.0), cues_raw, {HOST}, set()) == "星海旅人"
    assert presence.verify_callin_nickname(tmp_path, (0.0, 20.0), cues_short, {HOST}, set()) == "星海旅人"


@pytest.mark.parametrize("bad_nick", ["李豆沙233", "豆沙_01", "礼墨Sumi233", "嘉宾888", "舰长99", "水友_1", "老板2026"])
def test_ce02_post_shortening_host_peer_and_reserved_impersonation_blocked(tmp_path: Path, bad_nick: str) -> None:
    """CE-2 (B1-2): Post-shortening collisions with host, peer, or reserved role words always collapse to '连线'."""
    assert presence.sanitize_callin_pill(bad_nick, {HOST, "豆沙"}, {"礼墨Sumi"}) == "连线"
    assert presence.sanitize_callin_pill("星海旅人233", {HOST}, {"礼墨Sumi"}) == "星海旅人"
    once = presence.sanitize_callin_pill("星海旅人233", {HOST}, {"礼墨Sumi"})
    assert presence.sanitize_callin_pill(once, {HOST}, {"礼墨Sumi"}) == once

    ctx = _make_ctx(tmp_path / f"case_{bad_nick}")
    _write_moss(ctx.clip_dir, {"S01": (0.66, [(0.0, 4.0)]), "S02": (0.14, [(5.0, 10.0), (11.0, 16.0)])})
    lines = [
        _line(1, 0.0, 4.0, HOST, f"欢迎{bad_nick}"),
        _line(2, 5.0, 10.0, GUEST, f"我是{bad_nick}"),
        _line(3, 11.0, 16.0, GUEST, "来猜词"),
    ]
    presence.settle(ctx.clip_dir, ctx.session, lines)
    burned = ctx.clip_dir / "speaker/speaker.srt"
    burned.parent.mkdir(parents=True, exist_ok=True)
    burned.write_text(_format_srt(lines), encoding="utf-8")
    _write_json(
        ctx.clip_dir / "speaker/persons.json",
        [
            {"start_s": 0.0, "end_s": 4.0, "text": lines[0]["text"], "speaker": HOST, "person": HOST},
            {"start_s": 5.0, "end_s": 10.0, "text": lines[1]["text"], "speaker": GUEST, "person": bad_nick},
            {"start_s": 11.0, "end_s": 16.0, "text": lines[2]["text"], "speaker": GUEST, "person": bad_nick},
        ],
    )
    persons_path, _ = s5._person_styles(ctx, burned)
    assert persons_path is not None
    doc = json.loads(persons_path.read_text(encoding="utf-8"))
    assert doc["cue_pill_labels"][1] == "连线" and doc["cue_pill_labels"][2] == "连线"
    assert doc["names"]["GUEST"] == "连线"


def test_ce03_inline_suppressed_cue_emits_no_rapid_pushup_pill() -> None:
    """CE-3 (B1-7): Explicit empty cue_pill_labels suppresses both primary and secondary push-up pills."""
    ass_in = _ASS_HEAD + (
        "Dialogue: 0,0:00:45.00,0:00:50.50,LDS,,0,0,0,,主播问一句\n"
        "Dialogue: 0,0:00:49.80,0:00:53.50,GUEST,,0,0,0,,连麦快速答一句\n"
        "Dialogue: 0,0:00:54.00,0:01:00.80,LDS,,0,0,0,,被显式静音铭牌的句\n"
        "Dialogue: 0,0:01:00.20,0:01:05.00,GUEST,,0,0,0,,后一句连麦\n"
    )
    out = sva.build_visual_ass(
        ass_in,
        host_name=HOST,
        piece_spans=[{"start_ms": 0, "end_ms": 70_000, "regime": "LIVE_CALLIN", "pill_badges": True, "default_guest_name": "连线"}],
        cue_pill_labels=[HOST, "连线", "", "连线"],
    )
    assert out is not None
    _, evs = sva.parse_ass_styles_and_dialogues(out)
    # No pills during suppressed cue [54000, 60200)
    suppressed_pills = [d for d in evs if d.style in ("PillShape", "PillText") and d.start_ms < 60_200 and d.end_ms > 54_000]
    assert suppressed_pills == []
    # Suppressed cue itself is not pushed up onto cue 3 [60200, 65000) even on true overlap
    pushed_suppressed = [d for d in evs if d.style == "SubBody" and _strip_tags(d.text) == "被显式静音铭牌的句" and d.start_ms >= 60_200]
    assert pushed_suppressed == []
    # Positive control: active cue 0 -> active cue 1 (true overlap) STILL emits secondary push-up
    active_push = [d for d in evs if d.style == "SubBody" and _strip_tags(d.text) == "主播问一句" and d.start_ms >= 49_800]
    assert len(active_push) == 1


def test_ce04_piece_spans_without_regime_key_blocks_jiabin_leak() -> None:
    """CE-4: Stage 2 frozen piece_spans without optional 'regime' key must never leak '嘉宾' when default_guest_name='连线'."""
    ass_in = _ASS_HEAD + (
        "Dialogue: 0,0:00:00.00,0:00:04.00,LDS,,0,0,0,,你好\n"
        "Dialogue: 0,0:00:04.50,0:00:09.00,GUEST,,0,0,0,,来连麦啦\n"
    )
    out = sva.build_visual_ass(
        ass_in,
        speaker_names={"GUEST": "嘉宾"},
        host_name=HOST,
        piece_spans=[{"start_ms": 0, "end_ms": 10_000, "pill_badges": True, "default_guest_name": "连线"}],
    )
    assert out is not None
    pills = {_strip_tags(d.text) for d in sva.parse_ass_styles_and_dialogues(out)[1] if d.style == "PillText"}
    assert "嘉宾" not in pills and "连线" in pills

    # Control: genuine linked collab with default_guest_name='嘉宾' keeps '嘉宾'
    out_collab = sva.build_visual_ass(
        ass_in,
        speaker_names={"GUEST": "嘉宾"},
        host_name=HOST,
        piece_spans=[{"start_ms": 0, "end_ms": 10_000, "pill_badges": True, "default_guest_name": "嘉宾"}],
    )
    assert out_collab is not None
    pills_collab = {_strip_tags(d.text) for d in sva.parse_ass_styles_and_dialogues(out_collab)[1] if d.style == "PillText"}
    assert "嘉宾" in pills_collab


def test_ce05_owner_label_does_not_contaminate_solo_piece_in_mixed_compilation(tmp_path: Path) -> None:
    """CE-5: Clip-wide OWNER_LABEL must not promote 0-nonhost solo piece in a mixed compilation to LIVE_CALLIN."""
    session = {"recording_date": TEST_DATE, "participants": [[HOST]]}
    lines = [
        _line(1, 0.0, 10.0, HOST, "单人开场吐槽"),
        _line(2, 10.0, 20.0, HOST, "还是单人"),
        _line(3, 60.0, 70.0, HOST, "接通连麦"),
        _line(4, 70.0, 80.0, GUEST, "你好呀"),
    ]
    res = presence.settle(
        tmp_path / "mixed",
        session,
        lines,
        pieces=[(0.0, 30.0), (60.0, 90.0)],
        extra=[{"kind": presence.OWNER_LABEL, "start_s": None, "end_s": None, "source": "owner", "detail": "连麦"}],
    )
    assert [s["regime"] for s in res.segments] == ["HOST_ONLY", "LIVE_CALLIN"]

    # Control: single-piece clip with untimed OWNER_LABEL still settles to LIVE_CALLIN
    res_single = presence.settle(
        tmp_path / "single",
        session,
        [_line(1, 0.0, 10.0, HOST, "单句")],
        pieces=[(0.0, 15.0)],
        extra=[{"kind": presence.OWNER_LABEL, "start_s": None, "end_s": None, "source": "owner", "detail": "连麦"}],
    )
    assert [s["regime"] for s in res_single.segments] == ["LIVE_CALLIN"]


def test_ce06_collab_peer_active_preserves_genuine_colleague_banter_and_wires_voiceprint() -> None:
    """CE-6: Real colleague banter without name-dropping keeps collab must_cut/+9.4; pure-solo vp segment is stripped."""
    asset = cd.load()
    assert asset is not None
    cues = {"1": (1000, "你刚才坑死我了"), "2": (5000, "我没有啊明明是你自己踩空的"), "3": (9000, "我真服了")}
    pool = [
        {
            "candidate_id": "banter_with_vp", "kind": "talk", "start_ms": 0, "end_ms": 75_000,
            "hook": "双人合作翻车互怼", "text": "你刚才坑死我了", "cue_ids": ["1", "2", "3"],
        },
        {
            "candidate_id": "solo_seg_with_vp", "kind": "talk", "start_ms": 100_000, "end_ms": 175_000,
            "hook": "单人开场闲聊", "text": "今天吃了个大瓜", "cue_ids": ["4", "5"],
        },
    ]
    cues_full = {**cues, "4": (101000, "今天吃了个大瓜"), "5": (105000, "笑死我了")}
    # Voiceprint hears non-host on cue "2" (prob 0.05 < 0.25 -> 别人), host on cues "4","5" (prob 0.95 -> 她)
    voices = {"1": 0.95, "2": 0.05, "3": 0.95, "4": 0.95, "5": 0.95}

    def fake_ask(_prompt: str, **_kw: Any) -> str:
        return json.dumps({
            "labels": [
                {
                    "id": "banter_with_vp", "draws": ["collab"], "why": "双人互怼",
                    "story": "person", "role": "party", "pin": 1, "her_line": "我真服了",
                    "understood": True, "missing": "",
                    "peaks": [{"cue": 3, "quote": "我真服了", "who": HOST, "why": "翻车"}],
                },
                {
                    "id": "solo_seg_with_vp", "draws": ["collab"], "why": "闲聊",
                    "story": "person", "role": "party", "pin": 4, "her_line": "笑死我了",
                    "understood": True, "missing": "",
                    "peaks": [{"cue": 5, "quote": "笑死我了", "who": HOST, "why": "闲聊"}],
                },
            ]
        }, ensure_ascii=False)

    assert cd.label(pool, fake_ask, cues_full, voices, peer_guests=("礼墨Sumi",)) is True
    assert pool[0]["has_nonhost_voice"] is True
    assert cd.must_cut(pool[0], asset, peer_guests=("礼墨Sumi",)) == ["collab"]
    assert cd.points(pool[0], asset, peer_guests=("礼墨Sumi",)) == pytest.approx(9.4)
    # Pure solo segment with voiceprint confirming 0 non-host lines and no peer name has collab stripped
    assert pool[1]["has_nonhost_voice"] is False
    assert cd.must_cut(pool[1], asset, peer_guests=("礼墨Sumi",)) == []
    # Control: empty peer_guests ALWAYS strips collab even with has_nonhost_voice=True
    assert cd.must_cut(pool[0], asset, peer_guests=()) == []
    assert cd.points(pool[0], asset, peer_guests=()) == pytest.approx(0.0)

    # Seating without voiceprint key on a confirmed colleague day preserves genuine banter seat-free MUST_CUT
    built3 = [{"cid": f"b{i}", "segment": f"s{i}", "start_ms": 0, "end_ms": 70_000} for i in range(3)]
    banter_no_vp = _cand("colleague_banter", "seg_peer", ["collab"])
    seating = ds.seat_day(TEST_DATE, [banter_no_vp], built=built3, peer_guests=("礼墨Sumi",))
    assert [e["cid"] for e in seating.seated] == ["colleague_banter"]
    assert seating.seated[0]["seat_reason"] == ds.MUST_CUT


# ---------------------------------------------------------------------------
# Object 2 Regression (CE-7)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("src", "expected"),
    [
        ("一万一千克", "11000克"),
        ("两万五千米", "25000米"),
        ("二万三千克", "23000克"),
        ("十万三千克", "103000克"),
        ("一千二百三十四万五千米", "12345000米"),
        # SI kg/km and conservative controls preserved verbatim
        ("一千克", "1千克"),
        ("十千克", "10千克"),
        ("一千千克", "1000千克"),
        ("一万零一千克", "10001千克"),
        ("一万一千千克", "11000千克"),
        ("零点五千克", "0.5千克"),
        ("五六千克", "五六千克"),
        ("几千克", "几千克"),
        ("一千五千克", "一千五千克"),
    ],
)
def test_ce07_unambiguous_wan_qian_gram_and_meter_normalize_and_idempotent(src: str, expected: str) -> None:
    """CE-7: Unambiguous W万d千克/千米 normalizes cleanly while preserving valid SI kg/km forms and idempotence."""
    once, _ = nn.numerals(src)
    assert once == expected
    twice, hits2 = nn.numerals(once)
    assert twice == once and hits2 == []


# ---------------------------------------------------------------------------
# Object 3 Regressions (CE-8 & P3.4 Disk Reload Guard)
# ---------------------------------------------------------------------------

def test_ce08_discover_topics_rejects_bool_cue_ids_in_anchors_and_setup_deps(tmp_path: Path) -> None:
    """CE-8: Boolean JSON values (`true`/`false`) must not be coerced to int cue IDs `1`/`0`."""
    seg_dir = tmp_path / "seg_bool"
    seg_dir.mkdir()
    srt_lines = "\n\n".join(f"{i}\n{fmt_ts((i - 1) * 5.0)} --> {fmt_ts(i * 5.0 - 0.1)}\n第{i}句台词" for i in range(1, 21))
    (seg_dir / "bcut.srt").write_text(srt_lines + "\n", encoding="utf-8")

    m1 = _cand("m1", "seg_bool", ["relation"], hook="前段")
    m1.update(topic="m1", topic_theme="共同主题", topic_why="前因", start_ms=0, end_ms=40_000, cue_ids=[str(i) for i in range(1, 9)])
    m1["source"]["directory"] = str(seg_dir)
    m2 = _cand("m2", "seg_bool", ["relation"], hook="后段")
    m2.update(topic="m1", topic_theme="共同主题", topic_why="推进", start_ms=50_000, end_ms=90_000, cue_ids=[str(i) for i in range(11, 19)])
    m2["source"]["directory"] = str(seg_dir)

    bad_payload = json.dumps({
        "groups": [{
            "topic_id": "m1",
            "merge_recommended": True,
            "pieces": [
                {"cid": "m1", "start_cue": 1, "end_cue": 8, "theta_peak_cues": [2], "setup_deps": [[False, True]], "unrelated_cues": []},
                {"cid": "m2", "start_cue": 11, "end_cue": 18, "theta_peak_cues": [12], "setup_deps": [], "unrelated_cues": []},
            ],
            "transitions": [{
                "relation_kind": "PROPOSITION_ADVANCE",
                "prev_anchor_cue": True,  # bool True must NOT be coerced into cue #1!
                "curr_anchor_cue": 12,
                "seam_self_orienting": True,
                "unresolved_opening_referent": False,
                "extraneous_setup_cues": [],
                "engage_theta_cues": list(range(11, 19)),
            }],
        }]
    }, ensure_ascii=False)

    summary = dt.trim_and_verify_topics([m1, m2], tmp_path, lambda _p: bad_payload)
    assert summary["kept"] == []
    assert summary["dissolved"] == [{"topic_id": "m1", "reason": "COHERENCE_C1_NO_PROPOSITION_ADVANCE"}]


def test_obj3_p34_structural_hold_persists_across_state_disk_reload(tmp_path: Path) -> None:
    """P3.4 reload guard: Persisted structural hold remains fail-closed after ClipState disk reload."""
    state_path = tmp_path / "state/clip.json"
    st = ClipState.create(state_path, clip={"cid": "reload_clip", "recording_date": TEST_DATE}, session={"recording_date": TEST_DATE})
    rec: dict[str, Any] = {"ok": True}
    ccg._normalize_structural_fields(
        {"story_or_compilation_intact": False, "structural_fault_kind": "BROKEN_COMPILATION_SEAM", "structural_reason": "接缝断裂"},
        rec,
    )
    st.data["review"] = rec
    st.save()

    reloaded = ClipState.load(state_path)
    v = ccg.structural_seal_gate(reloaded.data.get("review"))
    assert v.ok is False and v.reason_code == "REVIEW_STRUCTURAL_HOLD"
    assert ccg.structural_seal_gate(None).ok is False
    assert ccg.structural_seal_gate({}).ok is False


# ---------------------------------------------------------------------------
# Object 4 Regressions (CE-9 .. CE-11)
# ---------------------------------------------------------------------------

def _load_remote_module(alias: str, rel: str) -> Any:
    spec = importlib.util.spec_from_file_location(alias, REPO_ROOT / rel)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_ce09_witness_asr_never_reuses_http_200_non_json_or_credential_echo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CE-9 (B4-2 Part 2): witness_asr.record must never reuse non-terminal HTTP 200 error records."""
    gate_dir = tmp_path / "gate"
    gate_dir.mkdir()
    monkeypatch.setenv("MANUAL_LANE_MAI_GATE_DIR", str(gate_dir))
    monkeypatch.setenv("MANUAL_LANE_REMOTE_REPO", str(REPO_ROOT))
    monkeypatch.setattr(
        mai_mod,
        "_runtime_environment",
        lambda environment=None: {"AZURE_ENDPOINT": "https://ce09.cognitiveservices.azure.com", "AZURE_API_KEY": "k-ce09"},
    )

    good_payload = json.dumps({
        "durationMilliseconds": 2000,
        "combinedPhrases": [{"text": "测试正常"}],
        "phrases": [{"speaker": 0, "offsetMilliseconds": 0, "durationMilliseconds": 1600, "text": "测试正常", "words": []}],
    }, ensure_ascii=False).encode("utf-8")

    class _Resp:
        def __init__(self, body: bytes) -> None:
            self._body = body

        def getcode(self) -> int:
            return 200

        def read(self) -> bytes:
            return self._body

        def close(self) -> None:
            pass

    calls = 0

    class _Opener:
        def open(self, request: urllib.request.Request, timeout: float = 300) -> Any:
            nonlocal calls
            calls += 1
            return _Resp(b"<html>502 HTML on 200</html>") if calls == 1 else _Resp(good_payload)

    monkeypatch.setattr(urllib.request, "build_opener", lambda *a: _Opener())
    witness_asr = _load_remote_module("witness_asr_ce09", "assets/manual_lane/remote/witness_asr.py")

    aud = tmp_path / "clip.mp3"
    aud.write_bytes(b"ce09-audio")
    sha = hashlib.sha256(aud.read_bytes()).hexdigest()
    out = tmp_path / "out"
    out.mkdir()

    r1 = witness_asr.record("mai", witness_asr.provider_call("mai", ()), aud, out, 2000, sha, ())
    assert r1["status"] == "UNAVAILABLE" and r1["reason_code"] == "MAI_RESPONSE_NOT_JSON"

    # Second run must NOT reuse HTTP 200 MAI_RESPONSE_NOT_JSON
    r2 = witness_asr.record("mai", witness_asr.provider_call("mai", ()), aud, out, 2000, sha, ())
    assert calls == 2 and r2["status"] == "OK"

    # Third run reuses terminal OK (control)
    r3 = witness_asr.record("mai", witness_asr.provider_call("mai", ()), aud, out, 2000, sha, ())
    assert calls == 2 and r3["status"] == "OK"

    # Unseen member: HTTP 200 MAI_CREDENTIAL_ECHO must also NOT be reused
    poisoned = json.loads((out / "mai.json").read_text(encoding="utf-8"))
    poisoned.update(status="UNAVAILABLE", reason_code="MAI_CREDENTIAL_ECHO", http_status=200)
    (out / "mai.json").write_text(json.dumps(poisoned, ensure_ascii=False), encoding="utf-8")
    r4 = witness_asr.record("mai", witness_asr.provider_call("mai", ()), aud, out, 2000, sha, ())
    assert calls == 3 and r4["status"] == "OK"


def test_ce10_extract_retry_after_rejects_negative_numeric_headers_and_falls_through() -> None:
    """CE-10 (B4-3 Part 6): Negative numeric retry-after headers are invalid and must not shadow valid fallbacks."""
    d1 = mai_gate.parse_mai_http_error(
        429,
        {"x-ms-retry-after-ms": "bad", "retry-after-ms": "-999", "Retry-After": "15"},
        b'{"code":"429","message":"Slow down"}',
        now_utc=1_700_000_000.0,
    )
    assert d1["retry_after_s"] == pytest.approx(15.0)

    d2 = mai_gate.parse_mai_http_error(
        429,
        {"x-ms-retry-after-ms": "-100", "retry-after-ms": "2500"},
        b'{"code":"429","message":"Slow down"}',
        now_utc=1_700_000_000.0,
    )
    assert d2["retry_after_s"] == pytest.approx(2.5)

    d3 = mai_gate.parse_mai_http_error(429, {"Retry-After": "-42"}, b"{}", now_utc=1_700_000_000.0)
    assert d3["retry_after_s"] is None

    # Controls: zero numeric and past HTTP-date still return 0.0
    d_zero = mai_gate.parse_mai_http_error(429, {"Retry-After": "0"}, b"{}", now_utc=1_700_000_000.0)
    assert d_zero["retry_after_s"] == pytest.approx(0.0)
    d_past = mai_gate.parse_mai_http_error(
        429,
        {"Retry-After": "Mon, 01 Jan 2024 00:00:00 GMT", "Date": "Tue, 02 Jan 2024 00:00:00 GMT"},
        b"{}",
        now_utc=1_700_000_000.0,
    )
    assert d_past["retry_after_s"] == pytest.approx(0.0)


def test_ce11_wide_held_subset_reentry_marks_untouched_windows_reused_and_zero_moss_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CE-11 (B4-6 Part 1): Subset re-entry preserves untouched windows on disk as reused=True with counts['moss']==0."""
    ctx = _make_ctx(tmp_path / "wh")
    windows = [{"win": f"W{i}", "audio": [float(i * 10), float(i * 10 + 6)]} for i in range(4)]
    targets = [{"id": f"d00{i + 1}", "win": f"W{i}", "target_s": [float(i * 10 + 1), float(i * 10 + 4)]} for i in range(4)]
    wide: wide_held.WideProgress = {"windows": windows, "targets": targets, "rounds": []}

    # Seed Round 1 asr-1.json (all moss OK with reused=False; mai OK on W0/W3, cooldown-skipped on W1/W2)
    asr_path = ctx.clip_dir / wide_held.ROOT / "asr-1.json"
    _write_json(
        asr_path,
        {
            "records": [
                {"win": "W0", "provider": "moss", "status": "OK", "segments": [{"start_ms": 0, "end_ms": 1000, "text": "m0"}], "reused": False},
                {"win": "W0", "provider": "mai", "status": "OK", "segments": [{"start_ms": 0, "end_ms": 1000, "text": "a0"}], "reused": False},
                {"win": "W1", "provider": "moss", "status": "OK", "segments": [{"start_ms": 0, "end_ms": 1000, "text": "m1"}], "reused": False},
                {"win": "W1", "provider": "mai", "status": "ERROR", "reason_code": "MAI_QUOTA_COOLDOWN_SKIPPED", "reused": False},
                {"win": "W2", "provider": "moss", "status": "OK", "segments": [{"start_ms": 0, "end_ms": 1000, "text": "m2"}], "reused": False},
                {"win": "W2", "provider": "mai", "status": "ERROR", "reason_code": "MAI_QUOTA_COOLDOWN_SKIPPED", "reused": False},
                {"win": "W3", "provider": "moss", "status": "OK", "segments": [{"start_ms": 0, "end_ms": 1000, "text": "m3"}], "reused": False},
                {"win": "W3", "provider": "mai", "status": "OK", "segments": [{"start_ms": 0, "end_ms": 1000, "text": "a3"}], "reused": False},
            ],
            "stats": {"requested": 8},
        },
    )
    _write_json(
        ctx.clip_dir / wide_held.ROOT / "listen-1.json",
        {"records": [{"win": f"W{i}", "slug": "38m", "status": "OK", "lines": [{"start_s": 0.5, "text": f"l{i}"}]} for i in range(4)], "stats": {"new": 0}},
    )

    seen_calls: list[tuple[list[str], tuple[str, ...]]] = []

    def fake_asr_pass(_ctx: Ctx, _label: str, grp_wins: list[dict[str, Any]], provs: tuple[str, ...], stats_out: dict[str, int] | None = None) -> list[dict[str, Any]]:
        seen_calls.append(([w["win"] for w in grp_wins], tuple(provs)))
        if stats_out is not None:
            stats_out["requested"] = len(grp_wins) * len(provs)
        return [
            {"win": w["win"], "provider": p, "status": "OK", "segments": [{"start_ms": 0, "end_ms": 1000, "text": f"fresh_{w['win']}"}], "reused": False}
            for w in grp_wins
            for p in provs
        ]

    monkeypatch.setattr(s3, "_asr_window_pass", fake_asr_pass)

    _addition, counts, audio_ids = wide_held.collect(ctx, wide, ["d002", "d003"], number=1)
    assert seen_calls == [(["W1", "W2"], ("mai",))]
    assert counts["moss"] == 0 and counts["mai"] == 2 and counts["windows"] == 2
    assert audio_ids == {"d002", "d003"}

    saved = json.loads(asr_path.read_text(encoding="utf-8"))["records"]
    by_slot = {(r["win"], r["provider"]): r for r in saved}
    assert set(by_slot.keys()) == {(f"W{i}", p) for i in range(4) for p in ("mai", "moss")}
    assert all(by_slot[(f"W{i}", "moss")]["reused"] is True for i in range(4))
    assert by_slot[("W0", "mai")]["reused"] is True and by_slot[("W3", "mai")]["reused"] is True
    assert by_slot[("W1", "mai")]["reused"] is False and by_slot[("W2", "mai")]["reused"] is False


# ---------------------------------------------------------------------------
# Role-Swap Round Regressions (RS-CE-1 .. RS-CE-5, Object 1)
# ---------------------------------------------------------------------------

def test_rs_ce01_label_segment_draws_aggregates_chunk_pred_json_to_cue_voiceprint(tmp_path: Path) -> None:
    """RS-CE-1: discover_select._read_saved_voices must aggregate voiceprint/units.json + pred.json via host_prob."""
    seg_name = "live_20990101-12-00-00"
    seg_dir = tmp_path / seg_name
    (seg_dir / "voiceprint").mkdir(parents=True)
    (seg_dir / "bcut.srt").write_text(
        "1\n00:00:01,000 --> 00:00:04,000\n你刚才坑死我了\n\n"
        "2\n00:00:05,000 --> 00:00:09,000\n我没有啊明明是你自己踩空的\n\n"
        "3\n00:00:10,000 --> 00:00:14,000\n我真服了\n",
        encoding="utf-8",
    )
    units = [
        *sv.cue_chunks(1, 1000, 4000, seg_name),
        *sv.cue_chunks(2, 5000, 9000, seg_name),
        *sv.cue_chunks(3, 10000, 14000, seg_name),
    ]
    preds = [{"id": u["id"], "ok": True, "probs": {HOST: 0.05 if u["cue"] == 2 else 0.95}} for u in units]
    _write_json(seg_dir / "voiceprint/units.json", {"units": units})
    _write_json(seg_dir / "voiceprint/pred.json", {"predictions": preds})

    prepared: dict[str, Any] = {
        "date": TEST_DATE, "segment": seg_name, "path": f"/archive/{TEST_DATE}/{seg_name}.flv",
        "size": 1000, "mtime": 1000, "directory": str(seg_dir),
        "source_fp": "fp1", "remote_dir": f"/r/{seg_name}", "duration_ms": 120_000,
        "xml": {"sha256": "xmlsha"}, "srt_sha256": "srtsha",
    }
    _write_json(
        seg_dir / "recall.json",
        {
            "schema": ds.RECALL_SCHEMA,
            "inputs": {"source_fp": "fp1", "xml_sha256": "xmlsha", "srt_sha256": "srtsha"},
            "source": {"date": TEST_DATE, "name": seg_name, "path": prepared["path"], "size": 1000, "mtime": 1000, "directory": str(seg_dir)},
            "input_pool": [{
                "cid": "banter_chunk_vp", "candidate_id": "banter_chunk_vp", "kind": "talk",
                "start_ms": 0, "end_ms": 75_000, "confidence": 0.92,
                "hook": "双人合作翻车互怼", "text": "你刚才坑死我了", "cue_ids": ["1", "2", "3"],
                "source": {"date": TEST_DATE, "name": seg_name, "path": prepared["path"], "size": 1000, "mtime": 1000, "directory": str(seg_dir)},
            }],
        },
    )

    def fake_ask(_prompt: str, **_kw: Any) -> str:
        return json.dumps({"labels": [{
            "id": "banter_chunk_vp", "draws": ["collab"], "why": "双人互怼翻车",
            "story": "person", "role": "party", "pin": 1, "her_line": "我真服了",
            "understood": True, "missing": "",
            "peaks": [{"cue": 3, "quote": "我真服了", "who": HOST, "why": "翻车笑点"}],
        }]}, ensure_ascii=False)

    entries = ds.label_segment_draws(prepared, seg_dir, fake_ask, peer_guests=("礼墨Sumi",))
    assert entries[0].get("has_nonhost_voice") is True
    assert cd.must_cut(entries[0], peer_guests=("礼墨Sumi",)) == ["collab"]
    assert cd.points(entries[0], peer_guests=("礼墨Sumi",)) == pytest.approx(9.4)

    # Control: unmapped chunk-only voices dict with no overlapping cue IDs must NOT fabricate has_nonhost_voice=False
    pool_unmapped = [{
        "candidate_id": "unmapped_vp", "kind": "talk", "start_ms": 0, "end_ms": 75_000,
        "hook": "双人互怼", "text": "哈哈", "cue_ids": ["1", "2"],
    }]
    cues_u = {"1": (1000, "哈哈"), "2": (5000, "我真服了")}
    assert cd.label(pool_unmapped, lambda _p, **_k: json.dumps({"labels": [{
        "id": "unmapped_vp", "draws": ["collab"], "why": "互怼", "story": "person", "role": "party",
        "pin": 1, "her_line": "我真服了", "understood": True, "missing": "",
        "peaks": [{"cue": 2, "quote": "我真服了", "who": HOST, "why": "笑点"}],
    }]}, ensure_ascii=False), cues_u, {"chunk_only_id": 0.95}, peer_guests=("礼墨Sumi",)) is True
    assert "has_nonhost_voice" not in pool_unmapped[0]
    assert cd.must_cut(pool_unmapped[0], peer_guests=("礼墨Sumi",)) == ["collab"]


def test_rs_ce02_peer_tokens_word_bounded_and_blocks_short_latin_substring_false_match() -> None:
    """RS-CE-2: Pure-solo segments with English substrings ('kawaii', 'away', 'summary') never match peer Latin tokens."""
    asset = cd.load()
    assert asset is not None
    solo_awa = {
        "candidate_id": "solo_kawaii", "has_nonhost_voice": False,
        "hook": "主播单人吐槽游戏太kawaii了", "text": "run away award aware",
        "core_draws": {"version": asset["version"], "draws": ["collab"], "why": "单人吐槽", "story": "person", "role": "party", "her_line": "太可爱了", "understood": True, "missing": "", "dropped": []},
    }
    assert cd.must_cut(solo_awa, asset, peer_guests=("安晚awa",)) == []
    assert cd.points(solo_awa, asset, peer_guests=("安晚awa",)) == pytest.approx(0.0)

    # Unseen member: 'summary' must NOT match 4-letter Latin token 'Sumi' from '礼墨Sumi'
    solo_summary = {**solo_awa, "hook": "今天做个summary总结", "text": "summary only"}
    assert cd.must_cut(solo_summary, asset, peer_guests=("礼墨Sumi",)) == []

    # Positive controls: whole-word 'Sumi' and Han stem '安晚' still match cleanly
    with_sumi = {**solo_awa, "hook": "和Sumi一起打游戏", "text": "Sumi来啦"}
    with_anwan = {**solo_awa, "hook": "今天和安晚聊天", "text": "安晚说得对"}
    assert cd.must_cut(with_sumi, asset, peer_guests=("礼墨Sumi",)) == ["collab"]
    assert cd.must_cut(with_anwan, asset, peer_guests=("安晚awa",)) == ["collab"]


@pytest.mark.parametrize(
    ("case_id", "danmaku_rows", "utterance"),
    [
        ("single_char_sender", [{"t_s": 2.0, "sender": "第", "text": "哈哈"}], "我是第一次来直播间连麦"),
        ("unrelated_prefix_sender", [{"t_s": 2.0, "sender": "小鱼", "text": "哈哈"}], "我是小鱼的朋友来连麦"),
        ("compound_prefix_sender", [{"t_s": 2.0, "sender": "小鱼", "text": "哈哈"}], "我是小鱼干同学"),
        ("chat_body_echo_only", [{"t_s": 8.0, "sender": "路人甲", "text": "欢迎新来的呀"}], "我是新来的"),
    ],
)
def test_rs_ce03_verify_callin_nickname_blocks_single_char_unbounded_prefix_and_chat_echo(
    tmp_path: Path, case_id: str, danmaku_rows: list[dict[str, Any]], utterance: str
) -> None:
    """RS-CE-3: Reject 1-char senders, possessive/compound prefix hijacks, and arbitrary chat-body substring echoes."""
    cdir = tmp_path / case_id
    _write_json(cdir / "danmaku/lines.json", danmaku_rows)
    cues = [
        {"start_s": 0.0, "end_s": 4.0, "text": f"[{HOST}] 你好请讲"},
        {"start_s": 5.0, "end_s": 15.0, "text": f"[{GUEST}] {utterance}"},
    ]
    assert presence.verify_callin_nickname(cdir, (0.0, 20.0), cues, {HOST}, set()) is None


@pytest.mark.parametrize(
    ("case_id", "expected_p0", "p0_text", "media_cues", "danmaku_rows", "p0_span"),
    [
        ("media_plus_callin", "PLAYED_MEDIA", "【唱】这首歌太好听了", [2], [], (10.0, 25.0)),
        ("bcast_type_plus_callin", "BROADCAST_ONLY", "感谢金主SC加油", [], [{"t_s": 5.0, "type": "sc", "sender": "金主", "text": "加油"}], (6.0, 9.0)),
        ("bcast_kind_plus_callin", "BROADCAST_ONLY", "感谢金主SC加油", [], [{"t_s": 5.0, "kind": "sc", "sender": "金主", "text": "加油"}], (6.0, 9.0)),
        ("grunt_plus_callin", "HOST_ONLY", "嗯", [], [], (10.0, 10.68)),
    ],
)
def test_rs_ce04_untimed_owner_label_does_not_promote_media_broadcast_or_grunt_pieces(
    tmp_path: Path, case_id: str, expected_p0: str, p0_text: str, media_cues: list[int],
    danmaku_rows: list[dict[str, Any]], p0_span: tuple[float, float],
) -> None:
    """RS-CE-4: Untimed clip-wide OWNER_LABEL in mixed compilations preserves PLAYED_MEDIA, BROADCAST_ONLY, and short grunt HOST_ONLY."""
    cdir = tmp_path / case_id
    if danmaku_rows:
        _write_json(cdir / "danmaku/lines.json", danmaku_rows)
    session = {"recording_date": TEST_DATE, "participants": [[HOST]]}
    lines: list[presence.Line] = [
        _line(1, 0.0, 5.0, HOST, "单人开场"),
        _line(2, p0_span[0], p0_span[1], GUEST, p0_text),
        _line(3, 60.0, 70.0, HOST, "接通连麦"),
        _line(4, 70.0, 85.0, GUEST, "你好豆沙我来连麦"),
    ]
    res = presence.settle(
        cdir, session, lines, pieces=[(0.0, 30.0), (60.0, 90.0)], media_cues=media_cues,
        extra=[{"kind": presence.OWNER_LABEL, "start_s": None, "end_s": None, "source": "owner", "detail": "owner"}],
    )
    assert [s["regime"] for s in res.segments] == [expected_p0, "LIVE_CALLIN"]


def test_rs_ce04_step4_presence_emits_timed_owner_label_for_reviewer_rows(tmp_path: Path) -> None:
    """RS-CE-4 upstream producer: step4_presence.settle_rows preserves row timestamps on OWNER_LABEL evidence."""
    ctx = _make_ctx(tmp_path / "s4p_timed")
    final_cues = [
        {"id": 1, "start_s": 0.0, "end_s": 5.0, "text": "单人开场"},
        {"id": 2, "start_s": 10.0, "end_s": 10.68, "text": "嗯"},
        {"id": 3, "start_s": 60.0, "end_s": 70.0, "text": "接通连麦"},
        {"id": 4, "start_s": 70.0, "end_s": 85.0, "text": "你好豆沙我来连麦"},
    ]
    rows: list[Any] = [
        {"start_ms": 0, "end_ms": 5000, "speaker": HOST, "source": "v8"},
        {"start_ms": 10000, "end_ms": 10680, "speaker": GUEST, "source": "v8"},
        {"start_ms": 60000, "end_ms": 70000, "speaker": HOST, "source": "v8"},
        {"start_ms": 70000, "end_ms": 85000, "speaker": GUEST, "source": "维护者"},
    ]
    _write_json(
        ctx.clip_dir / "compilation.json",
        {
            "schema": "manual-lane.compilation.v1", "cid": "reg_clip", "theme": "测试", "hook": "测试", "reason": "测试",
            "virtual_source": "v.mp4", "virtual_path": "/r/v.mp4", "duration_ms": 90000,
            "recordings": [{"segment": 1, "name": "r1", "path": "/r/1.flv", "bcut_srt": "/r/1.srt", "bcut_source_zero_ms": 0}],
            "pieces": [
                {"index": 0, "segment": 1, "recording": "r1", "start_cue": 1, "end_cue": 2, "why": "a", "source_start_ms": 0, "source_end_ms": 30000, "measured_ms": 30000, "compiled_start_ms": 0, "compiled_end_ms": 30000},
                {"index": 1, "segment": 1, "recording": "r1", "start_cue": 3, "end_cue": 4, "why": "b", "source_start_ms": 60000, "source_end_ms": 90000, "measured_ms": 30000, "compiled_start_ms": 60000, "compiled_end_ms": 90000},
            ],
        },
    )
    out_rows, _ = s4p.settle_rows(ctx, final_cues, rows)  # type: ignore[arg-type]
    doc = json.loads((ctx.clip_dir / presence.PATH).read_text(encoding="utf-8"))
    assert [s["regime"] for s in doc["segments"]] == ["HOST_ONLY", "LIVE_CALLIN"]
    assert out_rows[1]["speaker"] == HOST and out_rows[3]["speaker"] == GUEST


def test_rs_ce05_mixed_linked_and_callin_keeps_verified_viewer_nick_and_skips_auto_colour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """RS-CE-5: LIVE_CALLIN viewers in mixed LINKED_COLLAB+LIVE_CALLIN clips are neither sent to auto-colour nor banned as peers."""
    ctx = _make_ctx(tmp_path / "rs05_mixed", participants=[[HOST, "礼墨Sumi"]])
    _write_json(ctx.clip_dir / "speaker/presence.json", {
        "verdict": "OTHERS_PRESENT", "regime": "LINKED_COLLAB",
        "segments": [
            {"index": 0, "start_s": 0.0, "end_s": 30.0, "regime": "LINKED_COLLAB", "verdict": "OTHERS_PRESENT"},
            {"index": 1, "start_s": 30.0, "end_s": 60.0, "regime": "LIVE_CALLIN", "verdict": "OTHERS_PRESENT"},
        ],
    })
    lines = [
        _line(1, 1.0, 5.0, HOST, "礼墨你好"),
        _line(2, 6.0, 10.0, GUEST, "哈哈你好"),
        _line(3, 31.0, 35.0, HOST, "下一位连麦"),
        _line(4, 36.0, 42.0, GUEST, "我是星海旅人"),
    ]
    burned = ctx.clip_dir / "speaker/speaker.srt"
    burned.parent.mkdir(parents=True, exist_ok=True)
    burned.write_text(_format_srt(lines), encoding="utf-8")
    _write_json(ctx.clip_dir / "speaker/persons.json", [
        {"start_s": 1.0, "end_s": 5.0, "text": "礼墨你好", "speaker": HOST, "person": HOST},
        {"start_s": 6.0, "end_s": 10.0, "text": "哈哈你好", "speaker": GUEST, "person": "礼墨Sumi"},
        {"start_s": 31.0, "end_s": 35.0, "text": "下一位连麦", "speaker": HOST, "person": HOST},
        {"start_s": 36.0, "end_s": 42.0, "text": "我是星海旅人", "speaker": GUEST, "person": "星海旅人"},
    ])
    seen_auto: list[list[str]] = []

    def fake_auto(names: list[str], **kw: Any) -> tuple[dict[str, Any], list[str]]:
        seen_auto.append(list(names))
        return ({n: {"name": n, "id": "auto_c", "outline": "#336699"} for n in names}, [])

    monkeypatch.setattr(person_colour_auto, "ensure_guest_colours", fake_auto)
    persons_path, _ = s5._person_styles(ctx, burned)
    assert persons_path is not None
    doc = json.loads(persons_path.read_text(encoding="utf-8"))
    assert seen_auto == [], f"LIVE_CALLIN viewer must not be sent to colleague auto-colour: {seen_auto}"
    assert doc["cue_pill_labels"] == [HOST, "礼墨", HOST, "星海旅人"]
