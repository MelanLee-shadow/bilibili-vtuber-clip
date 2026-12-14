"""h1212-v3-finish-4 item 1 (admin 12-12): a clip that passed step 6 once and was sent back once ends with a cover.

A send-back changes the words, not whether a host face or a paid picture exists.  Replays 1587650 (round 1) and 213850
(round 3) and production 1501240 lost their cover on the rerun: the rerun asked for a new frame, whose host face was not
confirmed, and the clip's one paid picture (维护者 11-18, U138) was keyed by its prompt, which the new words change.  So it
could be neither reused nor drawn again (IMAGE_EDIT_LAYOUT_IMAGE_BUDGET_EXHAUSTED).

The ordinary path, end to end: step6_title_cover -> job.json -> the real cover_candidates.py and the skill's renderer on
local files.  Only the image-edit provider (src.autoslice.cover_generation._call_cpa_image_edit) and the vision readings
are fakes, so the real `generate()` decides whether a picture is drawn.  Pass 1: the frame shows no face the screenshot
reader confirms, so one sticker is drawn.  Then the review sends the pair back.  Another clip of the batch takes pass 1's
composition, so the rewrite needs a new one, and a new frame pick would land on a frame without her.  Pass 2 must still
end with a cover, from pass 1's frame and pass 1's sticker, with no second picture."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest
from fakes import COVER_BRIEF, SESSION, FakeCpa, FakeDanmaku, cover_verdict, srt
from PIL import Image, ImageDraw
from test_cover_rotation_peers import COVER_FONT_REMOTE, FONT, LocalRemote, needs_renderer

from src.autoslice import cover_generation
from src.autoslice.manual_lane import cover_blocks, cover_rewind, step6_cover_round
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane.adapters import Adapters, RemoteResult
from src.autoslice.manual_lane.lane_rules import rules
from src.autoslice.manual_lane.runner import Ctx
from src.autoslice.manual_lane.state import ClipState

SOLO = {**SESSION, "participants": [["李豆沙"]]}
HOST_FIG, HOST_FACE = [1225, 220, 1775, 1000], [1380, 300, 1620, 560]
STICKER_FIG, STICKER_FACE = [700, 100, 1300, 1080], [850, 260, 1150, 520]
KEPT_T, ELSEWHERE_T = 12.0, 30.0


def title(n: int, lines: list[str]) -> str:
    return json.dumps({"candidates": [{"title": f"【李豆沙】第{n}回她破防了", "on_stage": ["李豆沙"], "punchline_person": "她破防了",
                                       "swap_check": {"holds_with_other_host": False, "reason": "测试"}}],
                       "recommended": 0, "cover_lines": lines}, ensure_ascii=False)


def frames(t: float) -> dict:
    """The frame step's reading: no face box (the screenshot's head reader decides), her body on the right."""
    return {"chosen": t, "times": [t], "checked": [{"t": t, "verdict": "CLEAN"}],
            "boxes": {"danmaku": [[1650, 700, 1830, 1080]], "person": [HOST_FIG]}}


class WordsCpa(FakeCpa):
    """The cover brief follows the cover words, as the real cover-brief call does: new words, a new sticker prompt."""

    def ask(self, *, call_id, prompt_text, **kw):
        if call_id == "cover-brief":
            words = re.findall(r"她破防了|一口吃掉|先请示|松口", prompt_text)
            brief = dict(json.loads(COVER_BRIEF), expression="surprised " + "/".join(words))
            with self._lock:
                self._rows.append((call_id, prompt_text))
            return {"call_id": call_id, "model": kw.get("model"), "effort": kw.get("effort"), "rc": 0, "elapsed_s": 0.1,
                    "response_text": json.dumps(brief, ensure_ascii=False), "stderr_tail": ""}
        return super().ask(call_id=call_id, prompt_text=prompt_text, **kw)


class SendBackRemote(LocalRemote):
    """OCI3 as a local directory (test_cover_rotation_peers.LocalRemote); the route jobs run the uploaded tool with its own
    generate().  A frame pick after the first lands at `repick_t`: elsewhere, on a frame without her (1587650 round 1),
    or on the same frame (213850 round 3: only the words, and so the sticker's prompt, changed)."""

    def __init__(self, repick_t: float = ELSEWHERE_T):
        super().__init__()
        self.picks, self.repick_t = 0, repick_t
        self.edits: list[str] = []
        self.faceless = False      # the live-frame readers see no face this time (a reading that changed: the primary answered)
        self.blind = False         # no reader sees a face, not even on the sticker: nothing can be made, the pass stops
        self.outage = False        # the vision service does not answer (CPA_FALLBACK_FAILED): a stop that says nothing of the frame

    def run_script(self, *, name, body, timeout):
        self.scripts.append((name, body))
        cover = Path(body.split("mkdir -p ")[1].split()[0]).parent if "mkdir -p " in body else None
        if name == "s6-frame":
            (cover / "frames.json").write_text(json.dumps(frames(KEPT_T if not self.picks else self.repick_t)), encoding="utf-8")
            self.picks += 1
        elif cut := re.search(r"-ss (\S+) -i \S+ -frames:v 1 (\S+)", body):    # a frame cut (step 6's, or a redo's)
            if name == "s6-cover-frame":
                (cover / "fonts").mkdir(parents=True, exist_ok=True)
                shutil.copyfile(FONT, cover / "fonts" / Path(COVER_FONT_REMOTE).name)
            im = Image.new("RGB", (1920, 1080), (200, 205, 215))
            if abs(float(cut.group(1)) - KEPT_T) < 0.01:          # she is in the frame the first pass chose
                ImageDraw.Draw(im).rectangle(HOST_FIG, fill=(235, 220, 210))
            Path(cut.group(2)).parent.mkdir(parents=True, exist_ok=True)
            im.save(cut.group(2))
        elif name.startswith("s6-cover-job") and self.outage:
            return RemoteResult(1, "", "CPA_FALLBACK_FAILED: test outage")
        elif name.startswith("s6-cover-job"):
            import importlib.util
            tool, job_file = re.search(r"(\S+/cover/cover_candidates[.]py) '?([^\s']+)", body).groups()
            spec = importlib.util.spec_from_file_location(f"cc_kept_{len(self.scripts)}", tool)
            cc = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(cc)
            cc.vision = self._reading
            return RemoteResult(cc.main(["cover_candidates.py", job_file]), "", "")
        return RemoteResult(0, "", "")

    def _reading(self, job, name, question, images, out_dir):
        self.vision_names.append(name)
        if name.startswith("locate-screenshot-head"):        # the screenshot's head reader confirms no face
            return json.dumps({"host_face": None}), False
        if name.startswith("locate"):
            picture = Path(images[0][0])
            if self.blind or (self.faceless and picture.name != "gen-sticker.png"):
                return json.dumps({"host_face": None}), False
            if picture.name == "gen-sticker.png":
                return json.dumps({"host_face": STICKER_FACE}), False
            with Image.open(picture) as im:
                there = im.convert("RGB").getpixel((1500, 400)) == (235, 220, 210)
            return json.dumps({"host_face": HOST_FACE if there else None}), False
        verdict = cover_verdict(people=("李豆沙",), face=tuple(STICKER_FACE))
        verdict["people"]["expected"] = ["李豆沙"]
        return json.dumps(verdict, ensure_ascii=False), False

    def image_edit(self, *, reference_path, output_path, prompt, request_path, response_path, **_kw):
        """The provider: one picture per request, recorded."""
        self.edits.append(prompt)
        im = Image.new("RGBA", (1920, 1080), (0, 0, 0, 0))
        ImageDraw.Draw(im).rectangle(STICKER_FIG, fill=(235, 235, 250, 255))
        im.save(output_path)
        Path(request_path).write_text(json.dumps({"attempts": [{"model": "gpt-image-2.6-sunburst"}]}), encoding="utf-8")
        Path(response_path).write_text(json.dumps({"attempts": []}), encoding="utf-8")
        return {"status": "AI_BACKGROUND_READY", "selected_model": "gpt-image-2.6-sunburst",
                "attempted_models": ["gpt-image-2.6-sunburst"], "reason_code": None}


def _ctx(task: Path, remote: SendBackRemote, cpa: FakeCpa) -> Ctx:
    clip = {"cid": "kept", "recording_date": SOLO["recording_date"], "source_name": "src.flv", "start_ms": 0, "end_ms": 80_000,
            "start_cue": 1, "end_cue": 30, "hook": "测试", "mac_bcut_srt": "", "remote_dir": str(task / "remote/kept")}
    state = ClipState.create(task / "state/kept.json", clip=clip, session=SOLO)
    state.save()
    ctx = Ctx(state=state, session=state.data["session"], clip_dir=task / "clips/kept", remote_dir=str(task / "remote/kept"),
              adapters=Adapters(remote=remote, cpa=cpa, danmaku=FakeDanmaku()))
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(30), encoding="utf-8")
    return ctx


