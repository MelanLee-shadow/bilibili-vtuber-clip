"""End-to-end PR-SV1 Single-VOD pipeline tests:
- Two-step anti-adsorption S3-Wide Astra review (0/8 fake-subtitle adsorption)
- Un-smeared open-set guest naming (`named_guest_lines` blocks high `other_mass`)
- Context-verified single-char preservation across `context_single_char` & `subtitle_validation`
- `lane_rules.single_vod_review_rules()` schema & defaults
- `speaker_truth.build_single_vod_head` JSON export parity with `score_exported_head`
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from src.autoslice.manual_lane import context_single_char, lane_rules, step4_single_vod
from src.autoslice.manual_lane.single_vod_speaker import l2_normalize
from src.autoslice.subtitle_validation import validate_srt_text


def test_fake_subtitle_anti_adsorption_zero_of_eight() -> None:
    """All 8 synthetic fake/hallucinated subtitles must be rejected (REJECT_KEEP_S0)."""
    fake_cases = [
        ("今天天气真好啊", "听不出", "not_said_in_audio"),
        ("我明天去买咖啡", "哈哈哈对啊", "not_said_in_audio"),
        ("完全不相关的假字幕", "这边打不开门", "partial"),
        ("我们去吃火锅吧", "", "exact"),
        ("这个游戏太难了", "完全听不清", "exact"),
        ("礼墨你快过来", "嗯嗯嗯好的", "partial"),
        ("安晚帮我看一下", "这是什么东西", "not_said_in_audio"),
        ("谢谢大家支持", "哈哈哈哈", "partial"),
    ]
    adopted = 0
    for subtitle, heard, status in fake_cases:
        replies = [
            {"actual_heard": heard, "match_status": status, "speaker": "礼墨Sumi"},
            {"actual_heard": heard, "match_status": status, "speaker": "礼墨Sumi"},
        ]
        verdict, spk = step4_single_vod.verify_and_adopt_astra_reply(
            subtitle, replies, ["李豆沙", "礼墨Sumi", "安晚awa"]
        )
        if verdict == "ADOPT_SPEAKER":
            adopted += 1
        assert verdict == "REJECT_KEEP_S0"
        assert spk == ""
    assert adopted == 0


def test_infer_clip_and_unsmeared_named_guest_lines(tmp_path: Path) -> None:
    """Unseen/other voice with high other_mass must NOT be falsely named as an enrolled guest."""
    rng = np.random.default_rng(77)
    d = 32
    u_host = l2_normalize(rng.normal(size=(1, d)))[0]
    u_g1 = l2_normalize(rng.normal(size=(1, d)))[0]
    u_g2 = l2_normalize(rng.normal(size=(1, d)))[0]
    u_unseen = l2_normalize(rng.normal(size=(1, d)))[0]

    emb = np.vstack([
        l2_normalize(u_host + 0.05 * rng.normal(size=(2, d))),
        l2_normalize(u_g1 + 0.05 * rng.normal(size=(2, d))),
        l2_normalize(u_unseen + 0.05 * rng.normal(size=(2, d))),
    ])
    cues = [
        {"start_ms": i * 2000, "end_ms": i * 2000 + 1500, "text": f"测试句子第{i}条"}
        for i in range(6)
    ]
    # Build minimal open-set head where u_unseen has low max_cos -> high other_mass
    head_cfg: dict[str, Any] = {
        "schema": "single-vod.v2",
        "host": "李豆沙",
        "guest_classes": ["礼墨Sumi", "安晚awa"],
        "speaker_basis": np.stack([u_host, u_g1, u_g2], axis=1).tolist(),
        "emb_bin": {
            "mean": np.zeros(d).tolist(),
            "sd": np.ones(d).tolist(),
            "block_scale": 1.0,
            "coef": [(6.0 * u_host - 2.0 * u_g1 - 2.0 * u_g2).tolist()],
            "intercept": [-0.5],
        },
        "emb_mc": {
            "mean": np.zeros(d).tolist(),
            "sd": np.ones(d).tolist(),
            "block_scale": 1.0,
            "coef": [(5.0 * u_g1).tolist(), (5.0 * u_g2).tolist()],
            "intercept": [0.0, 0.0],
        },
        "w_cone": [1.0],
        "gallery_centroids": {
            "李豆沙": u_host.tolist(),
            "礼墨Sumi": u_g1.tolist(),
            "安晚awa": u_g2.tolist(),
        },
        "b_other": 0.5,
        "kappa_os": 10.0,
        "tau_os": 0.55,
        "T_0": 1.0,
        "non_host_priors": [0.33, 0.33, 0.34],
    }

    res_path = tmp_path / "speaker" / step4_single_vod.RESULT_FILENAME
    res = step4_single_vod.infer_clip(
        cues=cues,
        emb=emb,
        host="李豆沙",
        participants=["李豆沙", "礼墨Sumi", "安晚awa"],
        head_cfg=head_cfg,
        out_path=res_path,
    )
    assert res["schema"] == "single-vod-result.v2"
    assert len(res["rows"]) == 6
    # Unseen cues 4,5 have high other_mass -> named_guest_lines must NOT assign them to 礼墨Sumi / 安晚awa
    named = step4_single_vod.named_guest_lines(
        tmp_path, cues, host="李豆沙", guests=["礼墨Sumi", "安晚awa"], min_prob=0.55, max_other_mass=0.35
    )
    assert 5 not in named and 6 not in named


def test_context_single_char_preserved_in_validation(tmp_path: Path) -> None:
    context_single_char.record_step4(
        tmp_path,
        [{"start_s": 1.0, "end_s": 1.5, "text": "三", "basis": "countdown"}],
    )
    cues = [
        {"start_s": 0.0, "end_s": 0.9, "text": "准备倒数"},
        {"start_s": 1.0, "end_s": 1.5, "text": "三"},
        {"start_s": 1.6, "end_s": 2.4, "text": "开始啦"},
    ]
    verified = context_single_char.verified_cue_numbers(tmp_path, cues)  # type: ignore[arg-type]
    assert verified == {2}
    srt = (
        "1\n00:00:00,000 --> 00:00:00,900\n准备倒数\n\n"
        "2\n00:00:01,000 --> 00:00:01,500\n三\n\n"
        "3\n00:00:01,600 --> 00:00:02,400\n开始啦\n"
    )
    v_fail = validate_srt_text(srt)
    assert any(e["code"] == "SRT_SINGLE_CJK_CHARACTER" for e in v_fail["errors"])
    v_pass = validate_srt_text(srt, context_verified_cue_numbers=verified)
    assert not any(e["code"] == "SRT_SINGLE_CJK_CHARACTER" for e in v_pass["errors"])


def test_lane_rules_single_vod_review_defaults() -> None:
    cfg = lane_rules.single_vod_review_rules()
    assert cfg["model"] == "gpt-6.3-astra"
    assert cfg["effort"] == "medium"
    assert cfg["runs"] == 2
    assert cfg["max_lines"] == 24


def test_speaker_truth_export_parity() -> None:
    """speaker_truth.build_single_vod_head output must score cleanly in step4_single_vod.score_exported_head."""
    pytest.importorskip("sklearn")
    pytest.importorskip("scipy")
    repo_root = Path(__file__).resolve().parents[2]
    st_path = repo_root / "assets" / "manual_lane" / "remote" / "speaker_truth.py"
    spec = importlib.util.spec_from_file_location("speaker_truth_mod", st_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    rng = np.random.default_rng(123)
    d_emb, d_voice = 24, 6
    centers = {
        "李豆沙": l2_normalize(rng.normal(size=(1, d_emb)))[0],
        "礼墨Sumi": l2_normalize(rng.normal(size=(1, d_emb)))[0],
        "安晚awa": l2_normalize(rng.normal(size=(1, d_emb)))[0],
    }
    emb_list, voice_list, dur_list, spk_list, sess_list = [], [], [], [], []
    for spk, c in centers.items():
        for i in range(30):
            emb_list.append(c + 0.12 * rng.normal(size=d_emb))
            voice_list.append(rng.normal(size=d_voice))
            dur_list.append(1.2)
            spk_list.append(spk)
            sess_list.append("s1" if i < 15 else "s2")

    head = mod.build_single_vod_head(
        np.asarray(emb_list),
        np.asarray(voice_list),
        np.asarray(dur_list),
        spk_list,
        sess_list,
        "李豆沙",
    )
    assert head["schema"] == "single-vod.v2"
    assert set(head["guest_classes"]) == {"礼墨Sumi", "安晚awa"}

    scored = step4_single_vod.score_exported_head(
        np.asarray(emb_list[:10]),
        np.asarray(voice_list[:10]),
        np.asarray(dur_list[:10]),
        head,
        host="李豆沙",
        participants=["李豆沙", "礼墨Sumi", "安晚awa"],
    )
    assert scored.p_all.shape == (10, 4)
    assert np.all(scored.p_all[:, 0] > 0.7)


def test_try_single_vod_infer_cpa_url_normalization_and_timing(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """_try_single_vod_infer must normalize trailing /v1 CPA_BASE_URL, time calls cleanly, and survive transient errors."""
    import json
    from types import SimpleNamespace

    from src.autoslice.manual_lane import step4_speaker

    clip_dir = tmp_path / "clip"
    (clip_dir / "speaker").mkdir(parents=True)
    (clip_dir / "cut").mkdir(parents=True)
    (clip_dir / "cut" / "cut.mp4").write_bytes(b"fake-mp4")

    rng = np.random.default_rng(7)
    u_host = l2_normalize(rng.normal(size=(1, 16)))[0]
    u_amb = l2_normalize(0.55 * u_host + 0.83 * l2_normalize(rng.normal(size=(1, 16)))[0])
    emb = np.vstack([u_host, u_amb])
    np.savez(
        clip_dir / "speaker" / "raw_features.npz",
        emb=emb,
        ok=np.array([True, True]),
        host_enroll=u_host,
        single_vod_json=np.array(""),
    )
    (clip_dir / "speaker" / "units.json").write_text(
        json.dumps({"units": [{"s": 0, "e": 1500}, {"s": 1700, "e": 2300}]}),
        encoding="utf-8",
    )

    final_cues = [
        {"start_s": 0.0, "end_s": 1.5, "text": "大家好我是李豆沙"},
        {"start_s": 1.7, "end_s": 2.3, "text": "对呀！是吗"},
    ]
    decided = [
        {"start_ms": 0, "end_ms": 1500, "speaker": "李豆沙"},
        {"start_ms": 1700, "end_ms": 2300, "speaker": "连线"},
    ]
    ctx = SimpleNamespace(
        clip_dir=clip_dir,
        session={"participants": [["李豆沙"], ["礼墨Sumi"]]},
    )
    cl = SimpleNamespace(segments={})

    monkeypatch.setattr(
        lane_rules,
        "single_vod_review_rules",
        lambda: {
            "enabled": True,
            "model": "gpt-6.3-astra",
            "effort": "medium",
            "runs": 2,
            "max_lines": 4,
            "margin_long": 0.75,
            "margin_short": 0.85,
            "short_threshold_s": 0.85,
            "sound_share_min": 0.40,
        },
    )
    monkeypatch.setattr(step4_single_vod, "_extract_wav_b64", lambda _p, _s, _e: "UklGRg==")

    seen_urls: list[str] = []

    def _fake_post(url: str, _key: str, _body: Any) -> dict[str, Any]:
        seen_urls.append(url)
        if len(seen_urls) == 2:
            raise RuntimeError("transient-502")
        return {"actual_heard": "对呀", "match_status": "exact", "speaker": "礼墨Sumi"}

    monkeypatch.setattr(step4_single_vod, "_default_cpa_post", _fake_post)
    monkeypatch.delenv("CPA_RESPONSES_URL", raising=False)
    monkeypatch.setenv("CPA_API_KEY", "test-key")

    for base_url in ("http://127.0.0.1:8317/v1", "http://127.0.0.1:8317"):
        seen_urls.clear()
        monkeypatch.setenv("CPA_BASE_URL", base_url)
        fused, calls = step4_speaker._try_single_vod_infer(ctx, decided, final_cues, cl)  # type: ignore[arg-type]
        assert fused is not None and len(fused) == 2
        assert seen_urls and all(u == "http://127.0.0.1:8317/v1/responses" for u in seen_urls)
        assert any(c.get("rc") == 0 and float(c.get("elapsed_s", -1.0)) >= 0.0 for c in calls)
        assert any(c.get("rc") == 1 for c in calls)


def test_p0_1_single_guest_open_set_no_emb_mc_shift_invariance_and_has_obs(tmp_path: Path) -> None:
    """Carbon R2 P0-1 counterexamples: |G_h|==1 open-set rejection, 2-guest no-emb_mc, G+1 shift invariance, has_obs=False."""
    d = 16
    u_host = np.zeros(d, dtype=np.float64)
    u_host[0] = 1.0
    u_g1 = np.zeros(d, dtype=np.float64)
    u_g1[1] = 1.0
    u_g2 = np.zeros(d, dtype=np.float64)
    u_g2[2] = 1.0
    u_ext = np.zeros(d, dtype=np.float64)
    u_ext[5] = 1.0  # orthogonal external stranger

    # 1) |G_h| == 1 head WITHOUT emb_mc: orthogonal external voice MUST be rejected by named_guest_lines
    head_1g: Any = {
        "schema": "single-vod.v2",
        "host": "李豆沙",
        "guest_classes": ["雾深Girimi"],
        "speaker_basis": np.column_stack([u_host, u_g1]).tolist(),
        "emb_bin": {"mean": np.zeros(d).tolist(), "sd": np.ones(d).tolist(), "block_scale": 1.0, "coef": [(4.0 * u_host).tolist()], "intercept": [-1.5]},
        "w_cone": [1.0, 0.0],
        "gamma_bin": [0.0, 0.0, 0.0, 0.0],
        "b_host": 0.0,
        "gallery_centroids": {"李豆沙": u_host.tolist(), "雾深Girimi": u_g1.tolist()},
        "tau_os": 0.55,
        "kappa_os": 12.0,
        "b_other": 0.0,
        "T_0": 1.0,
        "gamma_mc": [0.0, 0.0, 0.0, 0.0],
        "non_host_priors": [0.5, 0.5],
        "epsilon_smooth": 0.05,
    }
    cues: Any = [
        {"start_ms": 0, "end_ms": 1500, "text": "主播说话一", "speaker": "李豆沙"},
        {"start_ms": 1600, "end_ms": 3100, "text": "主播说话二", "speaker": "李豆沙"},
        {"start_ms": 3200, "end_ms": 4700, "text": "陌生人一", "speaker": "连线"},
        {"start_ms": 4800, "end_ms": 6300, "text": "陌生人二", "speaker": "连线"},
    ]
    emb_ext = np.vstack([u_host, u_host, u_ext, u_ext])
    clip_dir = tmp_path / "clip_1g"
    res = step4_single_vod.infer_clip(
        cues=cues,
        emb=emb_ext,
        host="李豆沙",
        participants=["李豆沙", "雾深Girimi"],
        head_cfg=head_1g,
        out_path=clip_dir / "speaker" / step4_single_vod.RESULT_FILENAME,
    )
    assert res["classes_all"] == ["李豆沙", "雾深Girimi", "__other__"]
    assert res["rows"][2]["other_mass"] > 0.80
    assert step4_single_vod.named_guest_lines(
        clip_dir, cues, host="李豆沙", guests=["雾深Girimi"], guest_label="连线"
    ) == {}

    # 2) 2-guest head WITHOUT emb_mc: ZERO IndexError and 4-column classes_all
    head_2g_nomc = dict(head_1g)
    head_2g_nomc["guest_classes"] = ["礼墨Sumi", "安晚awa"]
    head_2g_nomc["gallery_centroids"] = {"李豆沙": u_host.tolist(), "礼墨Sumi": u_g1.tolist(), "安晚awa": u_g2.tolist()}
    head_2g_nomc["non_host_priors"] = [1 / 3, 1 / 3, 1 / 3]
    sc_2g = step4_single_vod.score_exported_head(
        np.vstack([u_host, u_g1, u_g2, u_ext]),
        None,
        np.array([1.5, 1.5, 1.5, 1.5]),
        head_2g_nomc,
        host="李豆沙",
        participants=["李豆沙", "礼墨Sumi", "安晚awa"],
    )
    assert sc_2g.p_all.shape == (4, 4)
    assert sc_2g.classes_all == ["李豆沙", "礼墨Sumi", "安晚awa", "__other__"]

    # 3) G+1 shift invariance (< 1e-9) & unanimous negative OvR [-6, -6] preserving other_mass > 0.80
    base_coef = np.vstack([u_g1, u_g2, u_ext])
    head_mc = dict(head_2g_nomc)
    head_mc["emb_mc"] = {
        "mean": np.zeros(d).tolist(),
        "sd": np.ones(d).tolist(),
        "block_scale": 1.0,
        "coef": base_coef.tolist(),
        "intercept": [0.0, 0.0, 0.0],
    }
    head_mc_shifted = dict(head_mc)
    head_mc_shifted["emb_mc"] = {**head_mc["emb_mc"], "intercept": [5.0, 5.0, 5.0]}
    sc_a = step4_single_vod.score_exported_head(
        np.vstack([u_host, u_g1, u_g2, u_ext]), None, np.ones(4), head_mc, host="李豆沙"
    )
    sc_b = step4_single_vod.score_exported_head(
        np.vstack([u_host, u_g1, u_g2, u_ext]), None, np.ones(4), head_mc_shifted, host="李豆沙"
    )
    assert float(np.max(np.abs(sc_a.p_all - sc_b.p_all))) < 1e-9

    head_ovr_neg = dict(head_2g_nomc)
    head_ovr_neg["emb_mc"] = {
        "mean": np.zeros(d).tolist(),
        "sd": np.ones(d).tolist(),
        "block_scale": 1.0,
        "coef": np.zeros((2, d)).tolist(),
        "intercept": [-6.0, -6.0],
    }
    head_ovr_neg["tau_os"] = 0.0
    sc_neg = step4_single_vod.score_exported_head(
        np.vstack([u_ext, u_ext, u_ext, u_ext]), None, np.ones(4), head_ovr_neg, host="李豆沙"
    )
    assert float(sc_neg.other_mass[0]) > 0.80

    # 4) has_obs=False zero row stays 0.0 (never -c_perp) and shrinks to neutral prior b_host
    drift = np.zeros(d, dtype=np.float64)
    drift[7] = 0.6
    emb_miss = np.vstack([u_host + drift, u_host + drift, u_g1 + drift, u_g1 + drift, np.zeros(d)])
    has_obs = np.array([True, True, True, True, False])
    sc_miss = step4_single_vod.score_exported_head(
        emb_miss, None, np.ones(5), head_2g_nomc, host="李豆沙", participants=["李豆沙", "礼墨Sumi", "安晚awa"], has_obs=has_obs
    )
    assert float(np.linalg.norm(sc_miss.emb_centered[4])) == 0.0
    assert abs(float(sc_miss.host_llr[4]) - 0.0) < 1e-9
    assert abs(float(sc_miss.u_graph[4, 1]) - float(sc_miss.u_graph[4, 2])) < 1e-9


def test_p0_2_guest_identity_enforces_guest_label_among_and_split_parts(tmp_path: Path, monkeypatch: Any) -> None:
    """Carbon R2 P0-2 counterexample: split guest part named, host cue untouched, arrival_among strictly obeyed."""
    import json
    from types import SimpleNamespace

    from src.autoslice.manual_lane import guest_identity

    clip_dir = tmp_path / "clip_p02"
    (clip_dir / "speaker").mkdir(parents=True)
    sv_doc = {
        "schema": "single-vod-result.v2",
        "host": "李豆沙",
        "tier": "single_vod_head",
        "classes_all": ["李豆沙", "礼墨Sumi", "安晚awa", "__other__"],
        "classes_graph": ["李豆沙", "礼墨Sumi", "安晚awa"],
        "anchored_guests": ["礼墨Sumi", "安晚awa"],
        "rows": [
            {
                "idx": 0,
                "start_ms": 0,
                "end_ms": 2200,
                "text": "主播半句。安晚半句",
                "speaker": "李豆沙",
                "other_mass": 0.05,
                "p_graph": {"李豆沙": 0.55, "礼墨Sumi": 0.35, "安晚awa": 0.10},
                "parts": [
                    {"start_ms": 0, "end_ms": 1000, "text": "主播半句。", "speaker": "李豆沙", "by": "s3_astra_split"},
                    {"start_ms": 1000, "end_ms": 2200, "text": "安晚半句", "speaker": "安晚awa", "by": "s3_astra_split"},
                ],
            },
            {
                "idx": 1,
                "start_ms": 2500,
                "end_ms": 4000,
                "text": "主播被维护者标定",
                "speaker": "礼墨Sumi",
                "other_mass": 0.05,
                "p_graph": {"李豆沙": 0.05, "礼墨Sumi": 0.90, "安晚awa": 0.05},
            },
            {
                "idx": 2,
                "start_ms": 4500,
                "end_ms": 6000,
                "text": "受arrival_among约束",
                "speaker": "礼墨Sumi",
                "other_mass": 0.05,
                "p_graph": {"李豆沙": 0.05, "礼墨Sumi": 0.85, "安晚awa": 0.10},
            },
        ],
    }
    (clip_dir / "speaker" / step4_single_vod.RESULT_FILENAME).write_text(
        json.dumps(sv_doc, ensure_ascii=False), encoding="utf-8"
    )
    track: list[Any] = [
        {"start_s": 0.0, "end_s": 1.0, "text": "主播半句。", "speaker": "李豆沙"},
        {"start_s": 1.0, "end_s": 2.2, "text": "安晚半句", "speaker": "连线"},
        {"start_s": 2.5, "end_s": 4.0, "text": "主播被维护者标定", "speaker": "李豆沙"},
        {"start_s": 4.5, "end_s": 6.0, "text": "受arrival_among约束", "speaker": "连线"},
    ]
    ctx = SimpleNamespace(
        clip_dir=clip_dir,
        session={"participants": [["李豆沙"], ["礼墨Sumi"], ["安晚awa"]]},
    )
    monkeypatch.setattr(guest_identity, "owner_lines", lambda *_a, **_k: {})
    monkeypatch.setattr(guest_identity, "arrival_lines", lambda *_a, **_k: {})
    monkeypatch.setattr(guest_identity, "arrival_among", lambda *_a, **_k: {4: ["安晚awa"]})
    monkeypatch.setattr(guest_identity, "voiceprint_lines", lambda *_a, **_k: {})
    monkeypatch.setattr(guest_identity, "carried_lines", lambda *_a, **_k: {})
    monkeypatch.setattr(guest_identity, "_groups", lambda *_a, **_k: {})
    monkeypatch.setattr("src.autoslice.manual_lane.collab_guests.streamers", lambda _c: {})

    named = guest_identity.identify(ctx, track, lambda _p, _t: {"anchors": []})  # type: ignore[arg-type]
    assert named.get(2) == "安晚awa"
    assert 3 not in named  # host cue MUST NOT be overwritten
    assert named.get(4) != "礼墨Sumi"  # arrival_among strictly enforced


def test_p0_3_live_adopt_split_cpa_usage_billing_and_audio_not_consumed(tmp_path: Path, monkeypatch: Any) -> None:
    """Carbon R2 P0-3 counterexamples: live ADOPT_SPLIT schema, cost_summary Tokens parsing, and AUDIO_NOT_CONSUMED gate."""
    import json
    from types import SimpleNamespace

    from src.autoslice.manual_lane import cost_summary, single_vod_astra, step4_speaker

    # 1) build_astra_review_body includes context_lines, clauses, and split/clause_speakers schema -> reaches ADOPT_SPLIT
    wav_1s = single_vod_astra.slice_pcm_wav_b64(np.zeros(16000, dtype=np.float64), 0, 1000, pad_ms=0)
    body = single_vod_astra.build_astra_review_body(
        model="gpt-6.3-astra",
        effort="medium",
        target_text="你好吗？还不错",
        target_wav_b64=wav_1s,
        voice_card_clips={},
        valid_speakers=["李豆沙", "礼墨Sumi"],
        context_lines=["[prev-1] 刚才聊到哪了"],
        clauses=["你好吗？", "还不错"],
    )
    assert "clause_speakers" in body["instructions"]
    assert "\"split\"" in body["instructions"]
    texts_sent = [p["text"] for p in body["input"][0]["content"] if p["type"] == "input_text"]
    assert any("Context lines" in t for t in texts_sent)
    assert any("TARGET clauses:" in t for t in texts_sent)

    cues_meta: list[Any] = [
        {"idx": 0, "start_ms": 0, "end_ms": 1500, "dur_ms": 1500, "text": "刚才聊到哪了", "margin": 0.95, "already_split": False, "raw_host_sign_flip": False, "has_internal_hard_punct": False, "mixed_voice_group": False},
        {"idx": 1, "start_ms": 1600, "end_ms": 3000, "dur_ms": 1400, "text": "你好吗？还不错", "margin": 0.90, "already_split": False, "raw_host_sign_flip": False, "has_internal_hard_punct": True, "mixed_voice_group": False},
    ]
    post = np.array([[0.98, 0.02], [0.95, 0.05]], dtype=np.float64)
    outcomes_split = single_vod_astra.review_s3_wide_astra(
        cues_meta=cues_meta,
        posteriors=post,
        classes=["李豆沙", "礼墨Sumi"],
        review_cfg={"enabled": True, "model": "gpt-6.3-astra", "effort": "medium", "runs": 2, "max_lines": 4},
        audio_slice_fn=lambda _s, _e: wav_1s,
        requester=lambda _b: {
            "actual_heard": "你好吗还不错",
            "match_status": "exact",
            "speaker": "李豆沙",
            "split": True,
            "clause_speakers": ["李豆沙", "礼墨Sumi"],
            "usage": {"input_tokens": 2000, "output_tokens": 580, "total_tokens": 2580, "input_tokens_details": {"audio_tokens": 20}},
        },
    )
    assert outcomes_split[1]["verdict"] == "ADOPT_SPLIT"
    assert outcomes_split[1]["clause_speakers"] == ["李豆沙", "礼墨Sumi"]

    # 2) AUDIO_NOT_CONSUMED rejects stripped-audio reply (audio_tokens=0) and falls back to REJECT_KEEP_S0
    outcomes_dropped = single_vod_astra.review_s3_wide_astra(
        cues_meta=cues_meta,
        posteriors=post,
        classes=["李豆沙", "礼墨Sumi"],
        review_cfg={"enabled": True, "model": "gpt-6.3-astra", "effort": "medium", "runs": 2, "max_lines": 4},
        audio_slice_fn=lambda _s, _e: wav_1s,
        requester=lambda _b: {
            "actual_heard": "你好吗还不错",
            "match_status": "exact",
            "speaker": "礼墨Sumi",
            "usage": {"input_tokens": 500, "input_tokens_details": {"audio_tokens": 0}},
        },
    )
    assert outcomes_dropped[1]["verdict"] == "REJECT_KEEP_S0"
    assert "AUDIO_NOT_CONSUMED" in str(outcomes_dropped[1].get("error") or "")

    # 3) _sv_requester records usage/request_id/key_tier -> cost_summary parses exact Tokens(2000, 580, 2580)
    clip_dir = tmp_path / "clip_billing"
    (clip_dir / "speaker").mkdir(parents=True)
    (clip_dir / "cut").mkdir(parents=True)
    (clip_dir / "cut" / "cut.mp4").write_bytes(b"fake")
    u0 = np.eye(16, dtype=np.float64)[0]
    u1 = l2_normalize((0.55 * u0 + 0.83 * np.eye(16, dtype=np.float64)[1])[None, :])[0]
    np.savez(clip_dir / "speaker" / "raw_features.npz", emb=np.vstack([u0, u1]), ok=np.array([True, True]), host_enroll=u0, single_vod_json=np.array(""))
    (clip_dir / "speaker" / "units.json").write_text(json.dumps({"units": [{"s": 0, "e": 1500}, {"s": 1700, "e": 2300}]}), encoding="utf-8")
    monkeypatch.setattr(lane_rules, "single_vod_review_rules", lambda: {"enabled": True, "model": "gpt-6.3-astra", "effort": "medium", "runs": 1, "max_lines": 4})
    monkeypatch.setattr(step4_single_vod, "_extract_wav_b64", lambda _p, _s, _e: wav_1s)
    monkeypatch.setattr(
        step4_single_vod,
        "_default_cpa_post",
        lambda _u, _k, _b: {
            "actual_heard": "对呀是吗",
            "match_status": "exact",
            "speaker": "礼墨Sumi",
            "usage": {"input_tokens": 2000, "output_tokens": 580, "total_tokens": 2580, "input_tokens_details": {"audio_tokens": 20}},
            "_request_id": "req-test-123",
            "_key_tier": "paid_relay",
            "_response_model": "gpt-6.3-astra",
        },
    )
    monkeypatch.setenv("CPA_BASE_URL", "http://127.0.0.1:8317")
    monkeypatch.setenv("CPA_API_KEY", "k")
    _fused, calls = step4_speaker._try_single_vod_infer(
        SimpleNamespace(clip_dir=clip_dir, session={"participants": [["李豆沙"], ["礼墨Sumi"]]}),  # type: ignore[arg-type]
        [{"start_ms": 0, "end_ms": 1500, "speaker": "李豆沙"}, {"start_ms": 1700, "end_ms": 2300, "speaker": "连线"}],  # type: ignore[arg-type]
        [{"start_s": 0.0, "end_s": 1.5, "text": "大家好我是李豆沙"}, {"start_s": 1.7, "end_s": 2.3, "text": "对呀！是吗"}],  # type: ignore[arg-type]
        SimpleNamespace(segments={}),  # type: ignore[arg-type]
    )
    assert len(calls) >= 1
    assert calls[0].get("key_tier") == "paid_relay"
    assert calls[0].get("request_id") == "req-test-123"
    tok = cost_summary._tokens(calls[0])  # type: ignore[arg-type]
    assert tok.input == 2000 and tok.output == 580 and tok.total == 2580


def test_r3_p0_1_cold_start_solo_oof_and_export_group_granularity(tmp_path: Path) -> None:
    """Carbon R3 P0-1: cold_start_solo label-collinear groups never collapse OOF, reads bre, and export_single_vod uses R.group."""
    pytest.importorskip("sklearn")
    pytest.importorskip("scipy")
    import json
    from types import SimpleNamespace

    repo_root = Path(__file__).resolve().parents[2]
    st_path = repo_root / "assets" / "manual_lane" / "remote" / "speaker_truth.py"
    spec = importlib.util.spec_from_file_location("speaker_truth_r3", st_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    rng = np.random.default_rng(20261226)
    d_emb, d_voice, d_bre = 24, 6, 7
    u_host = l2_normalize(rng.normal(size=(1, d_emb)))[0]
    u_neg1 = l2_normalize(rng.normal(size=(1, d_emb)))[0]
    u_neg2 = l2_normalize(rng.normal(size=(1, d_emb)))[0]

    # Case A: multi-day solo pos_sess + single "cohort" neg_sess (label-collinear -> previously collapsed to 58% recall)
    n_pos, n_neg = 150, 300
    pos_emb = l2_normalize(u_host[None, :] + 0.20 * rng.normal(size=(n_pos, d_emb)))
    neg_emb = np.vstack([
        l2_normalize(u_neg1[None, :] + 0.20 * rng.normal(size=(n_neg // 2, d_emb))),
        l2_normalize(u_neg2[None, :] + 0.20 * rng.normal(size=(n_neg - n_neg // 2, d_emb))),
    ])
    pos_voice = rng.normal(loc=0.5, scale=0.4, size=(n_pos, d_voice))
    neg_voice = rng.normal(loc=-0.5, scale=0.4, size=(n_neg, d_voice))
    pos_bre = rng.uniform(0.0, 0.5, size=(n_pos, d_bre))
    neg_bre = rng.uniform(0.0, 0.5, size=(n_neg, d_bre))
    pos_dur = rng.uniform(0.4, 3.0, size=n_pos)
    neg_dur = rng.uniform(0.4, 3.0, size=n_neg)
    pos_sess = np.array([f"solo:day{i % 5}" for i in range(n_pos)])

    solo_npz = tmp_path / "solo.npz"
    neg_npz = tmp_path / "neg.npz"
    out_json = tmp_path / "cold_start.json"
    np.savez(solo_npz, emb=pos_emb, voice=pos_voice, bre=pos_bre, dur_s=pos_dur, session=pos_sess)
    np.savez(neg_npz, emb=neg_emb, voice=neg_voice, bre=neg_bre, dur_s=neg_dur)

    mod.cold_start_solo(
        SimpleNamespace(solo_npz=str(solo_npz), neg_npz=str(neg_npz), out=str(out_json), host="李豆沙", n_pos=120)
    )
    head = json.loads(out_json.read_text(encoding="utf-8"))["single_vod"]
    assert head["cold_start_solo"] is True
    assert all(float(w) > 0.05 for w in head["w_cone"]), f"OOF collapsed w_cone={head['w_cone']}"

    # Held-out solo recall >= 95% and negative rejection >= 95%
    ho_pos = l2_normalize(u_host[None, :] + 0.20 * rng.normal(size=(60, d_emb)))
    ho_pv = rng.normal(loc=0.5, scale=0.4, size=(60, d_voice))
    ho_pb = rng.uniform(0.0, 0.5, size=(60, d_bre))
    sc_ho = step4_single_vod.score_exported_head(ho_pos, ho_pv, np.full(60, 1.5), head, host="李豆沙", bre=ho_pb)
    assert float(np.mean(sc_ho.p_all[:, 0] >= 0.5)) >= 0.95

    ho_neg = l2_normalize(u_neg1[None, :] + 0.20 * rng.normal(size=(60, d_emb)))
    ho_nv = rng.normal(loc=-0.5, scale=0.4, size=(60, d_voice))
    ho_nb = rng.uniform(0.0, 0.5, size=(60, d_bre))
    sc_neg = step4_single_vod.score_exported_head(ho_neg, ho_nv, np.full(60, 1.5), head, host="李豆沙", bre=ho_nb)
    assert float(np.mean(sc_neg.p_all[:, 0] < 0.5)) >= 0.95

    # Case B: single-group pos ("solo-0") vs single-group neg ("cohort") also produces non-zero OOF
    solo_1g = tmp_path / "solo_1g.npz"
    out_1g = tmp_path / "cold_start_1g.json"
    np.savez(solo_1g, emb=pos_emb, voice=pos_voice, bre=pos_bre, dur_s=pos_dur)
    mod.cold_start_solo(
        SimpleNamespace(solo_npz=str(solo_1g), neg_npz=str(neg_npz), out=str(out_1g), host="李豆沙", n_pos=120)
    )
    head_1g = json.loads(out_1g.read_text(encoding="utf-8"))["single_vod"]
    assert all(float(w) > 0.05 for w in head_1g["w_cone"])

    # Case C: export_single_vod passes clip-level R.group[keep] (not whole-session R.session[keep])
    import inspect

    src_export = inspect.getsource(mod.export_single_vod)
    assert "R.group[keep]" in src_export and "R.session[keep]" not in src_export


def test_r3_p0_2_unanchored_s_k_minus_1_invariance_and_external_npc_open_set_guard(tmp_path: Path) -> None:
    """Carbon R3 P0-2 counterexamples: (a) S_{K-1} invariance on unanchored 3-speaker audio; (b) external NPC voice never named."""
    from src.autoslice.manual_lane import single_vod_astra

    d = 16
    u_h = np.eye(d, dtype=np.float64)[0]
    u_a = np.eye(d, dtype=np.float64)[1]
    u_b = np.eye(d, dtype=np.float64)[2]
    u_npc = np.eye(d, dtype=np.float64)[7]  # orthogonal external NPC / video voice

    # (a) Unanchored 3-speaker audio (anchored_guests == []) with roster order swapped:
    # VoiceCards MUST only include host ("李豆沙"), and named_guest_lines MUST return {} in BOTH orders!
    head_unanchored: dict[str, Any] = {
        "schema": "single-vod.v2",
        "host": "李豆沙",
        "guest_classes": [],
        "speaker_basis": u_h[:, None].tolist(),
        "emb_bin": {"mean": [0.0] * d, "sd": [1.0] * d, "block_scale": 1.0, "coef": [(6.0 * u_h - 3.0 * u_a - 3.0 * u_b).tolist()], "intercept": [0.0]},
        "w_cone": [1.0],
        "gamma_bin": [0.0, 0.0, 0.0, 0.0],
        "gallery_centroids": {"李豆沙": u_h.tolist()},
    }
    emb_3 = np.vstack([u_h, u_h, u_a, u_a, u_b, u_b])
    cues_3 = [
        {"start_ms": i * 2500, "end_ms": i * 2500 + 1800, "text": f"无锚点普通对话第{i}句", "speaker": "李豆沙" if i < 2 else "连线"}
        for i in range(6)
    ]
    wav_1s = single_vod_astra.slice_pcm_wav_b64(np.zeros(16000, dtype=np.float64), 0, 1000, pad_ms=0)
    review_cfg: Any = {"enabled": True, "runs": 1, "max_lines": 6, "margin_long": 0.99, "margin_short": 0.99, "short_threshold_s": 0.85, "sound_share_min": 0.40}

    for order_idx, roster in enumerate((["李豆沙", "新嘉宾甲", "新嘉宾乙"], ["李豆沙", "新嘉宾乙", "新嘉宾甲"])):
        seen_bodies: list[Any] = []

        def _mock_req(body: Any, _first_guest: str = roster[1], _seen: list[Any] = seen_bodies) -> dict[str, Any]:
            _seen.append(body)
            return {"actual_heard": "无锚点普通对话第5句", "match_status": "exact", "speaker": _first_guest}

        cdir = tmp_path / f"unanchored_{order_idx}"
        res = step4_single_vod.infer_clip(
            cues=cues_3,
            emb=emb_3,
            host="李豆沙",
            participants=roster,
            head_cfg=head_unanchored,
            review_cfg=review_cfg,
            audio_slice_fn=lambda _s, _e: wav_1s,
            requester=_mock_req,
            out_path=cdir / "speaker" / step4_single_vod.RESULT_FILENAME,
        )
        assert res["anchored_guests"] == []
        # Verify NO VoiceCard was fabricated for unanchored guest names, and prompt allows 其他 / 听不出 abstention
        assert seen_bodies
        for body in seen_bodies:
            assert "其他" in body["instructions"] and "听不出" in body["instructions"]
            card_texts = [p["text"] for p in body["input"][0]["content"] if p["type"] == "input_text" and p["text"].startswith("VoiceCard [")]
            assert all("新嘉宾甲" not in t and "新嘉宾乙" not in t for t in card_texts)
        # Strict S_{K-1} invariance: named_guest_lines MUST return {} in BOTH participant orders even after ADOPT_SPEAKER
        named = step4_single_vod.named_guest_lines(cdir, cues_3, host="李豆沙", guests=roster[1:], guest_label="连线")
        assert named == {}

    # (b) Orthogonal external NPC voice (high other_mass > 0.70):
    # (b1) Astra returning "其他" / "听不出" cleanly abstains (REJECT_KEEP_S0)
    for abstain_spk in ("其他", "听不出"):
        v_abs, spk_abs = single_vod_astra.verify_and_adopt_astra_reply(
            "外放游戏台词",
            [{"actual_heard": "外放游戏台词", "match_status": "exact", "speaker": abstain_spk}],
            ["李豆沙", "礼墨Sumi", "安晚awa"],
        )
        assert v_abs == "REJECT_KEEP_S0" and spk_abs == ""

    # (b2) Even if S3-Wide returns ADOPT_SPEAKER for an enrolled guest on an external NPC voice, named_guest_lines blocks it!
    head_open: dict[str, Any] = {
        "schema": "single-vod.v2",
        "host": "李豆沙",
        "guest_classes": ["礼墨Sumi", "安晚awa"],
        "speaker_basis": np.column_stack([u_h, u_a, u_b]).tolist(),
        "emb_bin": {"mean": [0.0] * d, "sd": [1.0] * d, "block_scale": 1.0, "coef": [(6.0 * u_h - 2.0 * u_a - 2.0 * u_b).tolist()], "intercept": [-1.5]},
        "emb_mc": {"mean": [0.0] * d, "sd": [1.0] * d, "block_scale": 1.0, "coef": [(5.0 * u_a).tolist(), (5.0 * u_b).tolist()], "intercept": [0.0, 0.0]},
        "w_cone": [1.0],
        "gamma_bin": [0.0, 0.0, 0.0, 0.0],
        "gallery_centroids": {"李豆沙": u_h.tolist(), "礼墨Sumi": u_a.tolist(), "安晚awa": u_b.tolist()},
        "b_other": 0.5,
        "kappa_os": 10.0,
        "tau_os": 0.55,
        "T_0": 1.0,
        "non_host_priors": [1 / 3, 1 / 3, 1 / 3],
    }
    emb_npc = np.vstack([u_h, u_h, u_a, u_npc])
    cues_npc = [
        {"start_ms": 0, "end_ms": 1800, "text": "主播开场一", "speaker": "李豆沙"},
        {"start_ms": 2200, "end_ms": 4000, "text": "主播开场二", "speaker": "李豆沙"},
        {"start_ms": 4400, "end_ms": 6200, "text": "礼墨正常发言", "speaker": "连线"},
        {"start_ms": 6600, "end_ms": 8400, "text": "外放游戏台词", "speaker": "连线"},
    ]
    cdir_npc = tmp_path / "external_npc"
    res_npc = step4_single_vod.infer_clip(
        cues=cues_npc,
        emb=emb_npc,
        host="李豆沙",
        participants=["李豆沙", "礼墨Sumi", "安晚awa"],
        head_cfg=head_open,
        review_cfg=review_cfg,
        audio_slice_fn=lambda _s, _e: wav_1s,
        requester=lambda _b: {"actual_heard": "外放游戏台词", "match_status": "exact", "speaker": "礼墨Sumi"},
        out_path=cdir_npc / "speaker" / step4_single_vod.RESULT_FILENAME,
    )
    assert float(res_npc["rows"][3]["other_mass"]) > 0.70
    assert res_npc["rows"][3]["review"] is not None and res_npc["rows"][3]["review"]["verdict"] == "ADOPT_SPEAKER"
    named_npc = step4_single_vod.named_guest_lines(
        cdir_npc, cues_npc, host="李豆沙", guests=["礼墨Sumi", "安晚awa"], guest_label="连线", max_other_mass=0.35
    )
    assert 4 not in named_npc
    assert named_npc.get(3) == "礼墨Sumi"

    # (c) ADOPT_SPEAKER returning host must NOT fall through to p_graph and falsely name a guest
    cdir_hflip = tmp_path / "host_flip"
    cues_hflip = [
        cues_npc[0],
        cues_npc[1],
        {"start_ms": 4400, "end_ms": 6200, "text": "礼墨正常发言！对的", "speaker": "连线"},
    ]
    res_hflip = step4_single_vod.infer_clip(
        cues=cues_hflip,
        emb=emb_npc[:3],
        host="李豆沙",
        participants=["李豆沙", "礼墨Sumi", "安晚awa"],
        head_cfg=head_open,
        review_cfg=review_cfg,
        audio_slice_fn=lambda _s, _e: wav_1s,
        requester=lambda _b: {"actual_heard": "礼墨正常发言对的", "match_status": "exact", "speaker": "李豆沙"},
        out_path=cdir_hflip / "speaker" / step4_single_vod.RESULT_FILENAME,
    )
    assert res_hflip["rows"][2]["review"] is not None and res_hflip["rows"][2]["review"]["verdict"] == "ADOPT_SPEAKER"
    assert res_hflip["rows"][2]["speaker"] == "李豆沙"
    assert step4_single_vod.named_guest_lines(
        cdir_hflip, cues_hflip, host="李豆沙", guests=["礼墨Sumi", "安晚awa"], guest_label="连线"
    ) == {}


def test_r4_speaker_truth_nan_voice_empty_bre_ok_mask_and_imbalanced_cv(tmp_path: Path) -> None:
    """Verify speaker_truth handles all-NaN columns, empty bre (N,0), ok=False filtering, and 1-row group imbalance."""
    pytest.importorskip("sklearn")
    pytest.importorskip("scipy")
    import json
    from types import SimpleNamespace

    repo_root = Path(__file__).resolve().parents[2]
    st_path = repo_root / "assets" / "manual_lane" / "remote" / "speaker_truth.py"
    spec = importlib.util.spec_from_file_location("speaker_truth_r4", st_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    rng = np.random.default_rng(20261227)
    d_emb, d_voice = 16, 6
    u_h = l2_normalize(rng.normal(size=(1, d_emb)))[0]
    u_g = l2_normalize(rng.normal(size=(1, d_emb)))[0]

    # 1) All-NaN feature column produces finite sd=1.0 and strict JSON (no NaN)
    emb = np.vstack([l2_normalize(u_h[None, :] + 0.15 * rng.normal(size=(24, d_emb))), l2_normalize(u_g[None, :] + 0.15 * rng.normal(size=(24, d_emb)))])
    voice_nan = rng.normal(size=(48, d_voice))
    voice_nan[:, 2] = np.nan
    head_nan = mod.build_single_vod_head(
        emb, voice_nan, np.full(48, 1.5), ["李豆沙"] * 24 + ["礼墨Sumi"] * 24, [f"g{i % 4}" for i in range(48)], "李豆沙"
    )
    json.dumps(head_nan, allow_nan=False)
    assert head_nan["voice_bin"]["sd"][2] == 1.0
    assert all(float(w) > 0.05 for w in head_nan["w_cone"])

    # 2) cold_start_solo filters ok=False zero-norm rows and handles empty (N,0) bre vs (M,7) bre
    p_emb = l2_normalize(u_h[None, :] + 0.15 * rng.normal(size=(100, d_emb)))
    p_emb[:30] = 0.0
    p_ok = np.array([False] * 30 + [True] * 70)
    n_emb = l2_normalize(u_g[None, :] + 0.15 * rng.normal(size=(100, d_emb)))
    n_emb[:30] = 0.0
    n_ok = np.array([False] * 30 + [True] * 70)
    solo_p, neg_p, out_p = tmp_path / "solo.npz", tmp_path / "neg.npz", tmp_path / "cs.json"
    np.savez(solo_p, emb=p_emb, voice=rng.normal(loc=0.4, size=(100, d_voice)), bre=np.zeros((100, 0)), dur_s=np.full(100, 1.5), ok=p_ok)
    np.savez(neg_p, emb=n_emb, voice=rng.normal(loc=-0.4, size=(100, d_voice)), bre=np.zeros((100, 7)), dur_s=np.full(100, 1.5), ok=n_ok)
    mod.cold_start_solo(SimpleNamespace(solo_npz=str(solo_p), neg_npz=str(neg_p), out=str(out_p), host="李豆沙", n_pos=100))
    cs_head = json.loads(out_p.read_text(encoding="utf-8"))["single_vod"]
    json.dumps(cs_head, allow_nan=False)
    assert float(cs_head["w_cone"][0]) > 0.10

    # 3) Extreme 1-row group imbalance falls back to balanced StratifiedKFold
    y_imb = np.array([1] * 21 + [0] * 21)
    s_imb = np.array(["p0"] * 20 + ["p1"] * 1 + ["n0"] * 20 + ["n1"] * 1)
    splits = mod._choose_cone_cv_splits(np.zeros((42, 4)), y_imb, s_imb)
    assert splits is not None
    assert all(int(np.sum(y_imb[tr] == 0)) >= 3 and int(np.sum(y_imb[tr] == 1)) >= 3 for tr, _ in splits)


def test_r4_named_guest_lines_split_row_never_falls_through_to_whole_p_graph(tmp_path: Path) -> None:
    """A row with split parts whose overlapping part is <200ms MUST NOT fall through to whole-row p_graph."""
    import json

    (tmp_path / "speaker").mkdir(parents=True)
    doc = {
        "schema": "single-vod-result.v2",
        "host": "李豆沙",
        "tier": "single_vod_head",
        "classes_all": ["李豆沙", "礼墨Sumi", "__other__"],
        "classes_graph": ["李豆沙", "礼墨Sumi"],
        "anchored_guests": ["礼墨Sumi"],
        "rows": [
            {
                "idx": 0,
                "start_ms": 0,
                "end_ms": 2000,
                "text": "啊，嗯，好",
                "speaker": "李豆沙",
                "s0_speaker": "礼墨Sumi",
                "host_llr": -2.0,
                "other_mass": 0.1,
                "margin": 0.8,
                "p_all": {"李豆沙": 0.05, "礼墨Sumi": 0.85, "__other__": 0.10},
                "p_graph": {"李豆沙": 0.05, "礼墨Sumi": 0.95},
                "parts": [
                    {"start_ms": 0, "end_ms": 180, "text": "啊，", "speaker": "李豆沙", "by": "s3_astra_split"},
                    {"start_ms": 180, "end_ms": 360, "text": "嗯，", "speaker": "李豆沙", "by": "s3_astra_split"},
                    {"start_ms": 800, "end_ms": 2000, "text": "好", "speaker": "礼墨Sumi", "by": "s3_astra_split"},
                ],
                "review": {"verdict": "ADOPT_SPLIT", "speaker": "", "clause_speakers": ["李豆沙", "李豆沙", "礼墨Sumi"]},
            }
        ],
    }
    (tmp_path / "speaker" / step4_single_vod.RESULT_FILENAME).write_text(json.dumps(doc), encoding="utf-8")
    named = step4_single_vod.named_guest_lines(
        tmp_path, [{"start_ms": 0, "end_ms": 800, "text": "啊嗯", "speaker": "连线"}], host="李豆沙", guests=["礼墨Sumi"], guest_label="连线"
    )
    assert named == {}


def test_r4_p0_1_remote_media_host_s3_wide_separated_dirs_and_explicit_failure_disclosure(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Carbon R4 P0-1: separated clip_dir != remote_dir (no local cut.mp4, no controller CPA_API_KEY) routes S3-Wide
    via ctx.adapters.remote + root_script(env=['cpa']), returns desensitized reply + billing metadata, and never
    silently returns {} when media or CPA is unreachable."""
    import json
    import os
    import shutil
    import subprocess
    import threading
    import wave
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from types import SimpleNamespace

    from src.autoslice.manual_lane import cost_summary, step4_speaker
    from src.autoslice.manual_lane.adapters import Adapters, RemoteResult

    # Controller has NO CPA env vars and NO local cut/cut.mp4
    for env_k in ("CPA_API_KEY", "CPA_BASE_URL", "CPA_RESPONSES_URL", "AUTOSLICE_CPA_GPT_AUTH_TIERS"):
        monkeypatch.delenv(env_k, raising=False)

    clip_dir = tmp_path / "controller_clip"
    remote_dir = tmp_path / "media_host_remote"
    (clip_dir / "speaker").mkdir(parents=True)
    (remote_dir / "cut").mkdir(parents=True)

    # Create a real 3.5s audio file ONLY under remote_dir/cut/cut.mp4 (never under clip_dir)
    remote_cut = remote_dir / "cut" / "cut.mp4"
    wav_tmp = tmp_path / "seed.wav"
    with wave.open(str(wav_tmp), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * (16000 * 4))
    if shutil.which("ffmpeg"):
        proc_mk = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(wav_tmp), "-c:a", "aac", str(remote_cut)],
            capture_output=True,
            check=False,
        )
        assert proc_mk.returncode == 0 and remote_cut.is_file()
    else:
        remote_cut.write_bytes(wav_tmp.read_bytes())
    assert not (clip_dir / "cut" / "cut.mp4").exists()

    # Local mock /v1/responses HTTP server
    secret_token = "tok-remote-secret-value-9988"
    server_mode = {"status": 200}
    seen_auth: list[str] = []
    seen_audio_parts: list[int] = []

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: object) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            seen_auth.append(str(self.headers.get("Authorization") or ""))
            parts = body["input"][0]["content"]
            seen_audio_parts.append(sum(1 for p in parts if p.get("type") == "input_audio" and str(p.get("audio_url", "")).startswith("data:audio/wav;base64,")))
            if server_mode["status"] != 200:
                err_b = f"upstream error echoing {secret_token}".encode()
                self.send_response(server_mode["status"])
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(err_b)
                return
            resp = {
                "id": "req-remote-999",
                "model": "gpt-6.3-astra",
                "status": "completed",
                "output_text": json.dumps(
                    {"actual_heard": "对呀是吗", "match_status": "exact", "speaker": "礼墨Sumi"},
                    ensure_ascii=False,
                ),
                "usage": {
                    "input_tokens": 2200,
                    "output_tokens": 420,
                    "total_tokens": 2620,
                    "input_tokens_details": {"audio_tokens": 64},
                },
            }
            raw = json.dumps(resp, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("x-request-id", "req-remote-999")
            self.send_header("X-CPA-TRACE-ID", "cpa-0123456789abcdef-trace")
            self.end_headers()
            self.wfile.write(raw)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
    srv_thread.start()
    base_url = f"http://127.0.0.1:{srv.server_address[1]}"

    # Prepare raw features that trigger an S3-Wide candidate on cue 1
    u0 = np.eye(16, dtype=np.float64)[0]
    u1 = l2_normalize((0.55 * u0 + 0.83 * np.eye(16, dtype=np.float64)[1])[None, :])[0]
    np.savez(
        clip_dir / "speaker" / "raw_features.npz",
        emb=np.vstack([u0, u1]),
        ok=np.array([True, True]),
        host_enroll=u0,
        single_vod_json=np.array(""),
    )
    (clip_dir / "speaker" / "units.json").write_text(
        json.dumps({"units": [{"s": 0, "e": 1500}, {"s": 1700, "e": 2300}]}), encoding="utf-8"
    )
    decided: list[Any] = [
        {"start_ms": 0, "end_ms": 1500, "speaker": "李豆沙", "host_prob": 0.95},
        {"start_ms": 1700, "end_ms": 2300, "speaker": "李豆沙", "host_prob": 0.99},
    ]
    final_cues: list[Any] = [
        {"start_s": 0.0, "end_s": 1.5, "text": "大家好我是李豆沙"},
        {"start_s": 1.7, "end_s": 2.3, "text": "对呀！是吗"},
    ]
    cues_ms: list[Any] = [{"start_ms": 0, "end_ms": 1500}, {"start_ms": 1700, "end_ms": 2300}]
    monkeypatch.setattr(
        lane_rules,
        "single_vod_review_rules",
        lambda: {
            "enabled": True,
            "model": "gpt-6.3-astra",
            "effort": "medium",
            "runs": 1,
            "max_lines": 4,
            "margin_long": 0.75,
            "margin_short": 0.85,
            "short_threshold_s": 0.85,
            "sound_share_min": 0.40,
        },
    )

    remote_env_state: dict[str, str] = {
        "CPA_BASE_URL": base_url,
        "CPA_API_KEY": secret_token,
        "AUTOSLICE_CPA_GPT_AUTH_TIERS": json.dumps({"0123456789abcdef": "paid_relay"}),
    }

    class _MediaHostRemote:
        def __init__(self) -> None:
            self.scripts: list[tuple[str, str]] = []
            self.puts: list[str] = []

        def put(self, local: Path, remote_path: str) -> None:
            dst = Path(remote_path)
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(Path(local).read_bytes())
            self.puts.append(remote_path)

        def get(self, remote_path: str, local: Path) -> None:
            src = Path(remote_path)
            if not src.is_file():
                raise RuntimeError(f"missing {remote_path}")
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_bytes(src.read_bytes())

        def sha256(self, _remote_path: str) -> str | None:
            return None

        def run_script(self, *, name: str, body: str, timeout: int | None = None) -> RemoteResult:
            _ = timeout
            self.scripts.append((name, body))
            assert name == "s4-single-vod-astra"
            # Verify root_script(..., env=['cpa']) wrapper, valid bash syntax, and media-host cut path
            assert "cpa.env" in body and f"{remote_dir}/cut/cut.mp4" in body
            chk = subprocess.run(["bash", "-n"], input=body, text=True, capture_output=True, check=False)
            assert chk.returncode == 0, f"invalid bash in root_script body: {chk.stderr}"
            s3_dir = remote_dir / "speaker" / "s3_wide"
            sub_env = {k: v for k, v in os.environ.items() if not k.startswith("CPA_")}
            sub_env.update(remote_env_state)
            proc = subprocess.run(
                [
                    "/usr/bin/python3",
                    "-B",
                    str(s3_dir / "single_vod_astra_run.py"),
                    str(remote_dir / "cut" / "cut.mp4"),
                    str(s3_dir / "job.json"),
                    str(s3_dir / "out.json"),
                    "--route-salt",
                    remote_dir.name,
                ],
                env=sub_env,
                capture_output=True,
                text=True,
                check=False,
            )
            return RemoteResult(proc.returncode, proc.stdout, proc.stderr)

    try:
        remote = _MediaHostRemote()
        ctx = SimpleNamespace(
            clip_dir=clip_dir,
            remote_dir=str(remote_dir),
            session={"participants": [["李豆沙"], ["礼墨Sumi"]]},
            adapters=Adapters(remote=remote),
        )
        monkeypatch.setattr(step4_speaker, "_witness_clusters", lambda *_a, **_k: step4_speaker._Clusters())

        # (A) Success over separated remote_dir with real /usr/bin/python3 + ffmpeg + mock HTTP /v1/responses
        fused, calls, proc_lines = step4_speaker._speaker_clusters(ctx, final_cues, cues_ms, decided)  # type: ignore[arg-type]
        assert fused is not None and len(fused) == 2
        assert fused[1]["speaker"] == "连线" and fused[1].get("s3_wide_verdict") == "ADOPT_SPEAKER"
        assert seen_auth == [f"Bearer {secret_token}"]
        assert seen_audio_parts and seen_audio_parts[0] >= 1
        assert len(calls) == 1 and calls[0].get("rc") == 0
        assert calls[0].get("key_tier") == "paid_relay"
        assert calls[0].get("request_id") == "req-remote-999"
        assert calls[0].get("reported_model") == "gpt-6.3-astra"
        assert len(str(calls[0].get("route_tag") or "")) == 8
        tok = cost_summary._tokens(calls[0])  # type: ignore[arg-type]
        assert tok.input == 2200 and tok.output == 420 and tok.total == 2620
        assert any("S3-Wide 音频复核：完成" in ln for ln in proc_lines)
        # Verify desensitization: secret token, raw account segment & raw base64 audio never persisted
        res_text = (clip_dir / "speaker" / step4_single_vod.RESULT_FILENAME).read_text(encoding="utf-8")
        out_text = (clip_dir / "speaker" / "s3_wide_out.json").read_text(encoding="utf-8")
        assert secret_token not in res_text and secret_token not in out_text
        assert "0123456789abcdef" not in res_text and "0123456789abcdef" not in out_text
        assert "data:audio/wav;base64," not in res_text and "data:audio/wav;base64," not in out_text
        res_doc = json.loads(res_text)
        assert res_doc["s3_wide_status"]["status"] == "ok"
        rec_audio = [
            p for p in res_doc["rows"][1]["review"]["request_record"]["input"][0]["content"]
            if p.get("type") == "input_audio"
        ]
        assert rec_audio and all(int(p["bytes"]) > 10000 for p in rec_audio)

        # (B1) Secret scrubbing on upstream HTTP 500 error
        server_mode["status"] = 500
        fused_500, calls_500, _ = step4_speaker._speaker_clusters(ctx, final_cues, cues_ms, decided)  # type: ignore[arg-type]
        assert fused_500 is not None
        assert calls_500 and calls_500[0].get("rc") == 1
        assert secret_token not in json.dumps(calls_500, ensure_ascii=False)
        assert "[REDACTED]" in str(calls_500[0].get("reason") or "")
        server_mode["status"] = 200

        # (B2) Missing media file on media host -> explicit failure disclosure (never silent {})
        remote_cut.unlink()
        fused_nomedia, calls_nomedia, proc_nomedia = step4_speaker._speaker_clusters(
            ctx, final_cues, cues_ms, decided  # type: ignore[arg-type]
        )
        assert fused_nomedia is not None
        assert calls_nomedia and calls_nomedia[0].get("rc") == 1
        assert "S3_WIDE_MEDIA_MISSING" in str(calls_nomedia[0].get("reason") or "")
        doc_nomedia = json.loads((clip_dir / "speaker" / step4_single_vod.RESULT_FILENAME).read_text(encoding="utf-8"))
        assert doc_nomedia["s3_wide_status"]["status"] == "degraded_unavailable"
        assert "S3_WIDE_MEDIA_MISSING" in str(doc_nomedia["rows"][1]["review"].get("error") or "")
        assert any("降级保留 S0" in ln and "S3_WIDE_MEDIA_MISSING" in ln for ln in proc_nomedia)

        # (B3) Missing CPA_API_KEY inside media-host subshell -> explicit failure disclosure
        remote_cut.write_bytes(wav_tmp.read_bytes())
        remote_env_state["CPA_API_KEY"] = ""
        fused_nokey, calls_nokey, proc_nokey = step4_speaker._speaker_clusters(
            ctx, final_cues, cues_ms, decided  # type: ignore[arg-type]
        )
        assert fused_nokey is not None
        assert calls_nokey and calls_nokey[0].get("rc") == 1
        assert "S3_WIDE_CPA_CONFIG_MISSING" in str(calls_nokey[0].get("reason") or "")
        assert any("降级保留 S0" in ln and "S3_WIDE_CPA_CONFIG_MISSING" in ln for ln in proc_nokey)

        # (B4) Local fixture without remote adapter & missing cut/CPA -> explicit failure disclosure (never silent {})
        local_ctx = SimpleNamespace(clip_dir=clip_dir, session={"participants": [["李豆沙"], ["礼墨Sumi"]]})
        fused_loc, calls_loc = step4_speaker._try_single_vod_infer(
            local_ctx, decided, final_cues, step4_speaker._Clusters()  # type: ignore[arg-type]
        )
        assert fused_loc is not None
        assert calls_loc and calls_loc[0].get("rc") == 1
        assert "S3_WIDE_UNAVAILABLE" in str(calls_loc[0].get("reason") or "")
    finally:
        srv.shutdown()
        srv.server_close()


def test_r4_p0_2_guest_identity_disables_legacy_closed_set_voiceprint_when_single_vod_exists(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Carbon R4 P0-2: without monkeypatching voiceprint_lines, existing single_vod_result.json disables legacy
    closed-set chunks-pred.json so external/stranger voices (other_mass > 0.35) are never misattributed."""
    import json
    from types import SimpleNamespace

    from src.autoslice.manual_lane import guest_identity

    clip_dir = tmp_path / "clip_r4_p02"
    (clip_dir / "speaker").mkdir(parents=True)
    classes = ["李豆沙", "礼墨Sumi", "安晚awa"]
    sumi_closed = {"李豆沙": 0.01, "礼墨Sumi": 0.98, "安晚awa": 0.01}

    # Legacy closed-set chunks-pred.json falsely gives 0.98 to 礼墨Sumi on BOTH cue 2 (real) and cue 4 (external NPC)
    units = [
        {"id": "u2a", "s": 2000, "e": 3000, "lw": 3000, "cue": 2, "seg": "x"},
        {"id": "u2b", "s": 3000, "e": 3800, "lw": 3800, "cue": 2, "seg": "x"},
        {"id": "u4a", "s": 6000, "e": 7000, "lw": 7000, "cue": 4, "seg": "x"},
        {"id": "u4b", "s": 7000, "e": 7800, "lw": 7800, "cue": 4, "seg": "x"},
    ]
    preds = [{"id": u["id"], "ok": True, "probs": sumi_closed} for u in units]
    (clip_dir / guest_identity.VOICE_UNITS).write_text(json.dumps({"units": units}), encoding="utf-8")
    (clip_dir / guest_identity.VOICE_PREDS).write_text(
        json.dumps({"classes": classes, "predictions": preds}, ensure_ascii=False), encoding="utf-8"
    )

    track: list[Any] = [
        {"start_s": 0.0, "end_s": 1.8, "text": "主播开场", "speaker": "李豆沙"},
        {"start_s": 2.0, "end_s": 3.8, "text": "礼墨正常发言", "speaker": "连线"},
        {"start_s": 4.0, "end_s": 5.8, "text": "另一段对话", "speaker": "连线"},
        {"start_s": 6.0, "end_s": 7.8, "text": "外放视频游戏旁白", "speaker": "连线"},
    ]
    ctx = SimpleNamespace(
        clip_dir=clip_dir,
        session={"participants": [["李豆沙"], ["礼墨Sumi"], ["安晚awa"]]},
    )

    # First prove legacy closed-set voiceprint_lines WOULD falsely name cue 4 as 礼墨Sumi!
    assert guest_identity.voiceprint_lines(ctx, track, ["礼墨Sumi", "安晚awa"]) == {2: "礼墨Sumi", 4: "礼墨Sumi"}

    # Now write single_vod_result.json where cue 4 has high open-set other_mass=0.82 (> 0.35)
    sv_doc = {
        "schema": "single-vod-result.v2",
        "host": "李豆沙",
        "tier": "single_vod_head",
        "classes_all": ["李豆沙", "礼墨Sumi", "安晚awa", "__other__"],
        "classes_graph": ["李豆沙", "礼墨Sumi", "安晚awa"],
        "anchored_guests": ["礼墨Sumi", "安晚awa"],
        "rows": [
            {"idx": 0, "start_ms": 0, "end_ms": 1800, "text": "主播开场", "speaker": "李豆沙", "other_mass": 0.02, "p_graph": {"李豆沙": 0.96, "礼墨Sumi": 0.02, "安晚awa": 0.02}},
            {"idx": 1, "start_ms": 2000, "end_ms": 3800, "text": "礼墨正常发言", "speaker": "礼墨Sumi", "other_mass": 0.04, "p_graph": {"李豆沙": 0.02, "礼墨Sumi": 0.94, "安晚awa": 0.04}},
            {"idx": 2, "start_ms": 4000, "end_ms": 5800, "text": "另一段对话", "speaker": "安晚awa", "other_mass": 0.20, "p_graph": {"李豆沙": 0.10, "礼墨Sumi": 0.40, "安晚awa": 0.50}},
            {"idx": 3, "start_ms": 6000, "end_ms": 7800, "text": "外放视频游戏旁白", "speaker": "礼墨Sumi", "other_mass": 0.82, "p_graph": {"李豆沙": 0.02, "礼墨Sumi": 0.93, "安晚awa": 0.05}},
        ],
    }
    sv_path = clip_dir / "speaker" / step4_single_vod.RESULT_FILENAME
    sv_path.write_text(json.dumps(sv_doc, ensure_ascii=False), encoding="utf-8")

    # Do NOT monkeypatch voiceprint_lines! Only stub owner/arrival/carried/groups/streamers.
    monkeypatch.setattr(guest_identity, "owner_lines", lambda *_a, **_k: {})
    monkeypatch.setattr(guest_identity, "arrival_lines", lambda *_a, **_k: {})
    monkeypatch.setattr(guest_identity, "arrival_among", lambda *_a, **_k: {})
    monkeypatch.setattr(guest_identity, "carried_lines", lambda *_a, **_k: {})
    monkeypatch.setattr(guest_identity, "_groups", lambda *_a, **_k: {})
    monkeypatch.setattr("src.autoslice.manual_lane.collab_guests.streamers", lambda _c: {})

    named = guest_identity.identify(ctx, track, lambda _cid, _p: {"anchors": []})  # type: ignore[arg-type]
    assert named == {2: "礼墨Sumi"}
    assert 4 not in named  # External NPC voice abstention NOT bypassed by closed-set chunks-pred.json
    saved_first = json.loads((clip_dir / guest_identity.PATH).read_text(encoding="utf-8"))
    assert saved_first["voice"] == {"2": "礼墨Sumi"}

    # Updating single_vod_result.json invalidates cache key even while chunks-pred.json is unchanged
    sv_doc["rows"][2]["p_graph"] = {"李豆沙": 0.02, "礼墨Sumi": 0.04, "安晚awa": 0.94}
    sv_path.write_text(json.dumps(sv_doc, ensure_ascii=False), encoding="utf-8")
    named2 = guest_identity.identify(ctx, track, lambda _cid, _p: {"anchors": []})  # type: ignore[arg-type]
    assert named2 == {2: "礼墨Sumi", 3: "安晚awa"} and 4 not in named2


def test_r4_p1_1_host_prob_updated_and_inclip_protects_s3_wide_adopted_cues(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Carbon R4 P1-1: _try_single_vod_infer updates host_prob from row['p_all'][HOST], marks s3_wide_verdict on
    ADOPT_SPEAKER, and _inclip_after_fused protects s3_wide_audio from MOSS cluster flip."""
    import json
    from types import SimpleNamespace

    from src.autoslice.manual_lane import arrival, guest_identity, speaker_v8, step4_speaker

    clip_dir = tmp_path / "clip_p11"
    for sub in ("speaker", "witness", "cut"):
        (clip_dir / sub).mkdir(parents=True)
    (clip_dir / "cut" / "cut.mp4").write_bytes(b"fake")

    d = 16
    u_h = np.eye(d, dtype=np.float64)[0]
    u_g = np.eye(d, dtype=np.float64)[1]
    u_mid = l2_normalize((0.55 * u_h + 0.83 * u_g)[None, :])[0]
    # 6 cues: 0,1 strong host (MOSS A); 2,3 strong guest (MOSS B); 4 S3-Wide adopted guest (MOSS A); 5 unprotected short guest (MOSS A)
    emb = np.vstack([u_h, u_h, u_g, u_g, u_mid, u_mid])
    head_cfg: dict[str, Any] = {
        "schema": "single-vod.v2",
        "host": "李豆沙",
        "guest_classes": ["礼墨Sumi"],
        "speaker_basis": np.column_stack([u_h, u_g]).tolist(),
        "emb_bin": {
            "mean": [0.0] * d,
            "sd": [1.0] * d,
            "block_scale": 1.0,
            "coef": [(6.0 * u_h - 6.0 * u_g).tolist()],
            "intercept": [0.0],
        },
        "w_cone": [1.0],
        "gamma_bin": [0.0, 0.0, 0.0, 0.0],
        "gallery_centroids": {"李豆沙": u_h.tolist(), "礼墨Sumi": u_g.tolist()},
    }
    np.savez(
        clip_dir / "speaker" / "raw_features.npz",
        emb=emb,
        ok=np.ones(6, dtype=bool),
        host_enroll=u_h,
        single_vod_json=np.array(json.dumps(head_cfg, ensure_ascii=False)),
    )
    units = [{"s": i * 2000, "e": i * 2000 + 1800} for i in range(6)]
    (clip_dir / "speaker" / "units.json").write_text(json.dumps({"units": units}), encoding="utf-8")

    # Deliberately polluted stale v8 host_prob values on decided!
    decided: list[Any] = [
        {"start_ms": i * 2000, "end_ms": i * 2000 + 1800, "speaker": "李豆沙", "host_prob": 0.01 if i < 2 else 0.99, "units": 1}
        for i in range(6)
    ]
    texts = ["这是主播很长很长的锚点一句", "这是主播很长很长的锚点二句", "这是嘉宾很长很长的锚点一句", "这是嘉宾很长很长的锚点二句", "好呀", "嗯嗯"]
    final_cues: list[Any] = [{"start_s": i * 2.0, "end_s": i * 2.0 + 1.8, "text": texts[i]} for i in range(6)]
    cues_ms: list[Any] = [{"start_ms": i * 2000, "end_ms": i * 2000 + 1800} for i in range(6)]

    # S3-Wide adopts cue 4 as 礼墨Sumi, rejects cue 5 (leaves unprotected)
    monkeypatch.setattr(
        lane_rules,
        "single_vod_review_rules",
        lambda: {"enabled": True, "model": "gpt-6.3-astra", "effort": "medium", "runs": 1, "max_lines": 6, "margin_long": 0.90, "margin_short": 0.90, "short_threshold_s": 0.85, "sound_share_min": 0.40},
    )
    monkeypatch.setattr(step4_single_vod, "_extract_wav_b64", lambda _p, _s, _e: "UklGRg==")
    monkeypatch.setenv("CPA_BASE_URL", "http://127.0.0.1:8317")
    monkeypatch.setenv("CPA_API_KEY", "k")

    def _mock_post(_u: str, _k: str, body: Any) -> dict[str, Any]:
        joined = " ".join(p.get("text", "") for p in body["input"][0]["content"] if p.get("type") == "input_text")
        if "TARGET proposed subtitle: 好呀" in joined:
            return {"actual_heard": "好呀", "match_status": "exact", "speaker": "礼墨Sumi"}
        return {"actual_heard": "听不出", "match_status": "not_heard", "speaker": "听不出"}

    monkeypatch.setattr(step4_single_vod, "_default_cpa_post", _mock_post)

    state = SimpleNamespace(data={"clip": {"cid": "p11", "start_ms": 0, "end_ms": 12000}})
    ctx = SimpleNamespace(
        clip_dir=clip_dir,
        state=state,
        session={"participants": [["李豆沙"], ["礼墨Sumi"]]},
    )

    fused, _calls = step4_speaker._try_single_vod_infer(ctx, decided, final_cues, step4_speaker._Clusters())  # type: ignore[arg-type]
    assert fused is not None
    sv_doc = json.loads((clip_dir / "speaker" / step4_single_vod.RESULT_FILENAME).read_text(encoding="utf-8"))
    # host_prob is synchronized with single-vod p_all[HOST] (stale 0.01/0.99 eliminated)
    for row_d, row_sv in zip(fused, sv_doc["rows"], strict=True):
        assert row_d["host_prob"] == round(float(row_sv["p_all"]["李豆沙"]), 4)
    assert float(fused[0]["host_prob"]) > 0.90 and float(fused[2]["host_prob"]) < 0.10
    assert fused[4].get("s3_wide_verdict") == "ADOPT_SPEAKER"
    assert fused[4]["speaker"] == speaker_v8.GUEST_LABEL
    assert "s3_wide_verdict" not in fused[5]

    # Put cues 4 & 5 into MOSS host cluster A so inclip WOULD flip them to HOST unless protected
    moss_spans = [
        {"start_ms": i * 2000, "end_ms": i * 2000 + 1800, "speaker": "A" if i in (0, 1, 4, 5) else "B"}
        for i in range(6)
    ]
    (clip_dir / "witness" / "moss.json").write_text(
        json.dumps({"status": "OK", "input_sha256": "a" * 64, "segments": moss_spans}), encoding="utf-8"
    )
    monkeypatch.setattr(step4_speaker, "_inclip_audio_sha", lambda _c: "a" * 64)
    monkeypatch.setattr(arrival, "clip_letters", lambda _c: ({}, []))
    monkeypatch.setattr(guest_identity, "state_owner_rows", lambda _s: [])

    # Force cue 5 to GUEST with mid host_prob so MOSS cluster A overrides it, while cue 4 stays protected
    fused[4]["host_prob"] = 0.5
    fused[5]["speaker"] = speaker_v8.GUEST_LABEL
    fused[5]["host_prob"] = 0.5
    after, rec, _summary = step4_speaker._inclip_after_fused(
        ctx, final_cues, cues_ms, fused, 0.8, lane_rules.rules("speaker_inclip")  # type: ignore[arg-type]
    )
    assert rec["fallback"] is None
    assert after[4]["speaker"] == speaker_v8.GUEST_LABEL  # S3-Wide ADOPT_SPEAKER protected from MOSS flip!
    assert "inclip_previous" not in after[4]
    assert after[5]["speaker"] == speaker_v8.HOST         # Unprotected cue in same MOSS cluster A flipped to HOST
    assert [c["line"] for c in rec["changes"]] == [6]     # type: ignore[index]


def test_r4_p1_2_chunks_env_tracks_classifier_sha256_and_refreshes_stale_single_vod(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Carbon R4 P1-2: updating classifier.json in-place changes its SHA-256 digest in chunks_env, invalidating
    stale chunks-raw_features.npz on Step 4 without breaking legacy cache reuse."""
    import io
    import json
    import sys

    sys.path.insert(0, str(Path(__file__).parent))
    from fakes import FakeRemote, make_ctx

    from src.autoslice.manual_lane import step4_speaker
    from src.autoslice.manual_lane.adapters import RemoteResult
    from src.autoslice.manual_lane.srt_text import parse_srt

    current_sha = {"val": "sha_v1_old"}
    current_sv = {"val": "{}"}

    def _make_npz_bytes(sv_json: str) -> bytes:
        buf = io.BytesIO()
        np.savez(
            buf,
            emb=np.ones((1, 4), dtype=np.float32),
            ok=np.array([True]),
            host_enroll=np.ones(4, dtype=np.float32),
            single_vod_json=np.array(sv_json),
        )
        return buf.getvalue()

    class _ShaRemote(FakeRemote):
        def sha256(self, remote_path: str) -> str | None:
            if remote_path.endswith("/out/final/classifier.json"):
                return current_sha["val"]
            return None

    def _on_script(_name: str, body: str, remote: FakeRemote) -> RemoteResult:
        workdir = body.split()[-2]
        remote.files[f"{workdir}/out/pred.json"] = json.dumps({"predictions": []}).encode("utf-8")
        remote.files[f"{workdir}/out/raw_features.npz"] = _make_npz_bytes(current_sv["val"])
        return RemoteResult(0, "SPEAKER_V8_DONE\n", "")

    remote = _ShaRemote(on_script=_on_script)
    ctx = make_ctx(tmp_path, remote=remote, cpa=None)
    asr_dir = ctx.clip_dir / "asr"
    asr_dir.mkdir(parents=True, exist_ok=True)
    srt_text = "1\n00:00:01,000 --> 00:00:03,000\n一句测试台词\n"
    (asr_dir / "bcut.srt").write_text(srt_text, encoding="utf-8")
    monkeypatch.setattr(lane_rules, "primary_asr_srt_path", lambda d: d / "asr" / "bcut.srt")
    monkeypatch.setattr(step4_speaker.session_voices, "v8_env", lambda _c: "SPEAKER_V8_CODE_DIR=/frozen ")
    monkeypatch.setattr(step4_speaker, "_v8_configured", lambda: True)

    bcut = parse_srt(srt_text)

    # 1) Step 3 runs with classifier digest sha_v1_old
    step4_speaker.voice_chunks(ctx, bcut)
    assert len(remote.scripts) == 1
    assert "SPEAKER_V8_CLF_SHA256=sha_v1_old" in step4_speaker.chunks_env(ctx)
    assert str(np.load(ctx.clip_dir / "speaker" / "chunks-raw_features.npz")["single_vod_json"].item()) == "{}"

    # 2) Same digest -> Step 4 _v8_predictions reuses cached chunks (no rerun)
    got1 = step4_speaker._v8_predictions(ctx)
    assert not isinstance(got1, step4_speaker.StepOutcome)
    assert len(remote.scripts) == 1

    # 3) In-place classifier.json update on media host (SAME path /frozen, NEW digest sha_v2_new)
    current_sha["val"] = "sha_v2_new"
    current_sv["val"] = json.dumps({"schema": "single-vod.v2", "host": "李豆沙"}, ensure_ascii=False)
    got2 = step4_speaker._v8_predictions(ctx)
    assert not isinstance(got2, step4_speaker.StepOutcome)
    assert len(remote.scripts) == 2
    assert "SPEAKER_V8_CLF_SHA256=sha_v2_new" in step4_speaker.chunks_env(ctx)
    refreshed = json.loads(str(np.load(ctx.clip_dir / "speaker" / "chunks-raw_features.npz")["single_vod_json"].item()))
    assert refreshed["schema"] == "single-vod.v2"

    # 4) Legacy in-flight clip whose chunks-env.txt had no SHA suffix is also refreshed on Step 4
    (ctx.clip_dir / step4_speaker.CHUNKS_ENV).write_text("SPEAKER_V8_CODE_DIR=/frozen ", encoding="utf-8")
    got3 = step4_speaker._v8_predictions(ctx)
    assert not isinstance(got3, step4_speaker.StepOutcome)
    assert len(remote.scripts) == 3
    assert "SPEAKER_V8_CLF_SHA256=sha_v2_new" in step4_speaker.chunks_env(ctx)


def test_r5_root_script_real_bash_exec_redirect_block_and_unknown_route_tag(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """R5 review: execute real generated root_script body over special-char remote_dir, omit UNKNOWN route_tag,
    block 302 redirects without leaking Bearer token, and disclose empty/non-JSON 200 replies."""
    import json
    import os
    import shutil
    import subprocess
    import threading
    import wave
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from types import SimpleNamespace

    from src.autoslice.manual_lane import step4_speaker
    from src.autoslice.manual_lane.adapters import Adapters, RemoteResult

    for env_k in ("CPA_API_KEY", "CPA_BASE_URL", "CPA_RESPONSES_URL", "AUTOSLICE_CPA_GPT_AUTH_TIERS"):
        monkeypatch.delenv(env_k, raising=False)

    clip_dir = tmp_path / "ctrl_clip"
    remote_dir = tmp_path / "clip's $media dir"
    (clip_dir / "speaker").mkdir(parents=True)
    (remote_dir / "cut").mkdir(parents=True)
    remote_cut = remote_dir / "cut" / "cut.mp4"
    wav_tmp = tmp_path / "seed.wav"
    with wave.open(str(wav_tmp), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x01\x00" * (16000 * 3))
    if shutil.which("ffmpeg"):
        assert subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(wav_tmp), "-c:a", "aac", str(remote_cut)],
            capture_output=True, check=False,
        ).returncode == 0
    else:
        remote_cut.write_bytes(wav_tmp.read_bytes())

    secret_token = "tok-r5-redirect-secret"
    mode = {"kind": "ok_no_trace"}
    redirect_target_hits: list[str] = []

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: object) -> None:
            return

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            _ = self.rfile.read(length)
            if self.path == "/stolen":
                redirect_target_hits.append(str(self.headers.get("Authorization") or ""))
                self.send_response(200)
                self.end_headers()
                return
            if mode["kind"] == "redirect":
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_address[1]}/stolen")
                self.end_headers()
                return
            if mode["kind"] == "empty":
                resp = {"id": "req-empty", "model": "gpt-6.3-astra", "status": "completed", "output_text": "   "}
            elif mode["kind"] == "non_json":
                resp = {
                    "id": "req-txt",
                    "model": "gpt-6.3-astra",
                    "status": "completed",
                    "output_text": "我觉得像主播说的",
                    "usage": {"input_tokens": 2200, "output_tokens": 50, "input_tokens_details": {"audio_tokens": 64}},
                }
            else:
                resp = {
                    "id": "req-notrace",
                    "model": "gpt-6.3-astra",
                    "status": "completed",
                    "output_text": json.dumps(
                        {"actual_heard": "对呀是吗", "match_status": "exact", "speaker": "礼墨Sumi"},
                        ensure_ascii=False,
                    ),
                    "usage": {"input_tokens": 2200, "output_tokens": 80, "input_tokens_details": {"audio_tokens": 64}},
                }
            raw = json.dumps(resp, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            redirect_target_hits.append(str(self.headers.get("Authorization") or ""))
            self.send_response(200)
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base_url = f"http://127.0.0.1:{srv.server_address[1]}"

    u0 = np.eye(16, dtype=np.float64)[0]
    u1 = l2_normalize((0.55 * u0 + 0.83 * np.eye(16, dtype=np.float64)[1])[None, :])[0]
    np.savez(
        clip_dir / "speaker" / "raw_features.npz",
        emb=np.vstack([u0, u1]),
        ok=np.array([True, True]),
        host_enroll=u0,
        single_vod_json=np.array(""),
    )
    (clip_dir / "speaker" / "units.json").write_text(
        json.dumps({"units": [{"s": 0, "e": 1400}, {"s": 1600, "e": 2200}]}), encoding="utf-8"
    )
    decided: list[Any] = [
        {"start_ms": 0, "end_ms": 1400, "speaker": "李豆沙", "host_prob": 0.95},
        {"start_ms": 1600, "end_ms": 2200, "speaker": "李豆沙", "host_prob": 0.95},
    ]
    final_cues: list[Any] = [
        {"start_s": 0.0, "end_s": 1.4, "text": "大家好我是李豆沙"},
        {"start_s": 1.6, "end_s": 2.2, "text": "对呀！是吗"},
    ]
    cues_ms: list[Any] = [{"start_ms": 0, "end_ms": 1400}, {"start_ms": 1600, "end_ms": 2200}]
    monkeypatch.setattr(
        lane_rules,
        "single_vod_review_rules",
        lambda: {"enabled": True, "model": "gpt-6.3-astra", "effort": "medium", "runs": 1, "max_lines": 4, "margin_long": 0.75, "margin_short": 0.85, "short_threshold_s": 0.85, "sound_share_min": 0.40},
    )
    monkeypatch.setattr(step4_speaker, "_witness_clusters", lambda *_a, **_k: step4_speaker._Clusters())

    class _RealBashRemote:
        def put(self, local: Path, remote_path: str) -> None:
            dst = Path(remote_path)
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(Path(local).read_bytes())

        def get(self, remote_path: str, local: Path) -> None:
            src = Path(remote_path)
            if not src.is_file():
                raise RuntimeError(f"missing {remote_path}")
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_bytes(src.read_bytes())

        def sha256(self, _p: str) -> str | None:
            return None

        def run_script(self, *, name: str, body: str, timeout: int | None = None) -> RemoteResult:
            _ = (name, timeout)
            # Actually execute the generated root_script bash body (not just bash -n!)
            sub_env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "CPA_BASE_URL": base_url,
                "CPA_API_KEY": secret_token,
            }
            script = "#!/bin/bash\nset -uo pipefail\n_lane_local_user=1\n" + body
            proc = subprocess.run(["bash"], input=script, text=True, env=sub_env, capture_output=True, check=False)
            return RemoteResult(proc.returncode, proc.stdout, proc.stderr)

    try:
        ctx = SimpleNamespace(
            clip_dir=clip_dir,
            remote_dir=str(remote_dir),
            session={"participants": [["李豆沙"], ["礼墨Sumi"]]},
            adapters=Adapters(remote=_RealBashRemote()),
        )

        # (1) Real root_script execution over path with quote + space + $; absent X-CPA-TRACE-ID omits route_tag
        fused, calls, _proc = step4_speaker._speaker_clusters(ctx, final_cues, cues_ms, decided)  # type: ignore[arg-type]
        assert fused is not None and fused[1].get("s3_wide_verdict") == "ADOPT_SPEAKER"
        assert calls and calls[0].get("rc") == 0
        assert "route_tag" not in calls[0]

        # (2) 302 redirect MUST NOT be followed and MUST NOT leak Bearer token
        mode["kind"] = "redirect"
        fused_r, calls_r, proc_r = step4_speaker._speaker_clusters(ctx, final_cues, cues_ms, decided)  # type: ignore[arg-type]
        assert fused_r is not None and redirect_target_hits == []
        assert calls_r and calls_r[0].get("rc") == 1 and calls_r[0].get("tolerated") is True
        assert any("降级保留 S0" in ln for ln in proc_r)

        # (3) Empty 200 response rejected as CPA_RESPONSES_EMPTY_RESPONSE
        mode["kind"] = "empty"
        _f_e, calls_e, proc_e = step4_speaker._speaker_clusters(ctx, final_cues, cues_ms, decided)  # type: ignore[arg-type]
        assert calls_e and calls_e[0].get("rc") == 1 and calls_e[0].get("tolerated") is True
        assert "CPA_RESPONSES_EMPTY_RESPONSE" in str(calls_e[0].get("reason") or "")
        assert any("降级保留 S0" in ln for ln in proc_e)

        # (4) Non-JSON 200 response disclosed as S3_WIDE_PARSE_FAILED (never status=="ok")
        mode["kind"] = "non_json"
        _f_n, calls_n, proc_n = step4_speaker._speaker_clusters(ctx, final_cues, cues_ms, decided)  # type: ignore[arg-type]
        doc_n = json.loads((clip_dir / "speaker" / step4_single_vod.RESULT_FILENAME).read_text(encoding="utf-8"))
        assert doc_n["s3_wide_status"]["status"] == "degraded_unavailable"
        assert "S3_WIDE_PARSE_FAILED" in str(doc_n["s3_wide_status"].get("error") or "")
        assert any(ev.get("rc") == 1 and ev.get("tolerated") is True for ev in calls_n)
        assert any("降级保留 S0" in ln and "S3_WIDE_PARSE_FAILED" in ln for ln in proc_n)
    finally:
        srv.shutdown()
        srv.server_close()


def test_r5_s3_wide_voicecard_label_atomic_eof_wav_and_missing_ffmpeg(tmp_path: Path, monkeypatch: Any) -> None:
    """R5 review: failed/EOF VoiceCard omits BOTH label and audio (zero misalignment), EOF target aborts before HTTP,
    and missing ffmpeg records structured S3_WIDE_SLICE_FAILED instead of uncaught FileNotFoundError."""
    import shutil
    import subprocess
    import wave

    repo_root = Path(__file__).resolve().parents[2]
    run_path = repo_root / "assets" / "manual_lane" / "remote" / "single_vod_astra_run.py"
    spec = importlib.util.spec_from_file_location("single_vod_astra_run_r5", run_path)
    assert spec is not None and spec.loader is not None
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)

    # Create a real 2.5s media file
    wav_p = tmp_path / "seed.wav"
    cut_p = tmp_path / "cut.mp4"
    with wave.open(str(wav_p), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x02\x00" * (16000 * 2 + 8000))
    if shutil.which("ffmpeg"):
        assert subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(wav_p), "-c:a", "aac", str(cut_p)],
            capture_output=True, check=False,
        ).returncode == 0
    else:
        cut_p.write_bytes(wav_p.read_bytes())

    # 1) VoiceCard #1 past EOF (10s..11s -> 78-byte empty WAV header), VoiceCard #2 valid (0..1.2s), target valid (1.3..2.2s)
    parts_in = [
        {"type": "input_text", "text": "Allowed speakers: 李豆沙, 礼墨Sumi"},
        {"type": "input_audio_span", "label": "VoiceCard [礼墨Sumi] #1: bad-eof", "start_ms": 10000, "end_ms": 11000, "pad_ms": 200, "role": "card"},
        {"type": "input_audio_span", "label": "VoiceCard [李豆沙] #1: good-card", "start_ms": 0, "end_ms": 1200, "pad_ms": 200, "role": "card"},
        {"type": "input_text", "text": "TARGET proposed subtitle: 你好"},
        {"type": "input_audio_span", "start_ms": 1300, "end_ms": 2200, "pad_ms": 200, "role": "target"},
    ]
    resolved, err = runner._resolve_item_parts(cut_p, parts_in, {})
    assert err == ""
    texts = [p["text"] for p in resolved if p["type"] == "input_text"]
    assert not any("bad-eof" in t for t in texts)  # Failed card label MUST be omitted!
    assert any("good-card" in t for t in texts)
    # Every VoiceCard text is immediately followed by input_audio
    for idx_p, part in enumerate(resolved):
        if part["type"] == "input_text" and part["text"].startswith("VoiceCard "):
            assert resolved[idx_p + 1]["type"] == "input_audio"

    # 2) Target past EOF -> S3_WIDE_SLICE_FAILED, opener never called!
    http_called = []
    out_p = tmp_path / "out_eof.json"
    rc, doc = runner.run_job(
        cut_p,
        {
            "schema": "single-vod-astra-job.v1",
            "items": [{
                "idx": 0, "runs": 1, "model": "gpt-6.3-astra", "effort": "medium",
                "instructions": "test", "max_output_tokens": 100,
                "content": [{"type": "input_audio_span", "start_ms": 15000, "end_ms": 16000, "pad_ms": 200, "role": "target"}],
            }],
        },
        out_p,
        environment={"CPA_BASE_URL": "http://127.0.0.1:1", "CPA_API_KEY": "k"},
        opener=lambda *_a, **_k: http_called.append(1),
    )
    assert rc == 0 and http_called == []
    assert "S3_WIDE_SLICE_FAILED" in str(doc["items"]["0"].get("error") or "")
    assert doc["cpa_events"][0]["rc"] == 1 and doc["cpa_events"][0]["tolerated"] is True

    # 3) Missing ffmpeg -> clean structured error in out.json (never uncaught FileNotFoundError)
    monkeypatch.setattr(runner, "_ffmpeg_bin", lambda: None)
    out_no_ff = tmp_path / "out_noff.json"
    rc2, doc2 = runner.run_job(
        cut_p,
        {
            "schema": "single-vod-astra-job.v1",
            "items": [{
                "idx": 0, "runs": 1, "model": "gpt-6.3-astra", "effort": "medium",
                "instructions": "test", "max_output_tokens": 100,
                "content": [{"type": "input_audio_span", "start_ms": 0, "end_ms": 1000, "pad_ms": 200, "role": "target"}],
            }],
        },
        out_no_ff,
        environment={"CPA_BASE_URL": "http://127.0.0.1:1", "CPA_API_KEY": "k"},
    )
    assert rc2 == 0 and out_no_ff.is_file()
    assert "ffmpeg executable not found" in str(doc2["items"]["0"].get("error") or "")
    assert doc2["cpa_events"][0]["tolerated"] is True


def test_r5_runs2_partial_failure_degraded_status_and_fail_closed_miswired_ctx(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """R5 review: runs=2 with only 1 reply reports degraded_unavailable (not ok!), multi-cue partial failure reports
    degraded_partial, and miswired Ctx with remote_dir + _Forbidden remote never falls back to controller-local hooks."""
    import json
    from types import SimpleNamespace

    from src.autoslice.manual_lane import step4_speaker
    from src.autoslice.manual_lane.adapters import Adapters

    # 1) _summarize_s3_status on runs=2: 1/2 replies -> degraded_unavailable; 1 of 2 cues at 2/2 -> degraded_partial
    cfg2: Any = {"enabled": True, "runs": 2}
    st_unavail = step4_single_vod._summarize_s3_status(
        cfg2, {0: {"verdict": "REJECT_KEEP_S0", "speaker": "", "runs": 1, "error": "HTTPError 500"}}
    )
    assert st_unavail["status"] == "degraded_unavailable" and st_unavail["reviewed"] == 0

    st_partial = step4_single_vod._summarize_s3_status(
        cfg2,
        {
            0: {"verdict": "ADOPT_SPEAKER", "speaker": "礼墨Sumi", "runs": 2},
            1: {"verdict": "REJECT_KEEP_S0", "speaker": "", "runs": 1, "error": "HTTPError 503"},
        },
    )
    assert st_partial["status"] == "degraded_partial" and st_partial["reviewed"] == 1 and st_partial["candidate_count"] == 2
    assert "503" in str(st_partial.get("error") or "")

    # 2) Miswired production-like ctx (remote_dir set + default _Forbidden remote) MUST NOT call local hooks
    clip_dir = tmp_path / "miswired_clip"
    (clip_dir / "speaker").mkdir(parents=True)
    (clip_dir / "cut").mkdir(parents=True)
    (clip_dir / "cut" / "cut.mp4").write_bytes(b"local-should-not-be-read")
    u0 = np.eye(16, dtype=np.float64)[0]
    u1 = l2_normalize((0.55 * u0 + 0.83 * np.eye(16, dtype=np.float64)[1])[None, :])[0]
    np.savez(clip_dir / "speaker" / "raw_features.npz", emb=np.vstack([u0, u1]), ok=np.array([True, True]), host_enroll=u0, single_vod_json=np.array(""))
    (clip_dir / "speaker" / "units.json").write_text(json.dumps({"units": [{"s": 0, "e": 1500}, {"s": 1700, "e": 2300}]}), encoding="utf-8")
    monkeypatch.setenv("CPA_BASE_URL", "http://127.0.0.1:8317")
    monkeypatch.setenv("CPA_API_KEY", "should-never-be-read")
    monkeypatch.setattr(lane_rules, "single_vod_review_rules", lambda: {"enabled": True, "model": "gpt-6.3-astra", "effort": "medium", "runs": 2, "max_lines": 4})
    local_called = []
    monkeypatch.setattr(step4_single_vod, "_default_cpa_post", lambda *_a, **_k: local_called.append(1))
    miswired_ctx = SimpleNamespace(
        clip_dir=clip_dir,
        remote_dir="/media/host/clip",
        session={"participants": [["李豆沙"], ["礼墨Sumi"]]},
        adapters=Adapters(),  # _Forbidden("remote")
    )
    fused, calls = step4_speaker._try_single_vod_infer(
        miswired_ctx,  # type: ignore[arg-type]
        [{"start_ms": 0, "end_ms": 1500, "speaker": "李豆沙"}, {"start_ms": 1700, "end_ms": 2300, "speaker": "李豆沙"}],  # type: ignore[arg-type]
        [{"start_s": 0.0, "end_s": 1.5, "text": "大家好我是李豆沙"}, {"start_s": 1.7, "end_s": 2.3, "text": "对呀！是吗"}],  # type: ignore[arg-type]
        step4_speaker._Clusters(),
    )
    assert fused is not None and local_called == []
    assert calls and calls[0].get("rc") == 1 and calls[0].get("tolerated") is True
    assert "media-host remote adapter is not configured" in str(calls[0].get("reason") or "")
    # Verify _sv_process_lines discloses degraded_partial too
    res_p = clip_dir / "speaker" / step4_single_vod.RESULT_FILENAME
    doc = json.loads(res_p.read_text(encoding="utf-8"))
    doc["s3_wide_status"] = st_partial
    res_p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    lines = step4_speaker._sv_process_lines(miswired_ctx, "")  # type: ignore[arg-type]
    assert any("部分降级（完成 1/2 句" in ln and "503" in ln for ln in lines)


def test_r5_stale_single_vod_result_unlinked_on_mode_switch_and_corrupt_json_raises(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """R5 review: stale single_vod_result.json is unlinked when _speaker_clusters runs non-single-vod (e.g. arrival),
    and corrupt single_vod_result.json raises InputUnreadable in guest_identity.identify."""
    import json
    from types import SimpleNamespace

    import pytest

    from src.autoslice.manual_lane import arrival, guest_identity, step4_speaker
    from src.autoslice.manual_lane.input_guard import InputUnreadable

    clip_dir = tmp_path / "clip_stale_sv"
    (clip_dir / "speaker").mkdir(parents=True)
    sv_path = clip_dir / "speaker" / step4_single_vod.RESULT_FILENAME
    sv_path.write_text(json.dumps({"schema": "single-vod-result.v2", "rows": []}), encoding="utf-8")

    # 1) _speaker_clusters with arrival engine unlinks stale single_vod_result.json
    cl_arr = step4_speaker._Clusters(
        engines={arrival.ENGINE: [{"cluster": "g0", "speaker": "李豆沙", "spans": [], "ms": 1500}]},
        named={arrival.ENGINE: {"g0": {"speaker": "李豆沙"}}},
    )
    monkeypatch.setattr(step4_speaker, "_witness_clusters", lambda *_a, **_k: cl_arr)
    monkeypatch.setattr(step4_speaker, "_reviewer_speaker_rows", lambda _c: [])
    monkeypatch.setattr(guest_identity, "state_owner_rows", lambda _s: [])
    ctx = SimpleNamespace(
        clip_dir=clip_dir,
        state=SimpleNamespace(data={"clip": {"cid": "x", "start_ms": 0, "end_ms": 2000}}),
        session={"participants": [["李豆沙"], ["礼墨Sumi"], ["安晚awa"]]},
    )
    decided: list[Any] = [{"start_ms": 0, "end_ms": 1500, "speaker": "李豆沙", "host_prob": 0.95}]
    final_cues: list[Any] = [{"start_s": 0.0, "end_s": 1.5, "text": "主播说话"}]
    cues_ms: list[Any] = [{"start_ms": 0, "end_ms": 1500}]
    fused, _calls, _proc = step4_speaker._speaker_clusters(ctx, final_cues, cues_ms, decided)  # type: ignore[arg-type]
    assert fused is not None
    assert not sv_path.exists()

    # 2) Corrupt single_vod_result.json raises InputUnreadable in guest_identity.identify
    sv_path.write_text("{truncated json", encoding="utf-8")
    track: list[Any] = [
        {"start_s": 0.0, "end_s": 1.5, "text": "主播开场", "speaker": "李豆沙"},
        {"start_s": 2.0, "end_s": 3.5, "text": "嘉宾发言", "speaker": "连线"},
    ]
    monkeypatch.setattr(guest_identity, "owner_lines", lambda *_a, **_k: {})
    monkeypatch.setattr(guest_identity, "arrival_lines", lambda *_a, **_k: {})
    monkeypatch.setattr(guest_identity, "arrival_among", lambda *_a, **_k: {})
    with pytest.raises(InputUnreadable):
        guest_identity.identify(ctx, track, lambda _cid, _p: {"anchors": []})  # type: ignore[arg-type]


def test_r5_classifier_sha_quoted_spaces_single_probe_embedded_npz_and_chunk_isolation(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """R5 review: quoted code_dir with spaces works, _v8_predictions probes sha256 once on refresh, mismatched
    embedded classifier_sha256 in chunks-raw_features.npz triggers refresh, and chunk mode never falls back to stale unit npz."""
    import io
    import json
    import sys

    sys.path.insert(0, str(Path(__file__).parent))
    from fakes import FakeRemote, make_ctx

    from src.autoslice.manual_lane import step4_speaker
    from src.autoslice.manual_lane.adapters import RemoteResult
    from src.autoslice.manual_lane.srt_text import parse_srt

    sha_calls: list[str] = []
    current_sha = {"val": "sha_a"}

    def _make_npz_bytes(clf_sha: str) -> bytes:
        buf = io.BytesIO()
        np.savez(
            buf,
            emb=np.ones((1, 4), dtype=np.float32),
            ok=np.array([True]),
            host_enroll=np.ones(4, dtype=np.float32),
            single_vod_json=np.array("{}"),
            classifier_sha256=np.array(clf_sha),
        )
        return buf.getvalue()

    class _CountingShaRemote(FakeRemote):
        def sha256(self, remote_path: str) -> str | None:
            sha_calls.append(remote_path)
            if remote_path.endswith("/out/final/classifier.json"):
                return current_sha["val"]
            return None

    def _on_script(_name: str, body: str, remote: FakeRemote) -> RemoteResult:
        workdir = body.split()[-2]
        remote.files[f"{workdir}/out/pred.json"] = json.dumps({"predictions": []}).encode("utf-8")
        remote.files[f"{workdir}/out/raw_features.npz"] = _make_npz_bytes(current_sha["val"])
        return RemoteResult(0, "SPEAKER_V8_DONE\n", "")

    remote = _CountingShaRemote(on_script=_on_script)
    ctx = make_ctx(tmp_path, remote=remote, cpa=None)
    asr_dir = ctx.clip_dir / "asr"
    asr_dir.mkdir(parents=True, exist_ok=True)
    srt_text = "1\n00:00:01,000 --> 00:00:03,000\n一句测试台词\n"
    (asr_dir / "bcut.srt").write_text(srt_text, encoding="utf-8")
    monkeypatch.setattr(lane_rules, "primary_asr_srt_path", lambda d: d / "asr" / "bcut.srt")
    monkeypatch.setattr(step4_speaker, "_v8_configured", lambda: True)

    # 1) Quoted SPEAKER_V8_CODE_DIR with spaces parsed intact
    env_spaces = "SPEAKER_V8_CODE_DIR='/opt/path with spaces/v8' SPEAKER_V8_PYTHON=/bin/py "
    assert step4_speaker._classifier_sha256(ctx, env_spaces) == "sha_a"
    assert sha_calls[-1] == "/opt/path with spaces/v8/out/final/classifier.json"

    # 2) _v8_predictions cache invalidation invokes remote.sha256 ONCE (no duplicate SSH)
    monkeypatch.setattr(step4_speaker.session_voices, "v8_env", lambda _c: "SPEAKER_V8_CODE_DIR=/frozen ")
    step4_speaker.voice_chunks(ctx, parse_srt(srt_text))
    current_sha["val"] = "sha_b"
    sha_calls.clear()
    got = step4_speaker._v8_predictions(ctx)
    assert not isinstance(got, step4_speaker.StepOutcome)
    assert len(sha_calls) == 1
    assert len(remote.scripts) == 2

    # 3) Mismatched embedded classifier_sha256 inside chunks-raw_features.npz forces rerun even when CHUNKS_ENV matches
    (ctx.clip_dir / "speaker" / "chunks-raw_features.npz").write_bytes(_make_npz_bytes("sha_stale_embedded"))
    got2 = step4_speaker._v8_predictions(ctx)
    assert not isinstance(got2, step4_speaker.StepOutcome)
    assert len(remote.scripts) == 3
    assert str(np.load(ctx.clip_dir / "speaker" / "chunks-raw_features.npz")["classifier_sha256"].item()) == "sha_b"

    # 4) Chunk mode with missing chunks-raw_features.npz NEVER falls back to stale speaker/raw_features.npz
    (ctx.clip_dir / "speaker" / "chunks-raw_features.npz").unlink()
    (ctx.clip_dir / "speaker" / "raw_features.npz").write_bytes(_make_npz_bytes("sha_old_unit"))
    assert step4_speaker._sv_feature_paths(ctx) is None


def test_r6_step4_speaker_wiring_preserves_monkeypatch_seams(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Extracted step4_single_vod_wiring helpers must still honor step4_speaker._run_remote / _classifier_sha256 / _sv_feature_paths."""
    import json
    import sys

    sys.path.insert(0, str(Path(__file__).parent))
    from fakes import FakeRemote, make_ctx

    from src.autoslice.manual_lane import step4_speaker
    from src.autoslice.manual_lane.adapters import RemoteResult
    from src.autoslice.manual_lane.srt_text import parse_srt

    remote = FakeRemote()
    ctx = make_ctx(tmp_path, remote=remote, cpa=None)
    asr_dir = ctx.clip_dir / "asr"
    asr_dir.mkdir(parents=True, exist_ok=True)
    srt_text = "1\n00:00:01,000 --> 00:00:03,000\n测试台词一\n"
    (asr_dir / "bcut.srt").write_text(srt_text, encoding="utf-8")
    monkeypatch.setattr(lane_rules, "primary_asr_srt_path", lambda d: d / "asr" / "bcut.srt")
    monkeypatch.setattr(step4_speaker, "_v8_configured", lambda: True)
    monkeypatch.setattr(step4_speaker.session_voices, "v8_env", lambda _c: "SPEAKER_V8_CODE_DIR=/frozen ")

    # 1) step4_speaker._classifier_sha256 patch flows through _chunks_env_key
    monkeypatch.setattr(step4_speaker, "_classifier_sha256", lambda _c, _e: "patched_sha")
    assert "SPEAKER_V8_CLF_SHA256=patched_sha" in step4_speaker._chunks_env_key(ctx, "SPEAKER_V8_CODE_DIR=/frozen ")

    # 2) step4_speaker._run_remote patch intercepts voice_chunks and _v8_predictions
    seen_tags: list[str] = []

    def _spy_remote(_ctx: Any, name: str, body: str, timeout: int = 1800) -> RemoteResult:
        _ = timeout
        seen_tags.append(name)
        workdir = body.split()[-2]
        remote.files[f"{workdir}/out/pred.json"] = json.dumps({"predictions": []}).encode("utf-8")
        return RemoteResult(0, "SPEAKER_V8_DONE\n", "")

    monkeypatch.setattr(step4_speaker, "_run_remote", _spy_remote)
    _ch, err = step4_speaker.voice_chunks(ctx, parse_srt(srt_text))
    assert err == "" and seen_tags == ["s3-speaker-chunks"]

    # Force per-cue fallback path in _v8_predictions
    (ctx.clip_dir / "speaker" / "chunks-units.json").unlink()
    (ctx.clip_dir / "speaker" / "chunks-pred.json").unlink()
    got = step4_speaker._v8_predictions(ctx)
    assert not isinstance(got, step4_speaker.StepOutcome)
    assert seen_tags == ["s3-speaker-chunks", "s4-speaker-v8"]

    # 3) step4_speaker._sv_feature_paths patch flows through _try_single_vod_infer
    feat_calls: list[Path] = []

    def _spy_feat_paths(c: Any) -> None:
        feat_calls.append(c.clip_dir)
        return None

    monkeypatch.setattr(step4_speaker, "_sv_feature_paths", _spy_feat_paths)
    fused, sv_calls = step4_speaker._try_single_vod_infer(ctx, [], [], step4_speaker._Clusters())
    assert fused is None and sv_calls == [] and feat_calls == [ctx.clip_dir]

    # 4) step4_speaker._run_remote patch also intercepts S3-Wide remote batch runner inside _try_single_vod_infer
    monkeypatch.undo()
    ctx_sv = make_ctx(tmp_path / "sv_remote", remote=remote, cpa=None)
    ctx_sv.session["participants"] = [["李豆沙"], ["礼墨Sumi"]]
    monkeypatch.setattr(
        lane_rules,
        "single_vod_review_rules",
        lambda: {"enabled": True, "model": "gpt-6.3-astra", "effort": "medium", "runs": 1, "max_lines": 4},
    )
    u_h = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float64)
    u_g = np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float64)
    ambig = l2_normalize(np.array([[0.52, 0.48, 0.0, 0.0]]))[0]
    spk_dir = ctx_sv.clip_dir / "speaker"
    spk_dir.mkdir(parents=True, exist_ok=True)
    np.savez(
        spk_dir / "raw_features.npz",
        emb=np.vstack([u_h, u_g, ambig]),
        ok=np.array([True, True, True]),
        host_enroll=u_h,
        single_vod_json=np.array(
            json.dumps(
                {
                    "schema": "single-vod.v2",
                    "host": "李豆沙",
                    "guest_classes": ["礼墨Sumi"],
                    "speaker_basis": np.stack([u_h, u_g], axis=1).tolist(),
                    "emb_bin": {"mean": [0.0] * 4, "sd": [1.0] * 4, "block_scale": 1.0, "coef": [(4.0 * u_h - 4.0 * u_g).tolist()], "intercept": [0.0]},
                    "emb_mc": {"mean": [0.0] * 4, "sd": [1.0] * 4, "block_scale": 1.0, "coef": [(4.0 * u_g).tolist()], "intercept": [0.0]},
                    "w_cone": [1.0],
                    "gamma_bin": [0.0, 0.0, 0.0, 0.0],
                    "gallery_centroids": {"李豆沙": u_h.tolist(), "礼墨Sumi": u_g.tolist()},
                    "b_other": 0.5,
                    "kappa_os": 6.0,
                    "tau_os": 0.35,
                    "T_0": 1.0,
                    "non_host_priors": [0.5, 0.5],
                }
            )
        ),
    )
    final_cues = [
        {"id": 1, "start_s": 0.0, "end_s": 1.5, "text": "第一句主播"},
        {"id": 2, "start_s": 1.8, "end_s": 3.3, "text": "第二句嘉宾"},
        {"id": 3, "start_s": 3.6, "end_s": 5.0, "text": "第三句模糊待复核"},
    ]
    decided = [{"start_ms": int(c["start_s"] * 1000), "end_ms": int(c["end_s"] * 1000), "speaker": "李豆沙"} for c in final_cues]
    s3_tags: list[str] = []

    def _spy_s3(_ctx: Any, name: str, _body: str, timeout: int = 1800) -> RemoteResult:
        _ = timeout
        s3_tags.append(name)
        return RemoteResult(1, "", "simulated_s3_intercept")

    monkeypatch.setattr(step4_speaker, "_run_remote", _spy_s3)
    fused_sv, _calls_sv = step4_speaker._try_single_vod_infer(
        ctx_sv, decided, final_cues, step4_speaker._Clusters()  # type: ignore[arg-type]
    )
    assert fused_sv is not None and s3_tags == ["s4-single-vod-astra"]


def test_nonfinite_emb_and_empty_voice_handled_safely_in_single_vod() -> None:
    """Non-finite (+inf/-inf/NaN) embeddings must be treated as unobserved, and 0-width voice must fall back to emb-only."""
    d_emb, d_voice = 8, 4
    u_h = np.array([1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0], dtype=np.float64)
    u_g1 = np.array([0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0], dtype=np.float64)
    u_g2 = np.array([0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0], dtype=np.float64)
    head = {
        "schema": "single-vod.v2",
        "host": "H",
        "guest_classes": ["G1", "G2"],
        "huber_delta": 0.35,
        "speaker_basis": np.stack([u_h, u_g1, u_g2], axis=1).tolist(),
        "emb_bin": {"mean": [0.0] * d_emb, "sd": [1.0] * d_emb, "block_scale": 1.0, "coef": [(4.0 * u_h - 4.0 * u_g1).tolist()], "intercept": [0.0]},
        "voice_bin": {"mean": [0.0] * d_voice, "sd": [1.0] * d_voice, "block_scale": 1.0, "coef": [[1.0, 0.0, 0.0, 0.0]], "intercept": [0.0]},
        "w_cone": [1.0, 0.3],
        "gamma_bin": [0.2, 0.1, 0.1, 0.05],
        "b_host": 0.25,
        "gallery_centroids": {"H": u_h.tolist(), "G1": u_g1.tolist(), "G2": u_g2.tolist()},
        "gallery_centroids_centered": {"H": u_h.tolist(), "G1": u_g1.tolist(), "G2": u_g2.tolist()},
        "b_other": 0.0,
        "kappa_os": 12.0,
        "tau_os": 0.55,
        "T_0": 1.0,
        "gamma_mc": [0.25, 0.1, 0.1, 0.05],
        "epsilon_smooth": 0.05,
        "non_host_priors": [1 / 3, 1 / 3, 1 / 3],
        "emb_mc": {"mean": [0.0] * d_emb, "sd": [1.0] * d_emb, "block_scale": 1.0, "coef": [u_g1.tolist(), u_g2.tolist()], "intercept": [0.0, 0.0]},
        "voice_mc": {"mean": [0.0] * d_voice, "sd": [1.0] * d_voice, "block_scale": 1.0, "coef": [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]], "intercept": [0.0, 0.0]},
        "w_mc": [1.0, 0.3],
    }
    # Row 1 has +inf in dim 0 and 1.0 in dim 1 (guest dim): previously norm=+inf>1e-9 kept it observed and zeroed dim 0 -> misclassified as G1!
    emb = np.vstack([u_h, np.array([np.inf, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]), u_h, np.array([-np.inf, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0])])
    cues = [{"start_ms": i * 1000, "end_ms": (i + 1) * 1000, "text": f"句子{i}"} for i in range(4)]

    # 1) score_exported_head & infer_clip with +inf/-inf rows and 0-column voice (as speaker_v8_run.sh emits when voice missing)
    sc = step4_single_vod.score_exported_head(
        emb, np.zeros((4, 0)), np.ones(4), head, host="H", participants=["H", "G1", "G2"]  # type: ignore[arg-type]
    )
    assert np.isclose(sc.host_llr[1], 0.25, atol=1e-9)
    assert np.isclose(sc.host_llr[3], 0.25, atol=1e-9)
    assert np.allclose(sc.emb_centered[1], 0.0) and np.allclose(sc.emb_centered[3], 0.0)
    res = step4_single_vod.infer_clip(
        cues=cues, emb=emb, host="H", participants=["H", "G1", "G2"],
        voice=np.zeros((4, 0)), bre=np.zeros((4, 0)), head_cfg=head,  # type: ignore[arg-type]
    )
    assert [r["speaker"] for r in res["rows"]] == ["H", "H", "H", "H"]

    # 2) SoloVoiceAnchor must also pin non-finite rows to neutral anchor.bias without poisoning guest detection
    from src.autoslice.manual_lane.single_vod_speaker import SoloVoiceAnchor, score_zero_label_solo_anchor

    anchor = SoloVoiceAnchor(host_emb=u_h, bias=0.2)
    _p_h, llr_solo = score_zero_label_solo_anchor(emb, np.full(4, 5.0), anchor)
    assert np.isclose(llr_solo[1], 0.2, atol=1e-9)
    assert np.isclose(llr_solo[3], 0.2, atol=1e-9)
    assert llr_solo[0] > 0.0 and llr_solo[2] > 0.0


