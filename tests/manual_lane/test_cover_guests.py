"""The guests of a collaboration on the cover (70-cover-layout 「联动嘉宾」): the roster of one clip, the person asset pack, the
split screen, and each line by its speaker.

Owner, on a three-streamer collaboration whose covers showed only the host: 三人联动的封面只有主播时，最好能把别人加上;
11-02: 「两人地位同等，最好两个人同样大小」.  The host's own frame never shows guests who broadcast from their own rooms, so
the frame cannot be the only source of a guest."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fakes import SESSION, FakeCpa, FakeRemote, cover_verdict, fake_cover, make_ctx, srt
from PIL import Image, ImageDraw

from src.autoslice.manual_lane import cover_guests, step6_cover
from src.autoslice.manual_lane import layout as layout_mod
from src.autoslice.manual_lane import stage_impl as si
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane.lane_rules import rules
from src.autoslice.manual_lane.step6_cover import cover_layout_table

REPO = Path(__file__).resolve().parents[2]
COVER = {k: v for k, v in rules("cover").items() if not (k.startswith("_") or k.endswith("_source") or k == "source")}
FLOOR_PX = round(COVER["face_floor_frac"] * 1080)
FONT = Path(os.environ.get("LIDOUSHA_COVER_FONT") or Path.home() / ".local/share/fonts/lidousha/RuiZiZhenYan.ttf")
HOST, SUMI, AWA = "李豆沙", "礼墨Sumi", "安晚awa"
NAMES = [HOST, SUMI, AWA]


def _load(path: Path, name: str):
    sys.path.insert(0, str(si.REMOTE_TOOLS))          # the tool's sibling modules, as on the media host
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pack = _load(Path(si.REMOTE_TOOLS) / "cover_pack_guests.py", "tested_cover_pack_guests")
fetch = _load(REPO / "scripts/fetch_person_assets.py", "tested_fetch_person_assets")
# Skipped only where the private font or the skill is not on this machine.  The skill is the commit the deploy installs
# (config/title_skill_source.json, materialised by tests/title_skill_pin.py: si.COVER_RENDERER); one older than the split
# screen (no FRAME_SATURATION, no `at`) FAILS these tests: the media host renders with it.
needs_renderer = pytest.mark.skipif(not (FONT.is_file() and si.COVER_RENDERER.is_file()),
                                    reason="private cover font or skill renderer not present")


# ---- who says a line, who is part of the clip --------------------------------------------------------------------------

def _track(*cues):
    return [{"text": text, "speaker": speaker} for speaker, text in cues]


TRACK = _track((HOST, "我们是团队，我们不是敌人啊"), ("连线", "这个不是竞争模式吗"), ("连线", "原来不是对抗"), (HOST, "你们为什么有大招"))


def test_a_line_is_its_speakers_by_its_own_name_or_by_the_one_subtitle_line_it_stands_in():
    known = {2: AWA}                                           # guest_identity told line 2 apart, not line 3
    said = cover_guests.line_speakers(TRACK, known, ["我们是团队", "安晚：竞争模式？", "这个不是竞争模式吗", "原来不是对抗", "队友互坑"],
                                      NAMES, host_label=HOST)
    # named in the line; found in her line; a guest line not told apart is one of the guests (not guessed); a rewording
    assert said == [HOST, AWA, AWA, cover_guests.GUESTS, None]
    assert cover_guests.GUESTS == pack.GUESTS                  # the media host's tool reads the same word
    # the session's only guest is the guest of every guest line
    assert cover_guests.line_speakers(TRACK, {}, ["原来不是对抗"], [HOST, SUMI], host_label=HOST) == [SUMI]
    # the same words said by two people are nobody's
    twice = _track((HOST, "好耶"), ("连线", "好耶"))
    assert cover_guests.line_speakers(twice, {}, ["好耶"], [HOST, SUMI], host_label=HOST) == [None]


def test_guest_cover_quotes_use_the_saved_identity_and_omit_unattributable_lines():
    track = _track(("连线", "你说什么"), ("连线", "快下播了"), (HOST, "一起玩"), ("连线", "一起玩"))
    lines = ["连线：你说什么", "嘉宾：快下播了", "一起玩", "直播预告"]
    assert cover_guests.attributed_lines(track, {1: SUMI}, lines, NAMES, host_label=HOST) == ["礼墨：你说什么", "直播预告"]
    assert cover_guests.attributed_lines(track, {}, ["快下播了"], [HOST, AWA], host_label=HOST) == ["安晚：快下播了"]


def test_the_guests_of_a_clip_are_the_ones_heard_or_quoted_in_it():
    alone = _track((HOST, "我刚才说到哪了"), (HOST, "由菜的事"))               # after the call: only the host
    assert cover_guests.clip_guests(alone, {}, NAMES, [HOST, HOST], host_label=HOST) == []
    assert cover_guests.clip_guests(TRACK, {2: AWA, 3: AWA}, NAMES, [HOST, AWA], host_label=HOST) == [AWA]
    assert cover_guests.clip_guests(TRACK, {2: AWA}, NAMES, [HOST, None], host_label=HOST) == [SUMI, AWA]   # line 3 is someone's
    assert cover_guests.clip_guests(alone, {}, NAMES, [HOST, SUMI], host_label=HOST) == [SUMI]            # quoted on the cover


# ---- the pack ------------------------------------------------------------------------------------------------------

def _asset(**changes):
    base = {"id": "psplive-body", "kind": "body", "file": "1/psplive-body.webp", "sha256": "a" * 64, "alpha": True, "size": [1500, 1000],
            "fig": [300, 100, 1200, 1000], "cut_edges": ["B"], "face": [700, 350, 860, 480], "source_url": "https://example.invalid/b"}
    return {**base, **changes}


def test_the_cover_takes_the_first_whole_transparent_picture_a_measured_one_first_and_says_why_when_there_is_none():
    avatar = _asset(id="psplive-avatar", kind="avatar", cut_edges=["L", "R", "B"])      # her hair is cut by the picture's sides
    photo = _asset(id="bilibili-face", kind="face", alpha=False, fig=None, cut_edges=None)
    layer = cover_guests.cover_layer({"name": SUMI, "assets": [avatar, photo, _asset()]}, "/pack")
    assert isinstance(layer, dict)
    assert (layer["asset_id"], layer["src"], layer["sha256"], layer["name"]) == ("psplive-body", "/pack/1/psplive-body.webp", "a" * 64, SUMI)
    portrait = cover_guests.cover_layer({"name": SUMI, "assets": [avatar, photo]}, "/pack")
    assert isinstance(portrait, dict) and portrait["asset_id"] == "psplive-avatar" and portrait["portrait_only"]
    assert "没有" in cover_guests.cover_layer({"name": SUMI, "assets": []}, "/pack")
    # a picture the manifest has no face for (a colleague just added, a picture the official site changed) still stands
    # on the cover: her face is read on the media host (it used to leave her out until someone measured it by hand)
    unmeasured = cover_guests.cover_layer({"name": SUMI, "assets": [_asset(face=None)]}, "/pack")
    assert isinstance(unmeasured, dict) and unmeasured["face"] is None
    measured = cover_guests.cover_layer({"name": SUMI, "assets": [_asset(id="new", face=None), _asset()]}, "/pack")
    assert measured["asset_id"] == "psplive-body" and measured["face"] == [700, 350, 860, 480]


def test_pack_pictures_rotate_by_recorded_use_without_exempting_unreadable_assets():
    first = _asset(id="first")
    second = _asset(id="second", file="1/second.webp", sha256="b" * 64)
    person = {"name": SUMI, "assets": [first, second]}
    assert cover_guests.cover_layer(person, "/pack", ["first"])["asset_id"] == "second"
    assert cover_guests.cover_layer(person, "/pack", ["first", "second"])["asset_id"] == "first"
    picked = cover_guests.cover_layer(person, "/pack", ["first"])
    _, dropped = pack.usable([picked], lambda path: (_ for _ in ()).throw(FileNotFoundError(2, "missing", path)))
    assert dropped[0]["code"] == cover_guests.UNREADABLE and dropped[0]["name"] == SUMI


def test_collage_records_the_used_portrait_and_stops_when_that_file_cannot_be_read(tmp_path, monkeypatch):
    body = tmp_path / "body.png"
    avatar = tmp_path / "avatar.png"
    body_sha = _person(body, (20, 20, 80), (700, 350, 860, 480))
    avatar_sha = _person(avatar, (80, 20, 20), (700, 350, 860, 480))
    def asset(name, path, digest, kind):
        return {"name": name, "asset_id": kind, "kind": kind, "src": str(path), "sha256": digest,
                "fig": [300, 100, 1200, 1000], "face": [700, 350, 860, 480],
                "face_from": "manifest", "source_url": "https://example.invalid/x"}
    guest = asset(SUMI, body, body_sha, "body")
    guest.update(portrait_options=[asset(SUMI, avatar, avatar_sha, "face")], recent_asset_ids=["body"])
    other = asset(AWA, body, body_sha, "body")
    other.update(portrait_options=[], recent_asset_ids=[])
    fake_faces = {HOST: [600, 600, 900, 900], SUMI: [50, 600, 250, 800], AWA: [1400, 600, 1600, 800]}
    monkeypatch.setattr(pack.collab_layouts, "build", lambda run, route, host, family, blur:
                        (str(tmp_path / "composite.png"), fake_faces, [SUMI, HOST, AWA]))
    failures = []
    run = SimpleNamespace(pack=[guest, other], pack_sha=lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest(),
        pack_read_face=lambda *args: None, pack_dropped=[], people_used={}, portrait_skipped={}, people_faces={}, grounds={},
        host_name=HOST, host_side="right", sides={}, plans={}, speakers=[], lines=[{"text": "测试"}],
        column=SimpleNamespace(text=lambda *args: {"layout": "top", "lines": [{"text": "测试"}]}), specs=[],
        out=str(tmp_path), fail=lambda route, reason: failures.append(reason))
    pack.collage(run, "screenshot", {"kind": "frame"}, "note", None, None, "portraits")
    row = {}
    pack.row_facts(run, "screenshot", row)
    assert row["guests_on_cover"][0]["asset_id"] == "face"
    assert row["guests_on_cover"][0]["sha256"] == avatar_sha
    avatar.unlink()                                  # fixture made for this test only
    pack.collage(run, "screenshot", {"kind": "frame"}, "note", None, None, "portraits")
    assert failures == ["GUESTS_DO_NOT_FIT:PORTRAIT_UNUSABLE"]
    assert cover_guests.unreadable([{"guest_assets_dropped": run.pack_dropped}])[0]["code"] == cover_guests.UNREADABLE


def test_a_pack_picture_without_a_measured_face_is_read_inside_her_figure_and_dropped_by_name_when_not_found(tmp_path):
    src = tmp_path / "new.png"
    _person(src, (60, 40, 40), (700, 350, 860, 480))
    asked = []

    def read(flat, name, box):
        asked.append((name, box))
        with Image.open(flat) as im:                       # laid on a light ground: no transparent pixel is sent
            assert im.mode == "RGB" and im.getpixel((5, 5)) == (245, 245, 245) and im.getpixel((780, 400)) == (250, 230, 220)
        return [700, 350, 860, 480]

    layer = {"name": SUMI, "src": str(src), "sha256": "b" * 64, "fig": [300, 100, 1200, 1000], "face": None}
    kept, dropped = pack.faces([layer, dict(layer, face=[1, 2, 3, 4], name=AWA)], str(tmp_path), read)
    assert [(k["name"], k["face"], k["face_from"]) for k in kept] == [(SUMI, [700, 350, 860, 480], "看图"), (AWA, [1, 2, 3, 4], "manifest")]
    assert asked == [("locate-pack-" + "b" * 16, [300, 100, 1200, 1000])] and dropped == []
    _, dropped = pack.faces([layer], str(tmp_path), lambda *a: None)
    assert [d["name"] for d in dropped] == [SUMI] and "没在素材包的图里找到她的脸" in dropped[0]["why"]


def _clip(tmp_path, cues, identity=None):
    (tmp_path / "subs").mkdir()
    (tmp_path / "speaker").mkdir()
    blocks = [f"{i}\n00:00:{i:02d},000 --> 00:00:{i:02d},900\n" for i in range(1, len(cues) + 1)]
    (tmp_path / "subs/final.srt").write_text("\n".join(b + text + "\n" for b, (_, text) in zip(blocks, cues, strict=True)), encoding="utf-8")
    (tmp_path / "speaker/speaker.srt").write_text(
        "\n".join(b + f"[{speaker}] {text}\n" for b, (speaker, text) in zip(blocks, cues, strict=True)), encoding="utf-8")
    if identity is not None:
        (tmp_path / "title").mkdir()
        (tmp_path / "title/guest_identity.json").write_text(json.dumps({"lines": identity}), encoding="utf-8")
    return SimpleNamespace(clip_dir=tmp_path)


CUES = [(HOST, "我们是团队，我们不是敌人啊"), ("连线", "这个不是竞争模式吗"), (HOST, "你们为什么有大招")]


def _manifest(tmp_path, monkeypatch, people):
    path = tmp_path / "person_assets.json"
    path.write_text(json.dumps({"schema_version": cover_guests.SCHEMA, "people": people,
                                "media_root": {"env": "AUTOSLICE_PEOPLE_DIR"}}), encoding="utf-8")
    monkeypatch.setattr(cover_guests, "MANIFEST", path)
    monkeypatch.setenv("AUTOSLICE_PEOPLE_DIR", "/media/people")


def test_the_pack_pictures_are_looked_for_in_the_lanes_own_shared_assets(monkeypatch):
    """Until 11-25 the manifest named a directory under the root-owned deploy base, which the lane's user can neither
    create nor read, so every collaboration cover went out with the host alone.  The pictures sit with the
    lane's other shared assets (intro copies, cover font) under <work_root>/assets; AUTOSLICE_PEOPLE_DIR still overrides."""
    monkeypatch.delenv("AUTOSLICE_PEOPLE_DIR", raising=False)
    lane = layout_mod.layout()
    assert cover_guests.media_root(cover_guests.load_manifest()) == f"{lane.work_root}/assets/people" == lane.people_dir
    assert not lane.people_dir.startswith(lane.autoslice_base)
    monkeypatch.setenv("AUTOSLICE_PEOPLE_DIR", "/elsewhere/people")
    assert cover_guests.media_root(cover_guests.load_manifest()) == "/elsewhere/people"


