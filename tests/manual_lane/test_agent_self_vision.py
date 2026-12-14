"""Tests for `frame` tool 100% local-OCR-first + direct multimodal self-vision back to the Subtitle Agent."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
from PIL import Image

from agent_fakes import AgentCpa
from fakes import FakeRemote, make_ctx
from src.autoslice.manual_lane import step3_subtitles as step
from src.autoslice.manual_lane.adapters import RemoteResult


def _load_remote(name: str, monkeypatch: pytest.MonkeyPatch):
    remote_dir = Path(__file__).resolve().parents[2] / "assets/manual_lane/remote"
    monkeypatch.syspath_prepend(str(remote_dir))
    spec = importlib.util.spec_from_file_location(f"test_self_vis_{name}", remote_dir / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class MultimodalInspectCpa(AgentCpa):
    def __init__(self, rows, tools=()):
        super().__init__(rows, tools=tools)
        self.received_images: list[list[dict] | None] = []

    def ask(self, *, call_id, prompt_text, model, effort, remote_dir, tries=10, max_output_tokens=None, cache_key=None, images=None):
        self.received_images.append(images)
        return super().ask(call_id=call_id, prompt_text=prompt_text, model=model, effort=effort,
                           remote_dir=remote_dir, tries=tries, max_output_tokens=max_output_tokens, cache_key=cache_key)


def test_frame_tool_runs_local_ocr_first_then_attaches_image_directly_to_subtitle_agent_zero_separate_llm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    laf = _load_remote("look_at_frames", monkeypatch)
    cpa_text = _load_remote("cpa_text", monkeypatch)

    monkeypatch.setattr(laf.ocr_frames, "ocr_available", lambda: True)
    monkeypatch.setattr(laf.pick_frame, "ask", lambda *a, **k: pytest.fail("look_at_frames must NOT call a separate blind Vision LLM!"))

    def fake_extract(_cut, _t, out_path):
        Image.new("RGB", (1920, 1080), "teal").save(out_path, format="JPEG")
        return "b64"

    monkeypatch.setattr(laf.pick_frame, "extract", fake_extract)
    monkeypatch.setattr(
        laf.ocr_frames,
        "read_batch",
        lambda tier, frames, roi=None: {
            "frames": [
                {
                    "id": f["id"],
                    "t": f["t"],
                    "boxes": [{"box": [0.12, 0.15, 0.36, 0.22], "text": "没有和你们混熟的打算", "score": 0.94}],
                }
                for f in frames
            ]
        },
    )

    seen_reqs: set[str] = set()

    def on_script(name, _body, rem):
        if not name.startswith("s4-screen-look"):
            return RemoteResult(0, "", "")
        req_key = next(k for k in rem.files if k.endswith("-frames.json") and "look-" in k and k not in seen_reqs)
        seen_reqs.add(req_key)
        out_key = req_key.replace("-frames.json", "-out.json")
        local_req = tmp_path / f"req_{len(seen_reqs)}.json"
        local_out = tmp_path / f"out_{len(seen_reqs)}.json"
        local_fdir = tmp_path / f"fdir_{len(seen_reqs)}"
        local_req.write_bytes(rem.files[req_key])
        assert laf.main(["look_at_frames.py", "cut.mp4", str(local_fdir), str(local_req), str(local_out)]) == 0
        out_doc = json.loads(local_out.read_text(encoding="utf-8"))
        for fr in out_doc["frames"]:
            if fr.get("remote_image"):
                rem.files[fr["remote_image"]] = Path(fr["remote_image"]).read_bytes()
        rem.files[out_key] = local_out.read_bytes()
        return RemoteResult(0, "", "")

    tools = [
        {"tool": "frame", "t": 0.5, "question": "请抄录左上角可见的弹幕或配字原文"},
        {"tool": "frame", "t": 1.2, "question": "画面上展示的表情包角色是什么发型和服饰？"},
    ]
    rows = [{"id": "d001", "state": "ADOPT", "final_text": "没有和你们混熟的打算", "confidence": "高", "affects_meaning": False}]
    cpa = MultimodalInspectCpa(rows, tools=tools)
    ctx = make_ctx(tmp_path, remote=FakeRemote(on_script=on_script), cpa=cpa)
    ctx.session["participants"] = [["single speaker"]]
    for asr_name in ("bcut", "jianying"):
        p = ctx.clip_dir / f"asr/{asr_name}.srt"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("1\n00:00:00,000 --> 00:00:02,000\n没有和你们混熟的打算\n\n", encoding="utf-8")
    monkeypatch.setenv("MANUAL_LANE_ADJUDICATE_MODE", "C")
    monkeypatch.setattr("src.autoslice.manual_lane.playbook_step3.samples", lambda: 1)

    outcome = step._step3_body(ctx)
    assert outcome.ok, (outcome.reason, outcome.note)
    assert cpa.received_images[0] is None
    assert cpa.received_images[1] is not None and len(cpa.received_images[1]) == 1
    attached_img = cpa.received_images[1][0]
    assert "t=1.2s" in attached_img["label"] and Path(attached_img["remote_path"]).is_file()
    assert [c.get("purpose") for c in outcome.cpa].count("subtitle-frame") == 0
    assert attached_img["remote_path"] not in cpa.prompts[1]
    assert "没有和你们混熟的打算" in cpa.prompts[1]
    assert '"attached_to_agent": true' in cpa.prompts[1]

    body = cpa_text.build_body("测试提示词", images=[(attached_img["label"], "QUJD")])
    assert isinstance(body["input"], list) and body["input"][0]["role"] == "user"
    content = body["input"][0]["content"]
    assert content[0] == {"type": "input_text", "text": "测试提示词"}
    assert any(part.get("type") == "input_image" and part["image_url"].startswith("data:image/jpeg;base64,") for part in content)
