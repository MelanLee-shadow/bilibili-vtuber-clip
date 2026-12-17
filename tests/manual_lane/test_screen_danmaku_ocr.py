"""Tests for upfront screen-zone OCR danmaku extraction, screen-clock matching, and direct OCR frame queries."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from fakes import FakeRemote, make_ctx
from src.autoslice.manual_lane import answer_context, evidence_attach, name_consistency, playbook_evidence, read_aloud_copy, step3_evidence, title_pair
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.text.chat_read_aloud_match import in_chat_time_window, is_screen_clock


def _load_remote(name: str, monkeypatch: pytest.MonkeyPatch):
    remote_dir = Path(__file__).resolve().parents[2] / "assets/manual_lane/remote"
    monkeypatch.syspath_prepend(str(remote_dir))
    spec = importlib.util.spec_from_file_location(f"test_remote_{name}", remote_dir / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_survey_screen_ocr_detects_zones_and_deduplicates_scrolling_chat_and_sc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    survey = _load_remote("survey_screen_ocr", monkeypatch)
    monkeypatch.setattr(survey.ocr_frames, "ocr_available", lambda: True)
    monkeypatch.setattr(survey, "_vision_configured", lambda: ("", "", False))
    monkeypatch.setattr(survey.pick_frame, "extract", lambda _cut, _t, path: Path(path).write_bytes(b"jpg"))

    def fake_read_batch(tier, frames, roi=None):
        out = []
        for f in frames:
            t = float(f["t"])
            boxes = [
                {"box": [0.72, 0.25, 0.96, 0.30], "text": "路人甲：忘投了！还来得及吗", "score": 0.95},
                {"box": [0.72, 0.33, 0.97, 0.38], "text": "观众乙：那么枝堇今天有什么目标呢", "score": 0.96},
                {"box": [0.72, 0.41, 0.96, 0.46], "text": "观众丙：全是能能的照相机", "score": 0.93},
                {"box": [0.72, 0.49, 0.96, 0.54], "text": f"弹幕丁：第{int(t)//5}轮打卡", "score": 0.91},
                {"box": [0.04, 0.08, 0.22, 0.13], "text": "CN¥30 雪中月w", "score": 0.94},
                {"box": [0.04, 0.14, 0.32, 0.20], "text": "我只推荐雪狐桑", "score": 0.95},
                {"box": [0.08, 0.86, 0.36, 0.91], "text": "还是会寂寞" if t < 15 else "陪你去看星星", "score": 0.92},
            ]
            if roi is not None:
                boxes = [b for b in boxes if (b["box"][0] + b["box"][2]) / 2 <= roi[2] + 0.05]
            out.append({"id": f["id"], "t": t, "boxes": boxes})
        return {"engine": {"model": tier}, "frames": out}

    monkeypatch.setattr(survey.ocr_frames, "read_batch", fake_read_batch)
    layout_out, lines_out = tmp_path / "layout.json", tmp_path / "lines.json"
    assert survey.main(["survey_screen_ocr.py", "cut.mp4", str(tmp_path / "fr"), str(layout_out), str(lines_out), "30.0"]) == 0

    layout = json.loads(layout_out.read_text(encoding="utf-8"))
    assert layout["available"] is True
    assert layout["zones"]["chat_roi"] is not None and layout["zones"]["chat_roi"][0] > 0.65
    assert layout["zones"]["sc_roi"] is not None and layout["zones"]["lyrics_roi"] is not None

    rows = json.loads(lines_out.read_text(encoding="utf-8"))
    assert any(r["text"] == "那么枝堇今天有什么目标呢" and r.get("sender") == "观众乙" and r["clock"] == "screen" for r in rows)
    assert any(r.get("type") == "sc" and r["text"] == "我只推荐雪狐桑" and r.get("sender") == "雪中月w" for r in rows)
    target = [r for r in rows if r["text"] == "那么枝堇今天有什么目标呢"]
    assert len(target) == 1 and target[0]["end_t_s"] > target[0]["t_s"]


def test_danmaku_timeline_falls_back_to_screen_ocr_when_xml_missing(tmp_path: Path):
    expected_rows = [
        {"t_s": 41.0, "end_t_s": 46.5, "text": "那么枝堇今天有什么目标呢 要送多少车进维修站", "sender": "小粉螈", "clock": "screen", "source": "screen_ocr"}
    ]

    def on_script(name, _body, rem):
        if name == "s3-screen-danmaku":
            rd = ctx.remote_dir
            rem.files[f"{rd}/screen_ocr/layout.json"] = json.dumps({"available": True, "zones": {"chat_roi": [0.7, 0.1, 0.99, 0.9]}}).encode()
            rem.files[f"{rd}/screen_ocr/lines.json"] = json.dumps(expected_rows, ensure_ascii=False).encode()
            return RemoteResult(0, "", "")
        return RemoteResult(0, "", "")

    class MissingXmlChat:
        def fetch(self, _path: str) -> bytes:
            raise FileNotFoundError("no native xml for public replay")

    ctx = make_ctx(tmp_path, remote=FakeRemote(on_script=on_script), cpa=None)
    ctx.adapters.danmaku = MissingXmlChat()
    rows, unknown = step3_evidence.danmaku_timeline(ctx, 60.0)
    assert unknown == [] and rows == expected_rows
    assert json.loads((ctx.clip_dir / "danmaku/lines.json").read_text(encoding="utf-8")) == expected_rows
    assert (ctx.clip_dir / "subs/screen_layout.json").is_file()


def test_header_only_replay_xml_reads_screen_but_never_replaces_native_chat(tmp_path):
    paid_sc = {"t_s": 5.0, "end_t_s": 9.5, "type": "sc", "clock": "screen", "source": "screen_ocr", "sender": "观众甲", "text": "早安早安" * 10}
    dup_sc = {"t_s": 2.0, "end_t_s": 6.0, "type": "sc", "clock": "screen", "source": "screen_ocr", "sender": "观众乙", "text": "已有原生醒目留言"}
    screen = [{"t_s": 3.5, "clock": "screen", "text": "再来一次"}, paid_sc, dup_sc]

    def on_script(name, _body, rem):
        rem.files["/r/clip/screen_ocr/layout.json"] = b'{"available": true,"zones": {}}'
        rem.files["/r/clip/screen_ocr/lines.json"] = json.dumps(screen, ensure_ascii=False).encode()
        return RemoteResult(0, "", "")

    for tag, body in [
        ("empty", b""),
        ("recorder", b'<d p="11,1,25,0,0,0,0,0">ok</d>'),
        ("ordinary_only", b'<d p="11,1,25,0,0,0,0,0">ok</d>'),
        ("public_xml", b'<d p="11,1,25,0,0,0,0,0">ok</d>'),
        ("with_native_sc", '<d p="11,1,25,0,0,0,0,0">ok</d><sc ts="12.0" user="观众乙">已有原生醒目留言！</sc>'.encode()),
    ]:
        source = b"" if tag == "recorder" else b"<source>official-replay:EXAMPLE</source>"
        if tag == "public_xml":
            source = b"<source>k-v</source>"
        xml = b"<i><chatid>12345</chatid>" + source + body + b"</i>"
        remote = FakeRemote(on_script=on_script)
        ctx = make_ctx(tmp_path / tag, remote=remote, cpa=None, danmaku_xml=xml)
        (ctx.clip_dir / "cut").mkdir(parents=True)
        (ctx.clip_dir / "cut/cut.mp4").touch()
        rows, _ = step3_evidence.danmaku_timeline(ctx, 60.)
        if tag == "recorder":
            assert rows == [{"t_s": 1., "text": "ok"}]
            assert [name for name, _ in remote.scripts] == ["s3-screen-layout"]
            continue
        if tag == "empty":
            assert rows == screen
        elif tag in ("ordinary_only", "public_xml"):
            assert rows == [{"t_s": 1., "text": "ok"}, paid_sc, dup_sc]
        else:
            assert [r["text"] for r in rows] == ["ok", "已有原生醒目留言！", paid_sc["text"]]
            assert sum(r.get("clock") == "screen" for r in rows) == 1
        assert [name for name, _ in remote.scripts] == ["s3-screen-danmaku"]
        assert (ctx.clip_dir / "danmaku/recording.xml").read_bytes() == xml
        assert step3_evidence.danmaku_timeline(ctx, 60.)[0] == rows
        assert len(remote.scripts) == 1


def test_replay_reuses_layout_and_retries_failed_local_ocr_without_losing_native_rows(tmp_path):
    xml = b'<i><source>official-replay:EXAMPLE</source><d p="11,1,25,0,0,0,0,0">ok</d></i>'
    layout = {"available": True, "zones": {"chat_roi": [.1, .1, .3, .7]}, "calls": [{"kind": "layout_survey"}]}

    def on_script(_name, body, rem):
        assert "--known-layout" in body and "--known-chat" not in body
        assert json.loads(rem.files["/r/clip/screen_ocr/known_layout.json"]) == {"zones": layout["zones"]}
        rem.files["/r/clip/screen_ocr/layout.json"] = json.dumps({
            "available": True, "dense_available": len(rem.scripts) > 1, "zones": layout["zones"],
        }).encode()
        rem.files["/r/clip/screen_ocr/lines.json"] = b"[]"
        return RemoteResult(0, "", "")

    remote = FakeRemote(on_script=on_script)
    ctx = make_ctx(tmp_path, remote=remote, cpa=None, danmaku_xml=xml)
    (ctx.clip_dir / "cut").mkdir(parents=True)
    (ctx.clip_dir / "cut/cut.mp4").touch()
    path = ctx.clip_dir / "subs/screen_layout.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(layout))
    for _ in range(3):
        assert step3_evidence.danmaku_timeline(ctx, 60.)[0] == [{"t_s": 1., "text": "ok"}]
    assert len(remote.scripts) == 2 and json.loads(path.read_text()) == layout


def test_inline_scrolling_multiline_sc_without_sc_roi_aggregates_and_upgrades_across_scroll(monkeypatch):
    survey = _load_remote("survey_screen_ocr", monkeypatch)
    zones = {"chat_roi": [0.099, 0.148, 0.304, 0.692], "sc_roi": None, "chat_style": "stacked_bubble"}
    expected_40 = "就要团子" * 10
    frames = [
        {
            "t": 53.0,
            "boxes": [
                {"box": [0.117, 0.271, 0.185, 0.300], "score": 1.00, "text": "柠檬茶铺"},
                {"box": [0.120, 0.298, 0.169, 0.327], "score": 1.00, "text": "果冻可爱"},
                {"box": [0.121, 0.366, 0.177, 0.392], "score": 1.00, "text": "松果邮差"},
                {"box": [0.121, 0.390, 0.176, 0.415], "score": 0.99, "text": "CN¥30.00"},
                {"box": [0.118, 0.439, 0.269, 0.457], "score": 0.94, "text": "就要团子就要团子就要团子就要团子就要团"},
                {"box": [0.118, 0.456, 0.271, 0.478], "score": 0.84, "text": "子就要团干就要团子就要团子就要团子就要"},
                {"box": [0.118, 0.475, 0.139, 0.496], "score": 0.92, "text": "团子"},
                {"box": [0.120, 0.534, 0.206, 0.560], "score": 1.00, "text": "星轨时钟"},
                {"box": [0.120, 0.562, 0.179, 0.587], "score": 1.00, "text": "那就果冻吧"},
            ],
        },
        {
            "t": 57.5,
            "boxes": [
                # Header scrolled above chat_roi; cleaner OCR frame upgrades the SC body without emitting a second untyped row.
                {"box": [0.119, 0.169, 0.269, 0.188], "score": 0.99, "text": "就要团子就要团子就要团子就要团子就要团"},
                {"box": [0.118, 0.188, 0.270, 0.206], "score": 0.95, "text": "子就要团子就要团子就要团子就要团子就要"},
                {"box": [0.118, 0.205, 0.139, 0.227], "score": 0.99, "text": "团子"},
                {"box": [0.119, 0.263, 0.206, 0.294], "score": 1.00, "text": "星轨时钟"},
                {"box": [0.119, 0.291, 0.180, 0.319], "score": 1.00, "text": "那就果冻吧"},
            ],
        },
    ]
    rows = survey.extract_lines_from_frames(frames, zones)
    scs = [r for r in rows if r.get("type") == "sc"]
    assert len(scs) == 1
    assert scs[0]["text"] == expected_40 and len(scs[0]["text"]) == 40
    assert scs[0]["sender"] == "松果邮差"
    assert scs[0]["t_s"] == 53.0 and scs[0]["end_t_s"] == 57.5
    assert not any(r.get("type") != "sc" and ("就要团子" in r["text"] or "松果邮差" in r["text"]) for r in rows)
    assert any(r.get("sender") == "星轨时钟" and r["text"] == "那就果冻吧" for r in rows)
    frames[1]["boxes"][-1]["text"] = "就要团子"
    rows = survey.extract_lines_from_frames(frames, zones)
    assert any(r.get("sender") == "星轨时钟" and r["text"] == "就要团子" and not r.get("type") for r in rows)


def test_sc_body_keeps_spaces_and_respects_next_chat_and_currency_in_comments(monkeypatch):
    survey = _load_remote("survey_screen_ocr", monkeypatch)
    zones = {"chat_roi": [.1, .10, .4, .8], "chat_style": "inline_colon"}
    boxes = [{"text": text, "score": .98, "box": [.11, y, .36, y + .02]} for y, text in [
        (.18, "小窗"), (.20, "CN¥30"), (.244, "愿新歌 Live 一切顺利 "),
        (.264, "大家都在等你的下一首新歌"), (.320, "乙：门票只花了￥30"), (.348, "丙：下次见"),
    ]]
    rows = survey.extract_lines_from_frames([{"t": 2, "boxes": boxes}], zones)
    assert [(r.get("type"), r["text"]) for r in rows] == [
        ("sc", "愿新歌 Live 一切顺利 大家都在等你的下一首新歌"), (None, "门票只花了￥30"), (None, "下次见")]


def test_look_up_screen_interval_without_retiming_native_chat():
    from types import SimpleNamespace
    from src.autoslice.manual_lane.playbook_step3 import _Agent

    paid = dict(t_s=4, end_t_s=12, clock="screen", type="sc", text="放学路上")
    native = dict(t_s=4, text="放学路上")
    agent = SimpleNamespace(cut_len=60, chat=lambda: ([native, paid], []))
    assert _Agent.lookup(agent, {"tool": "danmaku", "start": 10, "end": 13}) == [paid]
    assert _Agent.lookup(agent, {"tool": "danmaku", "start": 13, "end": 14}) == []


def test_screen_clock_window_matches_simultaneous_readout_and_protects_from_name_consistency(tmp_path: Path):
    sender_row = {"t_s": 41.5, "text": "那么枝堇今天有什么目标呢"}
    screen_row = {"t_s": 41.5, "end_t_s": 47.0, "text": "那么枝堇今天有什么目标呢", "clock": "screen", "source": "screen_ocr"}
    cue = {"id": 1, "start_s": 40.0, "end_s": 42.5, "text": "那么枝瑾今天有什么目标呢"}

    assert not is_screen_clock(sender_row) and is_screen_clock(screen_row)
    assert not in_chat_time_window(sender_row, 40.0, 42.5, min_delay_s=2.0)
    assert in_chat_time_window(screen_row, 40.0, 42.5, min_delay_s=2.0)
    assert evidence_attach.read_aloud_hit(cue, [sender_row]) is None
    hit = evidence_attach.read_aloud_hit(cue, [screen_row])
    assert hit is not None and hit["text"] == "那么枝堇今天有什么目标呢"
    ranked = evidence_attach.danmaku_for_cue(cue, [screen_row], [cue["text"]])
    assert "画面可见" in evidence_attach.danmaku_view(ranked)[0]

    matches = playbook_evidence.readout_matches({"start_s": 40.0, "end_s": 41.2}, [cue["text"]], [screen_row])
    assert matches and matches[0]["relation"] == "readout_candidate"

    late_screen_row = {"t_s": 43.0, "end_t_s": 48.0, "text": "那么枝堇今天有什么目标呢", "clock": "screen"}
    assert read_aloud_copy._in_window(late_screen_row, 40.0, 42.5)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=None)
    ctx.state.data["clip"]["start_ms"] = 0
    (ctx.clip_dir / "danmaku").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "danmaku/lines.json").write_text(json.dumps([late_screen_row], ensure_ascii=False), encoding="utf-8")
    doubts = [{"id": "d001", "cue_id": 1, "abs_start_ms": 40000, "abs_end_ms": 42500, "state": "KEEP",
               "current": "那么枝堇今天有什么目标呢", "final_text": "那么枝堇今天有什么目标呢", "readings": {"bcut": "那么枝堇今天有什么目标呢"}}]
    assert name_consistency._protected_spans(ctx, doubts).get(1) == [(0, len("那么枝堇今天有什么目标呢"))]

    ac_ctx = answer_context.Context([{"id": 1, "start_s": 40.0, "end_s": 42.5, "text": "那么枝堇今天有什么目标呢"},
                                     {"id": 2, "start_s": 43.0, "end_s": 45.0, "text": "今天不送进维修站"}], [late_screen_row])
    assert 1 in ac_ctx.answered and ac_ctx.answered[1]["text"] == "那么枝堇今天有什么目标呢"
    assert title_pair.cover_chat_quote_problem(
        ["弹幕：那么枝堇今天有什么目标呢", "今天不送维修站"],
        [late_screen_row],
        cues=[{"start_s": 40.0, "end_s": 42.5, "text": "那么枝堇今天有什么目标呢"},
              {"start_s": 43.0, "end_s": 45.0, "text": "今天不送维修站"}],
        clip_dir=ctx.clip_dir,
    ) == ""


def test_look_at_frames_prescans_local_ocr_hints_and_attaches_image_for_complex_panel_or_mixed_queries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    laf = _load_remote("look_at_frames", monkeypatch)
    monkeypatch.setattr(laf.ocr_frames, "ocr_available", lambda: True)
    monkeypatch.setattr(laf.pick_frame, "extract", lambda _cut, _t, path: Path(path).write_bytes(b"jpg"))
    monkeypatch.setattr(laf.pick_frame, "ask", lambda *a, **k: pytest.fail("Separate blind Vision LLM must not be called in self-vision mode!"))

    monkeypatch.setattr(
        laf.ocr_frames, "read_batch",
        lambda tier, frames, roi=None: {
            "frames": [{"id": f["id"], "t": f["t"], "boxes": [
                {"box": [0.05, 0.22, 0.35, 0.27], "text": "雪中月：芝麻酱万岁！", "score": 0.92},
                {"box": [0.05, 0.30, 0.38, 0.35], "text": "路人：200个舰长抽大脚板", "score": 0.64},
            ]} for f in frames]
        },
    )
    req_path, out_path = tmp_path / "req.json", tmp_path / "out.json"
    q = "请分别辨认每帧的趴伏熊猫图案或玩偶。它旁边有没有直接标明名字或状态的配字？如有，请逐字抄出，并标明是在角色旁、弹幕栏还是直播界面。"
    req_path.write_text(json.dumps({"question": q, "budget_s": 60, "frames": [{"id": "f0", "t": 12.0}]}, ensure_ascii=False), encoding="utf-8")
    assert laf.main(["look_at_frames.py", "cut.mp4", str(tmp_path / "fr"), str(req_path), str(out_path)]) == 0
    doc = json.loads(out_path.read_text(encoding="utf-8"))
    fr = doc["frames"][0]
    assert fr["deferred_to_agent"] is True and fr["source"] == "agent_self_vision"
    assert "芝麻酱万岁" in fr["ocr_hint"] and "200个舰长" in fr["ocr_hint"] and Path(fr["remote_image"]).is_file()


def test_real_obs_chat_styles_stacked_bubble_and_timestamp_headers_and_static_noise(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    survey = _load_remote("survey_screen_ocr", monkeypatch)
    monkeypatch.setattr(survey.ocr_frames, "ocr_available", lambda: True)
    monkeypatch.setattr(survey.pick_frame, "extract", lambda _cut, _t, path: Path(path).write_bytes(b"jpg"))
    monkeypatch.setattr(survey, "_vision_configured", lambda: ("", "", False))

    def lidousha_batch(_tier, frames, roi=None):
        rows = []
        for idx, f in enumerate(frames):
            boxes = [
                {"box": [0.02, 0.02, 0.31, 0.07], "text": "本月舰礼：熊猫锅+舰限电台音声", "score": 0.96},
                {"box": [0.02, 0.25, 0.18, 0.29], "text": "竹风菌 23:40", "score": 0.95},
                {"box": [0.02, 0.30, 0.32, 0.36], "text": "上学的时候班上有同学风油精兑水喝", "score": 0.96},
                {"box": [0.02, 0.40, 0.22, 0.44], "text": "有无人开团 23:41", "score": 0.94},
                {"box": [0.02, 0.45, 0.28, 0.50], "text": f"藿香正气水呢第{idx % 3}句", "score": 0.95},
                {"box": [0.92, 0.85, 0.98, 0.95], "text": str(100 + idx), "score": 0.92},
            ]
            rows.append({"id": f["id"], "t": float(f["t"]), "boxes": boxes})
        return {"engine": {"model": "small"}, "frames": rows}

    monkeypatch.setattr(survey.ocr_frames, "read_batch", lidousha_batch)
    lf1, lnf1 = tmp_path / "l1.json", tmp_path / "ln1.json"
    assert survey.main(["survey_screen_ocr.py", "cut.mp4", str(tmp_path / "f1"), str(lf1), str(lnf1), "15.0"]) == 0
    z1 = json.loads(lf1.read_text(encoding="utf-8"))["zones"]
    r1 = json.loads(lnf1.read_text(encoding="utf-8"))
    assert z1["lyrics_roi"] is None
    assert z1["chat_style"] == "header_time_body"
    assert not any(r["text"] in {"40", "41"} or "熊猫锅" in r["text"] for r in r1), r1
    assert any(r.get("sender") == "竹风菌" and "风油精" in r["text"] for r in r1), r1

    def bubble_batch(_tier, frames, roi=None):
        rows = []
        for idx, f in enumerate(frames):
            boxes = [
                {"box": [0.72, 0.02, 0.80, 0.06], "text": "Wed", "score": 0.95},
                {"box": [0.81, 0.02, 0.90, 0.06], "text": "12/09", "score": 0.95},
                {"box": [0.68, 0.20, 0.80, 0.23], "text": "+Hopetul0728+", "score": 0.93},
                {"box": [0.68, 0.24, 0.96, 0.29], "text": "两年半的发育速度没有这一个月快", "score": 0.96},
                {"box": [0.68, 0.35, 0.78, 0.38], "text": "+自由高松灯+", "score": 0.94},
                {"box": [0.68, 0.39, 0.88, 0.44], "text": f"大大方方虚度{idx % 2}", "score": 0.95},
            ]
            rows.append({"id": f["id"], "t": float(f["t"]), "boxes": boxes})
        return {"engine": {"model": "small"}, "frames": rows}

    monkeypatch.setattr(survey.ocr_frames, "read_batch", bubble_batch)
    lf2, lnf2 = tmp_path / "l2.json", tmp_path / "ln2.json"
    assert survey.main(["survey_screen_ocr.py", "cut.mp4", str(tmp_path / "f2"), str(lf2), str(lnf2), "12.0"]) == 0
    r2 = json.loads(lnf2.read_text(encoding="utf-8"))
    texts2 = [r["text"] for r in r2]
    assert "Wed" not in texts2 and "12/09" not in texts2
    assert "+Hopetul0728+" not in texts2 and "Hopetul0728" not in texts2
    assert any(r.get("sender") == "Hopetul0728" and "两年半" in r["text"] for r in r2), r2


def test_one_call_vision_layout_survey_and_layout_only_mode_with_known_xml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from PIL import Image
    survey = _load_remote("survey_screen_ocr", monkeypatch)
    monkeypatch.setattr(survey.ocr_frames, "ocr_available", lambda: True)
    monkeypatch.setattr(survey.pick_frame, "extract", lambda _cut, _t, path: Image.new("RGB", (320, 180), "navy").save(path))
    monkeypatch.setattr(survey, "_vision_configured", lambda: ("mock-cpa", "mock-key", True))
    vision_calls = []

    def fake_ask(_base, _key, sheet_b64, _prompt, *, max_tokens, kind, t):
        assert "person_rois" in _prompt and "popup_rois" in _prompt
        vision_calls.append((kind, len(sheet_b64)))
        survey.pick_frame.CALLS.append({"kind": kind, "t": t, "model": "gpt-6.2-sol", "rc": 0})
        return json.dumps({
            "chat_roi": [0.66, 0.08, 0.99, 0.88],
            "person_rois": [[0.04, 0.03, 0.62, 0.97]],
            "popup_rois": [[0.66, 0.12, 0.97, 0.56]],
            "chat_style": "stacked_bubble",
            "chat_has_timestamp": False,
            "sc_roi": None,
            "bgm_widget": {"present": True, "lyrics_roi": [0.05, 0.84, 0.42, 0.94], "title_roi": [0.05, 0.78, 0.35, 0.83], "song_title": "还是会寂寞", "artist": "陈绮贞"},
            "video_player": {"playing": False, "video_box": None, "subtitle_roi": None, "has_burned_subtitles": False, "subtitle_language": "无"},
            "ignore_rois": [[0.70, 0.0, 0.95, 0.07]],
        }, ensure_ascii=False)

    monkeypatch.setattr(survey.pick_frame, "ask", fake_ask)
    monkeypatch.setattr(survey.ocr_frames, "read_batch", lambda tier, frames, roi=None: {"frames": [{"id": f["id"], "t": f["t"], "boxes": []} for f in frames]})

    known = tmp_path / "known.json"
    known.write_text(json.dumps([{"t_s": 2.0, "text": "已知弹幕"}], ensure_ascii=False), encoding="utf-8")
    lf, lnf = tmp_path / "layout.json", tmp_path / "lines.json"
    assert survey.main(["survey_screen_ocr.py", "cut.mp4", str(tmp_path / "fr"), str(lf), str(lnf), "20.0", "--layout-only", "--known-chat", str(known)]) == 0
    assert len(vision_calls) == 1 and vision_calls[0][0] == "layout_survey"
    doc = json.loads(lf.read_text(encoding="utf-8"))
    assert doc["layout_only"] is True and doc["zones"]["layout_source"] == "vision"
    assert doc["zones"]["bgm_widget"]["song_title"] == "还是会寂寞"
    from src.autoslice.manual_lane.reply_layout import position
    assert position(doc["zones"])["side"] == "right"
    assert json.loads(lnf.read_text(encoding="utf-8")) == []


def test_mixed_time_headers_do_not_consume_the_next_sender(monkeypatch):
    survey = _load_remote("survey_screen_ocr", monkeypatch)
    zones = {"chat_roi": [.69, .148, .895, .851], "chat_style": "header_time_body"}
    boxes = [{"text": s, "score": .96, "box": [.70, y, .84, y + .027]}
             for y, s in [(.20, "久笙Sava"), (.235, "大大方方虚度"),
                          (.31, "上一条正文缺失"), (.345, "竹风菌 23:40"), (.38, "风油精兑水喝")]]
    rows = survey.extract_lines_from_frames([{"t": 1, "boxes": boxes}], zones)
    pairs = [(r.get("sender"), r["text"]) for r in rows]
    assert ("久笙Sava", "大大方方虚度") in pairs
    assert ("竹风菌", "风油精兑水喝") in pairs
    assert all("23:40" not in body for _, body in pairs)



def test_split_same_row_clock_boxes_merge_with_sender_and_drop_sticker_only_headers(monkeypatch):
    survey = _load_remote("survey_screen_ocr", monkeypatch)
    zones = {"chat_roi": [0.69, 0.148, 0.895, 0.851], "sc_roi": [0.69, 0.10, 0.80, 0.147], "chat_style": "header_time_body"}
    # Exact geometry from real sumire_1209 stream: SC box above chat_roi, OCR-garbled top sender, and detached 13:05 boxes!
    boxes = [
        {"box": [0.708, 0.109, 0.757, 0.140], "score": 0.95, "text": "CN¥50"},
        {"box": [0.731, 0.144, 0.833, 0.164], "score": 0.86, "text": "灼眼的奥拉克尔13405"},
        {"box": [0.728, 0.169, 0.802, 0.196], "score": 1.00, "text": "速度昏睡欧卡"},
        {"box": [0.730, 0.311, 0.789, 0.336], "score": 1.00, "text": "我会骗你吗"},
        {"box": [0.797, 0.311, 0.826, 0.335], "score": 1.00, "text": "13:05"},
        {"box": [0.728, 0.339, 0.769, 0.370], "score": 1.00, "text": "聊会儿"},
        # Emoji-sticker message: sender + detached 13:05 with NO text bubble below -> must NOT emit sender name as chat text!
        {"box": [0.730, 0.396, 0.804, 0.420], "score": 0.98, "text": "终究不似少年游"},
        {"box": [0.805, 0.397, 0.834, 0.419], "score": 1.00, "text": "13:05"},
        {"box": [0.730, 0.445, 0.834, 0.468], "score": 0.88, "text": "终究个似少年游13805"},
        {"box": [0.730, 0.509, 0.777, 0.534], "score": 0.98, "text": "久笙Sava"},
        {"box": [0.780, 0.509, 0.809, 0.532], "score": 1.00, "text": "13:05"},
        {"box": [0.729, 0.539, 0.803, 0.567], "score": 1.00, "text": "大大方方虚度"},
    ]
    rows = survey.extract_lines_from_frames([{"t": 1.7, "boxes": boxes}], zones)
    pairs = [(r.get("sender"), r["text"]) for r in rows]
    assert ("灼眼的奥拉克尔", "速度昏睡欧卡") in pairs
    assert ("我会骗你吗", "聊会儿") in pairs
    assert ("久笙Sava", "大大方方虚度") in pairs
    assert not any("终究不似少年游" in body or "奥拉克尔" in body for _, body in pairs), pairs


@pytest.mark.parametrize("fixture", ["narrow_column", "wide_header_gap"])
def test_stacked_bubble_wraps_follow_the_measured_wrap_edge_not_character_counts(fixture, monkeypatch):
    # Real OCR geometry from two stacked-bubble layouts (nicknames pseudonymised).  The narrow column wraps
    # after ~8 characters, so a character-count rule split messages and re-read wrapped lines as senders.
    survey = _load_remote("survey_screen_ocr", monkeypatch)
    doc = json.loads((Path(__file__).parent / "fixtures/screen_ocr_stacked" / f"{fixture}.json").read_text(encoding="utf-8"))
    pairs = {(r.get("sender", ""), r["text"]) for r in survey.extract_lines_from_frames(doc["frames"], doc["zones"])}
    senders = {s for s, _ in pairs}
    if fixture == "narrow_column":
        assert ("观众甴某某某某某某某某某某", "本来就是需要人工核实一下的付费内容，阿B希望能线上自动处理，降本增笑") in pairs
        assert ("观众畂某某", "我深刻怀疑今年复联五真实存在了，感觉世界线变动了，各种事情都变了") in pairs
        # A full-width last line followed by the next nickname after bubble padding stays a separate message.
        assert ("观众甼某某某某某某26", "辛苦了辛苦了[大哭][大哭]") in pairs
        assert not any(t.startswith("本来就是") or t.startswith("费内容") for t in senders)
    else:
        assert ("观众电某某26", "我看到他们过来都把垃圾主动给他们了(0)") in pairs
        assert ("观众甴某某", "没事 电台也不是不能接受") in pairs
        # A nickname long enough to reach the wrap edge is still a nickname: its message follows after a header gap.
        assert ("观众甹某某某某某某某", "哈哈哈") in pairs
        assert not any(t.startswith("把垃圾") or t.startswith("我看到") for t in senders)