def _chosen(ctx: Ctx) -> dict:
    return json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))["cover_route"]


def _first_pass_then_send_back(tmp_path, monkeypatch, remote, titles=3):
    """Pass 1 makes its cover with the one sticker; another clip of the batch then takes that composition (the rewrite needs a
    new one) and the review sends the pair back.  Returns (ctx, the composition pass 1 used, the script count before pass 2)."""
    monkeypatch.setattr(cover_generation, "_call_cpa_image_edit", lambda **kw: remote.image_edit(**kw))
    monkeypatch.setattr(cover_blocks, "rules", lambda name: {**rules(name), "blocks_enabled": False})   # blocks: not this test
    monkeypatch.setattr(step6_cover_round, "pick_emote", lambda *_a, **_k: (None, {"reason": "测试：没有对得上的表情包"}, []))
    words = [["她破防了", "先请示"], ["她破防了", "一口吃掉"], ["她破防了", "松口"]]
    ctx = _ctx(tmp_path, remote, WordsCpa([title(n + 1, w) for n, w in enumerate(words[:titles])]))
    first = si.step6_title_cover(ctx)
    assert first.ok, (first.reason, first.note)
    pass1 = _chosen(ctx)
    assert pass1["chosen"]["route"] == "ai_sticker" and len(remote.edits) == 1     # no free picture: one sticker drawn
    held = pass1["chosen"]["template_id"]
    assert ctx.state.data["cover_retry"]["paid_picture"]["kind"] == "ai_sticker"

    # another clip of the batch takes that composition meanwhile: the rewrite needs a new one
    other = tmp_path / "clips/other/title"
    other.mkdir(parents=True)
    (other / "candidates.json").write_text(json.dumps({"cover_route": {
        "method": "skill.candidates", "at": "2099-01-01T00:00:00Z", "recording_date": SOLO["recording_date"],
        "chosen": {"route": "screenshot", "template_id": held, "style_id": "s4-orange-red-tm3-r70-dark"}}}), encoding="utf-8")
    sent = cover_rewind.request(ctx, "复审：归属", by="review", words=["归属：测试，第 2 句不是她说的"])
    assert sent.ok and sent.rewind
    return ctx, held, len(remote.scripts)


