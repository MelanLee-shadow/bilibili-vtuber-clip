"""The guests a cover must show, held on the final picture (70-cover-layout 「联动嘉宾」), the stream's base frames not repeated
(「同场不重复底帧」), and three equals' cover words (「三人封面的字」).

Owner, on 784080 and the other covers of a three-streamer collaboration that showed only the host: 三人联动的封面只有主播时，最好能把别人加上  11-25, on that day's covers: 封面每次都是这个样子，没有新意."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

from fakes import FakeCpa, FakeRemote, make_ctx

from src.autoslice import cover_layout_rotation as layouts
from src.autoslice.channel_profile import load_channel_profile
from src.autoslice.manual_lane import adapters, collab_guests, cover_guests, step6_cover
from src.autoslice.manual_lane.step6_title import _short_for_many
from src.autoslice.manual_lane.step6_cover_round import cover_record_guests


def test_dirty_layers_alone_do_not_block_the_cover_fallback():
    from src.autoslice.manual_lane import cover_redo

    row = {"id": "screenshot", "route": "screenshot", "status": "RENDERED",
           "score": {"status": "VETO", "vetoes": ["CPA_VETO:clean_layers"]}}
    clean, all_rendered = cover_redo.fallback_pool([row])
    assert clean == all_rendered == [row]
    assert cover_redo.unfit_vetoes(row) == []

REPO = Path(__file__).resolve().parents[2]
REMOTE = Path(adapters.CPA_TEXT_SCRIPT).parent
HOST, SUMI, AWA, NAN = "李豆沙", "礼墨Sumi", "安晚awa", "南町Nightin"


def _load(name):
    if str(REMOTE) not in sys.path:
        sys.path.insert(0, str(REMOTE))                   # the tool's sibling modules, as on the media host (tests/remote_script_modules.py takes it off again)
    spec = importlib.util.spec_from_file_location(f"{name}_guest_gate", REMOTE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---- the four sets -------------------------------------------------------------------------------------------------------

def _clip(tmp_path, cues):
    (tmp_path / "subs").mkdir()
    (tmp_path / "speaker").mkdir()
    blocks = [f"{i}\n00:00:{i:02d},000 --> 00:00:{i:02d},900\n" for i in range(1, len(cues) + 1)]
    (tmp_path / "subs/final.srt").write_text("\n".join(b + t + "\n" for b, (_, t) in zip(blocks, cues, strict=True)), encoding="utf-8")
    (tmp_path / "speaker/speaker.srt").write_text(
        "\n".join(b + f"[{s}] {t}\n" for b, (s, t) in zip(blocks, cues, strict=True)), encoding="utf-8")
    return SimpleNamespace(clip_dir=tmp_path)


def test_a_person_only_talked_about_is_not_asked_on_the_cover(tmp_path, monkeypatch):
    """11-24: 南町 was talked about in the collaboration of 礼墨 and 安晚, and was not in the call."""
    monkeypatch.setattr(collab_guests, "streamers", lambda ctx: {NAN: ["南町"], SUMI: ["礼墨"], AWA: ["安晚"]})
    monkeypatch.setattr(cover_guests, "MANIFEST", tmp_path / "absent.json")
    ctx = _clip(tmp_path, [(HOST, "南町昨天说她今天也要来"), ("连线", "礼墨说她来不了")])
    made = cover_guests.roster(ctx, [HOST, SUMI], {"guest": []}, ["南町也要来"])
    assert made["present"] == [SUMI] and made["mentioned"] == [NAN]
    assert NAN not in made["needed_on_cover"] and NAN not in made["required"]
    assert made["line"].startswith(f"只被提到、不在连线里的人：{NAN}（不上封面）；")


# ---- shown means seen on the picture ------------------------------------------------------------------------------------

def _verdict(cc, present):
    ok = {"pass": True, "reason": "看图"}
    return json.dumps({"people": {"expected": [cc.crop_mod.HOST, SUMI], "present": present, "reason": "看图"},
                       "hook_fit": {"score": 2, "reason": "看图"}, "face": [1300, 300, 1600, 650], "keep": [],
                       **{k: ok for k in (*cc.cover_confirm.JUDGE_FLAGS, "clean_layers")}}, ensure_ascii=False)


def _judge(monkeypatch, tmp_path, cc, presents, job):
    answers = [_verdict(cc, p) for p in presents]
    asked = []
    monkeypatch.setattr(cc, "vision", lambda job, name, q, images, out: (asked.append(name), (answers[len(asked) - 1], False))[1])
    return cc.judge(job, "screenshot", "q", "cand.png", "frame.png", str(tmp_path)), asked


def test_a_guest_the_cover_must_show_is_read_off_the_picture_and_confirmed_like_a_veto(monkeypatch, tmp_path):
    cc = _load("cover_candidates")
    host = cc.crop_mod.HOST
    job = {"needed_on_cover": [SUMI]}
    (answer, _, votes), asked = _judge(monkeypatch, tmp_path, cc, [[host], [host, SUMI], [host, SUMI]], job)
    assert len(asked) == 3 and votes["needed_present"] == {"pass": True, "fails": 1, "judged": 3}
    assert SUMI in cc.parse_verdict(answer)["people"]["present"]          # the settled verdict is one that sees her
    (answer, _, votes), _ = _judge(monkeypatch, tmp_path, cc, [[host], [host], [host, SUMI]], job)
    assert votes["needed_present"]["pass"] is False and SUMI not in cc.parse_verdict(answer)["people"]["present"]
    (_, _, votes), asked = _judge(monkeypatch, tmp_path, cc, [[host]], {})     # nobody needed: one clean reading
    assert votes is None and len(asked) == 1


def test_a_clean_layers_suggestion_does_not_trigger_extra_vision_calls(monkeypatch, tmp_path):
    cc = _load("cover_candidates")
    verdict = json.loads(_verdict(cc, [cc.crop_mod.HOST, SUMI]))
    verdict["clean_layers"] = {"pass": False, "reason": "构图层次可以更清楚"}
    asked = []
    monkeypatch.setattr(cc, "vision", lambda *args: (asked.append(args[1]), (json.dumps(verdict), False))[1])
    (answer, _, votes) = cc.judge({"needed_on_cover": [SUMI]}, "screenshot", "q", "cand.png", "frame.png", str(tmp_path))
    assert len(asked) == 1 and votes is None and cc.parse_verdict(answer)["clean_layers"]["pass"] is False


def test_the_chosen_covers_record_keeps_the_four_sets_and_names_who_had_no_picture(tmp_path):
    ctx = make_ctx(tmp_path / "task", remote=FakeRemote(), cpa=FakeCpa([]))
    roster = {"present": [SUMI, AWA], "mentioned": [NAN], "needed_on_cover": [SUMI, AWA], "source": "pack",
              "layers": [], "missing": [{"name": AWA, "why": "素材包里没有这个人"}], "required": [SUMI]}
    winner = {"verdict": {"people": {"present": [HOST, SUMI]}}, "guests_on_cover": [], "guest_assets_dropped": []}
    process: list[str] = []
    record = cover_record_guests(ctx, {"roster": roster, "participants": [HOST, SUMI, AWA]}, winner, process)
    assert record["present"] == [SUMI, AWA] and record["mentioned"] == [NAN] and record["actually_visible"] == [SUMI]
    assert record["needed_on_cover"] == [SUMI, AWA] and record["missing"] == [{"name": AWA, "why": "素材包里没有这个人"}]
    wanted = tmp_path / "task/knowledge/person-assets-wanted-2026-10-24.json"
    assert json.loads(wanted.read_text(encoding="utf-8"))["wanted"] == {AWA: {"why": "素材包里没有这个人", "clips": ["clip"]}}
    assert any(str(wanted) in line for line in process) and any("判官在成图上看得见 礼墨Sumi" in line for line in process)
    cover_record_guests(ctx, {"roster": roster, "participants": [HOST, SUMI, AWA]}, winner, [])   # a rerun adds nothing
    assert json.loads(wanted.read_text(encoding="utf-8"))["wanted"][AWA]["clips"] == ["clip"]


# ---- the stream's base frames ---------------------------------------------------------------------------------------------

FACE = '{"face": [800, 200, 1000, 420]}'


def _pick(pf, monkeypatch, tmp_path, answers, hashes, avoid, times="93.3,89.3,97.3"):
    monkeypatch.setattr(pf, "find_action", lambda cut, d, base, key: {"t": None})
    monkeypatch.setattr(pf, "extract", lambda cut, t, path: f"img-{t}")
    monkeypatch.setattr(pf, "face_hash", lambda path, box: hashes[int(Path(path).stem.split("-")[1])])
    replies = iter(answers)
    monkeypatch.setattr(pf, "ask", lambda base, key, image, question, **kw: next(replies))
    monkeypatch.setattr(pf, "frame_read_workers", lambda: 1)      # the replies are in the order of the questions: frames one by one
    monkeypatch.setenv("CPA_BASE_URL", "https://cpa.invalid/v1")
    monkeypatch.setenv("CPA_API_KEY", "test-only")
    (tmp_path / "avoid.json").write_text(json.dumps(avoid), encoding="utf-8")
    out = tmp_path / "out.json"
    pf.main(["pick_frame.py", "cut.mp4", str(tmp_path / "f"), str(out), times, str(tmp_path / "avoid.json")])
    return json.loads(out.read_text(encoding="utf-8"))


def test_a_frame_like_a_base_frame_of_this_streams_covers_is_passed_over(monkeypatch, tmp_path):
    pf = _load("pick_frame")
    same, other = "f" * 64, "0" * 64
    avoid = {"source": "src.flv", "offset_s": 100.0,
             "covers": [{"cid": "a", "source": "src.flv", "t_source": 500.0, "dhash": same}]}
    doc = _pick(pf, monkeypatch, tmp_path, ["CLEAN", FACE, "CLEAN", FACE, '{"person": []}'], [same, other], avoid)
    assert doc["chosen"] == 89.3 and doc["base"]["dhash"] == other and "a 的封面底帧脸一样" in doc["checked"][0]["repeat"]
    # the same moment of the same recording repeats whatever her face reads
    avoid["covers"][0].update(t_source=100.0 + 93.3 + 4, dhash=None)
    doc = _pick(pf, monkeypatch, tmp_path, ["CLEAN", FACE, "CLEAN", FACE, '{"person": []}'], [same, other], avoid,
                times="93.3,60.0")
    assert doc["chosen"] == 60.0 and "同一时刻（相差 4.0s）" in doc["checked"][0]["repeat"]
    # every frame repeats: the first of them is taken, and says so
    doc = _pick(pf, monkeypatch, tmp_path, ["CLEAN", FACE, "CLEAN", FACE, '{"person": []}'], [other, other],
                {**avoid, "covers": [{"cid": "a", "source": "x.flv", "t_source": 0.0, "dhash": other}]}, times="93.3,89.3")
    assert doc["chosen"] == 93.3 and doc["base"]["repeat_forced"] is True


def test_a_cut_pieced_together_is_compared_by_her_face_only(monkeypatch, tmp_path):
    pf = _load("pick_frame")
    avoid = {"source": "src.flv", "offset_s": None, "covers": [{"cid": "a", "source": "src.flv", "t_source": 193.3, "dhash": None}]}
    assert pf.repeat_of(93.3, None, avoid) is None
    assert pf.repeat_of(93.3, None, {**avoid, "offset_s": 100.0}).startswith("a 的封面底帧同一时刻")


def _sibling(ctx, cid, route, base_frame, date="2026-10-24"):
    path = ctx.clip_dir.parent / cid / "title/candidates.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"cover_route": {"method": "skill.candidates", "at": f"2026-10-24T0{len(cid)}:00:00Z",
                                                "recording_date": date, "chosen": {"route": route},
                                                "base_frame": base_frame}}), encoding="utf-8")


def test_the_stream_s_earlier_live_frame_covers_are_the_ones_avoided(tmp_path):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    seen = {"source": "src.flv", "t_source": 50.0, "dhash": "f" * 64}
    _sibling(ctx, "a", "screenshot", seen)
    _sibling(ctx, "bb", "ai_sticker", seen)                         # a generated picture shows no live frame
    _sibling(ctx, "ccc", "cutout", seen, date="2026-10-23")         # another stream
    _sibling(ctx, "dddd", "screenshot", None)                       # chosen before the frames were recorded
    avoid = step6_cover.base_avoid(ctx)
    assert avoid == {"source": "src.flv", "offset_s": 10.0, "covers": [dict(seen, cid="a")]}


def test_the_frames_are_looked_for_at_the_selections_peak_when_the_punchline_is_no_subtitle(tmp_path):
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    ctx.state.data["clip"]["peaks"] = [{"quote": "你们为什么有大招", "at_ms": 40_000}, {"quote": "我们是团队", "at_ms": 25_000},
                                       {"quote": "片外", "at_ms": 200_000}]
    peaks = step6_cover.clip_peaks(ctx, 70.0)
    assert peaks == [(30.0, "你们为什么有大招"), (15.0, "我们是团队")]
    cues = [{"text": "别的话", "start_s": 1.0, "end_s": 2.0}]
    assert step6_cover._cover_frame_time(cues, ["她喊", "我们是团队啊"], 70.0, peaks) == 15.0
    assert step6_cover._cover_frame_time(cues, ["她喊", "别的话"], 70.0, peaks) == 1.5     # the subtitle still comes first
    assert step6_cover._cover_frame_time(cues, ["她喊", "全新"], 70.0, ()) == 35.0


# ---- three equals' words --------------------------------------------------------------------------------------------------

def test_three_equals_words_use_global_140px_floor_without_wordy_override():
    table = layouts.load_table(step6_cover.cover_layout_table())
    by_id = {t["template_id"]: t for t in table["templates"]}
    bottom, top = by_id["collab-bodies-bottom"], by_id["collab-bodies-top"]
    assert table["punch_floor_px"] == 140
    assert "wordy_punch_floor_px" not in bottom
    assert "no_guest_lines" not in by_id["collab-portraits"]["applies"]
    assert "no_guest_lines" not in by_id["collab-stacked"]["applies"]
    assert layouts.punch_floor(table, bottom, {"wordy": True, "people_count": 3}) == 140
    assert layouts.punch_floor(table, bottom, {"wordy": True, "people_count": 2}) == 140
    assert layouts.punch_floor(table, bottom, {"wordy": False, "people_count": 3}) == 140
    assert layouts.punch_floor(table, top, {"wordy": True, "people_count": 3}) == 140
    assert table["short_punch_chars"] == 6 and table["short_punch_chars_people_min"] == 3


def test_every_channels_copy_of_the_template_table_says_the_same():
    assets = REPO / "assets"
    filename = "cover_layout_templates.json"
    canonical = (assets / "lidousha" / filename).read_bytes()
    copies = {assets / channel / filename for channel in ("huali", "sumi", "sumire", "_template")}
    copies.update(assets.glob(f"*/{filename}"))
    for manifest in (REPO / "profiles").glob("*/profile.json"):
        if manifest.parent.name == "_template":  # Its manifest points to a placeholder; the shipped asset is above.
            continue
        profile = load_channel_profile(REPO, manifest_path=manifest, environ={})
        copies.add(profile.asset_file("cover_layout_templates"))
    for copy in sorted(copies):
        assert copy.read_bytes() == canonical, f"{copy} differs from the lidousha cover layout table"


def test_a_cover_of_two_is_not_wordy(tmp_path, monkeypatch):
    monkeypatch.setattr(cover_guests, "roster", lambda *a, **k: {"needed_on_cover": [SUMI]})
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    assert _short_for_many(ctx, "t", ["她们俩", "九个字的笑点行啊啊"], [HOST, SUMI], []) is False
    assert ctx.adapters.cpa.calls == []


def test_three_equals_words_are_never_shortened_and_are_laid_out_wordy(tmp_path, monkeypatch):
    """11-24 298620, 1254550, 1064220 (the 11-29 diagnosis): the punchline written short for three equal faces lost
    who said it (「我没把自己变绿啊」 became 「安晚：绿豆沙」).  The layout adapts to the words: no call, `wordy`."""
    monkeypatch.setattr(cover_guests, "roster", lambda *a, **k: {"needed_on_cover": [SUMI, AWA]})
    ctx = make_ctx(tmp_path, remote=FakeRemote(), cpa=FakeCpa([]))
    lines, process = ["红黄蓝说成红黄绿", "我没把自己变绿啊"], []
    assert _short_for_many(ctx, "t", lines, [HOST, SUMI, AWA], process) is True
    assert ctx.adapters.cpa.calls == [] and lines == ["红黄蓝说成红黄绿", "我没把自己变绿啊"]
    assert "渲染拒绝时按构图容量回写" in process[-1] and "punch_floor_px" in process[-1]
    assert _short_for_many(ctx, "t", ["她们仨", "六个字笑点"], [HOST, SUMI, AWA], []) is False
    assert not (REPO / "assets/manual_lane/prompts/cover_short_many.md").exists()


# --——review of the gate ------------------------------------------------------------------------------------

def _rendered(cid, *vetoes):
    return {"id": cid, "route": cid, "status": "RENDERED", "score": {"status": "VETO", "vetoes": list(vetoes)}}


def test_the_fallback_never_waves_through_a_cover_without_a_guest_it_must_show():
    """When every candidate was vetoed, the fallback's look chose among those not vetoed on their material, and a cover
    the judge saw without one of the guests was among them (ROSTER_INCOMPLETE is not material): it went out as fit."""
    from src.autoslice.manual_lane import cover_redo

    rows = [_rendered("screenshot", f"{cover_guests.ROSTER_INCOMPLETE}:{AWA}"),
            _rendered("emote", "FINAL_TEXT_OVERLAPS_OBSERVED_FACE_OR_IDENTITY")]
    clean, rendered = cover_redo.fallback_pool(rows)
    assert clean == [] and len(rendered) == 2
    only = [_rendered("screenshot", f"{cover_guests.ROSTER_INCOMPLETE}:{AWA}"), _rendered("cutout", "CPA_VETO:identity", "X")]
    assert cover_redo.fallback_pool(only)[0] == []
    flag = cover_redo.material_flag(cover_redo.fewest_vetoes(only))       # step 10 sends nothing on the flag
    assert flag["axes"] == [f"{cover_guests.ROSTER_INCOMPLETE}:{AWA}"] and "漏了该上封面的嘉宾" in cover_redo.flag_line(flag)
    assert not cover_redo.is_material(f"{cover_guests.ROSTER_INCOMPLETE}:{AWA}")      # nor is it redone for that


def test_fallback_returns_face_and_font_rejections_to_the_shared_rewrite():
    from src.autoslice.manual_lane import step6_cover_round

    rows = [_rendered("screenshot", "FINAL_TEXT_OVERLAPS_OBSERVED_FACE_OR_IDENTITY"),
            _rendered("emote", "PUNCH_BELOW_120")]
    cv = SimpleNamespace(ctx=None, log=SimpleNamespace(rows=rows), calls=[], process=[])
    result = step6_cover_round.pick_cover(cv, ["封面字"], "标题", "主播")
    assert not result.ok and result.reason == "COVER_RENDER_FAILED_RC23"
    assert "FINAL_TEXT_OVERLAPS" in result.note and "PUNCH_BELOW_120" in result.note


def test_a_guest_with_a_picture_the_judge_does_not_see_is_recorded_on_the_cover(tmp_path):
    ctx = make_ctx(tmp_path / "task", remote=FakeRemote(), cpa=FakeCpa([]))
    roster = {"present": [SUMI, AWA], "mentioned": [], "needed_on_cover": [SUMI, AWA], "source": "pack",
              "layers": [], "missing": [], "required": [SUMI, AWA]}
    winner = {"verdict": {"people": {"present": [HOST, SUMI]}}, "guests_on_cover": [], "guest_assets_dropped": []}
    process: list[str] = []
    record = cover_record_guests(ctx, {"roster": roster, "participants": [HOST, SUMI, AWA]}, winner, process)
    assert record["not_visible"] == [AWA] and record["missing"] == []
    assert any(f"有图却在成图上看不见 {AWA}" in line for line in process)


def test_a_failed_reading_of_a_guests_face_is_no_picture_without_a_face(tmp_path):
    """A pack picture whose face the manifest does not carry is read on the media host; a call that gave no answer was
    taken for "her face is not in it" and the cover went out without her."""
    cc, pack = _load("cover_confirm"), _load("cover_pack_guests")
    def fail(n):
        raise OSError("HTTP Error 502")
    assert cc.confirm_found(fail, lambda a: a) is None
    try:
        cc.confirm_found(fail, lambda a: a, strict=True)
        raise AssertionError("a failed first call must raise")
    except OSError:
        pass
    answers = iter(["没有", None, None])
    def later_fail(n):
        if (got := next(answers)) is None:
            raise OSError("HTTP Error 502")
        return got, False
    try:     # nothing located once, the other readings got no answer: not the readings' word
        cc.confirm_found(later_fail, lambda a: None, strict=True)
        raise AssertionError("readings that failed must raise")
    except ValueError as exc:
        assert "502" in str(exc)
    from PIL import Image
    src = tmp_path / "g.png"
    Image.new("RGBA", (40, 40)).save(src)
    layer = {"name": AWA, "src": str(src), "sha256": "b" * 64, "fig": [0, 0, 40, 40], "face": None}
    def broken(*a):
        raise OSError("HTTP Error 502")
    kept, dropped = pack.faces([layer], str(tmp_path), broken)
    assert kept == [] and dropped[0]["code"] == pack.FACE_READ_FAILED == cover_guests.FACE_READ_FAILED
    row = {"guest_assets_dropped": dropped}
    assert cover_guests.unreadable([row]) == dropped and cover_guests.faceless(row) == []     # the cover stops on it


def test_the_days_record_of_pictures_to_fetch_is_read_by_status_until_the_pack_has_her(tmp_path, monkeypatch):
    ctx = make_ctx(tmp_path / "task", remote=FakeRemote(), cpa=FakeCpa([]))
    cover_guests.note_wanted(ctx, [{"name": AWA, "why": "素材包里没有这个人"}])
    monkeypatch.setattr(cover_guests, "MANIFEST", tmp_path / "absent.json")
    task = tmp_path / "task"
    assert cover_guests.wanted(task) == {AWA: {"why": "素材包里没有这个人", "dates": ["2026-10-24"], "clips": ["clip"]}}
    assert len(cover_guests.wanted_lines(task)) == 1 and AWA in cover_guests.wanted_lines(task)[0]
    manifest = tmp_path / "people.json"
    whole = {"id": "b", "kind": "body", "file": "2/b.webp", "sha256": "a" * 64, "alpha": True, "fig": [0, 0, 9, 9],
             "cut_edges": ["B"], "face": [1, 1, 5, 5], "source_url": "u"}
    manifest.write_text(json.dumps({"schema_version": cover_guests.SCHEMA, "media_root": {"env": "X"},
                                    "people": [{"name": AWA, "assets": [whole]}]}), encoding="utf-8")
    monkeypatch.setattr(cover_guests, "MANIFEST", manifest)
    assert cover_guests.wanted(task) == {}                                  # fetched since: off the list
    ctx.session["recording_date"] = ""
    try:
        cover_guests.note_wanted(ctx, [{"name": AWA, "why": "x"}])
        raise AssertionError("no recording date must raise")
    except ValueError:
        pass


def test_the_composition_is_planned_before_the_title_writer_and_frame():
    import inspect

    from src.autoslice.manual_lane import step6_title

    body = inspect.getsource(step6_title.step6_title_cover)
    assert body.index("cover_layout_feedback.prepare(") < body.index("pick_title(") < body.index("_pick_cover_frame(")
