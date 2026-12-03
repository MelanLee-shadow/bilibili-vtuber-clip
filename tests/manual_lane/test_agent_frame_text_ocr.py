"""The first Step 3 run can request a literal on-screen line within an explicit region."""

import importlib.util
import json
from pathlib import Path

import pytest
from agent_fakes import AgentCpa
from test_agent_frame import agent_ctx, frame_result, look_remote, looks, rows

from src.autoslice.manual_lane import agent_frame, step3_subtitles


ROI = [0.2, 0.5, 0.7, 0.85]
ANCHORS = ["中熊猫", "棕熊猫"]
REQUEST = {"tool": "frame", "t": 1.0, "read_text": {"roi": ROI, "anchors": ANCHORS}}


def test_step3_frame_text_scope_reaches_the_host_without_any_step4_product(tmp_path, monkeypatch):
    remote = look_remote(answer="我是棕熊猫")
    ctx = agent_ctx(tmp_path, remote, AgentCpa(rows(), tools=[REQUEST]), monkeypatch)
    assert not (ctx.clip_dir / "speaker").exists()
    assert step3_subtitles._step3_body(ctx).ok
    sent, = [json.loads(v) for k, v in remote.files.items() if k.endswith("-frames.json") and "look" in k]
    assert sent["frames"] == [{"id": "f0", "t": 1.0, "read_text": REQUEST["read_text"]}]
    assert frame_result(ctx)["frames"][0]["answer"] == "我是棕熊猫"
    assert len(looks(remote)) == 1


@pytest.mark.parametrize("changes", [
    {"question": "这是不是另一个人在说？"},
    {"read_text": {"roi": [0, 0, 1, 1], "anchors": ANCHORS}},
    {"read_text": {"roi": ROI, "anchors": ["?"]}},
    {"read_text": {"roi": ROI, "anchors": ["x" * 100]}},
])
def test_mixed_or_unbounded_copy_request_is_refused_before_looking(tmp_path, monkeypatch, changes):
    remote = look_remote()
    ctx = agent_ctx(tmp_path, remote, AgentCpa(rows(), tools=[{**REQUEST, **changes}]), monkeypatch)
    assert step3_subtitles._step3_body(ctx).ok
    assert "read_text" in frame_result(ctx)["error"] and looks(remote) == []


@pytest.fixture
def reader(monkeypatch):
    script = agent_frame.SCRIPT
    monkeypatch.syspath_prepend(str(script.parent))
    spec = importlib.util.spec_from_file_location("test_agent_frame_scoped_reader", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.ocr_frames, "ocr_available", lambda: True)
    monkeypatch.setattr(module.pick_frame, "extract", lambda _cut, _t, path: Path(path).write_bytes(b"fixture image"))
    monkeypatch.setattr(module.pick_frame, "CALLS", [])
    return module


def box(text, score=.98, rect=(.28, .58, .59, .70)):
    return {"text": text, "score": score, "box": rect}


def test_scoped_reader_requires_a_unique_supported_line_and_uses_vision_for_other_frames(tmp_path, monkeypatch, reader):
    boxes = [
        [box("我是棕熊猫")],
        [box("无关的直播提醒")],
        [box("中熊猫"), box("棕熊猫")],
        [box("棕熊猫", rect=(.2, .55, .6, .6))],
        [box("棕熊猫", score=.78)],
        [box("中熊猫已来直播间")],
    ]
    asked = []

    def ocr(tier, frames, *, roi):
        assert tier == "small" and roi == ROI
        return {"frames": [dict(f, boxes=b) for f, b in zip(frames, boxes, strict=True)]}

    def vision(_base, _key, _image, question, *, max_tokens, kind, t):
        asked.append(t)
        assert "找到唯一一行才逐字抄出" in question and "ocr-copy:" not in question
        return '{"seen":false,"answer":""}'

    monkeypatch.setattr(reader.ocr_frames, "read_batch", ocr)
    monkeypatch.setattr(reader.pick_frame, "ask", vision)
    question, spec = agent_frame._question(REQUEST)
    request = tmp_path / "in.json"
    request.write_text(json.dumps({"question": question, "frames": [{"id": f"f{i}", "t": i, "read_text": spec}
                                                                      for i in range(len(boxes))],
                                   "danmaku": [{"t_s": 5, "text": "中熊猫已来直播间"}]}))
    path = tmp_path / "out.json"
    assert reader.main(["look_at_frames", "cut", str(tmp_path / "frames"), str(request), str(path)]) == 0
    result = json.loads(path.read_bytes())
    assert result["frames"][0]["answer"] == "我是棕熊猫"
    assert result["ocr_frames"] == 1 and sorted(asked) == [1, 2, 3, 4, 5]


def test_free_form_question_text_has_no_reserved_prefix(tmp_path, monkeypatch):
    question = "ocr-copy: 她在抄哪个写满字的纸盒？"
    remote = look_remote()
    ctx = agent_ctx(tmp_path, remote, AgentCpa(rows(), tools=[{"tool": "frame", "t": 1.0, "question": question}]), monkeypatch)
    assert step3_subtitles._step3_body(ctx).ok
    sent, = [json.loads(v) for k, v in remote.files.items() if k.endswith("-frames.json") and "look" in k]
    assert sent["question"] == question and sent["frames"] == [{"id": "f0", "t": 1.0}]
