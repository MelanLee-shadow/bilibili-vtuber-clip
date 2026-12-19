"""Tests for `frame` tool 100% local-OCR-first + direct multimodal self-vision back to the Subtitle Agent."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
from PIL import Image

from agent_fakes import AgentCpa
from fakes import FakeRemote, make_ctx
from src.autoslice.manual_lane import step3_subtitles as step
from src.autoslice.manual_lane.adapters import RemoteResult

PRODUCTION_MIXED_VISUAL_QUESTIONS = (
    "请分别辨认每帧的趴伏熊猫图案或玩偶。它旁边有没有直接标明名字或状态的配字？如有，请逐字抄出，并标明是在角色旁、弹幕栏还是直播界面。重点核对是否可见 kmx 或「酣睡中」。",
    "主播当时的眼部、脸部或头部有没有明显的墨镜、哭泣表情或其他外观变化？若有画面文字标注形态，请读出文字并说明其位置。",
    "请识别主播正在展示的画面。鞋子上或附近有什么趴着的形象，能辨认是熊猫、球还是别的物件吗？105.5秒是否能看见她所指的装饰位置？如有相关文字，请注明它属于展示内容还是弹幕。",
    "请对照这三帧里主播指向的画面。91秒趴在袜边的小熊猫和112至113秒画面中的熊猫是否有可辨认的相同特征，例如闭眼、趴姿或zzz？分别说明所在位置，并抄出画面上直接标注该熊猫的文字（如果有）。",
    "主播当时是什么形象，是否戴墨镜或切换形态？如果画面有标明形态名的文字，请抄出原字并说明它在画面中的位置和来源。",
    "画面若有趴着睡觉的熊猫，请辨认它身边的配字、是否有「kmx」标记，以及这些字属于图像本身还是弹幕栏。请按各秒分别回答。",
    "这几秒是否可见正在被指的趴睡熊猫、睡眠字样，或直播弹幕区显示的「这个鞋带算是kmx帮忙系的」？若看得到，请辨认文字位于图案上还是弹幕区，弹幕发送名清楚时也请读出。",
)


def _forget_remote_modules(monkeypatch: pytest.MonkeyPatch) -> None:
    """The remote scripts import each other by bare name (`import pick_frame`), so the first test of a process that imports one
    leaves it in sys.modules.  Another test may then replace `pick_frame` there while `frame_batch` keeps the old object: the patch
    below lands on the new one and frame_batch calls the real ffmpeg (witness: this test failed in 1 of 6 runs of the lane batch,
    `Error opening input file cut.mp4`, depending on which tests the worker had run before it).  Start from none, put them back after."""
    remote_dir = Path(__file__).resolve().parents[2] / "assets/manual_lane/remote"
    for path in remote_dir.glob("*.py"):
        monkeypatch.delitem(sys.modules, path.stem, raising=False)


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


@pytest.mark.parametrize("left_by_an_earlier_test", [False, True])
def test_frame_tool_never_withholds_images_on_mixed_visual_questions_while_keeping_pure_text_copy_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, left_by_an_earlier_test: bool
):
    if left_by_an_earlier_test:  # frame_batch cached with a `pick_frame` that is no longer the one in sys.modules
        monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "assets/manual_lane/remote"))
        __import__("frame_batch")
        monkeypatch.delitem(sys.modules, "pick_frame")
    _forget_remote_modules(monkeypatch)
    laf = _load_remote("look_at_frames", monkeypatch)
    cpa_text = _load_remote("cpa_text", monkeypatch)

    assert not hasattr(laf, "ocr_panel_question"), "Heuristic panel regex interception must be removed"
    for q in PRODUCTION_MIXED_VISUAL_QUESTIONS:
        assert not laf.text_question(q), f"Mixed visual+text question must not be treated as pure text copy: {q}"
    assert laf.text_question("请读出画面左上角显示的文字")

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
        # 1. Pure short literal text copy -> settled 100% by local RapidOCR (0 image attached)
        {"tool": "frame", "t": 0.5, "question": "请读出画面左上角显示的文字"},
        # 2. Pure visual appearance question -> attaches t=1.2s image + ocr_hint
        {"tool": "frame", "t": 1.2, "question": "画面上展示的表情包角色是什么发型和服饰？"},
        # 3. Real production mixed visual+text question (previously false-positived by ocr_panel_question!) -> attaches t=1.6s image + ocr_hint
        {"tool": "frame", "t": 1.6, "question": PRODUCTION_MIXED_VISUAL_QUESTIONS[0]},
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
    assert cpa.received_images[1] is not None and len(cpa.received_images[1]) == 2
    labels = [img["label"] for img in cpa.received_images[1]]
    assert any("t=1.2s" in lb for lb in labels) and any("t=1.6s" in lb for lb in labels)
    assert not any("t=0.5s" in lb for lb in labels)
    assert [c.get("purpose") for c in outcome.cpa].count("subtitle-frame") == 0

    body = cpa_text.build_body("测试提示词", images=[(cpa.received_images[1][0]["label"], "QUJD")])
    content = body["input"][0]["content"]
    assert content[0] == {"type": "input_text", "text": "测试提示词"}
    assert any(part.get("type") == "input_image" and part["image_url"].startswith("data:image/jpeg;base64,") for part in content)