def test_speaker_truth_write_version_preserves_single_vod_and_enroll_and_strict_json(tmp_path: Path) -> None:
    """write_version must carry base single_vod & emb_enroll.npz so session_voices never breaks Single-VOD, and reject NaN JSON."""
    import json

    pytest.importorskip("sklearn")
    pytest.importorskip("scipy")
    repo_root = Path(__file__).resolve().parents[2]
    st_path = repo_root / "assets" / "manual_lane" / "remote" / "speaker_truth.py"
    spec = importlib.util.spec_from_file_location("speaker_truth_wv", st_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    base = tmp_path / "base"
    (base / "code").mkdir(parents=True)
    (base / "out" / "final").mkdir(parents=True)
    (base / "code" / "oci3_embed.py").write_text(f"ROOT = '{base}'\n", encoding="utf-8")
    (base / "code" / "oci3_feats.py").write_text(f"ROOT = '{base}'\n", encoding="utf-8")
    np.savez(base / "out" / "emb_enroll.npz", enroll_lds_1__full=np.array([1.0, 0.0]))
    sv_head = {"schema": "single-vod.v2", "host": "李豆沙", "guest_classes": ["礼墨Sumi"]}
    (base / "out" / "final" / "classifier.json").write_text(
        json.dumps({"class_order": ["李豆沙", "礼墨Sumi"], "single_vod": sv_head}), encoding="utf-8"
    )

    vd = tmp_path / "session_ver"
    clf_in = {"class_order": ["李豆沙", "礼墨Sumi"], "version": "session-v1"}
    mod.write_version(vd, base, clf_in)
    assert "single_vod" not in clf_in  # caller dict not mutated
    assert (vd / "out" / "emb_enroll.npz").is_file()
    written = json.loads((vd / "out" / "final" / "classifier.json").read_text(encoding="utf-8"))
    assert written["single_vod"] == sv_head

    with pytest.raises(ValueError):
        mod._write_json_atomic(tmp_path / "bad.json", {"x": float("nan")})


def test_inclip_audio_sha_creates_missing_witness_dir_and_sv_normalizes_multiline(tmp_path: Path, monkeypatch: Any) -> None:
    """_inclip_audio_sha must mkdir -p remote_dir/witness before mktemp; _try_single_vod_infer must flatten multiline cues via plain_text_of."""
    import json
    from types import SimpleNamespace

    from src.autoslice.manual_lane import step4_speaker
    from src.autoslice.manual_lane.adapters import RemoteResult

    seen_body: list[str] = []

    def _spy(_ctx: Any, _name: str, body: str, timeout: int = 180) -> RemoteResult:
        _ = timeout
        seen_body.append(body)
        return RemoteResult(0, "b" * 64 + "  /r/witness/inclip-check-abc.mp3\n", "")

    monkeypatch.setattr(step4_speaker, "_run_remote", _spy)
    ctx = SimpleNamespace(remote_dir="/tmp/fake-remote/c1")
    assert step4_speaker._inclip_audio_sha(ctx) == "b" * 64  # type: ignore[arg-type]
    assert len(seen_body) == 1
    assert "mkdir -p /tmp/fake-remote/c1/witness" in seen_body[0]
    assert seen_body[0].index("mkdir -p") < seen_body[0].index("mktemp")

    # _try_single_vod_infer flattens display line breaks via plain_text_of (matching step4_speaker)
    clip_dir = tmp_path / "clip"
    spk_dir = clip_dir / "speaker"
    spk_dir.mkdir(parents=True)
    u_h = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float64)
    np.savez(spk_dir / "raw_features.npz", emb=np.vstack([u_h, u_h]), ok=np.array([True, True]), host_enroll=u_h)
    ctx2 = SimpleNamespace(clip_dir=clip_dir, remote_dir="", adapters=None, session={"participants": [["李豆沙"], ["礼墨Sumi"]]})
    cues = [
        {"id": 1, "start_s": 0.0, "end_s": 1.2, "text": "第一行\n第二行"},
        {"id": 2, "start_s": 1.3, "end_s": 2.4, "text": "hello\nworld"},
    ]
    decided = [{"start_ms": int(c["start_s"] * 1000), "end_ms": int(c["end_s"] * 1000), "speaker": "李豆沙"} for c in cues]
    fused, _calls = step4_speaker._try_single_vod_infer(ctx2, decided, cues, step4_speaker._Clusters())  # type: ignore[arg-type]
    assert fused is not None
    res_doc = json.loads((spk_dir / "single_vod_result.json").read_text(encoding="utf-8"))
    assert res_doc["rows"][0]["text"] == "第一行第二行"
    assert res_doc["rows"][1]["text"] == "hello world"
