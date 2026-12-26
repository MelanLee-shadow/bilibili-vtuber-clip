"""Architecture & pair-integrity tests (SSOT pair_rules, lazy isolated blind-read, 3-line blocks verbatim layout,
carrier veto, causal SC/comment verification, near-copy LCS gate, secondary-line readback gate, and channel neutrality)."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
from pathlib import Path

from fakes import FakeCpa, FakeRemote, make_ctx
from src.autoslice.manual_lane import (
    channel,
    chat_window,
    cover_blocks,
    cover_guests,
    cover_thumb,
    step6_title,
    title_authority,
    title_pair,
    title_pair_judge,
    title_understanding,
)
from src.autoslice.manual_lane.runner import StepOutcome

REPO = Path(__file__).resolve().parents[2]


def test_pair_rules_single_source_of_truth_sentinel_wiring(monkeypatch):
    assert not (REPO / "assets/manual_lane/prompts/title_pair_rules.md").exists()
    real = title_authority.load_title_editorial_method()
    sentinel = "PAIR_SSOT_SENTINEL_V46_UNIQUE_TOKEN"
    fake_with = type(real)(**{**real.__dict__, "pair_rules": sentinel})
    monkeypatch.setattr(title_authority, "load_title_editorial_method", lambda: fake_with)

    pline = title_understanding.pairing_prompt_line({"pairing": "互相解释", "topic_cues": [2], "answer_cues": [5]})
    assert pline.count(sentinel) == 1
    p_prompt, _ = title_authority.pair_prompt("1 0:00.00 [主播甲] 测试", "【主播甲】测试标题", ["第一行", "第二行"])
    assert p_prompt.count(sentinel) == 1 and "互相解释" not in p_prompt      # the pair judge reads no pairing

    fake_without = type(real)(**{**real.__dict__, "pair_rules": ""})
    monkeypatch.setattr(title_authority, "load_title_editorial_method", lambda: fake_without)
    assert sentinel not in title_understanding.pairing_prompt_line({"pairing": "互相解释", "topic_cues": [2], "answer_cues": [5]})


def test_lean_lazy_isolated_pair_blind_read_skips_unreadable_pair_unjudged_without_cover_only_mend(tmp_path, monkeypatch):
    host = channel.HOST
    srt_text = (
        f"1\n00:00:00,000 --> 00:00:05,000\n"
        f"[{host}] 说是我把大家带跑偏的我不认，线下见面张口就乱喊头衔，但要是叫我总策划，我倒挺想当！\n"
    )
    pair0_title = "要是叫我总策划呢，我倒挺想当！"
    pair1_title = "说是我把大家带跑偏的我不认，但要是叫我总策划，我倒挺想当！"
    r0 = json.dumps({
        "candidates": [
            {
                "landing": 1,
                "archetype": "嘴硬破功",
                "title_body": pair0_title,
                "on_stage": [host],
                "cover_mode": "giant",
                "cover_lines": ["队长会长团长馆长", "这能怪我吗？"],
            },
            {
                "landing": 1,
                "archetype": "嘴硬破功",
                "title_body": pair1_title,
                "on_stage": [host],
                "cover_mode": "blocks",
                "cover_lines": ["线下见我就乱喊", "队长会长团长", "这能怪我吗？"],
            },
        ],
        "recommended": 0,
        "pair": {"title_carries": "主线两拍反差", "cover_carries": "线下乱喊实例"},
        "cover_lines": ["队长会长团长馆长", "这能怪我吗？"],
        "pick_order": ["o0", "o1"],
        "picks": {
            "o0": {"grade": "很不错", "why": "第一", "research": {"named": True, "voice": True, "setup": True}},
            "o1": {"grade": "很不错", "why": "第二", "research": {"named": True, "voice": True, "setup": True}},
        },
    }, ensure_ascii=False)
    cbr_reject = json.dumps({
        "readings": [{"index": 0, "what": False, "fun": True, "fun_words": "反驳", "why": "四个头衔无主语无动词"}]
    }, ensure_ascii=False)
    cbr_pass = json.dumps({
        "readings": [{"index": 0, "what": True, "fun": True, "fun_words": "反驳", "why": "三行主谓场景完整秒懂"}]
    }, ensure_ascii=False)

    cpa = FakeCpa([r0], cover_blind_read=[cbr_reject, cbr_pass])
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt_text, encoding="utf-8")

    picked = step6_title._pick_title(ctx)
    assert not isinstance(picked, StepOutcome), picked
    assert not any("cover-text-fix" in c for c in cpa.calls)
    assert picked[0] == f"【{host}】{pair1_title}"
    assert picked[1] == ["线下见我就乱喊", "队长会长团长", "这能怪我吗？"]

    cbr0 = cpa.prompts[cpa.calls.index("cover-blind-read-r0")]
    tbr0 = cpa.prompts[cpa.calls.index("title-blind-read-r0")]
    assert "线下见我就乱喊" not in cbr0
    assert "线下见我就乱喊" not in tbr0 and pair1_title not in tbr0


def test_three_line_cover_auto_routes_to_blocks_and_verbatim_allows_two_plus_one_split():
    cands = [{"title_body": "测试", "cover_mode": "giant", "cover_lines": ["线下见我就乱喊", "队长会长团长", "这能怪我吗？"]}]
    title_pair.prepare_candidates_cover(cands, lambda xs: list(xs))
    assert cands[0]["cover_mode"] == "blocks"

    lines = ["线下见我就乱喊", "队长会长团长", "这能怪我吗？"]
    two_plus_one = [
        {"rows": ["线下见我就乱喊", "队长会长团长"], "zone": "head", "punch": False},
        {"rows": ["这能怪我吗？"], "zone": "chest", "punch": True},
    ]
    assert cover_blocks.verbatim_problem(two_plus_one, lines) == ""
    three_blocks = [
        {"rows": ["线下见我就乱喊"], "zone": "head", "punch": False},
        {"rows": ["队长会长团长"], "zone": "left", "punch": False},
        {"rows": ["这能怪我吗？"], "zone": "chest", "punch": True},
    ]
    assert cover_blocks.verbatim_problem(three_blocks, lines) == ""
    altered = [
        {"rows": ["线下见我就乱喊", "队长会长"], "zone": "head", "punch": False},
        {"rows": ["这能怪我吗？"], "zone": "chest", "punch": True},
    ]
    assert cover_blocks.verbatim_problem(altered, lines) != ""


def test_a_pair_failure_is_pair_only_when_the_fact_judge_passed_the_title():
    pair_fail = {"overall": "FAIL", "fail_reasons": ["题封分工不成立"]}
    assert title_pair.pair_only_failure({"overall": "FAIL", "runs": [{"overall": "PASS"}], "pair": pair_fail})
    assert not title_pair.pair_only_failure({"overall": "FAIL", "runs": [{"overall": "FAIL"}], "pair": pair_fail})
    assert not title_pair.pair_only_failure({"overall": "PASS", "runs": [{"overall": "PASS"}], "pair": pair_fail})


def test_read_aloud_sc_attribution_bridges_adjacent_cues_and_blocks_short_echo(tmp_path):
    (tmp_path / "danmaku").mkdir()
    (tmp_path / "asr").mkdir()
    rows = [
        {"t_s": 81.2, "type": "sc", "sender": "观众甲", "text": "快停嘴快停嘴痛死啦别咬团子啦不要咬小团子"},
        {"t_s": 54.8, "text": "主播是总策划"},
        {"t_s": 60.0, "text": "还真是啊"},
        {"t_s": 140.0, "type": "sc", "sender": "观众乙", "text": "偏要咬小团子"},
    ]
    (tmp_path / "danmaku/lines.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    cues = [
        {"start_s": 55.0, "end_s": 59.0, "speaker": "主播", "text": "但要是说我是总策划呢，我倒挺想当。"},
        {"start_s": 61.0, "end_s": 62.5, "speaker": "主播", "text": "还真是啊"},
        {"start_s": 118.7, "end_s": 121.0, "speaker": "主播", "text": "快停嘴快停嘴痛死啦"},
        {"start_s": 121.0, "end_s": 122.1, "speaker": "主播", "text": "别咬团子啦"},
        {"start_s": 122.1, "end_s": 123.5, "speaker": "主播", "text": "不要咬小团子"},
        {"start_s": 123.5, "end_s": 125.3, "speaker": "主播", "text": "偏要咬，偏要咬小团子"},
    ]
    notes = chat_window.read_aloud_notes(tmp_path, cues)
    joined = "\n".join(notes)
    assert "字幕第 3 句是主播念出观众SC（发送者：观众甲）" in joined
    assert "字幕第 4 句是主播念出观众SC（发送者：观众甲）" in joined
    assert "字幕第 5 句是主播念出观众SC（发送者：观众甲）" in joined
    assert "字幕第 1 句" not in joined
    assert "字幕第 2 句" not in joined
    assert "字幕第 6 句" not in joined


def test_reading_doubts_captures_same_shown_char_across_different_misread_guesses():
    def _r(read_as: str) -> dict:
        return {
            "verdict": {
                "face_recognizable": {"pass": True, "reason": "ok"},
                "punch_legible": {"pass": False, "reason": "misread", "doubts": [["胡", read_as]], "unread": []},
            }
        }

    got = cover_thumb.reading_doubts([_r("娇"), _r("奶"), _r("奶")], ["第一行", "第二行含胡"])
    assert got == [["胡", "奶"], ["胡", "娇"]]
    disjoint = [
        {"verdict": {"face_recognizable": {"pass": True}, "punch_legible": {"pass": False, "doubts": [["胡", "娇"]], "unread": []}}},
        {"verdict": {"face_recognizable": {"pass": True}, "punch_legible": {"pass": False, "doubts": [["童", "重"]], "unread": []}}},
    ]
    assert cover_thumb.reading_doubts(disjoint, ["第一行", "第二行"]) == []


def test_cover_blocks_accepts_uppercase_sc_prefix_and_dynamic_fans_name(tmp_path, monkeypatch):
    host = channel.HOST
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    (ctx.clip_dir / "title").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "title/candidates.json").write_text(
        json.dumps({"cover_mode": "blocks", "cover_lines": ["SC：别咬呀", "偏要咬"]}, ensure_ascii=False),
        encoding="utf-8",
    )
    cap = {
        "status": "CAPACITY",
        "guests": [],
        "capacity": {
            "head": {"punch_120px_clear": {"rows": 1, "chars": 10}, "other_120px_clear": {"rows": 1, "chars": 10}},
            "chest": {"punch_120px_clear": {"rows": 1, "chars": 10}, "other_120px_clear": {"rows": 1, "chars": 10}},
        },
    }

    class DummyCv:
        def __init__(self):
            self.ctx = ctx
            self.job = {"renderer": "/r/render_cover.py", "styles": "/r/styles.json", "font": "/r/f.ttf", "font_routing": True}
            self.calls = []

    def fake_run(kind, payload):
        if kind.endswith("capacity"):
            return cap
        return {
            "status": "RENDERED",
            "image_sha256": "a" * 64,
            "punch_font_size": 172,
            "style_id": "s2-blocks-style",
            "blocks": payload["blocks"],
            "face_audit": {"lower_ok": False},
        }

    def fake_ask(_ctx, _cid, _prompt, *, problem, **_kw):
        ans = {
            "blocks": [
                {"rows": ["SC：别咬呀"], "who": "SC", "zone": "head", "punch": False},
                {"rows": ["偏要咬"], "who": host, "zone": "chest", "punch": True},
            ]
        }
        assert problem(ans) == "", f"Unexpected problem: {problem(ans)}"
        return ans, ""

    out = cover_blocks.try_blocks(
        DummyCv(),
        {"id": "screenshot", "face_measured": [100, 100, 300, 300], "spec": {"bg": "/r/bg.png", "face": [100, 100, 300, 300], "main_face": [100, 100, 300, 300]}},
        ["SC：别咬呀", "偏要咬"],
        title=f"【{host}】测试标题",
        identity=host,
        names=[host],
        subtitles=f"1 0:00.00 [{host}] 别咬呀\n2 0:02.00 [{host}] 偏要咬",
        plain=cover_blocks.norm("别咬呀偏要咬SC：别咬呀"),
        cues=["别咬呀", "偏要咬"],
        text_problems=lambda _rows: [],
        run=fake_run,
        ask=fake_ask,
        thumb=lambda *_a, **_k: {"status": "PASS", "image_sha256": "a" * 64},
    )
    assert out.applied is True

    orig_text = dict(channel.text())
    monkeypatch.setattr(channel, "text", lambda: {**orig_text, "fans_name": "帕宝"})
    assert cover_guests._chat_prefix("帕宝：冲呀") == ("帕宝", "冲呀")
    assert cover_guests._chat_prefix("kmx：冲呀") is None


def test_only_a_word_for_word_repeat_is_caught_while_near_copies_and_distinct_wording_pass():
    names = [channel.HOST]
    title = f"【{channel.HOST}】一块展板上面站了三个队长，这也叫双人纪念照啊？"
    assert title_pair.cover_repeats_title(title, ["一块展板上面站了三个队长", "这也叫双人纪念照啊？"], names) is True
    assert title_pair.cover_repeats_title(title, ["一块展板站仨队长", "这也算纪念照？"], names) is False
    assert title_pair.cover_repeats_title(title, ["这也算纪念照？", "一块展板站仨队长"], names) is False
    assert title_pair.cover_repeats_title(
        f"【{channel.HOST}】一块展板三套礼服，配角独站一边，这也叫双人纪念照？",
        ["展板上仨穿礼服", "偏有一个落单"],
        names,
    ) is False


def test_sc_and_danmaku_cover_prefix_causal_and_fail_closed_verification():
    rows = [
        {"t_s": 80.0, "type": "sc", "sender": "观众甲", "text": "快停嘴快停嘴痛死啦不要咬团子呀"},
        {"t_s": 40.0, "type": None, "sender": "观众乙", "text": "太吵啦给主播一拳"},
        {"t_s": 135.0, "type": None, "sender": "观众丙", "text": "偏要咬小团子"},
    ]
    cues = [
        {"start_s": 45.0, "end_s": 48.0, "text": "太吵啦给主播一拳"},
        {"start_s": 118.0, "end_s": 122.0, "text": "快停嘴快停嘴痛死啦不要咬团子呀"},
        {"start_s": 123.0, "end_s": 126.0, "text": "偏要咬小团子"},
    ]
    assert title_pair.cover_chat_quote_problem(["普通封面字"], None) == ""
    assert "缺少弹幕" in title_pair.cover_chat_quote_problem(["SC：快停嘴"], None)
    assert title_pair.cover_chat_quote_problem(["SC：快停嘴！", "痛死啦！"], rows, cues=cues) == ""
    assert title_pair.cover_chat_quote_problem(["ＳＣ:不要咬团子呀", "偏要咬小团子"], rows, cues=cues) == ""
    assert "找不到" in title_pair.cover_chat_quote_problem(["SC：要咬团子呀"], rows, cues=cues)
    # only the prefixed line is checked against the chat (a line after it is the cover's own words)
    assert title_pair.cover_chat_quote_problem(["SC：快停嘴！", "要咬团子呀"], rows, cues=cues) == ""
    assert "SC" in title_pair.cover_chat_quote_problem(["SC：给主播一拳"], rows, cues=cues)
    assert title_pair.cover_chat_quote_problem(["弹幕：给主播一拳"], rows, cues=cues) == ""
    cues_with_tail = [*cues, {"start_s": 180.0, "end_s": 182.0, "text": "下一段结尾句"}]
    assert "找不到" in title_pair.cover_chat_quote_problem(["弹幕：偏要咬小团子"], rows, cues=cues_with_tail)


def test_secondary_line_severe_misread_fails_cover_readback_while_single_char_blur_passes():
    rb_path = REPO / "assets/manual_lane/remote/cover_readback.py"
    spec = importlib.util.spec_from_file_location("crb_v469", rb_path)
    rb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rb)

    one_off = rb.compare(["配角站旁边", "纯背景板吧！"], "纯背景板吧！", ["配甜站旁边", "纯背景板吧！"])
    assert one_off["pass"] is True and one_off["small"] == [["角", "甜"]]
    three_off = rb.compare(["团子就是一坨", "一口吞掉"], "一口吞掉", ["团子的手一抖", "一口吞掉"])
    assert three_off["pass"] is False and len(three_off["doubts"]) >= 2
    garbled = rb.compare(["配角也穿礼服", "连伴郎都不像"], "连伴郎都不像", ["美丽世界里的", "连伴郎都不像"])
    assert garbled["pass"] is False and "糊成别的话" in garbled["reason"]


def test_shared_lane_prompts_contain_zero_leaked_channel_editorial_rules():
    banned = ("荒诞画面", "吐槽反问", "压实", "SC：", "报幕腔")
    for p in sorted((REPO / "assets/manual_lane/prompts").glob("*.md")):
        txt = p.read_text(encoding="utf-8")
        # The standalone cover read identifies viewer messages by their actual attribution markers.
        if p.name == "cover_blind_read.md":
            txt = txt.replace("以「弹幕：」「SC：」开头的，是观众的留言。", "")
        assert not [w for w in banned if w in txt], f"{p.name} leaked channel rule words"


def test_pair_judge_injects_read_aloud_block_and_render_cover_latin_font_metadata(tmp_path, monkeypatch):
    import title_skill_pin

    cpa = FakeCpa([])
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "danmaku").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text("1\n00:00:10,000 --> 00:00:14,000\n快停嘴快停嘴痛死啦\n", encoding="utf-8")
    (ctx.clip_dir / "danmaku/lines.json").write_text(
        json.dumps([{"t_s": 5.0, "type": "sc", "sender": "观众甲", "text": "快停嘴快停嘴痛死啦"}]), encoding="utf-8"
    )
    calls = []
    verdict = title_pair_judge.judge(ctx, "title-judge-tpj-test", "1 0:00.10 快停嘴快停嘴痛死啦", f"【{channel.HOST}】测试标题", ["SC：快停嘴"], calls)
    assert isinstance(verdict, dict) and verdict["overall"] == "PASS"
    assert chat_window.READ_ALOUD_HEAD in cpa.prompts[0]

    rc_path = title_skill_pin.scripts_dir() / "render_cover.py"
    spec = importlib.util.spec_from_file_location("rc_v469", rc_path)
    rc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rc)
    styles = rc.load_styles(str(REPO / "assets/lidousha/cover_style_rotation.json"))
    rc.install_table(styles)

    main_f = tmp_path / "SmileySans-Oblique.ttf"
    zcool_f = tmp_path / "ZCOOLKuaiLe-Regular.ttf"
    shutil.copy2(REPO / "assets/lidousha/fonts/SmileySans-Oblique.ttf", main_f)
    shutil.copy2(REPO / "assets/lidousha/fonts/ZCOOLKuaiLe-Regular.ttf", zcool_f)
    monkeypatch.delenv("LIDOUSHA_COVER_LATIN_FONT", raising=False)
    assert Path(rc.latin_font(str(main_f))).name == "ZCOOLKuaiLe-Regular.ttf"

    env_f = tmp_path / "custom-second.ttf"
    shutil.copy2(zcool_f, env_f)
    monkeypatch.setenv("LIDOUSHA_COVER_LATIN_FONT", str(env_f))
    assert rc.latin_font(str(main_f)) == str(env_f)
    monkeypatch.delenv("LIDOUSHA_COVER_LATIN_FONT", raising=False)

    mac_pool = tmp_path / "pool"
    mac_pool.mkdir()
    shutil.copy2(main_f, mac_pool / "SmileySans-Oblique.ttf")
    shutil.copy2(zcool_f, mac_pool / "ZCOOLKuaiLe-Regular.ttf")
    p_main = str(mac_pool / "SmileySans-Oblique.ttf")
    p_alt = str(mac_pool / "ZCOOLKuaiLe-Regular.ttf")
    pool_styles = {
        **styles,
        "font_routing": {**styles["font_routing"], "giant": ["zhenyan", "rounded_heavy"]},
        "font_pool": {
            "zhenyan": {"file": "SmileySans-Oblique.ttf", "sha256": rc.GLYPHS.file_sha256(p_main)},
            "rounded_heavy": {"file": "ZCOOLKuaiLe-Regular.ttf", "sha256": rc.GLYPHS.file_sha256(p_alt)},
        },
    }
    rc.install_table(pool_styles)
    assert os.path.abspath(rc.latin_font(p_main)) == os.path.abspath(p_alt)
    sel_sc = rc.select_cover_font({"lines": [{"text": "SC：快停嘴"}], "font_routing": True}, p_main, pool_styles, sha="0" * 32)
    assert sel_sc["font_id"] != "zhenyan"
    sel_disc = rc.select_cover_font({"lines": [{"text": "上Discord语音"}], "font_routing": True}, p_main, pool_styles, sha="0" * 32)
    assert sel_disc["font_id"] == "zhenyan"


def test_prior_accepted_receipt_preserves_cover_mode_and_candidates_fallback(tmp_path):
    from src.autoslice.manual_lane import title_acceptance

    receipt_clip = tmp_path / "with_receipt_mode"
    (receipt_clip / "title").mkdir(parents=True)
    pair_ok = {"title": "【主播甲】测试标题", "cover_lines": ["测试封面"], "overall": "PASS"}
    judge_ok = {"overall": "PASS", "fail_reasons": [], "cover": {"overall": "PASS", "fail_reasons": []}}
    title_acceptance.write(receipt_clip, "【主播甲】测试标题", "step6", judge_ok, cover_lines=["测试封面"], pair=pair_ok, cover_mode="giant")
    loaded = title_acceptance.load_receipt(receipt_clip)
    assert loaded.status == "ok" and loaded.receipt is not None and loaded.receipt["cover_mode"] == "giant"

    chosen = {"title": "【主播甲】测试标题", "prior_accepted": True, "prior_cover": ["第一行", "第二行"], "cover_mode": "blocks"}
    fields = title_pair.chosen_cover_fields(title_pair.cand_cover_lines(chosen), title_pair.cand_cover_mode(chosen))
    assert fields == {"cover_lines": ["第一行", "第二行"], "cover_mode": "blocks"}      # the kept title's own layout

    bad_clip = tmp_path / "bad_mode"
    (bad_clip / "title").mkdir(parents=True)
    raw = json.loads((receipt_clip / "title/accepted.json").read_text(encoding="utf-8"))
    raw["cover_mode"] = "weird"
    (bad_clip / "title/accepted.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    assert title_acceptance.load_receipt(bad_clip).status == "corrupt"


def test_cover_blocks_rejects_standalone_bracket_host_name_filler(tmp_path):
    host = channel.HOST
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    cap = {
        "status": "CAPACITY",
        "guests": [],
        "capacity": {
            "head": {"punch_120px_clear": {"rows": 1, "chars": 10}, "other_120px_clear": {"rows": 1, "chars": 10}},
            "chest": {"punch_120px_clear": {"rows": 1, "chars": 10}, "other_120px_clear": {"rows": 1, "chars": 10}},
        },
    }

    class DummyCv:
        def __init__(self):
            self.ctx = ctx
            self.job = {"renderer": "/r/render_cover.py", "styles": "/r/styles.json", "font": "/r/f.ttf"}
            self.calls = []

    seen_err = []

    def fake_ask(_ctx, _cid, _prompt, *, problem, **_kw):
        bad = {
            "blocks": [
                {"rows": ["SC：不要吃我呀"], "who": "SC", "zone": "head", "punch": True},
                {"rows": [f"（{host}）"], "who": "", "zone": "chest", "punch": False},
            ]
        }
        seen_err.append(problem(bad))
        return {"blocks": []}, ""

    out = cover_blocks.try_blocks(
        DummyCv(),
        {"id": "screenshot", "face_measured": [100, 100, 300, 300], "spec": {"bg": "/r/bg.png", "face": [100, 100, 300, 300], "main_face": [100, 100, 300, 300]}},
        ["SC：不要吃我呀"],
        title=f"【{host}】测试标题",
        identity=host,
        names=[host],
        subtitles=f"1 0:00.00 [{host}] 不要吃我呀",
        plain=cover_blocks.norm("不要吃我呀"),
        cues=["不要吃我呀"],
        text_problems=lambda _rows: [],
        run=lambda _kind, _payload: cap,
        ask=fake_ask,
    )
    assert not out.applied and seen_err and "禁止用括号主播名" in seen_err[0]


def test_legibility_redraw_switches_to_sans_heavy_and_excludes_white_strokes(tmp_path, monkeypatch):
    import hashlib
    import title_skill_pin
    from src.autoslice.manual_lane import cover_glyph_redraw

    clip = tmp_path / "clip"
    (clip / "cover/cand").mkdir(parents=True)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    ctx.clip_dir = clip
    ctx.remote_dir = "/r"
    payloads = []
    redrawn_bytes = b"redrawn-sans-heavy-dark"
    redrawn_sha = hashlib.sha256(redrawn_bytes).hexdigest()

    def fake_remote(_ctx, _cid, payload):
        payloads.append(payload)
        (clip / "cover/cand/screenshot.png").write_bytes(redrawn_bytes)
        return {"status": "RENDERED", "image": "/r/cover/cand/screenshot.png", "image_sha256": redrawn_sha, "style_id": "s2-pink-blue-tm4-r55-dark"}

    monkeypatch.setattr(cover_glyph_redraw, "_remote_run", fake_remote)
    row = {"id": "screenshot", "spec": {"layout": "top", "lines": [{"text": "立牌上都穿婚纱"}], "style_id": "s5-pink-blue-t3-r85-white"}, "render": {"style_id": "s5-pink-blue-t3-r85-white"}}
    job = {"renderer": str(title_skill_pin.scripts_dir() / "render_cover.py"), "styles": str(REPO / "assets/lidousha/cover_style_rotation.json"), "font": "/f.ttf", "recent_style_ids": ["s4-orange-red-tm3-r70-dark"]}
    fail_v = {"status": "FAIL", "punch_legible": False, "reason": "副行糊成别的话"}
    process = []
    out = cover_glyph_redraw.legibility_redraw(ctx, job, row, fail_v, lambda sha: {"status": "PASS", "punch_legible": True, "image_sha256": sha}, process)
    assert out["status"] == "PASS" and row["image_sha256"] == redrawn_sha
    assert row["render"]["style_id"] == "s2-pink-blue-tm4-r55-dark"
    assert payloads[0]["spec"]["font_id"] == "sans_heavy" and "style_id" not in payloads[0]["spec"]
    assert "s5-pink-blue-t3-r85-white" in payloads[0]["recent_style_ids"] and "s4-orange-red-tm3-r70-dark" in payloads[0]["recent_style_ids"]
    assert cover_glyph_redraw.legibility_redraw(ctx, job, row, fail_v, lambda _s: fail_v, []) is fail_v



def test_single_line_blocks_normalizes_to_giant_and_actual_template_separates_solo_vs_pack_blocks():
    from src.autoslice.manual_lane import cover_pick

    # 1-line cover_lines tagged as "blocks" normalizes to "giant" so try_blocks never dead-ends on <=3-char single line
    cands = [{"title_body": "测试", "cover_mode": "blocks", "cover_lines": ["SC：别咬我呀"]}]
    title_pair.prepare_candidates_cover(cands, lambda xs: list(xs))
    assert cands[0]["cover_mode"] == "giant"
    assert title_pair.chosen_cover_fields(["SC：别咬我呀"], "blocks")["cover_mode"] == "giant"

    # Solo blocks cover reports "blocks" in actual_template (does not consume solo line template "diagonal")
    solo_blk = {
        "layout": "blocks",
        "template_id": "blocks",
        "cover_layout": {"template_id": "diagonal", "actual_layout": {"text": "diagonal", "rows": "lines"}},
    }
    assert cover_pick.actual_template(solo_blk) == "blocks"

    # Pack collab blocks cover still reports underlying pack composition template ("collab-portraits") for pack rotation
    pack_blk = {
        "layout": "blocks",
        "template_id": "blocks",
        "cover_layout": {"template_id": "collab-portraits", "actual_layout": {"text": "top", "rows": "lines", "pack_layout": "portraits"}},
    }
    assert cover_pick.actual_template(pack_blk) == "collab-portraits"