@needs_renderer
@pytest.mark.parametrize(("repick_t", "faceless"), [(ELSEWHERE_T, False), (KEPT_T, False), (ELSEWHERE_T, True)],
                         ids=["new_pick_elsewhere", "new_pick_same_frame", "kept_frame_reads_no_face_this_time"])
def test_a_rewrite_that_needs_a_new_layout_keeps_the_first_pass_frame_and_its_one_paid_picture(tmp_path, monkeypatch, repick_t, faceless):
    remote = SendBackRemote(repick_t)
    ctx, held, scripts_before = _first_pass_then_send_back(tmp_path, monkeypatch, remote)
    remote.faceless = faceless           # the frame's readers may answer otherwise on the rerun: the kept sticker needs none of them

    second = si.step6_title_cover(ctx)
    assert second.ok, (second.reason, second.note)
    pass2 = _chosen(ctx)
    assert pass2["chosen"]["template_id"] != held                       # a new composition
    assert pass2["chosen"]["route"] == "ai_sticker" and pass2["generation"]["ai_sticker"]["kept"] is True
    assert len(remote.edits) == 1                                       # the first pass's picture, no second one
    assert not any(name == "s6-frame" for name, _ in remote.scripts[scripts_before:])   # the frame the first pass chose
    assert pass2.get("frame_s", KEPT_T) == KEPT_T
    assert any("沿用本片前一遍已出的那张 AI 图" in line for line in second.process)
    assert any("沿用前一遍选定并判读过的这一帧" in line for line in second.process)