def test_guests_who_are_not_in_the_frame_come_from_the_pack_and_one_without_a_picture_is_named(tmp_path, monkeypatch):
    _manifest(tmp_path, monkeypatch, [{"name": SUMI, "assets": [_asset()]}])
    ctx = _clip(tmp_path, CUES)
    made = cover_guests.roster(ctx, [HOST, SUMI, "团外的人"], {"guest": []}, ["我们是团队", "竞争模式吗"])
    assert made["source"] == "pack" and made["required"] == [SUMI] and made["needed_on_cover"] == [SUMI, "团外的人"]
    assert [layer["name"] for layer in made["layers"]] == [SUMI] and made["layers"][0]["src"] == "/media/people/1/psplive-body.webp"
    assert made["missing"] == [{"name": "团外的人", "why": "素材包里没有这个人"}]
    assert "缺团外的人的素材" in made["line"] and "不上封面" in made["line"] and SUMI in made["line"]
    assert made["line_speakers"] == [HOST, cover_guests.GUESTS]   # two guests, the guest line not told apart: one of them


def test_a_repository_without_a_pack_says_so_for_every_guest(tmp_path, monkeypatch):
    monkeypatch.setattr(cover_guests, "MANIFEST", tmp_path / "absent.json")
    made = cover_guests.roster(_clip(tmp_path, CUES), [HOST, SUMI], {"guest": []}, ["我们是团队"])
    assert made["layers"] == [] and made["required"] == [] and made["source"] == "none"
    assert made["missing"] == [{"name": SUMI, "why": "这个仓库没有人物素材包清单"}] and "照没有素材包时的做法" in made["line"]


