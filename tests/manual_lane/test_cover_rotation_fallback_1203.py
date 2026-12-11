"""The ordinary lane keeps recent, measured layouts reachable without new model calls."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from fakes import FakeCpa, FakeRemote, cover_verdict, fake_cover, make_ctx, srt
from test_cover_u608_flow import _title

from src.autoslice.manual_lane import cover_guests, cover_layout_feedback, review_cover, step6_cover, step6_title
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.step6_cover_types import CoverRenderResult


@pytest.mark.parametrize("fresh_available", [False, True])
def test_adjacent_measured_layout_remains_reachable_through_step6(tmp_path, monkeypatch, fresh_available):
    table = json.loads(step6_cover.cover_layout_table().read_text(encoding="utf-8"))
    allowed = {"top-two", "bottom"} if fresh_available else {"top-two"}
    table["templates"] = [t for t in table["templates"] if t["template_id"] in allowed]
    table_path = tmp_path / "layouts.json"
    table_path.write_text(json.dumps(table, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(step6_cover, "cover_layout_table", lambda: table_path)

    attempts = []

    def remote_script(name, body, remote):
        if not name.startswith("s6-cover-job"):
            return RemoteResult(0, "", "")
        filename = re.search(r"cover/(job-[^ ]+\.json)", body).group(1)
        job = json.loads(remote.files[f"/r/clip/cover/{filename}"])
        target = job["layout_target"]
        attempts.append((target, tuple(job["routes"])))
        if target == "bottom":
            failure = "LAYOUT_INAPPLICABLE: bottom: no usable frame"
            rows = [{"id": route, "route": route, "status": "FAILED", "failure": failure}
                    for route in job["routes"]]
            remote.files[f"/r/clip/cover/cand/{job['result']}"] = json.dumps({"rows": rows, "calls": []}).encode()
        else:
            fake_cover(remote, "/r/clip", rows=[("screenshot", cover_verdict(
                people=("李豆沙",), face=(1250, 300, 1650, 760)))], calls=[], body=body)
        return RemoteResult(0, "", "")

    cpa = FakeCpa([_title(["小李不行吗"])])
    ctx = make_ctx(tmp_path, remote=FakeRemote(on_script=remote_script), cpa=cpa)
    (ctx.clip_dir / "subs").mkdir(parents=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    prior = ctx.clip_dir.parent / "prior" / "title/candidates.json"
    prior.parent.mkdir(parents=True)
    prior.write_text(json.dumps({"cover_route": {
        "method": "skill.candidates", "at": "2026-10-24T10:00:00Z", "recording_date": ctx.session["recording_date"],
        "chosen": {"route": "screenshot", "template_id": "side-left", "cover_layout": {
            "template_id": "side-left", "actual_layout": {"text": "top", "rows": "lines"}}}}}), encoding="utf-8")

    assert step6_cover._lane_covers(ctx)[0]["template_id"] == "top-two"
    result = step6_title.step6_title_cover(ctx)
    assert result.ok, (result.reason, result.note, result.process)
    chosen = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))["cover_route"]
    assert chosen["chosen"]["template_id"] == "top-two"
    assert chosen["chosen"]["layout_tier"]["tier"] == 2
    assert chosen["image_generation_used"] is False
    assert [target for target, _ in attempts] == (["bottom", "top-two"] if fresh_available else ["top-two"])
    assert all(not {"cutout", "ai_sticker", "ai_scene"}.intersection(routes) for _, routes in attempts)
    assert not any(name.startswith("cover-layout-mend") for name in cpa.calls)
    assert any("第二档" in line for line in result.process)


def test_selector_recent_tier_is_still_counted_in_candidate_ranking():
    row = {"route": "screenshot", "cover_layout": {"template_id": "top-two", "rotation_tier": 2}}
    assert "top-two" in step6_cover.cover_repeats(row, {"rotation": {}})
    assert step6_cover.cover_repeats({**row, "cover_layout": {"template_id": "bottom"}}, {"rotation": {}}) is None


def test_empty_second_tier_reports_an_actual_review_exclusion(tmp_path, monkeypatch):
    table = json.loads(step6_cover.cover_layout_table().read_text(encoding="utf-8"))
    table["templates"] = [t for t in table["templates"] if t["template_id"] in {"top-two", "bottom"}]
    table_path = tmp_path / "layouts.json"
    table_path.write_text(json.dumps(table, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(step6_cover, "cover_layout_table", lambda: table_path)
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    (ctx.clip_dir / "subs").mkdir(parents=True)
    (ctx.clip_dir / "subs/final.srt").write_text("字幕", encoding="utf-8")
    ctx.state.data["cover_retry"] = {"active": True, "rejected": ["top-two"]}
    monkeypatch.setattr(cover_guests, "roster", lambda *_: {"source": "frame", "needed_on_cover": []})
    monkeypatch.setattr(step6_cover, "_lane_covers", lambda _: [{"template_id": "top-two", "recording_date": "other"}])
    intent = ctx._cover_layout_intent = cover_layout_feedback.prepare(ctx, ["李豆沙"])
    assert [t["template_id"] for t in intent["templates"]] == ["bottom"]
    process = []
    assert cover_layout_feedback.paid_last(ctx, lambda _: CoverRenderResult(True), ["测试"], [], process, []).ok
    assert "第二档为空" in process[0] and "top-two：复审否掉的构图" in process[0]
    assert "都不成" not in process[0]


@pytest.mark.parametrize("rejected", [False, True])
def test_review_ranks_step_six_layout_first_even_when_recent_but_still_respects_rejection(tmp_path, monkeypatch, rejected):
    table = json.loads(step6_cover.cover_layout_table().read_text(encoding="utf-8"))
    table["templates"] = [t for t in table["templates"] if t["template_id"] in {"top-two", "bottom"}]
    original = next(t for t in table["templates"] if t["template_id"] == "top-two")
    (tmp_path / "subs").mkdir()
    (tmp_path / "cover").mkdir()
    (tmp_path / "subs/final.srt").write_text("字幕", encoding="utf-8")
    (tmp_path / "cover/job.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(cover_layout_feedback, "review_template", lambda _: (table, original, {}))
    monkeypatch.setattr(cover_layout_feedback, "prepare", lambda *_: {
        "history": ["top-two"], "session_history": ["top-two"], "tier2_deprioritized": {"top-two": "相邻字位"}})
    monkeypatch.setattr(review_cover, "_chosen_input", lambda _: ({"chosen": "screenshot"}, {"route": "screenshot"}))
    retry = {"rejected": ["top-two"]} if rejected else {}
    ctx = SimpleNamespace(clip_dir=tmp_path, state=SimpleNamespace(data={"cover_retry": retry}))
    _, options = cover_layout_feedback.review_order(ctx, ["李豆沙"])
    assert [item["template_id"] for item in options] == (["bottom"] if rejected else ["top-two", "bottom"])


def test_skill_chooser_ranks_measured_recent_layout_behind_fresh_candidate(tmp_path):
    font = Path(os.environ.get("LIDOUSHA_COVER_FONT") or Path.home() / ".local/share/fonts/lidousha/RuiZiZhenYan.ttf")
    chooser = step6_cover.COVER_RENDERER.parent / "choose_cover.py"
    if not font.is_file() or not chooser.is_file():
        pytest.skip("local cover font or skill chooser unavailable")
    frame = tmp_path / "frame.png"
    Image.new("RGB", (1920, 1080), (180, 190, 230)).save(frame)
    for name, face in (("recent", [600, 500, 1300, 1000]), ("fresh", [1300, 300, 1600, 650])):
        spec = {"id": name, "frame": str(frame), "people": "together", "face": face,
                "lines": [{"text": "团队游戏"}, {"text": "胜似对抗"}]}
        (tmp_path / f"{name}.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    candidates = [{"name": name, "route": "screenshot", "spec": f"{name}.json", "present": ["李豆沙"],
                   "hook_fit": hook} for name, hook in (("recent", 2), ("fresh", 0))]
    card = {"clip": "t", "participants": ["李豆沙"], "candidates": candidates,
            "recent": {"routes": [], "emotes": [], "templates": ["top-two", "diagonal", "bottom-banner"]}}
    card_path = tmp_path / "card.json"
    card_path.write_text(json.dumps(card, ensure_ascii=False), encoding="utf-8")
    done = subprocess.run([sys.executable, str(chooser), str(card_path), "--font", str(font),
                           "--styles", str(step6_cover.COVER_STYLES), "--layouts", str(step6_cover.cover_layout_table()),
                           "--out-dir", str(tmp_path / "out")], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    rows = {row["name"]: row for row in json.loads((tmp_path / "out/choose.json").read_text(encoding="utf-8"))}
    assert rows["recent"]["score"] >= rows["fresh"]["score"]
    assert rows["recent"]["cover_layout"]["rotation_tier"] == 2 and rows["recent"]["repeat"]
    assert rows["fresh"]["repeat"] is None
    assert "选用： fresh" in done.stdout
