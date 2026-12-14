"""The font a cover was drawn in reaches the next cover's job, by both records the rotation reads (h1212-v3-finish-3).

12-12 replay: every job's `recent_font_ids` was [] across twelve covers.  The job reads `font_id` off the recent-cover rows
(step6_cover._lane_covers -> cover_fonts.recent_font_ids), but step 6 never wrote it into `cover_route.chosen`, the cross-task
history (cover_scope.note) copied a fixed key list without it, and its row replaces the candidates row of the same cover.
The keys the rotation reads back are one tuple (step6_cover_types.ROTATION_KEYS) that every writer and the reader follow.

Offline fakes only: no network, no SSH, no paid API calls."""
from __future__ import annotations

import json
import re
import typing

from cover_u608_fakes import fake_cover
from fakes import FakeCpa, FakeRemote, cover_verdict, make_ctx, srt
from test_cover_u608_flow import _title

from src.autoslice.manual_lane import cover_fonts, cover_scope, step6_cover, step6_title
from src.autoslice.manual_lane.adapters import RemoteResult
from src.autoslice.manual_lane import step6_cover_types

FONT = "rounded_heavy"


def _step6(tmp_path):
    """Step 6 on a fake host whose renderer drew every candidate in FONT (render.style_selection, as render_cover records it)."""
    def remote_script(name, body, remote):
        if name.startswith("s6-cover-job"):
            job = json.loads(remote.files[f"/r/clip/cover/{re.search(r'cover/(job-[^ ]+[.]json)', body).group(1)}"])
            render = {"measured_lines": [{"x": 300, "y": 40, "w": 600, "h": 180}], "layout": "top", "composition": "peers_equal",
                      "template_id": job.get("layout_target") or "top-two", "style_id": "s1",
                      "style_selection": {"style_id": "s1", "font_id": FONT, "font_sha256": "f" * 64}}
            fake_cover(remote, "/r/clip", rows=[("screenshot", cover_verdict(people=("李豆沙",), face=(1250, 300, 1650, 760)))],
                       calls=[], body=body, extra={"screenshot": {"render": render}})
        return RemoteResult(0, "", "")

    ctx = make_ctx(tmp_path, remote=FakeRemote(on_script=remote_script), cpa=FakeCpa([_title(["小李不行吗"])]))
    (ctx.clip_dir / "subs").mkdir(parents=True)
    (ctx.clip_dir / "subs/final.srt").write_text(srt(3), encoding="utf-8")
    result = step6_title.step6_title_cover(ctx)
    assert result.ok, (result.reason, result.note, result.process)
    return ctx


def test_step6_records_the_drawn_font_and_the_next_cover_of_the_task_reads_it(tmp_path):
    ctx = _step6(tmp_path)
    chosen = json.loads((ctx.clip_dir / "title/candidates.json").read_text(encoding="utf-8"))["cover_route"]["chosen"]
    assert chosen.get("font_id") == FONT
    assert set(step6_cover_types.ROTATION_KEYS) <= set(chosen), "step 6's record leaves out a key the rotation reads"
    sibling = make_ctx(tmp_path / "sibling", remote=FakeRemote(), cpa=FakeCpa([]))
    sibling.clip_dir = ctx.clip_dir.parent / "next-clip"
    rows = step6_cover._lane_covers(sibling)
    assert [r.get("font_id") for r in rows] == [FONT]
    assert cover_fonts.recent_font_ids(rows) == [FONT]


def test_the_cross_task_history_keeps_the_font_when_its_row_replaces_the_candidates_row(tmp_path, monkeypatch):
    """A peer task's cover is read twice, from its candidates record and from the history; the history row (same task, clip,
    time and template) is read last and replaces the other, so it must carry every key the rotation reads."""
    root = tmp_path / "lane"
    peer_clip = root / "peer-task" / "clips" / "c-peer"
    (peer_clip / "title").mkdir(parents=True)
    route = {"method": "skill.candidates", "at": "2026-12-12T10:00:00Z", "recording_date": "2026-12-10",
             "peers": {"names": [step6_cover.channel.HOST]},
             "chosen": {"route": "screenshot", "main_emote": None, "style_id": "s1", "host_side": "right", "layout": "top",
                        "composition_key": ["screenshot", "a", "b"], "background_id": None, "template_id": "top-two",
                        "font_id": FONT}}
    (peer_clip / "title/candidates.json").write_text(json.dumps({"cover_route": route}), encoding="utf-8")
    monkeypatch.setattr(cover_scope, "for_context", lambda _ctx: root)
    peer = make_ctx(tmp_path / "p", remote=FakeRemote(), cpa=FakeCpa([]))
    peer.clip_dir = peer_clip
    cover_scope.note(peer, route)
    history = json.loads((root / f".cover-history-{step6_cover.channel.PROFILE_ID}.jsonl").read_text(encoding="utf-8"))
    assert history["route"]["chosen"].get("font_id") == FONT
    keys = step6_cover_types.ROTATION_KEYS
    assert {k: history["route"]["chosen"][k] for k in keys} == {k: route["chosen"][k] for k in keys}

    ours = make_ctx(tmp_path / "o", remote=FakeRemote(), cpa=FakeCpa([]))
    ours.clip_dir = root / "our-task" / "clips" / "c-ours"
    ours.clip_dir.mkdir(parents=True)
    rows = step6_cover._lane_covers(ours)
    assert len(rows) == 1 and rows[0].get("font_id") == FONT
    assert set(keys) <= set(rows[0])
    assert cover_fonts.recent_font_ids(rows) == [FONT]


def test_every_key_the_rotation_reads_back_is_in_both_typed_records():
    """Scan (b) of h1212-v3-finish-3: a key read back with no field to carry it is the 12-12 defect again."""
    keys = set(step6_cover_types.ROTATION_KEYS)
    assert keys <= set(typing.get_type_hints(step6_cover_types.CoverChoice, localns={"JsonValue": object}))
    assert keys <= set(step6_cover_types.RecentCover.__annotations__)