def test_guests_her_own_frame_shows_are_taken_from_the_frame_as_before(tmp_path, monkeypatch):
    _manifest(tmp_path, monkeypatch, [{"name": SUMI, "assets": [_asset()]}, {"name": AWA, "assets": [_asset(file="2/b.webp")]}])
    ctx = _clip(tmp_path, CUES)
    both = cover_guests.roster(ctx, NAMES, {"guest": [[0, 0, 500, 900], [600, 0, 1100, 900]]}, ["我们是团队"])
    assert both["source"] == "frame" and both["layers"] == [] and both["required"] == [SUMI, AWA]
    # review: a frame short of one of them waived both (required []), and nothing was recorded; which of the
    # two the frame shows nobody knows, so the pack's pictures stand for both, and the tool is given no frame guest
    one = cover_guests.roster(ctx, NAMES, {"guest": [[0, 0, 500, 900]]}, ["我们是团队"])
    assert one["source"] == "pack" and one["required"] == [SUMI, AWA] and "分不清缺谁" in one["line"]
    lane = make_ctx(tmp_path / "task", remote=FakeRemote(), cpa=FakeCpa([]))
    (lane.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (lane.clip_dir / "subs/final.srt").write_text(srt(2), encoding="utf-8")
    job = step6_cover._cover_job(lane, ["我们是团队"], {"roster": one, "participants": NAMES},
                        {"person": [[1200, 0, 1700, 1080]], "guest": [[0, 0, 500, 900]]}, "t", NAMES, "她", ["screenshot"])
    assert job["guest_box"] is None and job["guest_boxes"] == [] and [g["name"] for g in job["guest_assets"]] == [SUMI, AWA]
    assert job["source_guest_boxes"] == [[0, 0, 500, 900]]  # still needed to keep their pixels out of the host panel


def test_a_clip_where_only_the_host_speaks_adds_nobody(tmp_path):
    ctx = _clip(tmp_path, [(HOST, "她们挂了电话"), (HOST, "我一个人说")])
    made = cover_guests.roster(ctx, NAMES, {"guest": []}, ["一个人的电影", "那很好了"])
    assert made["needed_on_cover"] == [] and made["layers"] == [] and made["required"] == [] and "不加嘉宾" in made["line"]
    assert made["present"] == [SUMI, AWA]                       # in the call, not on this cover
    assert cover_guests.roster(ctx, [HOST], {"guest": []}, ["一个人的电影"])["line"] == ""       # no collaboration: nothing to say


# ---- eligibility ---------------------------------------------------------------------------------------------------------

def _row(present, on_cover=(), **extra):
    verdict = cover_verdict(people=NAMES)
    verdict["people"]["expected"], verdict["people"]["present"] = NAMES, list(present)
    return {"id": "screenshot", "route": "screenshot", "status": "RENDERED", "verdict": verdict, "punch_font_size": 180,
            "face_measured": [100, 500, 400, 800], "render": {"measured_lines": []},
            "guests_on_cover": [{"name": name} for name in on_cover], **extra}


def test_a_candidate_without_a_guest_the_cover_can_show_is_not_eligible():
    """现在缺人只少 3 分 -> 名单里的人没到齐不算合格: the host-only screenshot used to win the free stage with P1."""
    plan = {"participants": NAMES, "recent": {}, "peers": {"peers": False, "names": NAMES}, "roster": {"required": [SUMI, AWA]}}
    rows, eligible = si._scored_rows([_row([HOST])], plan)
    assert eligible == [] and "ROSTER_INCOMPLETE:礼墨Sumi、安晚awa" in rows[0]["score"]["vetoes"]
    # the tool's word that it put the pack's guests there is not enough: the judge has to see them on the picture
    faces = {"guest_faces_measured": [[500, 500, 800, 800], [1000, 500, 1300, 800]], "expected_guest_count": 2}
    rows, eligible = si._scored_rows([_row([HOST], on_cover=[SUMI, AWA], **faces)], plan)
    assert eligible == [] and "ROSTER_INCOMPLETE:礼墨Sumi、安晚awa" in rows[0]["score"]["vetoes"]
    rows, eligible = si._scored_rows([_row(NAMES, on_cover=[SUMI, AWA], **faces)], plan)
    assert eligible == ["screenshot"]
    # a guest whose pack picture shows no face anybody found cannot be shown and is not asked for
    lost = [{"name": AWA, "code": cover_guests.FACE_UNREAD, "src": "/media/people/2/psplive-body.webp", "why": "没找到脸"}]
    one = {"guest_faces_measured": [[500, 500, 800, 800]], "expected_guest_count": 1}
    rows, eligible = si._scored_rows([_row([HOST, SUMI], on_cover=[SUMI], guest_assets_dropped=lost, **one)], plan)
    assert eligible == ["screenshot"]
    # 11-24 784080: a picture the media host could not read used to exempt her in the same way, and the host-only
    # screenshot won with P1; such a picture no longer exempts anybody (and stops the cover before this, _render_cover)
    gone = [{"name": AWA, "code": cover_guests.UNREADABLE, "src": "/media/people/2/psplive-body.webp", "why": "读不到"}]
    rows, eligible = si._scored_rows([_row([HOST, SUMI], on_cover=[SUMI], guest_assets_dropped=gone, **one)], plan)
    assert eligible == [] and "ROSTER_INCOMPLETE:安晚awa" in rows[0]["score"]["vetoes"]
    # nobody to ask for (no picture of anyone): the cover is judged as before
    rows, eligible = si._scored_rows([_row([HOST])], {**plan, "roster": {"required": []}})
    assert eligible == ["screenshot"] and rows[0]["score"]["P"] == 1


def test_pack_guests_are_held_to_the_same_face_height_as_the_host():
    plan = {"peers": {"peers": True, "names": NAMES}}
    row = {"verdict": {"people": {"present": [HOST]}}, "face_measured": [100, 500, 400, 800], "expected_guest_count": 2,
           "guests_on_cover": [{"name": SUMI}, {"name": AWA}], "guest_faces_measured": [[500, 500, 800, 800], [1000, 500, 1300, 800]]}
    assert si.peer_face_vetoes(row, plan) == []
    row["guest_faces_measured"][1] = [1000, 500, 1200, 700]
    assert set(si.peer_face_vetoes(row, plan)) == {"GUEST_FACE_BELOW_25_PERCENT", "PEER_FACE_SIZE_UNEQUAL"}


def test_only_foreground_routes_follow_the_free_stage():
    assert si.cover_stages({"peers": {"peers": True}}) == [["screenshot", "emote"], ["cutout"]]
    assert si.cover_stages({"peers": {"peers": False}}) == [["screenshot", "emote"], ["ai_sticker"]]


def _render_with_dropped(tmp_path, monkeypatch, dropped):
    rows = [("screenshot", cover_verdict(face=(1380, 470, 1600, 650))), ("cutout", cover_verdict())]

    def script(name, body, remote):
        if name.startswith("s6-cover-job"):
            fake_cover(remote, ctx.remote_dir, rows=rows, body=body,
                       extra={route: {"guest_assets_dropped": dropped} for route in ("screenshot", "cutout")})
        return RemoteResult(0, "", "")

    remote = FakeRemote(on_script=script)
    ctx = make_ctx(tmp_path, remote=remote, cpa=FakeCpa([]), session=dict(SESSION, participants=[[n] for n in NAMES]))
    (ctx.clip_dir / "subs").mkdir(parents=True, exist_ok=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(5), encoding="utf-8")
    layers = [{"name": SUMI}, {"name": AWA}]
    monkeypatch.setattr(cover_guests, "roster", lambda *a, **k: {
        "present": [SUMI, AWA], "mentioned": [], "needed_on_cover": [SUMI, AWA], "source": "pack", "layers": layers,
        "missing": [], "required": [SUMI, AWA], "line_speakers": [None], "line": "联动嘉宾：源画面里没有别的主播"})
    plan = {**si.cover_plan(ctx, ["她破防了"], {"quotes": []}, NAMES), "brief": {"scene_needed": True}}
    made = si._render_cover(ctx, [], ["她破防了"], frame_t=1, plan=plan, boxes={"person": [[700, 200, 1100, 900]], "guest": []},
                            names=NAMES)
    return made, [name for name, _ in remote.scripts if name.startswith("s6-cover-job")]


def test_the_paid_route_is_settled_on_the_pack_pictures_the_free_stage_found_a_face_in(tmp_path, monkeypatch):
    """The roster is read from the repository's manifest; whether a face is found in the pictures is known only once
    the free stage ran on the media host.  None was: the scene the story needs is the one generated picture, as before."""
    lost = [{"name": n, "code": cover_guests.FACE_UNREAD, "src": f"/media/people/{n}.webp", "why": "没找到脸"} for n in (SUMI, AWA)]
    made, jobs = _render_with_dropped(tmp_path, monkeypatch, lost)
    assert jobs == ["s6-cover-job-screenshot", "s6-cover-job-cutout"]


def test_a_listed_picture_the_media_host_cannot_read_stops_the_cover_with_her_name_and_path(tmp_path, monkeypatch):
    """11-24 784080: both guests' pictures were listed and the media host could not read them; the cover went out with
    the host alone.  Now no cover is made (and nothing is paid for) until the pictures are there."""
    gone = [{"name": AWA, "code": cover_guests.UNREADABLE, "src": "/media/people/2/psplive-body.webp",
             "why": "素材包的图在这台主机上读不到（No such file or directory：/media/people/2/psplive-body.webp）"}]
    made, jobs = _render_with_dropped(tmp_path, monkeypatch, gone)
    assert not made.ok and made.reason == cover_guests.UNREADABLE and jobs == ["s6-cover-job-screenshot"]
    assert AWA in made.note and "/media/people/2/psplive-body.webp" in made.note
    assert any("GUEST_ASSET_UNREADABLE" in line and "不退回只放主播" in line for line in made.process)


def test_equals_from_the_pack_take_turns_at_the_sides_like_equals_in_the_frame():
    plan = {"peers": {"peers": True}, "rotation": {"previous_host_side": "right"}}
    assert si.cover_host_side(plan, {"person": [[1200, 0, 1700, 1080]], "guest": []})[0] == "right"     # alone in the frame: as the frame
    assert si.cover_host_side({**plan, "roster": {"layers": [{"name": SUMI}]}}, {"person": [[1200, 0, 1700, 1080]], "guest": []})[0] == "left"


# ---- the split screen (numbers) -------------------------------------------------------------------------------------------

def _guest(name, face=(700, 350, 860, 480), fig=(300, 100, 1200, 1000)):
    return {"name": name, "kind": "layer", "cut_bottom": True, "face": list(face), "fig": list(fig), "src": "x", "cutout": "alpha"}


FRAME_HOST = {"name": HOST, "kind": "frame", "face": [800, 480, 1160, 690]}      # a talk frame: her face in the middle, 210 px high


def test_the_row_puts_each_speaker_where_her_line_can_stand_and_otherwise_the_hosts_side():
    # three people: the punchline is too wide for a side panel inside the feed-safe zone (260-1660), so its speaker
    # stands in the middle; line 1's speaker stands left
    assert pack.line_up(HOST, [SUMI, AWA], [HOST, AWA], "right")[0] == [HOST, AWA, SUMI]
    assert pack.line_up(HOST, [SUMI, AWA], [AWA, HOST], "left")[0] == [AWA, HOST, SUMI]
    assert pack.line_up(HOST, [SUMI, AWA], [None, HOST], "right")[0] == [SUMI, HOST, AWA]
    assert pack.line_up(HOST, [SUMI, AWA], [SUMI, None], "right")[0] == [SUMI, AWA, HOST]
    # the punchline is one of the guests', not told apart: both guests left of the middle, the host right
    assert pack.line_up(HOST, [SUMI, AWA], [HOST, pack.GUESTS], "left")[0] == [SUMI, AWA, HOST]
    assert pack.line_up(HOST, [SUMI, AWA], [None, None], "left")[0] == [HOST, SUMI, AWA]     # nobody known: the side stands
    # two people: line 1's speaker left, the punchline's right
    assert pack.line_up(HOST, [SUMI], [SUMI, HOST], "left")[0] == [SUMI, HOST]
    assert pack.line_up(HOST, [SUMI], [HOST, HOST], "left")[0] == [HOST, SUMI]
    assert pack.line_up(HOST, [SUMI], [], "right")[0] == [SUMI, HOST]


def test_each_line_gets_the_x_of_its_speakers_face():
    faces = {HOST: [100, 500, 500, 800], AWA: [1400, 500, 1800, 800]}
    lines = pack.anchor([{"text": "我们是团队"}, {"text": "竞争模式？"}, {"text": "旁白"}], [HOST, AWA, None], faces, HOST)
    assert lines == [{"text": "我们是团队", "at": 300}, {"text": "竞争模式？", "at": 1600}, {"text": "旁白"}]
    assert pack.anchor([{"text": "a"}], [SUMI], faces, HOST) == [{"text": "a"}]          # her speaker is not on the cover
    # one of the guests, not told apart: over both guests when they stand together, else over nobody
    together = {SUMI: [100, 500, 500, 800], AWA: [740, 500, 1140, 800], HOST: [1380, 500, 1780, 800]}
    assert pack.anchor([{"text": "b"}], [pack.GUESTS], together, HOST) == [{"text": "b", "at": 620}]
    apart = {SUMI: [100, 500, 500, 800], HOST: [740, 500, 1140, 800], AWA: [1380, 500, 1780, 800]}
    assert pack.anchor([{"text": "b"}], [pack.GUESTS], apart, HOST) == [{"text": "b"}]


def test_a_pack_picture_that_is_missing_or_changed_on_the_host_is_dropped_by_name(tmp_path):
    good, changed = tmp_path / "good.png", tmp_path / "changed.png"
    good.write_bytes(b"good")
    changed.write_bytes(b"other bytes")

    def sha(path):
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()

    assets = [{"name": SUMI, "src": str(good), "sha256": hashlib.sha256(b"good").hexdigest()},
              {"name": AWA, "src": str(changed), "sha256": hashlib.sha256(b"manifest bytes").hexdigest()},
              {"name": "南町Nightin", "src": str(tmp_path / "absent.png"), "sha256": "0" * 64}]
    kept, dropped = pack.usable(assets, sha)
    assert [k["name"] for k in kept] == [SUMI] and kept[0]["cutout"] == "alpha"
    assert [d["name"] for d in dropped] == [AWA, "南町Nightin"] and "sha256" in dropped[0]["why"] and "读不到" in dropped[1]["why"]
    assert {d["code"] for d in dropped} == {pack.UNREADABLE} and dropped[1]["src"] == str(tmp_path / "absent.png")
    assert pack.usable(None, sha) == ([], [])


# ---- the split screen (pictures) -------------------------------------------------------------------------------------------

def _person(path: Path, colour, face, fig=(300, 100, 1200, 1000), size=(1500, 1000)):
    """A transparent picture with one figure (a block) whose face is a lighter block."""
    im = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    draw.rectangle((fig[0], fig[1], fig[2] - 1, fig[3] - 1), fill=(*colour, 255))
    draw.rectangle((face[0], face[1], face[2] - 1, face[3] - 1), fill=(250, 230, 220, 255))
    im.save(path)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_a_frame_with_a_detected_other_person_cannot_be_reused_as_the_host_panel(tmp_path):
    cc = _load(si.COVER_CANDIDATES_TOOL, "pack_contamination_candidates")
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"blur": []}), encoding="utf-8")
    failed = []
    run = SimpleNamespace(job={"screenshot_spec": str(spec), "source_person_boxes": [[700, 0, 1400, 1080]],
                               "source_guest_boxes": [[415, 506, 1017, 1080]], "source_guest_boxes_unknown": False},
                          frame="unused.png", pack=[{"name": SUMI}], head=lambda: ([800, 321, 1200, 608], 4),
                          fail=lambda route, reason: failed.append((route, reason)))
    cc.Run.screenshot(run)
    assert failed == [("screenshot", "PACK_FRAME_CONTAINS_OTHER_PERSON")]
    # A newly selected frame has to be inspected itself; the previous frame's empty boxes are not evidence for it.
    failed.clear()
    run.job.update(source_guest_boxes=[], source_guest_boxes_unknown=True)
    cc.Run.screenshot(run)
    assert failed == [("screenshot", "PACK_FRAME_GUESTS_UNCHECKED")]


@pytest.mark.parametrize(("name", "asset_id"), [(SUMI, "avatar-2"), (AWA, "new-portrait")])
def test_recent_guest_asset_ids_are_read_from_the_actual_sibling_cover_record(tmp_path, monkeypatch, name, asset_id):
    record = tmp_path / "earlier" / "title" / "candidates.json"
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"cover_route": {
        "method": "skill.candidates", "at": "2026-11-24T01:00:00Z",
        "chosen": {"route": "screenshot", "template_id": "collab-pair"},
        "guests": {"on_cover": [{"name": name, "asset_id": asset_id}]},
    }}), encoding="utf-8")
    monkeypatch.setattr(step6_cover, "_other_live", lambda *_: [record])
    covers = step6_cover._lane_covers(SimpleNamespace(clip_dir=tmp_path / "current"))
    assert covers[0]["guest_assets"] == {name: asset_id}


def test_a_recent_cover_record_that_cannot_be_read_stops_instead_of_dropping_out_of_the_repeat_check(tmp_path, monkeypatch):
    """an unreadable sibling candidates.json was skipped, so its cover could be repeated unseen."""
    from src.autoslice.manual_lane.input_guard import InputUnreadable

    record = tmp_path / "earlier" / "title" / "candidates.json"
    record.parent.mkdir(parents=True)
    record.write_text('{"cover_route": {"method": "skill.cand', encoding="utf-8")
    monkeypatch.setattr(step6_cover, "_other_live", lambda *_: [record])
    with pytest.raises(InputUnreadable, match="近期封面记录"):
        step6_cover._lane_covers(SimpleNamespace(clip_dir=tmp_path / "current"))
    gone = tmp_path / "removed" / "title" / "candidates.json"       # deleted between the listing and the read
    monkeypatch.setattr(step6_cover, "_other_live", lambda *_: [gone])
    assert step6_cover._lane_covers(SimpleNamespace(clip_dir=tmp_path / "current")) == []


def test_unattributed_lines_are_not_assumed_to_belong_to_the_host():
    compose = _load(Path(si.REMOTE_TOOLS) / "cover_compose.py", "unattributed_cover_compose")
    run = SimpleNamespace(pack=[{"name": SUMI}], guest_boxes=[], job={}, lines=[{"text": "一句话"}],
                          column=SimpleNamespace(rows=[]), host_name=HOST, speakers=[None])
    assert compose.facts(run, "screenshot")["guest_line"] is True
    run.speakers = []
    assert compose.facts(run, "screenshot")["guest_line"] is True
    run.speakers = [HOST]
    assert compose.facts(run, "screenshot")["guest_line"] is False