def test_the_paid_picture_is_reused_only_on_the_frame_it_was_drawn_on_and_only_by_its_own_bytes(tmp_path, monkeypatch):
    """The remote seam alone: the real generate() with the provider faked."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("cc_kept_seam", si.COVER_CANDIDATES_TOOL)
    cc = importlib.util.module_from_spec(spec)
    monkeypatch.syspath_prepend(str(si.COVER_CANDIDATES_TOOL.parent))
    spec.loader.exec_module(cc)
    remote = SendBackRemote()
    monkeypatch.setattr(cover_generation, "_call_cpa_image_edit", lambda **kw: remote.image_edit(**kw))
    frame, ref, out = tmp_path / "frame.png", tmp_path / "ref.png", tmp_path / "gen-sticker.png"
    Image.new("RGB", (64, 36), (1, 2, 3)).save(frame)
    Image.new("RGB", (16, 16), (4, 5, 6)).save(ref)
    job = {"frame": str(frame), "repo": str(Path(si.__file__).resolve().parents[3])}
    assert cc.generate(job, "ai_sticker", "expression A", str(ref), str(out))["status"] == "AI_BACKGROUND_READY"
    made = cc.GENERATIONS["ai_sticker"]
    handle = {"path": made["path"], "sha256": made["sha256"], "frame_sha256": cc.sha(str(frame)), "model": made["model"]}
    spent = dict(job, layout_reuse_only=True)
    # new words, a new prompt: without the handle the spent budget refuses (the defect), with it the same picture comes back
    assert cc.generate(spent, "ai_sticker", "expression B", str(ref), str(out))["reason_code"] == "LAYOUT_IMAGE_BUDGET_EXHAUSTED"
    assert cc.generate(dict(spent, kept_pictures={"ai_sticker": handle}), "ai_sticker", "expression B", str(ref),
                       str(tmp_path / "r2.png"))["status"] == "REUSED"
    assert cc.sha(str(tmp_path / "r2.png")) == made["sha256"] and len(remote.edits) == 1
    Image.new("RGB", (64, 36), (9, 9, 9)).save(frame)                 # another frame: the picture is not its own
    assert cc.generate(dict(spent, kept_pictures={"ai_sticker": handle}), "ai_sticker", "expression B", str(ref),
                       str(out))["reason_code"] == "KEPT_PICTURE_UNUSABLE"
    assert len(remote.edits) == 1


@needs_renderer
def test_a_stop_on_the_kept_frame_releases_it_and_the_next_send_back_keeps_again(tmp_path, monkeypatch):
    """1501240: a frame on which nothing fits must not be tried run after run.  A pass that stops on the kept frame releases it,
    the run after the stop picks afresh; the next send-back keeps the frame it then worked on."""
    from src.autoslice.manual_lane import cover_kept

    remote = SendBackRemote(KEPT_T)
    ctx, _held, scripts_before = _first_pass_then_send_back(tmp_path, monkeypatch, remote)
    remote.blind = True                                                 # nothing can be made on it this time
    stopped = si.step6_title_cover(ctx)
    assert not stopped.ok and ctx.state.data["cover_retry"]["released"] is True
    assert not any(name == "s6-frame" for name, _ in remote.scripts[scripts_before:])      # it was the kept frame
    assert len(remote.edits) == 1                                       # and no second picture for it
    remote.blind, scripts_before = False, len(remote.scripts)
    again = si.step6_title_cover(ctx)                                   # the run after the stop, no send-back
    assert any(name == "s6-frame" for name, _ in remote.scripts[scripts_before:])          # picks afresh
    assert again.ok, (again.reason, again.note)
    assert cover_kept.frame_kept(ctx, frames(KEPT_T)) is None           # still released until the next send-back (the test below)


@needs_renderer
def test_a_service_failure_on_the_kept_frame_keeps_it_for_the_next_run(tmp_path, monkeypatch):
    """A vision outage is no verdict on the frame (production 1501240 had a CPA_CALL_FAILED stop): the rerun stops, the frame
    stays kept, and the next run takes it again with the paid sticker, asking the frame step nothing."""
    remote = SendBackRemote(ELSEWHERE_T)
    ctx, held, scripts_before = _first_pass_then_send_back(tmp_path, monkeypatch, remote)
    remote.outage = True
    stopped = si.step6_title_cover(ctx)
    assert not stopped.ok and stopped.reason == "CPA_CALL_FAILED", (stopped.reason, stopped.note)
    assert not ctx.state.data["cover_retry"].get("released")
    remote.outage, scripts_before = False, len(remote.scripts)
    again = si.step6_title_cover(ctx)
    assert again.ok, (again.reason, again.note)
    assert not any(name == "s6-frame" for name, _ in remote.scripts[scripts_before:])   # still the kept frame
    assert _chosen(ctx)["generation"]["ai_sticker"]["kept"] is True and len(remote.edits) == 1


@pytest.mark.parametrize(("retry", "kept"), [({}, False), ({"active": True}, True), ({"paid_picture": {"kind": "ai_sticker"}}, False),
                                             ({"active": True, "released": True}, False)],
                         ids=["no_chain", "chain", "paid_but_no_chain", "chain_released_by_a_stop"])
def test_the_frame_is_kept_only_inside_an_open_rewind_chain(tmp_path, retry, kept):
    from src.autoslice.manual_lane import cover_kept

    remote = SendBackRemote()
    ctx = _ctx(tmp_path, remote, FakeCpa([]))
    ctx.state.data["cover_retry"] = retry
    assert bool(cover_kept.frame_kept(ctx, frames(KEPT_T))) is kept
    assert cover_kept.frame_kept(ctx, {"times": [1.0]}) is None        # nothing was chosen: nothing to keep


def test_a_cover_a_redo_made_on_another_frame_keeps_that_frame_and_its_reading_through_two_send_backs(tmp_path):
    """The verified frame is the one the cover was made on: when a redo moved the screenshot off the frame step's choice (its
    head reader found no face there), the rerun keeps the redo frame with that redo's own boxes, not the faceless first frame,
    and keeps it through a second send-back (the record lives in cover_retry, not in a round number of choose.json)."""
    from src.autoslice.manual_lane import cover_kept

    ctx = _ctx(tmp_path, SendBackRemote(), FakeCpa([]))
    earlier = dict(frames(KEPT_T), times=[KEPT_T, 16.0, 8.0], host_face_search={"status": "SWITCHED"})
    (ctx.clip_dir / "cover").mkdir(parents=True)
    (ctx.clip_dir / "cover/frames.json").write_text(json.dumps(earlier), encoding="utf-8")
    ctx.state.data["cover_retry"] = {}
    cover_kept.working_frame(ctx, KEPT_T)                               # pass 1 works on the frame step's choice ...
    cover_kept.note_frame(ctx, {"chosen": 16.0, "boxes": {"face": [HOST_FACE]}, "frame_size": [1920, 1080]})   # ... its cover is on a redo frame
    for why in ("归属：测试", "事实：测试"):                             # two send-backs, the second after a pass on the redo frame
        ctx.state.data["cover_retry"]["released"] = True                # the pass before stopped on it: a send-back keeps it again
        assert cover_rewind.request(ctx, f"复审：{why}", by="review", words=[why]).ok
        assert "released" not in ctx.state.data["cover_retry"]
        kept = cover_kept.frame_kept(ctx, earlier)
        assert kept["doc"]["chosen"] == 16.0 and kept["doc"]["boxes"] == {"face": [HOST_FACE]} and "16.00s" in kept["note"]
        assert "host_face_search" not in kept["doc"]                    # that reading was about the first frame
        assert cover_kept.working_frame(ctx, 16.0) == [KEPT_T, 16.0, 8.0]   # the alternates: the frames the step looked at
        assert ctx.state.data["cover_retry"]["kept_frame"]["chosen"] == 16.0   # a pass on it does not overwrite it
        ctx.state.data["cover_retry"].pop("pending_by", None)           # the rewind ran (the runner clears it)
    ctx.state.data["cover_retry"] = {}
    assert cover_kept.frame_kept(ctx, earlier) is None and cover_kept.working_frame(ctx, 16.0) is None