@needs_renderer
@pytest.mark.parametrize("template_id,composition", [
    ("collab-bodies-bottom", "collab_bodies"), ("collab-portraits", "collab_portraits"),
    ("collab-stacked", "collab_stacked"), ("collab-bodies-top", "collab_bodies"),
    ("panels-top", "split_panels"), ("panels-bottom", "split_panels"), ("panels-diagonal", "split_panels"),
])
def test_free_collaboration_templates_reach_the_real_renderer(tmp_path, template_id, composition):
    cc = _load(si.COVER_CANDIDATES_TOOL, "collab_candidates_" + template_id.replace("-", "_"))
    frame = tmp_path / "frame.png"
    Image.new("RGB", (1920, 1080), (38, 75, 120)).save(frame)
    game = template_id in ("collab-portraits", "collab-stacked")
    face = [1550, 750, 1730, 918] if game else [810, 600, 1110, 900] if template_id == "panels-top" else [810, 340, 1110, 640]
    if template_id == "collab-bodies-bottom":
        face = [810, 140, 1110, 440]
    guests = []
    for index, name in enumerate((SUMI, AWA)):
        body = tmp_path / f"{index}-body.png"
        sha = _person(body, (80 + index * 80, 50, 80), (700, 350, 860, 480))
        guests.append({"name": name, "asset_id": "body", "kind": "body", "src": str(body), "sha256": sha,
                       "fig": [300, 100, 1200, 1000], "face": [700, 350, 860, 480], "source_url": "https://example.invalid/x"})
    table = json.loads(cover_layout_table().read_text(encoding="utf-8"))
    table["templates"] = [t for t in table["templates"] if t["template_id"] == template_id]
    table_path = tmp_path / "layout.json"
    table_path.write_text(json.dumps(table), encoding="utf-8")
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps({"frame": str(frame), "blur": []}), encoding="utf-8")
    job = {"frame": str(frame), "screenshot_spec": str(spec_path), "out": str(tmp_path / "out"),
           "lines": ["我们是团队", "真的很好笑"], "font": str(FONT), "styles": str(si.COVER_STYLES),
           "renderer": str(si.COVER_RENDERER), "redraw": str(si.COVER_REDRAW), "repo": str(REPO), "rules": COVER,
           "host_box": [300, 0, 1600, 1080], "guest_box": None, "guest_boxes": [],
           "source_person_boxes": [[300, 0, 1600, 1080]], "source_guest_boxes": [], "source_guest_boxes_unknown": False,
           "routes": ["screenshot"], "brief": {}, "emote": None, "fans_emote": None, "judge_model": "test-judge",
           "content_sha256": hashlib.sha256(b"collab").hexdigest(), "peers": True, "peer_names": NAMES,
           "host_side": "right", "identity": "熊猫耳", "judge_question": "{route}（{route_note}）",
           "column_rows": [], "layouts": str(table_path), "guest_assets": guests, "host_name": HOST,
           "line_speakers": [HOST, HOST], "needed_on_cover": [SUMI, AWA]}
    if game:
        job["source_person_boxes"] = [[1430, 560, 1860, 1080]]
    def vision(job_, name, question, images, out_dir):
        if name.startswith("locate-screenshot-head"):
            return json.dumps({"host_face": face, "host_head_top": 600 if game else 100, "game_screen": game}), False
        return json.dumps(cover_verdict(people=NAMES), ensure_ascii=False), False
    cc.vision = vision
    job_path = tmp_path / "job.json"
    job_path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    assert cc.main(["cover_candidates.py", str(job_path)]) == 0
    row = json.loads((tmp_path / "out/result.json").read_text(encoding="utf-8"))["rows"][0]
    assert row["status"] == "RENDERED" and row["render"]["composition"] == composition
    assert row["pixel_audit"]["status"] == "PASS" and (tmp_path / "out/screenshot.title-mask.png").is_file()
    assert {g["name"] for g in row["guests_on_cover"]} == {SUMI, AWA}
    assert row["punch_font_size"] >= 120
    assert Image.open(row["image"]).size == (1920, 1080)
    if composition == "split_panels":     # everyone the same size, every face at least the 25 % line (§6 同等地位同大)
        heights = {g["face"][3] - g["face"][1] for g in row["guests_on_cover"]} | {row["face_measured"][3] - row["face_measured"][1]}
        assert max(heights) - min(heights) <= 2 and min(heights) >= FLOOR_PX, heights


def test_a_collaboration_cover_is_ranked_by_its_smallest_face():
    """U608 行政 (1627860): the host's face 310 px over the game screen, the two round portraits 196 px; the
    cover's people are equals (§6 「联动带上嘉宾，同等地位同大」), so the candidate stands under the 25 % line and ranks last."""
    from src.autoslice.manual_lane.cover_pick import face_view

    row = {"face_measured": [546, 574, 895, 884], "verdict": {"face": [546, 574, 895, 884]},
           "guests_on_cover": [{"name": AWA, "face": [115, 750, 325, 946]}, {"name": SUMI, "face": [1569, 751, 1831, 946]}]}
    assert face_view(row)["face_px"] == 195 < FLOOR_PX
    assert face_view({**row, "guests_on_cover": [{"name": AWA, "face": [115, 500, 325, 810]}]})["face_px"] == 310
    assert face_view({k: v for k, v in row.items() if k != "guests_on_cover"})["face_px"] == 310   # solo: the host's own


def test_small_guest_portraits_are_only_allowed_for_the_explicit_three_person_layouts():
    plan = {"peers": {"peers": True, "names": NAMES}}
    row = {"expected_guest_count": 2, "face_measured": [500, 400, 800, 700],
           "guest_faces_measured": [[100, 700, 240, 830], [1400, 700, 1540, 830]],
           "guests_on_cover": [{"name": SUMI}, {"name": AWA}], "render": {"composition": "collab_portraits"}}
    assert step6_cover.peer_face_vetoes(row, plan) == []
    assert "GUEST_FACE_BELOW_25_PERCENT" in step6_cover.peer_face_vetoes({**row, "render": {"composition": "split_panels"}}, plan)
    assert "GUEST_PORTRAIT_TOO_SMALL" in step6_cover.peer_face_vetoes({**row, "guest_faces_measured": [[100, 700, 200, 810], [1400, 700, 1540, 830]]}, plan)


@needs_renderer
def test_talking_host_stays_in_the_frame_between_the_two_official_bodies(tmp_path):
    cc = _load(si.COVER_CANDIDATES_TOOL, "pack_candidates")
    frame, spec_path = tmp_path / "frame.png", tmp_path / "spec.json"
    Image.new("RGB", (1920, 1080), (40, 60, 120)).save(frame)
    host_face = FRAME_HOST["face"]
    guests = []
    for index, (name, colour) in enumerate(((SUMI, (60, 40, 40)), (AWA, (200, 200, 220)))):
        path = tmp_path / f"guest-{index}.png"
        sha = _person(path, colour, (700, 350, 860, 480))
        guests.append({"name": name, "asset_id": "psplive-body", "kind": "body", "src": str(path), "sha256": sha,
                       "fig": [300, 100, 1200, 1000], "face": None if name == SUMI else [700, 350, 860, 480],   # 礼墨's: not measured
                       "source_url": "https://example.invalid/x"})
    guests.append({"name": "南町Nightin", "asset_id": "psplive-body", "kind": "body", "src": str(tmp_path / "absent.png"),
                   "sha256": "0" * 64, "fig": [0, 0, 1, 1], "face": [0, 0, 1, 1], "source_url": "https://example.invalid/y"})
    spec_path.write_text(json.dumps({"id": "screenshot", "frame": str(frame), "crop": [0, 0, 1920], "layout": "auto", "keep": [],
                                     "lines": [{"text": "我们是团队"}, {"text": "竞争模式？"}], "face": [560, 150, 1360, 850],
                                     "blur": [[60, 280, 300, 780]]}), encoding="utf-8")
    table = json.loads(cover_layout_table().read_text(encoding="utf-8"))
    table["templates"] = [t for t in table["templates"] if t["template_id"] in {"collab-bodies-top", "collab-bodies-bottom"}]
    table_path = tmp_path / "split-layouts.json"
    table_path.write_text(json.dumps(table), encoding="utf-8")
    job = {"frame": str(frame), "screenshot_spec": str(spec_path), "out": str(tmp_path / "cand"), "lines": ["我们是团队", "竞争模式？"],
           "font": str(FONT), "styles": str(si.COVER_STYLES), "renderer": str(si.COVER_RENDERER), "redraw": str(si.COVER_REDRAW),
           "repo": str(REPO), "rules": COVER, "host_box": [506, 0, 1496, 1080], "guest_box": None, "guest_boxes": [],
           "source_person_boxes": [[506, 0, 1496, 1080]], "source_guest_boxes": [], "source_guest_boxes_unknown": False,
           "routes": ["screenshot"], "brief": {}, "emote": None, "fans_emote": None, "judge_model": "test-judge",
           "content_sha256": hashlib.sha256(b"clip").hexdigest(), "peers": True, "peer_names": [HOST, SUMI, AWA, "南町Nightin"],
           "host_side": "right", "identity": "熊猫耳", "judge_question": "{route}（{route_note}）",
           "column_rows": [], "layouts": str(table_path), "guest_assets": guests, "host_name": HOST, "line_speakers": [HOST, AWA]}
    asked = []

    def vision(job_, name, question, images, out_dir):
        asked.append((name, question))
        if name.startswith("locate-screenshot-head"):
            return json.dumps({"host_face": host_face, "host_head_top": 200}), False
        if name.startswith("locate-pack-"):                              # inside her figure [300, 100, 1200, 1000]
            return json.dumps({"face": [400, 250, 560, 380]}), False
        verdict = cover_verdict(people=[HOST, SUMI, AWA])
        return json.dumps(verdict, ensure_ascii=False), False

    cc.vision = vision
    job_path = tmp_path / "job.json"
    job_path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    assert cc.main(["cover_candidates.py", str(job_path)]) == 0
    row = json.loads((tmp_path / "cand/result.json").read_text(encoding="utf-8"))["rows"][0]
    assert row["status"] == "RENDERED" and row["render"]["composition"] == "collab_bodies"
    assert row["render"]["host_side"] == "middle"                      # line 1 is hers: she stands left, 安晚 (the punchline) in the middle
    on_cover = {g["name"]: g for g in row["guests_on_cover"]}
    assert set(on_cover) == {SUMI, AWA} and on_cover[SUMI]["sha256"] == guests[0]["sha256"]
    assert (on_cover[SUMI]["face_from"], on_cover[AWA]["face_from"]) == ("看图", "manifest")     # read on the host, inside her figure
    assert [d["name"] for d in row["guest_assets_dropped"]] == ["南町Nightin"]      # her picture is not here: named, nobody stands in
    host = row["face_measured"]
    heights = [host[3] - host[1], *[g["face"][3] - g["face"][1] for g in on_cover.values()]]
    assert heights[0] >= FLOOR_PX and abs(heights[1]-heights[2]) <= 1 and min(heights[1:]) >= 120
    assert all(st["outline"] == 0 and st["h"] <= 910 for st in row["spec"]["stickers"])
    assert row["spec"]["frame"] == str(frame)
    assert on_cover[SUMI]["face"][2] <= host[0] and host[2] <= on_cover[AWA]["face"][0]
    assert row["guest_faces_measured"] == [on_cover[SUMI]["face"], on_cover[AWA]["face"]] and row["expected_guest_count"] == 2
    # each line stands by its speaker: hers over her panel on the left, 安晚's over the right
    first, punch = row["render"]["measured_lines"]
    assert first["x"] + first["w"] / 2 < punch["x"] + punch["w"] / 2
    assert on_cover[AWA]["face"][0] <= punch["x"] + punch["w"] / 2 <= on_cover[AWA]["face"][2]     # over 安晚's face
    assert all(line["x"] >= 260 and line["x"] + line["w"] <= 1660 for line in (first, punch))      # the feed-safe zone holds
    assert row["spec"]["lines"][0]["at"] == round((host[0] + host[2]) / 2)
    # the picture: her frame in her panel, each guest's own colours in hers, at her face
    cover = Image.open(tmp_path / "cand/screenshot.png").convert("RGB")

    def centre(box):
        return round((box[0] + box[2]) / 2), round((box[1] + box[3]) / 2)

    assert cover.getpixel(centre(on_cover[SUMI]["face"])) == (250, 230, 220) and cover.getpixel(centre(on_cover[AWA]["face"])) == (250, 230, 220)
    assert not row.get("panel_grounds")
    note = next(question for name, question in asked if name.startswith("screenshot.judge"))
    assert "素材包的官方图" in note and f"从左到右 {SUMI}、{HOST}、{AWA}" in note              # the judge is told who stands where


def _renderer_checks(renderer, tmp_path):
    """What the split screen needs of the skill's renderer: `at`, layers leaving the canvas, the frame's saturation."""
    assert renderer.FRAME_SATURATION > 1                              # cover_pack_guests.paint gives her frame the same boost
    renderer.install_table(renderer.load_styles(str(si.COVER_STYLES)))
    layer = tmp_path / "layer.png"
    _person(layer, (60, 40, 40), (100, 100, 200, 200), fig=(0, 0, 300, 600), size=(300, 600))
    Image.new("RGB", (1920, 1080), (180, 190, 230)).save(tmp_path / "frame.png")
    spec = {"id": "at", "frame": str(tmp_path / "frame.png"), "layout": "top", "face": [700, 600, 1200, 900],
            "stickers": [{"src": str(layer), "cutout": "alpha", "x": -200, "y": -300, "h": 1500, "outline": 0}],
            "lines": [{"text": "左边的话", "at": 300}, {"text": "右边", "at": 1800}]}
    cover, record, _ = renderer.render(spec, str(FONT), content_sha256=hashlib.sha256(b"at").hexdigest())
    first, punch = record
    padding = getattr(renderer, "TEXT_PIXEL_PAD", 0)                  # older pinned renderer lacks the shadow margin
    assert first["x"] == 260 + padding
    assert punch["x"] + punch["w"] == 1660 - padding and first["at"] == 300 and punch["at"] == 1800
    assert cover.getpixel((20, 900)) == (60, 40, 40)                  # the layer that starts above and left of the canvas is there


@needs_renderer
def test_the_renderer_centres_a_line_on_its_speaker_inside_the_safe_zone_and_pastes_a_layer_that_leaves_the_canvas(tmp_path):
    _renderer_checks(_load(si.COVER_RENDERER, "pack_renderer"), tmp_path)


def _choose(tmp_path, card):
    """The skill's own chooser (choose_cover.py) on a scorecard; its printed table."""
    import subprocess
    tmp_path.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1920, 1080), (180, 190, 230)).save(tmp_path / "frame.png")
    (tmp_path / "spec.json").write_text(json.dumps({"id": "c", "frame": str(tmp_path / "frame.png"), "layout": "top",
                                                    "face": [600, 500, 1300, 1000], "lines": [{"text": "团队游戏"}, {"text": "胜似对抗"}]}),
                                        encoding="utf-8")
    card = dict(card, clip="t", recent={"routes": [], "emotes": []}, candidates=[
        {"name": "+".join(p), "route": "screenshot", "spec": "spec.json", "present": p, "hook_fit": 1} for p in card["candidates"]])
    (tmp_path / "card.json").write_text(json.dumps(card, ensure_ascii=False), encoding="utf-8")
    done = subprocess.run([sys.executable, str(si.COVER_RENDERER.parent / "choose_cover.py"), str(tmp_path / "card.json"),
                           "--font", str(FONT), "--styles", str(si.COVER_STYLES), "--out-dir", str(tmp_path / "out")],
                          capture_output=True, text=True)
    return done.stdout + done.stderr


@needs_renderer
def test_the_skills_chooser_drops_a_cover_without_a_collaboration_guest_it_could_show_and_nobody_else(tmp_path):
    """名单没到齐不算合格 holds the session's guests to the cover; a participant who is not one (kmx, in the hook) missing
    still only costs the people score, as before."""
    out = _choose(tmp_path / "kmx", {"participants": [HOST, "kmx"], "candidates": [[HOST, "kmx"], [HOST]]})
    assert "淘汰" not in out and "缺：kmx" in out, out
    out = _choose(tmp_path / "guests", {"participants": NAMES, "guests": [SUMI, AWA], "candidates": [NAMES, [HOST, SUMI]]})
    assert f"淘汰：拿得到图的人没上封面：{AWA}" in out, out
    out = _choose(tmp_path / "nopic", {"participants": NAMES, "guests": [SUMI, AWA], "no_picture": {AWA: "素材包里没有她的图"},
                                       "candidates": [NAMES, [HOST, SUMI]]})
    assert "淘汰" not in out and f"缺：{AWA}" in out, out
    assert "no_picture 里的人不在 guests 里" in _choose(tmp_path / "bad", {"participants": [HOST, "kmx"], "no_picture": {"kmx": "x"},
                                                                       "candidates": [[HOST]]})


@needs_renderer
def test_the_skills_chooser_uses_a_recent_template_when_no_fresh_composition_fits(tmp_path):
    """A recent family stays usable when no fresh composition fits."""
    import subprocess
    tmp_path.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1920, 1080), (180, 190, 230)).save(tmp_path / "frame.png")
    (tmp_path / "spec.json").write_text(json.dumps({"id": "c", "frame": str(tmp_path / "frame.png"), "people": "together",
                                                    "face": [600, 500, 1300, 1000], "lines": [{"text": "团队游戏"}, {"text": "胜似对抗"}]}),
                                        encoding="utf-8")
    card = {"clip": "t", "participants": [HOST], "candidates": [
                {"name": "A", "route": "screenshot", "spec": "spec.json", "present": [HOST], "hook_fit": 1}],
            "recent": {"routes": [], "emotes": [], "templates": ["top-two", "diagonal", "bottom-banner"]}}
    (tmp_path / "card.json").write_text(json.dumps(card, ensure_ascii=False), encoding="utf-8")
    done = subprocess.run([sys.executable, str(si.COVER_RENDERER.parent / "choose_cover.py"), str(tmp_path / "card.json"),
                           "--font", str(FONT), "--styles", str(si.COVER_STYLES), "--layouts", str(cover_layout_table()),
                           "--out-dir", str(tmp_path / "out")], capture_output=True, text=True)
    out = done.stdout + done.stderr
    assert done.returncode == 0 and "选用： A" in out and json.loads((tmp_path / "out/choose.json").read_text())[0]["cover_layout"]["rotation_tier"] == 2, out


# ---- fetching the pack ------------------------------------------------------------------------------------------------------

CONFIG = ('var LIVER_INFOS=[{key:"sumi",name:"礼墨",name_en:"Sumi",introduction:"a\\nb",body_image_left:"28%",buid:435243735,'
          'brid:23222837,videos:["BV1"],body_image:"liver/sumi-body-1.webp",avatar_image:"liver/sumi-avatar-2.webp"},'
          '{key:"ttt",name:"汀汀汀",buid:0xc6a17a5600b5b,brid:1,body_image:"liver/ttt-body-3.webp",avatar_image:"liver/ttt-avatar-4.webp"}];')


def test_the_member_config_is_read_by_account_id():
    members = fetch.psplive_members("https://psplive.com/static/js/homepage-config-x.js", CONFIG)
    assert members[435243735] == {"key": "sumi", "name": "礼墨", "page": "https://psplive.com/static/js/homepage-config-x.js",
                                  "body": "https://psplive.com/static/images/liver/sumi-body-1.webp",
                                  "avatar": "https://psplive.com/static/images/liver/sumi-avatar-2.webp"}
    assert 0xc6a17a5600b5b in members                               # an id the script writes in hex
    assert fetch.psplive_config_url('<script src="static/js/homepage-config-a3ed9c0872.js">').endswith("homepage-config-a3ed9c0872.js")
    with pytest.raises(SystemExit, match="PSPLIVE_CONFIG_NOT_FOUND"):
        fetch.psplive_config_url("<html></html>")


def test_a_pictures_facts_say_whether_it_can_stand_on_a_cover(tmp_path):
    whole, cut = tmp_path / "whole.png", tmp_path / "cut.png"
    _person(whole, (1, 2, 3), (40, 40, 60, 60), fig=(20, 10, 80, 100), size=(100, 100))      # cut by the bottom edge only
    _person(cut, (1, 2, 3), (40, 40, 60, 60), fig=(0, 10, 100, 100), size=(100, 100))        # and by both sides
    facts = fetch.facts(whole.read_bytes())
    assert (facts["size"], facts["alpha"], facts["fig"], facts["cut_edges"]) == ([100, 100], True, [20, 10, 80, 100], ["B"])
    assert facts["sha256"] == hashlib.sha256(whole.read_bytes()).hexdigest() and facts["bytes"] == whole.stat().st_size
    assert fetch.facts(cut.read_bytes())["cut_edges"] == ["L", "R", "B"]
    opaque = tmp_path / "photo.jpg"
    Image.new("RGB", (50, 50), (9, 9, 9)).save(opaque)
    assert fetch.facts(opaque.read_bytes())["alpha"] is False and fetch.facts(opaque.read_bytes())["fig"] is None


def test_an_unchanged_picture_keeps_its_measured_face_and_a_changed_one_keeps_the_old_record():
    old = {"id": "psplive-body", "sha256": "a", "face": [1, 2, 3, 4], "fetched_at": "2026-11-24T00:00:00Z"}
    gone = {"id": "garb-1-01", "sha256": "g", "face": None}
    person = {"name": SUMI, "assets": [old, gone], "superseded": []}
    same = fetch.merged(person, [{"id": "psplive-body", "sha256": "a"}], "2026-12-01T00:00:00Z")
    assert same["assets"] == [old, gone] and same["superseded"] == []                    # nothing re-dated, nothing lost
    new = fetch.merged(person, [{"id": "psplive-body", "sha256": "b"}, {"id": "bilibili-face", "sha256": "f"}], "2026-12-01T00:00:00Z")
    assert new["assets"][0] == {"id": "psplive-body", "sha256": "b", "fetched_at": "2026-12-01T00:00:00Z", "face": None}
    assert new["superseded"] == [dict(old, superseded_at="2026-12-01T00:00:00Z")] and gone in new["assets"]


def test_the_check_names_every_missing_or_changed_picture_and_the_manifest_text_round_trips(tmp_path):
    (tmp_path / "1").mkdir()
    (tmp_path / "1/a.png").write_bytes(b"a")
    (tmp_path / "1/b.png").write_bytes(b"not b")
    manifest = {"schema_version": fetch.SCHEMA, "people": [{"name": SUMI, "bilibili_mid": 1, "sources": {}, "superseded": [], "assets": [
        {"id": "a", "file": "1/a.png", "sha256": hashlib.sha256(b"a").hexdigest()},
        {"id": "b", "file": "1/b.png", "sha256": hashlib.sha256(b"b").hexdigest()},
        {"id": "c", "file": "1/c.png", "sha256": "0" * 64}]}]}
    assert fetch.check(manifest, tmp_path) == [f"CHANGED {SUMI} b {tmp_path / '1/b.png'}", f"MISSING {SUMI} c {tmp_path / '1/c.png'}"]
    assert json.loads(fetch.dumps(manifest)) == manifest
    with pytest.raises(SystemExit, match="outside the repository"):
        fetch.main(["--out", str(REPO / "assets/manual_lane/people"), "--check"])


# ---- the lane's side of the tool run ------------------------------------------------------------------------------------------

def test_the_job_carries_the_packs_pictures_the_speakers_and_the_hosts_name(tmp_path):
    ctx = _clip(tmp_path, CUES)
    ctx.remote_dir = "/media/clip"
    layer = {"name": SUMI, "asset_id": "psplive-body", "src": "/media/people/1/psplive-body.webp"}
    plan = {"roster": {"source": "pack", "layers": [layer], "line_speakers": [HOST, None]}, "peers": {"peers": True, "names": [HOST, SUMI]},
            "brief": {}, "rotation": {}, "emote": None, "fans_emote": None}
    job = step6_cover._cover_job(ctx, ["我们是团队", "竞争模式吗"], plan, {"person": [[1200, 0, 1700, 1080]], "guest": []}, "标题",
                        [HOST, SUMI], "熊猫耳", ["screenshot"])
    assert job["guest_assets"] == [layer] and job["line_speakers"] == [HOST, None] and job["host_name"] == HOST
    assert job["source_guest_boxes_unknown"] is False
    unchecked = step6_cover._cover_job(ctx, ["a", "b"], plan, {}, "标题", [HOST, SUMI], "熊猫耳", ["screenshot"])
    assert unchecked["source_guest_boxes_unknown"] is True
    assert "素材包的官方图" in job["judge_question"]                 # the judge's question knows the split screen
    assert step6_cover._cover_job(ctx, ["a", "b"], {**plan, "roster": None}, None, "标题", [HOST], "熊猫耳", ["screenshot"])["guest_assets"] == []


def test_every_module_the_tool_imports_is_sent_to_the_media_host_with_it():
    import re

    tools, sent = Path(si.REMOTE_TOOLS), (REPO / "src/autoslice/manual_lane/step6_cover.py").read_text(encoding="utf-8")
    seen, todo = set(), ["cover_candidates"]
    while todo:
        name = todo.pop()
        for found in re.findall(r"^(?:import|from) ([a-z_]+)", (tools / f"{name}.py").read_text(encoding="utf-8"), re.MULTILINE):
            if (tools / f"{found}.py").is_file() and found not in seen:
                seen.add(found)
                todo.append(found)
    assert "cover_pack_guests" in seen
    assert [name for name in sorted(seen) if f'"{name}.py"' not in sent] == []


def test_a_guest_the_title_prefix_does_not_name_is_not_put_on_the_cover(tmp_path, monkeypatch):
    """a clip of the host alone, whose lines the voice classifier had partly labelled as a guest's, was
    titled 【李豆沙】 and drew the session's two colleagues beside her.  The title's prefix names the people of the clip."""
    _manifest(tmp_path, monkeypatch, [{"name": SUMI, "assets": [_asset()]}, {"name": AWA, "assets": [_asset(file="2/b.webp")]}])
    ctx = _clip(tmp_path, CUES)                                # guest lines nobody told apart: every guest, until now
    assert cover_guests.roster(ctx, NAMES, {"guest": []}, ["我们是团队"])["needed_on_cover"] == [SUMI, AWA]
    alone = cover_guests.roster(ctx, NAMES, {"guest": []}, ["我们是团队"], title="【李豆沙】今天的精神多得用不完")
    assert alone["needed_on_cover"] == [] and alone["layers"] == [] and alone["required"] == []
    one = cover_guests.roster(ctx, NAMES, {"guest": []}, ["我们是团队"], title="【李豆沙×礼墨Sumi】我们是团队")
    assert one["needed_on_cover"] == [SUMI] and [layer["name"] for layer in one["layers"]] == [SUMI]
    both = cover_guests.roster(ctx, NAMES, {"guest": []}, ["我们是团队"], title="【李豆沙×礼墨Sumi×安晚awa】我们是团队")
    assert both["needed_on_cover"] == [SUMI, AWA]
    # a frame that shows both of them cannot give a cover that needs one: her picture comes from the pack
    two_boxes = {"guest": [[0, 0, 500, 900], [600, 0, 1100, 900]]}
    assert cover_guests.roster(ctx, NAMES, two_boxes, ["我们是团队"], title="【李豆沙×礼墨Sumi】我们是团队")["source"] == "pack"
    assert cover_guests.roster(ctx, NAMES, two_boxes, ["我们是团队"], title="【李豆沙×礼墨Sumi×安晚awa】我们是团队")["source"] == "frame"
    # a title without the channel's prefix says nothing about who is in the clip
    assert cover_guests.roster(ctx, NAMES, {"guest": []}, ["我们是团队"], title="我们是团队")["needed_on_cover"] == [SUMI, AWA]


def test_clean_rects_excludes_foreground_guests_and_rejects_face_overlap():
    crop_mod = _load(Path(si.REMOTE_TOOLS) / "cover_face_crop.py", "clean_rects_crop_mod")
    assert crop_mod.clean_rects([930, 310, 1315, 590], [[124, 451, 721, 1080], [1351, 548, 1875, 1080]]) == [[721, 0, 1351, 1080]]
    assert crop_mod.clean_rects([800, 300, 1120, 580], [[100, 660, 950, 1080], [960, 660, 1800, 1080]]) == [[0, 0, 1920, 660]]
    assert crop_mod.clean_rects([900, 300, 1200, 580], [[0, 0, 500, 1080], [0, 500, 500, 1080]]) == [[500, 0, 1920, 1080]]
    assert crop_mod.clean_rects([800, 400, 1100, 650], [[0, 0, 1920, 300]]) == [[0, 300, 1920, 1080]]
    assert crop_mod.clean_rects([855, 315, 1200, 595], [[418, 506, 1020, 1080], [991, 595, 1519, 1080]]) == []
    others, err = crop_mod.other_person_boxes(
        {"source_guest_boxes": [[124, 451, 721, 1080]], "source_person_boxes": [[1351, 548, 1875, 1080]],
         "source_guest_boxes_unknown": False},
        [930, 310, 1315, 590],
    )
    assert err is None and others == [[124, 451, 721, 1080], [1351, 548, 1875, 1080]]
    unknown, err = crop_mod.other_person_boxes({"source_guest_boxes": [], "source_guest_boxes_unknown": True}, [930, 310, 1315, 590])
    assert unknown is None and err == "PACK_FRAME_GUESTS_UNCHECKED"


@needs_renderer
def test_two_foreground_guests_overlapping_lower_body_are_excluded_from_host_panel_while_keeping_face_minimum(tmp_path):
    cc = _load(si.COVER_CANDIDATES_TOOL, "clean_panel_candidates")
    frame = tmp_path / "frame.png"
    im = Image.new("RGB", (1920, 1080), (40, 60, 120))
    draw = ImageDraw.Draw(im)
    draw.rectangle((720, 0, 1349, 1079), fill=(210, 220, 240))
    draw.rectangle((930, 310, 1314, 589), fill=(250, 230, 220))
    draw.rectangle((120, 450, 719, 1079), fill=(255, 0, 0))
    draw.rectangle((1350, 545, 1874, 1079), fill=(0, 255, 0))
    im.save(frame)
    guests = []
    for index, (name, colour) in enumerate(((SUMI, (60, 40, 40)), (AWA, (200, 200, 220)))):
        path = tmp_path / f"guest-{index}.png"
        sha = _person(path, colour, (700, 350, 860, 480))
        guests.append({"name": name, "asset_id": "psplive-body", "kind": "body", "src": str(path), "sha256": sha,
                       "fig": [300, 100, 1200, 1000], "face": [700, 350, 860, 480], "source_url": "https://example.invalid/x"})
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps({"frame": str(frame), "blur": []}), encoding="utf-8")
    table_path = tmp_path / "layouts.json"
    table_path.write_text(cover_layout_table().read_text(encoding="utf-8"), encoding="utf-8")
    job = {"frame": str(frame), "screenshot_spec": str(spec_path), "out": str(tmp_path / "cand"),
           "lines": ["直播结束了", "禁止结束了"], "font": str(FONT), "styles": str(si.COVER_STYLES),
           "renderer": str(si.COVER_RENDERER), "redraw": str(si.COVER_REDRAW), "repo": str(REPO), "rules": COVER,
           "host_box": [720, 0, 1350, 1080], "guest_box": None, "guest_boxes": [],
           "source_person_boxes": [[720, 0, 1350, 1080]],
           "source_guest_boxes": [[120, 450, 720, 1080], [1350, 545, 1875, 1080]],
           "source_guest_boxes_unknown": False,
           "routes": ["screenshot"], "brief": {}, "emote": None, "fans_emote": None, "judge_model": "test-judge",
           "content_sha256": hashlib.sha256(b"witness1").hexdigest(), "peers": True, "peer_names": NAMES,
           "host_side": "right", "identity": "熊猫耳", "judge_question": "{route}（{route_note}）",
           "column_rows": [], "layouts": str(table_path), "guest_assets": guests, "host_name": HOST,
           "line_speakers": [SUMI, HOST], "needed_on_cover": [SUMI, AWA]}

    def vision(job_, name, question, images, out_dir):
        if name.startswith("locate-screenshot-head"):
            return json.dumps({"host_face": [930, 310, 1315, 590], "host_head_top": 0}), False
        return json.dumps(cover_verdict(people=NAMES), ensure_ascii=False), False

    cc.vision = vision
    job_path = tmp_path / "job.json"
    job_path.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    assert cc.main(["cover_candidates.py", str(job_path)]) == 0
    row = json.loads((tmp_path / "cand/result.json").read_text(encoding="utf-8"))["rows"][0]
    assert row["status"] == "RENDERED"
    face = row["face_measured"]
    assert face[3] - face[1] >= FLOOR_PX
    assert row["crop_plan"]["clean_crop"] == [720, 0, 1350, 1080]
    rendered = Image.open(tmp_path / "cand/screenshot.png").convert("RGB")
    for r, g, b in getattr(rendered, "get_flattened_data", rendered.getdata)():
        assert not (r > 215 and g < 40 and b < 40)
        assert not (r < 40 and g > 215 and b < 40)


def test_partial_or_missing_source_guest_measurement_sets_unknown_and_blocks_cutout(tmp_path):
    clip_root = tmp_path / "clip"
    clip_root.mkdir()
    ctx = _clip(clip_root, CUES)
    ctx.remote_dir = "/media/clip"
    layers = [{"name": SUMI, "asset_id": "psplive-body", "src": "/media/people/1/psplive-body.webp"},
              {"name": AWA, "asset_id": "psplive-body", "src": "/media/people/2/psplive-body.webp"}]
    plan = {"roster": {"source": "pack", "present": [SUMI, AWA], "layers": layers, "line_speakers": [HOST, HOST]},
            "peers": {"peers": True, "names": NAMES}, "brief": {}, "rotation": {}, "emote": None, "fans_emote": None}
    missing_guest = step6_cover._cover_job(ctx, ["a", "b"], plan, {"person": [[720, 0, 1350, 1080]]},
                                           "标题", NAMES, "熊猫耳", ["cutout"])
    assert missing_guest["source_guest_boxes_unknown"] is True
    missing_person = step6_cover._cover_job(ctx, ["a", "b"], plan, {"guest": []}, "标题", NAMES, "熊猫耳", ["cutout"])
    assert missing_person["source_guest_boxes_unknown"] is True
    explicit_empty = step6_cover._cover_job(ctx, ["a", "b"], plan, {"person": [[720, 0, 1350, 1080]], "guest": []},
                                            "标题", NAMES, "熊猫耳", ["cutout"])
    assert explicit_empty["source_guest_boxes_unknown"] is False

    cc = _load(si.COVER_CANDIDATES_TOOL, "cutout_guard_candidates")
    frame = tmp_path / "frame.png"
    im = Image.new("RGB", (1920, 1080), (40, 60, 120))
    draw = ImageDraw.Draw(im)
    draw.rectangle((720, 0, 1349, 1079), fill=(210, 220, 240))
    draw.rectangle((120, 450, 719, 1079), fill=(255, 0, 0))
    draw.rectangle((1350, 545, 1874, 1079), fill=(0, 255, 0))
    im.save(frame)
    orig_generate = cc.generate
    try:
        refs = []
        cc.generate = lambda *a, **k: (refs.append(a[3]), {"status": "STOP_NO_GEN"})[1]
        for label, extra, head_box, expected_err in [
            ("unknown", {"source_person_boxes": [[720, 0, 1350, 1080]], "source_guest_boxes": [], "source_guest_boxes_unknown": True},
             [930, 310, 1315, 590], "PACK_FRAME_GUESTS_UNCHECKED"),
            ("overlap", {"source_person_boxes": [[720, 0, 1350, 1080]], "source_guest_boxes": [[418, 506, 1020, 1080], [991, 595, 1519, 1080]],
                         "source_guest_boxes_unknown": False},
             [855, 315, 1200, 595], "PACK_FRAME_CONTAINS_OTHER_PERSON"),
        ]:
            failed = []
            run = SimpleNamespace(
                job={"brief": {}, "host_box": [720, 0, 1350, 1080], **extra},
                routes=["cutout"], frame=str(frame), out=str(tmp_path / label), brief={},
                cut_png=str(tmp_path / f"{label}.png"), pack=[{"name": SUMI}, {"name": AWA}],
                redraw=SimpleNamespace(build_prompt=lambda b, k: "prompt"),
                head=lambda hb=head_box: (hb, 0),
                failed=failed, fail=lambda route, reason, f=failed: f.append({"id": route, "route": route, "failure": reason}),
            )
            os.makedirs(run.out, exist_ok=True)
            cc.Run.cutout(run)
            assert refs == [] and failed == [{"id": "cutout", "route": "cutout", "failure": expected_err}]

        failed = []
        run = SimpleNamespace(
            job={"brief": {}, "host_box": [720, 0, 1350, 1080],
                 "source_person_boxes": [[720, 0, 1350, 1080]],
                 "source_guest_boxes": [[120, 450, 720, 1080], [1350, 545, 1875, 1080]],
                 "source_guest_boxes_unknown": False},
            routes=["cutout"], frame=str(frame), out=str(tmp_path / "clean"), brief={},
            cut_png=str(tmp_path / "clean.png"), pack=[{"name": SUMI}, {"name": AWA}],
            redraw=SimpleNamespace(build_prompt=lambda b, k: "prompt"),
            head=lambda: ([930, 310, 1315, 590], 0),
            failed=failed, fail=lambda route, reason, f=failed: f.append({"id": route, "route": route, "failure": reason}),
        )
        os.makedirs(run.out, exist_ok=True)
        cc.Run.cutout(run)
        assert len(refs) == 1
        ref_im = Image.open(refs[0]).convert("RGB")
        assert ref_im.size == (630, 1080)
        for r, g, b in getattr(ref_im, "get_flattened_data", ref_im.getdata)():
            assert not (r > 215 and g < 40 and b < 40)
            assert not (r < 40 and g > 215 and b < 40)
    finally:
        cc.generate = orig_generate


def test_pick_frame_box_question_asks_for_every_other_person():
    pf = _load(Path(si.REMOTE_TOOLS) / "pick_frame.py", "pick_frame_question_check")
    assert "另一位主播" not in pf.BOX_QUESTION
    assert "每一位" in pf.BOX_QUESTION or "所有" in pf.BOX_QUESTION


def test_c1_pick_frame_converts_1280x720_boxes_to_source_space_and_marks_outside_unknown(tmp_path, monkeypatch):
    pf = _load(Path(si.REMOTE_TOOLS) / "pick_frame.py", "pick_frame_c1_test")
    crop_mod = _load(Path(si.REMOTE_TOOLS) / "cover_face_crop.py", "cover_face_crop_c1_test")
    answer = json.dumps({
        "danmaku": [],
        "person": [[600, 75, 1275, 1050]],
        "face": [[1170, 300, 1260, 420]],
        "guest": [[1290, 150, 1800, 900]],
    })
    boxes = pf.read_boxes(answer, frame_size=(1280, 720))
    assert boxes is not None
    assert boxes["person"] == [[400, 50, 850, 700]]
    assert boxes["guest"] == [[860, 100, 1200, 600]]
    assert boxes["face"] == [[780, 200, 840, 280]]

    roster = {"source": "pack", "present": [SUMI], "layers": [{"name": SUMI}]}
    state = step6_cover.source_guest_state(boxes, roster, [HOST, SUMI], frame_size=(1280, 720))
    assert state["source_guest_boxes_unknown"] is False
    others, err = crop_mod.other_person_boxes(state, [780, 200, 840, 280], 1280, 720)
    assert err is None and others == [[860, 100, 1200, 600]]
    rects = crop_mod.clean_rects([780, 200, 840, 280], others, 1280, 720)
    assert rects == [[0, 0, 860, 720]]
    # Real guest pixel (870, 210) stays outside the host panel's clean rect.
    assert not any(r[0] <= 870 < r[2] and r[1] <= 210 < r[3] for r in rects)

    # Minor edge overshoot clips cleanly to source frame bounds.
    clipped = pf.read_boxes(json.dumps({"danmaku": [], "person": [[600, 75, 1275, 1050]], "face": [], "guest": [[1200, 150, 1940, 900]]}),
                            frame_size=(1280, 720))
    assert clipped is not None and clipped["guest"] == [[800, 100, 1280, 600]]
    # Box wholly inside letterbox pillarbox pad of a 1000x1000 image ends up empty -> unknown (None), never dropped to [].
    padded = pf.read_boxes(json.dumps({"danmaku": [], "person": [[500, 100, 1400, 900]], "face": [], "guest": [[0, 0, 200, 200]]}),
                           frame_size=(1000, 1000))
    assert padded is not None and padded["guest"] is None
    # Passing unconverted 1920x1080 out-of-frame box into 1280x720 source space also fails closed instead of dropping to [].
    unconverted_state = {"source_person_boxes": [[400, 50, 850, 700]], "source_guest_boxes": [[1290, 150, 1800, 900]],
                         "source_guest_boxes_unknown": False}
    assert crop_mod.other_person_boxes(unconverted_state, [780, 200, 840, 280], 1280, 720) == (None, "PACK_FRAME_GUESTS_UNCHECKED")

    # End-to-end --boxes-only on a 1280x720 PNG writes converted coordinates and frame_size.
    frame = tmp_path / "src_720p.png"
    out_json = tmp_path / "boxes.json"
    Image.new("RGB", (1280, 720), (30, 50, 90)).save(frame)
    seen_sizes = []
    monkeypatch.setenv("CPA_BASE_URL", "http://stub.invalid")
    monkeypatch.setenv("CPA_API_KEY", "stub-key")

    def fake_ask(base_url, key, image_b64, question, max_tokens=400, kind="boxes", t=None):
        import base64
        import io
        with Image.open(io.BytesIO(base64.b64decode(image_b64))) as shown:
            seen_sizes.append(shown.size)
        return answer

    monkeypatch.setattr(pf, "ask", fake_ask)
    assert pf.main(["pick_frame.py", "--boxes-only", str(frame), str(out_json)]) == 0
    assert seen_sizes == [(1920, 1080)]
    written = json.loads(out_json.read_text(encoding="utf-8"))
    assert written["frame_size"] == [1280, 720]
    assert written["boxes"]["person"] == [[400, 50, 850, 700]]
    assert written["boxes"]["guest"] == [[860, 100, 1200, 600]]


def test_c2_missing_null_or_invalid_guest_field_stays_unknown_while_explicit_empty_is_clean(tmp_path):
    pf = _load(Path(si.REMOTE_TOOLS) / "pick_frame.py", "pick_frame_c2_test")
    crop_mod = _load(Path(si.REMOTE_TOOLS) / "cover_face_crop.py", "cover_face_crop_c2_test")
    assert pf.read_boxes('{"person": [[100, 100, 500, 800]]}')["guest"] is None
    assert pf.read_boxes('{"person": [[100, 100, 500, 800]], "guest": null}')["guest"] is None
    assert pf.read_boxes('{"person": [[100, 100, 500, 800]], "guest": [[2500, 0, 2600, 100]]}')["guest"] is None
    explicit = pf.read_boxes('{"person": [[100, 100, 500, 800]], "guest": []}')
    assert explicit["guest"] == []

    roster = {"source": "pack", "present": [SUMI, AWA], "layers": [{"name": SUMI}, {"name": AWA}]}
    for bad_raw in ({"person": [[100, 100, 500, 800]]},
                    {"person": [[100, 100, 500, 800]], "guest": None},
                    {"person": [[100, 100, 500, 800]], "guest": [[2500, 0, 2600, 100]]}):
        _, _, parsed = step6_cover._frame_choice({"chosen": 10.0, "boxes": bad_raw}, 10.0, [10.0])
        state = step6_cover.source_guest_state(parsed, roster, NAMES)
        assert state["source_guest_boxes_unknown"] is True, bad_raw
        assert crop_mod.other_person_boxes(state, [150, 150, 250, 250], 1920, 1080) == (None, "PACK_FRAME_GUESTS_UNCHECKED")

    _, _, clean_parsed = step6_cover._frame_choice({"chosen": 10.0, "boxes": explicit}, 10.0, [10.0])
    clean_state = step6_cover.source_guest_state(clean_parsed, roster, NAMES)
    assert clean_state["source_guest_boxes_unknown"] is False
    assert crop_mod.other_person_boxes(clean_state, [150, 150, 250, 250], 1920, 1080) == ([], None)


def test_c3_687120_real_stored_boxes_refile_person_without_session_count_comparison(tmp_path):
    crop_mod = _load(Path(si.REMOTE_TOOLS) / "cover_face_crop.py", "cover_face_crop_c3_test")
    ctx = _clip(tmp_path, CUES)
    ctx.remote_dir = "/media/clip"
    layers = [{"name": SUMI, "asset_id": "psplive-body", "src": "/media/people/1/psplive-body.webp"},
              {"name": AWA, "asset_id": "psplive-body", "src": "/media/people/2/psplive-body.webp"}]
    plan = {"roster": {"source": "pack", "present": [SUMI, AWA], "layers": layers, "line_speakers": [HOST, HOST]},
            "peers": {"peers": True, "names": NAMES}, "brief": {}, "rotation": {}, "emote": None, "fans_emote": None}
    real_boxes = {"person": [[1351, 548, 1875, 1080]], "guest": [[124, 451, 721, 1080]]}
    state = step6_cover.source_guest_state(real_boxes, plan["roster"], NAMES)
    assert state["source_guest_boxes_unknown"] is False
    assert "source_expected_guests" not in state
    job = step6_cover._cover_job(ctx, ["直播结束了", "禁止结束了"], plan, real_boxes, "标题", NAMES, "熊猫耳", ["screenshot"])
    assert job["source_guest_boxes_unknown"] is False
    assert "source_expected_guests" not in job
    others, err = crop_mod.other_person_boxes(job, [930, 310, 1315, 590], 1920, 1080)
    assert err is None and others == [[124, 451, 721, 1080], [1351, 548, 1875, 1080]]
    assert crop_mod.clean_rects([930, 310, 1315, 590], others, 1920, 1080) == [[721, 0, 1351, 1080]]

    # 3-person session where only one guest stands in the source frame is not marked unknown by session count.
    one_on_screen = step6_cover.source_guest_state(
        {"person": [[100, 100, 500, 800]], "guest": [[1200, 100, 1700, 900]]},
        plan["roster"], NAMES,
    )
    assert one_on_screen["source_guest_boxes_unknown"] is False
    assert crop_mod.other_person_boxes(one_on_screen, [150, 150, 350, 350], 1920, 1080) == ([[1200, 100, 1700, 900]], None)


def test_c4_old_job_missing_new_fields_is_refused_with_unchecked(tmp_path):
    crop_mod = _load(Path(si.REMOTE_TOOLS) / "cover_face_crop.py", "cover_face_crop_c4_test")
    cc = _load(si.COVER_CANDIDATES_TOOL, "candidates_c4_test")
    witness_job_path = Path("/private/tmp/claude-501/-Users-维护者-Project-vtuber-slice/31c6c563-9856-4cfb-9888-9cb9620062cf/scratchpad/agy/cover-remnant/semantictalk_687120_810500_11242159/job-cutout.json")
    old_job = (json.loads(witness_job_path.read_text(encoding="utf-8")) if witness_job_path.is_file() else {
        "host_box": [1351, 548, 1875, 1080], "source_guest_boxes": [[124, 451, 721, 1080]], "source_guest_boxes_unknown": False,
        "guest_assets": [{"name": SUMI}, {"name": AWA}], "brief": {},
    })
    assert "source_person_boxes" not in old_job
    assert crop_mod.other_person_boxes(old_job, [930, 310, 1315, 590], 1920, 1080) == (None, "PACK_FRAME_GUESTS_UNCHECKED")

    frame = tmp_path / "frame.png"
    spec = tmp_path / "spec.json"
    Image.new("RGB", (1920, 1080), (40, 60, 120)).save(frame)
    spec.write_text(json.dumps({"blur": []}), encoding="utf-8")
    for route in ("screenshot", "cutout", "ai_sticker"):
        failed = []
        run_job = dict(old_job, frame=str(frame), screenshot_spec=str(spec), out=str(tmp_path / route),
                       work=str(tmp_path / route), routes=[route])
        os.makedirs(run_job["out"], exist_ok=True)
        orig_generate = cc.generate
        try:
            called = []
            cc.generate = lambda *a, **k: (called.append(a), {"status": "STOP"})[1]
            run = SimpleNamespace(
                job=run_job, routes=[route], frame=str(frame), out=run_job["out"], brief={},
                cut_png=str(tmp_path / f"{route}-cut.png"), pack=[{"name": SUMI}, {"name": AWA}],
                expected_people=1, host_box=old_job["host_box"], group_failed=False, guest_layers=[],
                redraw=SimpleNamespace(build_prompt=lambda b, k: "prompt"),
                head=lambda: ([930, 310, 1315, 590], 0),
                failed=failed, fail=lambda r, reason, f=failed: f.append({"id": r, "route": r, "failure": reason}),
            )
            getattr(cc.Run, route)(run)
            assert called == []
            assert failed == [{"id": route, "route": route, "failure": "PACK_FRAME_GUESTS_UNCHECKED"}]
        finally:
            cc.generate = orig_generate


def test_c5_generated_cutout_never_compares_generated_face_against_source_boxes(tmp_path):
    frame = tmp_path / "frame.png"
    cut_png = tmp_path / "gen-cutout.png"
    body_path = tmp_path / "guest.png"
    Image.new("RGB", (1920, 1080), (40, 60, 120)).save(frame)
    Image.new("RGBA", (1920, 1080), (200, 180, 180, 255)).save(cut_png)
    sha = _person(body_path, (80, 50, 80), (700, 350, 860, 480))
    guest_layer = {"name": SUMI, "asset_id": "psplive-body", "kind": "body", "cutout": "alpha", "src": str(body_path),
                   "sha256": sha, "fig": [300, 100, 1200, 1000], "face": [700, 350, 860, 480],
                   "source_url": "https://example.invalid/x", "face_from": "manifest"}
    from src.autoslice.cover_style_rotation import REPO_TABLE
    style_table = json.loads(Path(REPO_TABLE).read_text(encoding="utf-8"))
    renderer = SimpleNamespace(
        H=1080, STYLES=style_table["styles"], FRAME_SATURATION=1.1, MIN_PUNCH=120,
        MIN_CONTRAST=style_table["contrast"]["min_distance"], STROKES=style_table["strokes"],
        PAL={n: (tuple(p["top"]), tuple(p["bottom"])) for n, p in style_table["palette"].items()},
        cutout=lambda im, mode: im.convert("RGBA"),
        subdued_frame=lambda image: image,
        paste_sticker=lambda canvas, st: None,
        text_size=lambda text, font, size, stroke: (100, 60),
    )
    table = json.loads(cover_layout_table().read_text(encoding="utf-8"))
    tmpl = next(t for t in table["templates"] if t["template_id"] == "collab-bodies-top")
    for gen_face in ([1000, 200, 1100, 300], [480, 200, 580, 300]):
        failed, specs = [], []
        run = SimpleNamespace(
            job={"source_person_boxes": [[100, 100, 500, 800]], "source_guest_boxes": [],
                 "source_guest_boxes_unknown": False, "content_sha256": hashlib.sha256(b"c5").hexdigest(),
                 "rules": COVER},
            cut_png=str(cut_png), frame=str(frame), out=str(tmp_path / f"out-{gen_face[0]}"),
            renderer=renderer, pack=[guest_layer], host_name=HOST, host_side="right",
            speakers=[HOST, HOST], row=[SUMI, HOST], row_why="按顺序", pack_top_min=300,
            lines=[{"text": "甲"}, {"text": "乙"}], rules=COVER,
            column=SimpleNamespace(template=tmpl, text=lambda r, lns: {"layout": "top", "lines": lns}),
            text_ink=lambda spec: (style_table["styles"][0], lambda i, s: (100, 60)),
            people_used={}, portrait_skipped={}, people_faces={}, sides={}, grounds={}, plans={}, specs=specs,
            fail=lambda r, reason, f=failed: f.append((r, reason)),
        )
        os.makedirs(run.out, exist_ok=True)
        pack.cutout(run, lambda *a: gen_face, lambda *a, **k: [[100, 100, 1600, 1080]])
        assert failed == [] and len(specs) == 1


def test_c6_non_clean_crop_template_refusal_keeps_its_real_reason_and_render_failed():
    compose = _load(Path(si.REMOTE_TOOLS) / "cover_compose.py", "cover_compose_c6_test")
    orig_select = compose.layouts.select
    try:
        failed, specs = [], []
        run = SimpleNamespace(
            job={}, table={}, pack=[{"name": SUMI}], guest_boxes=[], lines=[{"text": "很长一句字"}],
            column=SimpleNamespace(template=None, rows=[]), host_name=HOST, speakers=[HOST],
            specs=specs, failed=failed, layouts={}, pack_frame_excluded=True,
            fail=lambda r, reason, f=failed: f.append({"id": r, "route": r, "failure": reason}),
        )

        def raise_render_refused(*args, **kwargs):
            raise compose.layouts.TemplateRefused("NO_TEMPLATE_FITS: RENDER_REFUSED: text too long")

        compose.layouts.select = raise_render_refused
        compose.compose(run, "screenshot", lambda: None)
        assert failed == [{"id": "screenshot", "route": "screenshot",
                           "failure": "NO_TEMPLATE_FITS: RENDER_REFUSED: text too long", "status": "RENDER_FAILED"}]
        assert run.layouts["screenshot"]["failure"] == "NO_TEMPLATE_FITS: RENDER_REFUSED: text too long"

        failed.clear()
        run.layouts.clear()

        def raise_clean_too_small(*args, **kwargs):
            raise compose.layouts.TemplateRefused("NO_TEMPLATE_FITS: panels-top does_not_fit: GUESTS_DO_NOT_FIT:COLLAB_CLEAN_CROP_TOO_SMALL")

        compose.layouts.select = raise_clean_too_small
        compose.compose(run, "screenshot", lambda: None)
        assert failed == [{"id": "screenshot", "route": "screenshot", "failure": "PACK_FRAME_CONTAINS_OTHER_PERSON"}]
        assert run.layouts["screenshot"]["failure"] == "PACK_FRAME_CONTAINS_OTHER_PERSON"
    finally:
        compose.layouts.select = orig_select


def test_c7_circle_crop_finds_largest_feasible_square_in_narrow_clean_rect():
    collab = _load(Path(si.REMOTE_TOOLS) / "cover_collab_layouts.py", "collab_layouts_c7_test")
    face = [912, 20, 952, 80]
    clean = [900, 0, 1040, 1080]
    x0, y0, x1, y1, used = collab.portrait_crop_box(face, [clean], 620, 270)
    side = x1 - x0
    assert side == y1 - y0 and used == clean
    assert x0 >= clean[0] and y0 >= clean[1] and x1 <= clean[2] and y1 <= clean[3]
    cx, cy, r = (x0 + x1) / 2, (y0 + y1) / 2, side / 2
    assert all((px - cx) ** 2 + (py - cy) ** 2 <= r * r + 1e-9 for px in (face[0], face[2]) for py in (face[1], face[3]))
    assert 620 * (face[3] - face[1]) / side >= 270
    with pytest.raises(ValueError, match="COLLAB_CLEAN_CROP_TOO_SMALL"):
        collab.portrait_crop_box([900, 10, 960, 70], [[895, 0, 965, 1080]], 620, 270)


def test_solo_room_cat_or_prop_false_positives_do_not_block_pack_routes(tmp_path):
    """In solo-room streams, small misdetected boxes (cats, plushies, ornaments, icons) or a torso-only host box
    must not deadlock screenshot, cutout_ref, sticker_region, or game_host on PACK_FRAME_* errors."""
    frame = tmp_path / "solo.png"
    Image.new("RGB", (1920, 1080), (40, 60, 120)).save(frame)
    hf = [800, 300, 1160, 600]

    # 1. Small cat/prop box overlapping host face edge -> ignored by screenshot, cutout_ref, and sticker_region.
    cat_job = {
        "source_person_boxes": [[500, 100, 1450, 1080]],
        "source_guest_boxes": [[1050, 480, 1270, 680]],   # 220x200 cat/ornament touching hf
        "source_guest_boxes_unknown": False,
    }
    others, err = pack._source_other_people(cat_job, hf, 1920, 1080)
    assert err is None and others == []

    # 2. Larger plushie sitting wholly inside the host's own body silhouette -> ignored.
    lap_pet_job = {
        "source_person_boxes": [[500, 100, 1450, 1080]],
        "source_guest_boxes": [[880, 640, 1220, 960]],    # 340x320 wholly inside host body, <35% area
        "source_guest_boxes_unknown": False,
    }
    others, err = pack._source_other_people(lap_pet_job, hf, 1920, 1080)
    assert err is None and others == []

    # 3. Guest-free solo frame where the sole person box is the host's torso starting slightly below hf centre.
    torso_job = {
        "source_person_boxes": [[600, 520, 1320, 1080]],
        "source_guest_boxes": [],
        "source_guest_boxes_unknown": False,
    }
    others, err = pack._source_other_people(torso_job, hf, 1920, 1080)
    assert err is None and others == []

    # 4. cutout_ref and sticker_region pass the full frame / region cleanly without cropping or failing.
    run = SimpleNamespace(job=cat_job, frame=str(frame), out=str(tmp_path), head=lambda: (hf, 120))
    assert pack.cutout_ref(run) == (str(frame), None)
    assert pack.sticker_region(run, hf, [500, 100, 1450, 1080]) == ([500, 100, 1450, 1080], None)

    # 5. game_host ignores small cat/prop/sprite boxes instead of deadlocking with PACK_FRAME_GUESTS_UNCHECKED,
    #    still fails closed on unknown metadata and on genuinely large co-present person boxes.
    host_png = tmp_path / "host.png"
    host_sha = _person(host_png, (200, 200, 220), (700, 350, 860, 480))
    host_asset = {"name": HOST, "asset_id": "host-body", "kind": "body", "src": str(host_png), "sha256": host_sha,
                  "fig": [300, 100, 1200, 1000], "face": [700, 350, 860, 480], "source_url": "https://example.invalid/h"}
    called = []
    orig_collage = pack.collage
    try:
        pack.collage = lambda r, route, host, note, emote, blur, fam: called.append((route, host["name"], fam))
        failed = []
        game_run = SimpleNamespace(
            job={"source_person_boxes": [[1500, 820, 1740, 1040]], "source_guest_boxes": [[100, 840, 280, 1020]],
                 "source_guest_boxes_unknown": False, "host_asset": host_asset},
            frame=str(frame), out=str(tmp_path), pack_sha=lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest(),
            pack_read_face=lambda *a: None, pack_dropped=[],
            column=SimpleNamespace(template={"pack_layout": "portraits"}),
            fail=lambda route, reason: failed.append((route, reason)),
        )
        pack.game_host(game_run, {"blur": []})
        assert failed == [] and called == [("screenshot", HOST, "portraits")]

        # Unchecked still fails with PACK_FRAME_GUESTS_UNCHECKED.
        game_run.job["source_guest_boxes_unknown"] = True
        pack.game_host(game_run, {"blur": []})
        assert failed[-1] == ("screenshot", "PACK_FRAME_GUESTS_UNCHECKED")

        # Real large other person on game screen fails with PACK_FRAME_CONTAINS_OTHER_PERSON.
        game_run.job.update(source_guest_boxes_unknown=False, source_person_boxes=[], source_guest_boxes=[[120, 450, 720, 1080]])
        pack.game_host(game_run, {"blur": []})
        assert failed[-1] == ("screenshot", "PACK_FRAME_CONTAINS_OTHER_PERSON")
    finally:
        pack.collage = orig_collage




def test_sc_and_danmaku_colon_prefixes_preserved_on_cover_without_becoming_collab_guests():
    # Host reads a viewer SC aloud on her own audio track: `SC：...` and `弹幕：...` stay intact (neither stripped to bare quote
    # when matching a host cue, nor dropped when condensed), and never register "SC" as a missing collab guest.
    track = _track((HOST, "松口松口疼死我了"), (HOST, "不要吃我呀"), (HOST, "就要吃，就要吃panda"))
    lines = ["sc:松口松口！", "SC：别吃panda！", "弹幕：不是一坨"]
    got = cover_guests.attributed_lines(track, {}, lines, [HOST], host_label=HOST)
    assert got == ["SC：松口松口！", "SC：别吃panda！", "弹幕：不是一坨"]
    speakers = cover_guests.line_speakers(track, {}, got, [HOST], host_label=HOST)
    assert speakers == [None, None, None]
    assert cover_guests.clip_guests(track, {}, [HOST], speakers, host_label=HOST) == []
